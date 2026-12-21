import asyncio
from collections import deque
import logging
import socket
import sys
import threading
from typing import Any, Callable, Deque, Dict, Optional, Tuple, cast

from app.models.raw_event import RawEvent
from app.receiver.metrics import ReceiverMetrics
from app.receiver.protocol import DEFAULT_MAX_UDP_PAYLOAD_BYTES, SyslogUDPProtocol

logger = logging.getLogger(__name__)

DEFAULT_UDP_HOST = "0.0.0.0"
DEFAULT_UDP_PORT = 5514
DEFAULT_QUEUE_SIZE = 10_000
DEFAULT_SO_RCVBUF = 4 * 1024 * 1024  # 4MB theo NFR-03, TDD v2 Mục 2.1 & tiêu chuẩn DoD N42-13
_SELECTOR_STARTUP_TIMEOUT_SEC = 5.0


def expected_min_rcvbuf_readback(requested_bytes: int) -> int:
    """Tính ngưỡng SO_RCVBUF readback tối thiểu kỳ vọng theo hệ điều hành.

    Linux nhân đôi giá trị SO_RCVBUF cho kernel bookkeeping (socket(7)),
    trong khi Windows giữ nguyên giá trị được cấp phát.
    """
    if sys.platform.startswith("linux"):
        return 2 * requested_bytes
    return requested_bytes


def _require_int(value: int, name: str, *, min_value: int, max_value: Optional[int] = None) -> int:
    """Xác thực tham số số nguyên thuần (từ chối bool/float) trong miền hợp lệ."""
    if type(value) is not int:
        raise ValueError(f"{name} phải là số nguyên (không phải {type(value).__name__}), nhận được: {value!r}")
    if value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} phải <= {max_value}, nhận được: {value}")
    return value


def _is_proactor_loop(loop: asyncio.AbstractEventLoop) -> bool:
    """Kiểm tra event loop hiện tại có phải Windows ProactorEventLoop hay không."""
    proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
    return proactor_cls is not None and isinstance(loop, proactor_cls)


class _ThreadSafeDatagramTransport:
    """Proxy an toàn đa luồng cho DatagramTransport chạy trên SelectorEventLoop riêng."""

    def __init__(
        self,
        raw_transport: asyncio.DatagramTransport,
        selector_loop: asyncio.AbstractEventLoop,
        selector_thread_id: int,
    ) -> None:
        self._raw_transport = raw_transport
        self._selector_loop = selector_loop
        self._selector_thread_id = selector_thread_id
        self._closing = False
        self._sock = raw_transport.get_extra_info("socket")
        self._sockname = raw_transport.get_extra_info("sockname")

    def _run_on_selector(self, fn: Callable[[], Any], *, wait: bool = True, timeout: float = 2.0) -> None:
        if threading.get_ident() == self._selector_thread_id:
            fn()
            return
        if self._selector_loop.is_closed():
            return

        done = threading.Event() if wait else None

        def _invoke() -> None:
            try:
                fn()
            finally:
                if done is not None:
                    done.set()

        try:
            self._selector_loop.call_soon_threadsafe(_invoke)
        except RuntimeError:
            return
        if done is not None:
            done.wait(timeout=timeout)

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name == "socket" and self._sock is not None:
            return self._sock
        if name == "sockname" and self._sockname is not None:
            return self._sockname
        return self._raw_transport.get_extra_info(name, default)

    def is_closing(self) -> bool:
        return self._closing or self._raw_transport.is_closing()

    def pause_reading(self) -> None:
        self._run_on_selector(self._raw_transport.pause_reading, wait=True)

    def resume_reading(self) -> None:
        self._run_on_selector(self._raw_transport.resume_reading, wait=True)

    def sendto(self, data: bytes, addr: Any = None) -> None:
        self._run_on_selector(lambda: self._raw_transport.sendto(data, addr), wait=False)

    def close(self) -> None:
        self._closing = True
        self._run_on_selector(self._raw_transport.close, wait=True)

    def abort(self) -> None:
        self._closing = True
        self._run_on_selector(self._raw_transport.abort, wait=True)

    def get_protocol(self) -> Any:
        return self._raw_transport.get_protocol()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw_transport, name)


class _BoundedEventLoopBridge:
    """Cầu nối chuyển RawEvent có giới hạn từ selector thread sang main event loop.

    Giới hạn số phần tử chờ chuyển tối đa bằng ``max_pending`` và chỉ đăng ký tối đa
    một callback flush tại một thời điểm trên ``caller_loop``, tránh tích tụ callback
    và payload ngoài ``queue_size`` khi event loop chính chậm hoặc bị chặn.
    """

    def __init__(
        self,
        caller_loop: asyncio.AbstractEventLoop,
        caller_thread_id: int,
        metrics: ReceiverMetrics,
        max_pending: int,
    ) -> None:
        self._caller_loop = caller_loop
        self._caller_thread_id = caller_thread_id
        self._metrics = metrics
        self._max_pending = max(1, max_pending)
        self._protocol: Optional[SyslogUDPProtocol] = None
        self._lock = threading.Lock()
        self._pending: Deque[Tuple[RawEvent, int]] = deque()
        self._flush_scheduled: bool = False
        self._closed: bool = False
        self._warned_full_episode: bool = False

    def bind_protocol(self, protocol: SyslogUDPProtocol) -> None:
        self._protocol = protocol

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def flush_scheduled(self) -> bool:
        with self._lock:
            return self._flush_scheduled

    def submit(self, event: RawEvent, epoch: int) -> None:
        proto = self._protocol
        if threading.get_ident() == self._caller_thread_id:
            if proto is not None:
                proto.enqueue_event(event, epoch=epoch)
            return

        need_schedule = False
        dropped = False
        should_warn = False

        with self._lock:
            if self._closed or proto is None or self._caller_loop.is_closed():
                if proto is not None:
                    self._metrics.record_handoff_drop(epoch)
                return
            if len(self._pending) >= self._max_pending:
                dropped = True
                if not self._warned_full_episode:
                    self._warned_full_episode = True
                    should_warn = True
            else:
                self._pending.append((event, epoch))
                if not self._flush_scheduled:
                    self._flush_scheduled = True
                    need_schedule = True

        if dropped:
            self._metrics.record_handoff_drop(epoch)
            if should_warn:
                logger.warning(
                    "UDP selector handoff buffer is full (%d items); dropping packet from %s",
                    self._max_pending,
                    event.source_ip,
                )
            return

        if need_schedule:
            try:
                self._caller_loop.call_soon_threadsafe(self.flush)
            except RuntimeError:
                self.close_and_clear(record_drops=True)

    def flush(self) -> None:
        proto = self._protocol
        if proto is None:
            with self._lock:
                self._pending.clear()
                self._flush_scheduled = False
            return

        with self._lock:
            if self._closed or not self._pending:
                self._flush_scheduled = False
                self._warned_full_episode = False
                return
            batch = list(self._pending)
            self._pending.clear()
            self._warned_full_episode = False

        next_idx = 0
        try:
            for idx, (event, epoch) in enumerate(batch):
                if self._closed:
                    break
                try:
                    proto.enqueue_event(event, epoch=epoch)
                except Exception as exc:
                    self._metrics.record_error(epoch)
                    logger.error(
                        "Unexpected error while flushing buffered UDP event from %s: %s",
                        event.source_ip,
                        exc,
                        exc_info=True,
                    )
                next_idx = idx + 1
        finally:
            if next_idx < len(batch):
                for _, rem_epoch in batch[next_idx:]:
                    self._metrics.record_handoff_drop(rem_epoch)
            batch.clear()
            with self._lock:
                if not self._closed and self._pending and not self._caller_loop.is_closed():
                    try:
                        self._caller_loop.call_soon(self.flush)
                        self._flush_scheduled = True
                    except RuntimeError:
                        dropped_epochs = [epoch for _, epoch in self._pending]
                        self._pending.clear()
                        self._flush_scheduled = False
                        for rem_epoch in dropped_epochs:
                            self._metrics.record_handoff_drop(rem_epoch)
                else:
                    self._flush_scheduled = False

    def begin_shutdown(self) -> None:
        """Ngừng nhận thêm gói và ngăn flush() đẩy thêm vào queue chính khi đang stop()."""
        with self._lock:
            self._closed = True
            self._flush_scheduled = False
            self._warned_full_episode = False

    def close_and_clear(self, *, record_drops: bool = False) -> None:
        dropped_epochs: list[int] = []
        with self._lock:
            self._closed = True
            if record_drops and self._pending:
                dropped_epochs = [epoch for _, epoch in self._pending]
            self._pending.clear()
            self._flush_scheduled = False
            self._warned_full_episode = False
        for epoch in dropped_epochs:
            self._metrics.record_handoff_drop(epoch)


class SyslogReceiverServer:
    """Quản lý vòng đời máy chủ tiếp nhận Syslog UDP (Module M1 - BE1)."""

    def __init__(
        self,
        host: str = DEFAULT_UDP_HOST,
        port: int = DEFAULT_UDP_PORT,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        queue: Optional[asyncio.Queue[RawEvent]] = None,
        metrics: Optional[ReceiverMetrics] = None,
        so_rcvbuf: int = DEFAULT_SO_RCVBUF,
        max_payload_bytes: int = DEFAULT_MAX_UDP_PAYLOAD_BYTES,
        device_cache=None,
    ) -> None:
        _require_int(port, "port", min_value=0, max_value=65535)
        if queue is None:
            _require_int(queue_size, "queue_size", min_value=1)
        _require_int(so_rcvbuf, "so_rcvbuf", min_value=0)
        _require_int(max_payload_bytes, "max_payload_bytes", min_value=1)

        self.device_cache = device_cache
        self.host = host
        self.port = port
        self.queue_size = queue.maxsize if queue is not None else queue_size
        self.queue: asyncio.Queue[RawEvent] = queue if queue is not None else asyncio.Queue(maxsize=queue_size)
        self.metrics: ReceiverMetrics = metrics or ReceiverMetrics()
        self.so_rcvbuf = so_rcvbuf
        self.max_payload_bytes = max_payload_bytes
        self.transport: Optional[asyncio.DatagramTransport] = None
        self.protocol: Optional[SyslogUDPProtocol] = None
        self._is_running: bool = False
        self._accepting_events: bool = False
        self._lifecycle_lock: asyncio.Lock = asyncio.Lock()
        self._selector_loop: Optional[asyncio.AbstractEventLoop] = None
        self._selector_thread: Optional[threading.Thread] = None
        self._handoff_bridge: Optional[_BoundedEventLoopBridge] = None

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def bound_port(self) -> int:
        """Trả về port thực tế socket đang bind (hữu ích khi bind port 0)."""
        if self.transport:
            sockname = self.transport.get_extra_info("sockname")
            if sockname and len(sockname) > 1:
                return sockname[1]
        return self.port

    @property
    def rcvbuf_size(self) -> Optional[int]:
        """Trả về kích thước thực tế của socket receive buffer (SO_RCVBUF)."""
        if self.transport:
            sock = self.transport.get_extra_info("socket")
            if sock:
                return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        return None

    async def start(self) -> None:
        """Khởi động lắng nghe UDP socket trên cổng cấu hình."""
        async with self._lifecycle_lock:
            if self._is_running:
                logger.warning("SyslogReceiverServer is already running on %s:%d", self.host, self.port)
                return

            self._accepting_events = True
            transport: Optional[asyncio.DatagramTransport] = None
            try:
                loop = asyncio.get_running_loop()
                if _is_proactor_loop(loop):
                    # Windows ProactorEventLoop bỏ qua datagram UDP 0-byte trong _loop_reading();
                    # chạy socket UDP trên SelectorEventLoop riêng để giữ đúng hợp đồng TC-ING-002.
                    transport, protocol = await self._start_on_selector_thread(loop)
                else:
                    transport, protocol = await loop.create_datagram_endpoint(
                        lambda: SyslogUDPProtocol(
                            queue=self.queue,
                            metrics=self.metrics,
                            max_payload_bytes=self.max_payload_bytes,
                            device_cache=self.device_cache,
                        ),
                        local_addr=(self.host, self.port),
                    )

                # Cấu hình SO_RCVBUF tối thiểu 4MB phòng chống tràn đệm tầng nhân hệ điều hành (DoD N42-13)
                sock = transport.get_extra_info("socket")
                if sock and self.so_rcvbuf > 0:
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.so_rcvbuf)
                    except OSError as err:
                        logger.warning("Could not set SO_RCVBUF to %d: %s", self.so_rcvbuf, err)

                self.transport = transport
                self.protocol = protocol
                actual_rcvbuf = self.rcvbuf_size
                if self.so_rcvbuf > 0 and actual_rcvbuf is not None:
                    expected_min = expected_min_rcvbuf_readback(self.so_rcvbuf)
                    if actual_rcvbuf < expected_min:
                        logger.warning(
                            "OS capped SO_RCVBUF: requested=%d, expected_min_readback=%d, actual=%d "
                            "(on Linux check net.core.rmem_max)",
                            self.so_rcvbuf,
                            expected_min,
                            actual_rcvbuf,
                        )
                self._is_running = True
            except BaseException:
                self._is_running = False
                self._accepting_events = False
                self._cleanup_selector_sync(transport=transport)
                self.transport = None
                self.protocol = None
                raise

            logger.info(
                "Syslog UDP Receiver listening on %s:%d (queue_size=%d, requested_SO_RCVBUF=%d, actual_SO_RCVBUF=%s)",
                self.host,
                self.bound_port,
                self.queue_size,
                self.so_rcvbuf,
                actual_rcvbuf,
            )

    def _cleanup_selector_sync(
        self,
        transport: Optional[asyncio.DatagramTransport] = None,
        selector_loop: Optional[asyncio.AbstractEventLoop] = None,
        selector_thread: Optional[threading.Thread] = None,
    ) -> None:
        """Đóng transport, dừng SelectorEventLoop và chờ thread nền thoát an toàn."""
        target_transport = transport or self.transport
        if target_transport is not None and not target_transport.is_closing():
            target_transport.close()

        target_loop = selector_loop if selector_loop is not None else self._selector_loop
        target_thread = selector_thread if selector_thread is not None else self._selector_thread
        bridge = self._handoff_bridge
        if selector_loop is None:
            self._selector_loop = None
            self._handoff_bridge = None
        if selector_thread is None:
            self._selector_thread = None

        if bridge is not None:
            bridge.begin_shutdown()
        if target_loop is not None and not target_loop.is_closed():
            try:
                target_loop.call_soon_threadsafe(target_loop.stop)
            except RuntimeError:
                pass
        if target_thread is not None and target_thread.is_alive():
            target_thread.join(timeout=2.0)

        if bridge is not None:
            bridge.close_and_clear(record_drops=True)

    async def _start_on_selector_thread(
        self,
        caller_loop: asyncio.AbstractEventLoop,
    ) -> tuple[asyncio.DatagramTransport, SyslogUDPProtocol]:
        """Mở UDP endpoint trên SelectorEventLoop riêng khi caller dùng ProactorEventLoop."""
        caller_thread_id = threading.get_ident()
        ready_event = threading.Event()
        abort_event = threading.Event()
        state_lock = threading.Lock()
        startup_state: Dict[str, Any] = {}
        bridge = _BoundedEventLoopBridge(
            caller_loop=caller_loop,
            caller_thread_id=caller_thread_id,
            metrics=self.metrics,
            max_pending=self.queue_size,
        )

        def _enqueue_from_protocol(event: RawEvent, epoch: int) -> None:
            if not self._accepting_events:
                self.metrics.record_handoff_drop(epoch)
                return
            bridge.submit(event, epoch)

        def _thread_main() -> None:
            selector_loop = asyncio.SelectorEventLoop()
            asyncio.set_event_loop(selector_loop)
            selector_thread_id = threading.get_ident()

            with state_lock:
                if abort_event.is_set():
                    startup_state["loop_closed"] = True
                    selector_loop.close()
                    ready_event.set()
                    return
                startup_state["selector_loop"] = selector_loop

            async def _open_endpoint() -> tuple[asyncio.DatagramTransport, SyslogUDPProtocol]:
                return await selector_loop.create_datagram_endpoint(
                    lambda: SyslogUDPProtocol(
                        queue=self.queue,
                        metrics=self.metrics,
                        max_payload_bytes=self.max_payload_bytes,
                        device_cache=self.device_cache,
                        enqueue_callback=_enqueue_from_protocol,
                    ),
                    local_addr=(self.host, self.port),
                )

            raw_transport: Optional[asyncio.DatagramTransport] = None
            open_task: Optional[asyncio.Task[tuple[asyncio.DatagramTransport, SyslogUDPProtocol]]] = None
            try:
                open_task = selector_loop.create_task(_open_endpoint())
                with state_lock:
                    startup_state["open_task"] = open_task
                raw_transport, protocol = selector_loop.run_until_complete(open_task)
                proxy_transport = _ThreadSafeDatagramTransport(
                    raw_transport=raw_transport,
                    selector_loop=selector_loop,
                    selector_thread_id=selector_thread_id,
                )
                protocol.transport = cast(asyncio.DatagramTransport, proxy_transport)
                bridge.bind_protocol(protocol)
                with state_lock:
                    startup_state["raw_transport"] = raw_transport
                    if abort_event.is_set():
                        if not raw_transport.is_closing():
                            raw_transport.close()
                        selector_loop.run_until_complete(asyncio.sleep(0))
                        startup_state["loop_closed"] = True
                        selector_loop.close()
                        ready_event.set()
                        return
                    startup_state["transport"] = proxy_transport
                    startup_state["protocol"] = protocol
            except BaseException as exc:
                with state_lock:
                    startup_state["error"] = exc
                    startup_state["loop_closed"] = True
                ready_event.set()
                try:
                    pending = [t for t in asyncio.all_tasks(selector_loop) if not t.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        selector_loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                finally:
                    selector_loop.close()
                return

            ready_event.set()
            try:
                if not abort_event.is_set():
                    selector_loop.run_forever()
            finally:
                try:
                    if raw_transport is not None and not raw_transport.is_closing():
                        raw_transport.close()
                    selector_loop.run_until_complete(asyncio.sleep(0))
                    pending = [t for t in asyncio.all_tasks(selector_loop) if not t.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        selector_loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                finally:
                    with state_lock:
                        startup_state["loop_closed"] = True
                    selector_loop.close()

        def _cleanup_aborted_start() -> None:
            abort_event.set()
            bridge.begin_shutdown()
            with state_lock:
                sel_loop = startup_state.get("selector_loop")
                loop_closed = startup_state.get("loop_closed", False)
                raw_tr = startup_state.get("raw_transport")
                open_task_ref = startup_state.get("open_task")
            if sel_loop is not None and not loop_closed:

                def _stop_loop_and_close() -> None:
                    if open_task_ref is not None and not open_task_ref.done():
                        open_task_ref.cancel()
                    if raw_tr is not None and not raw_tr.is_closing():
                        raw_tr.close()
                    if open_task_ref is None or open_task_ref.done():
                        sel_loop.stop()

                try:
                    sel_loop.call_soon_threadsafe(_stop_loop_and_close)
                except RuntimeError:
                    pass
            if thread.is_alive():
                thread.join(timeout=2.0)
            bridge.close_and_clear(record_drops=True)

        thread = threading.Thread(
            target=_thread_main,
            name=f"syslog-udp-selector-{self.port}",
            daemon=True,
        )
        thread.start()
        try:
            ready = await asyncio.to_thread(ready_event.wait, _SELECTOR_STARTUP_TIMEOUT_SEC)
            if not ready:
                raise TimeoutError("Timed out waiting for UDP SelectorEventLoop thread to start")
            if "error" in startup_state:
                raise startup_state["error"]
            if "transport" not in startup_state or "protocol" not in startup_state:
                raise TimeoutError("Timed out waiting for UDP SelectorEventLoop thread to start")
        except BaseException:
            _cleanup_aborted_start()
            raise

        self._selector_loop = startup_state["selector_loop"]
        self._selector_thread = thread
        self._handoff_bridge = bridge
        return cast(asyncio.DatagramTransport, startup_state["transport"]), startup_state["protocol"]

    def status_snapshot(self) -> Dict[str, Any]:
        """Trả về ảnh chụp cấu hình socket, độ sâu queue và metrics hiện tại (N42-32)."""
        return {
            "host": self.host,
            "port": self.bound_port,
            "is_running": self._is_running,
            "requested_so_rcvbuf": self.so_rcvbuf,
            "actual_so_rcvbuf": self.rcvbuf_size,
            "max_payload_bytes": self.max_payload_bytes,
            "queue_size": self.queue_size,
            "queue_depth": self.queue.qsize(),
            "metrics": self.metrics.snapshot(),
        }

    async def stop(self) -> None:
        """Dừng lắng nghe UDP socket và giải phóng tài nguyên (Graceful Shutdown)."""
        async with self._lifecycle_lock:
            if not self._is_running:
                return

            self._is_running = False
            bridge = self._handoff_bridge
            self._handoff_bridge = None
            if bridge is not None:
                bridge.begin_shutdown()
            if self.transport and not self.transport.is_closing():
                self.transport.close()

            selector_loop = self._selector_loop
            selector_thread = self._selector_thread
            self._selector_loop = None
            self._selector_thread = None

            if selector_loop is not None and not selector_loop.is_closed():
                try:
                    selector_loop.call_soon_threadsafe(selector_loop.stop)
                except RuntimeError:
                    pass
            if selector_thread is not None and selector_thread.is_alive():
                await asyncio.to_thread(selector_thread.join, 2.0)

            if bridge is not None:
                bridge.close_and_clear(record_drops=True)
            self._accepting_events = False
            logger.info("Syslog UDP Receiver stopped on %s:%d", self.host, self.port)
