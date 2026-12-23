"""Bounded IOS XR console operations. No device connection is made at import/startup."""

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import threading
import time
from uuid import uuid4

from .control_output import TAIL_SECONDS, capture_output, configured_rest_urls, deliver, output_settings
from .transport import lab_address

try:
    import telnetlib
except ImportError:  # Python 3.13 removed telnetlib; the QA image uses Python 3.12.
    telnetlib = None


INTERFACE = "GigabitEthernet0/0/0/0"
SHOW_INTERFACE = "show interfaces " + INTERFACE
CYCLE_ACTIONS = {"cycle", "bgp_cycle"}
DOWN_ACTIONS = {"port_down", "bgp_down"}
UP_ACTIONS = {"port_up", "bgp_up"}
OUTPUT_ACTIONS = CYCLE_ACTIONS | DOWN_ACTIONS | UP_ACTIONS | {"link_flap"}
OUTPUT_CHANNELS = ("udp", "rest", "file")
CHECK_ACTIONS = {"check", "bgp_check"}
RECOVERY_ACTIONS = {"recover", "bgp_recover"}
SUPPORTED_ACTIONS = OUTPUT_ACTIONS | CHECK_ACTIONS | RECOVERY_ACTIONS
BGP_ACTIONS = {action for action in SUPPORTED_ACTIONS if action.startswith("bgp_")}
TERMINAL_ESCAPE = rb"\x1b\[[0-?]*[ -/]*[@-~]"
PROMPT_END = rb"(?:[\x08\x20\t\r\n]|" + TERMINAL_ESCAPE + rb")*$"
PROMPT_START = rb"(?:^|[\r\n])(?:" + TERMINAL_ESCAPE + rb")*"
PROMPT = re.compile(PROMPT_START + rb"RP/[A-Za-z0-9/]+:[\w.-]+(?:\(config[^\r\n)]*\))?#" + PROMPT_END)
NXOS_PROMPT = re.compile(PROMPT_START + rb"[\w.-]+(?:\([^\r\n)]*\))*[#>]" + PROMPT_END)
PAGER = re.compile(rb"(?i)(?:--\s*more\s*--|press (?:any key|space) to continue)")
CONSOLE_CONFIG = re.compile(rb"\(config[^\r\n)]*\)[#>]" + PROMPT_END)
VERSION_RESPONSE_TIMEOUT = 20
PROMPT_REDRAW_TIMEOUT = 5
LOGIN_PROMPTS = [
    PROMPT,
    re.compile(rb"(?i)(?:^|[\r\n])(?:Username|(?:[\w.-]+\s+)?login):[ \t]*$"),
    re.compile(rb"(?i)(?:^|[\r\n])Password:[ \t]*$"),
    re.compile(rb"(?i)Press RETURN to get started\."),
]
DEVICE_PROFILES = {
    "xrv": {"vendor": "Cisco", "model": "XRv", "platform": "IOS XR"},
    "nexus": {"vendor": "Cisco", "model": "Nexus", "platform": "NX-OS"},
}
ERROR = re.compile(r"(?im)^\s*(?:%\s*(?:Invalid|Failed|Error|Ambiguous|Incomplete)|!!%|.*commit.*failed)")
TERMINAL = {"completed", "stopped", "failed", "restore_required"}
CONNECTION_TTL_SECONDS = 30 * 60
MAX_CONNECTIONS = 16


class DeviceError(RuntimeError):
    """Only fixed, credential-free messages from our adapter may reach the UI."""


def failure_reason(exc):
    if isinstance(exc, TimeoutError):
        return "TCP_TIMEOUT", "Kết nối mạng tới console bị timeout; kiểm tra Tailscale, server và cổng console"
    if isinstance(exc, ConnectionRefusedError):
        return "TCP_REFUSED", "Console từ chối kết nối; kiểm tra node đang chạy và số cổng"
    if isinstance(exc, EOFError):
        return "CONSOLE_CLOSED", "Console đã đóng kết nối trước khi hoàn tất"
    if isinstance(exc, DeviceError):
        return "DEVICE_ERROR", str(exc)
    if isinstance(exc, OSError):
        return "CONNECTION_OR_IO_ERROR", "Lỗi kết nối hoặc ghi bằng chứng; kiểm tra mạng và thư mục kết quả"
    return "CONTROL_ERROR", "Không hoàn tất được thao tác; cần kiểm tra thiết bị"


def now():
    return datetime.now(timezone.utc).isoformat()


def link_flap_plan(body):
    """Operator attestation of the deployed rule, never a fallback to repository seeds."""
    rule = body.get("link_flap_rule")
    if not isinstance(rule, dict) or set(rule) != {"min_transitions", "window_seconds", "interface_layer", "verified"}:
        raise ValueError("Cần đối chiếu và nhập rule Link Flap đang áp dụng ở hệ thống nhận")
    if rule["verified"] is not True or rule["interface_layer"] != "physical":
        raise ValueError("Cần xác nhận rule đang bật, áp dụng cho cổng này và đếm lớp physical")
    threshold, window = rule["min_transitions"], rule["window_seconds"]
    if type(threshold) is not int or not 1 <= threshold <= 20:
        raise ValueError("Lượt Link Flap hỗ trợ ngưỡng từ 1 đến 20 chuyển trạng thái vật lý")
    if type(window) is not int or not 1 <= window <= 86400:
        raise ValueError("Cửa sổ rule phải từ 1 đến 86400 giây")
    cycles = (threshold + 1) // 2
    if (2 * cycles - 1) * body.get("hold_seconds", 10) >= window:
        raise ValueError("Khoảng nghỉ đã chiếm hết cửa sổ rule; cần giảm khoảng nghỉ")
    return {**rule, "cycles": cycles}


def link_flap_source_times(sequence):
    """Read IOS XR source times without rewriting logs or assuming a device timezone."""
    result = []
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    for _, payload in sequence:
        header = payload.partition("%")[0]
        match = re.search(
            r"(?:LC|RP|SP|RSP|DRP)/\d+/[A-Za-z0-9]+/CPU\d+:\s*("
            + "|".join(months)
            + r")\s+(\d{1,2})\s+(?:(\d{4})\s+)?(\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?)(?![\d.])",
            header,
        )
        if not match:
            raise DeviceError("Không xác minh được thời gian nguồn trong log vật lý IOS XR")
        stamp = datetime.fromisoformat(
            f'{match[3] or "2000"}-{months.index(match[1]) + 1:02d}-{int(match[2]):02d}T{match[4]}'
        )
        # Anchor to a leap year; allow only the normal December -> January rollover.
        if not match[3] and result and result[-1].month == 12 and stamp.month == 1:
            stamp = stamp.replace(year=result[-1].year + 1)
        elif not match[3] and result:
            stamp = stamp.replace(year=result[-1].year)
        result.append(stamp)
    return result


def settings():
    values = {key: os.getenv("QA_CONTROL_" + key.upper(), "") for key in ("host", "port", "username", "password")}
    if not all(values.values()) or telnetlib is None:
        raise ValueError("Cần Python 3.12 và QA_CONTROL_HOST/PORT/USERNAME/PASSWORD ở backend")
    try:
        port = int(values["port"])
    except ValueError:
        raise ValueError("QA_CONTROL_PORT phải là số cổng console") from None
    if not 1 <= port <= 65535 or any(c in values["username"] + values["password"] for c in "\r\n"):
        raise ValueError("Cấu hình console không hợp lệ")
    values["port"] = port
    return values


def browser_settings(body):
    if set(body) - {"device_type"} != {"vendor", "host", "port", "username", "password"} or body["vendor"] != "cisco":
        raise ValueError("Hiện chỉ hỗ trợ kết nối thiết bị Cisco")
    device_type = body.get("device_type", "xrv")
    if not isinstance(device_type, str) or device_type not in DEVICE_PROFILES:
        raise ValueError("Chọn loại thiết bị Cisco XRv hoặc Nexus")
    host, port = body["host"], body["port"]
    if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Cần địa chỉ IPv4 và cổng console hợp lệ")
    try:
        address = IPv4Address(host.strip())
    except ValueError:
        raise ValueError("Cần địa chỉ IPv4 của PNETLab") from None
    if not lab_address(address, allow_shared=True):
        raise ValueError("Chỉ hỗ trợ địa chỉ lab hoặc Tailscale")
    endpoint = f"{address}:{port}"
    default_endpoint = f'{os.getenv("QA_CONTROL_HOST", "")}:{os.getenv("QA_CONTROL_PORT", "")}'
    allowed = {default_endpoint: os.getenv("QA_CONTROL_SYSLOG_TAG", "")}
    for entry in os.getenv("QA_CONTROL_ALLOWED_ENDPOINTS", "").split(","):
        target, separator, tag = entry.strip().partition("=")
        allowed[target] = tag if separator else allowed.get(target, "")
    if endpoint not in allowed:
        raise ValueError("IP và cổng chưa được phép trong QA_CONTROL_ALLOWED_ENDPOINTS của backend")
    for key, limit in (("username", 128), ("password", 256)):
        value = body[key]
        if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
            raise ValueError("Tên đăng nhập hoặc mật khẩu console không hợp lệ")
    if telnetlib is None:
        raise ValueError("Kết nối console cần Python 3.12")
    return {
        "host": str(address),
        "port": port,
        "username": body["username"],
        "password": body["password"],
        "syslog_tag": allowed[endpoint],
        "device_type": device_type,
    }


def bgp_target(peer=None, asn=None):
    """Only a configured default-VRF IPv4 lab neighbor may be changed."""
    peer = os.getenv("QA_CONTROL_BGP_PEER", "") if peer is None else peer
    asn = os.getenv("QA_CONTROL_BGP_AS", "") if asn is None else asn
    if not (peer and asn):
        raise ValueError("KB-05 cần QA_CONTROL_BGP_PEER và QA_CONTROL_BGP_AS")
    try:
        address = IPv4Address(peer)
    except ValueError:
        raise ValueError("Peer KB-05 phải là IPv4 trong lab 10.10.0.0/16") from None
    if address not in IPv4Network("10.10.0.0/16"):
        raise ValueError("Peer KB-05 phải là IPv4 trong lab 10.10.0.0/16")
    if not re.fullmatch(r"[0-9]{1,10}", asn) or not 1 <= int(asn) <= 4294967295:
        raise ValueError("AS cục bộ của KB-05 không hợp lệ")
    return {"peer": str(address), "asn": int(asn)}


class Console:
    def __init__(self, config):
        self.config = config
        self.conn = None

    def __enter__(self):
        self.conn = telnetlib.Telnet(self.config["host"], self.config["port"], timeout=5)
        try:
            prompts = [*LOGIN_PROMPTS, NXOS_PROMPT]
            # Read any existing login prompt before sending a blank line to wake the console.
            index, _, data = self.conn.expect(prompts, timeout=0.5)
            if index < 0:
                self.conn.write(b"\r")
            deadline = time.monotonic() + 20
            username_sent = password_sent = return_sent = False
            while time.monotonic() < deadline:
                if index in (0, 4):
                    if CONSOLE_CONFIG.search(data):
                        raise DeviceError("Console đang có phiên cấu hình; cần kiểm tra thủ công")
                    prompt = PROMPT if index == 0 else NXOS_PROMPT
                    if prompt is PROMPT:
                        # Set the terminal length before requesting multiline IOS XR output.
                        self.command("terminal length 0")
                    self.verify_device(prompt)
                    return self
                if index == 1:
                    if password_sent:
                        raise DeviceError("Console yêu cầu đăng nhập lại; kiểm tra thông tin đăng nhập")
                    if not username_sent:
                        self.conn.write(self.config["username"].encode() + b"\r")
                        username_sent = True
                elif index == 2:
                    if not username_sent:
                        raise DeviceError("Console đang dở bước nhập mật khẩu; hãy kết thúc phiên đăng nhập thủ công")
                    if password_sent:
                        raise DeviceError("Console yêu cầu lại mật khẩu; kiểm tra thông tin đăng nhập")
                    self.conn.write(self.config["password"].encode() + b"\r")
                    password_sent = True
                elif index == 3 and not (return_sent or username_sent):
                    self.conn.write(b"\r")
                    return_sent = True
                index, _, data = self.conn.expect(prompts, timeout=max(0, deadline - time.monotonic()))
                if index < 0:
                    break
            raise DeviceError("Console không trả dấu nhắc đăng nhập hoặc dấu nhắc thiết bị Cisco")
        except Exception:
            self.conn.close()
            raise

    def __exit__(self, *_):
        if self.conn:
            self.conn.close()

    def verify_device(self, prompt):
        self.conn.write(b"show version\r")
        deadline = time.monotonic() + VERSION_RESPONSE_TIMEOUT
        pages = []
        complete = False
        for _ in range(40):
            index, _, data = self.conn.expect([prompt, PAGER], timeout=max(0, deadline - time.monotonic()))
            if index == 0 and not pages and prompt.fullmatch(data):
                # The shared console can redraw its idle prompt before the command response.
                continue
            pages.append(data)
            if index == 0:
                complete = True
                break
            if index == -1:
                break
            self.conn.write(b" ")
        else:
            raise DeviceError("Kết quả `show version` quá dài để xác nhận thiết bị")

        version = re.sub(TERMINAL_ESCAPE, b"", b"".join(pages))
        if ERROR.search(version.decode("utf-8", errors="replace")):
            raise DeviceError("Thiết bị từ chối lệnh `show version`; kiểm tra quyền của tài khoản console")
        if re.search(rb"(?i)\bCisco\s+Nexus(?:[\s0-9-]|$)", version):
            actual = "nexus"
        elif re.search(rb"(?i)\bCisco IOS XR\b", version):
            actual = "xrv"
        else:
            if not complete:
                raise DeviceError(
                    "Console chưa trả thông tin phiên bản; đóng console PNETLab đang mở rồi thử kết nối lại"
                )
            raise DeviceError("Không xác định được loại thiết bị từ `show version`; kiểm tra lại cổng console")
        expected = self.config.get("device_type", "xrv")
        if actual != expected:
            connected_model = DEVICE_PROFILES[actual]["model"]
            selected_model = DEVICE_PROFILES[expected]["model"]
            raise DeviceError(
                f"Cổng console đang nối đến Cisco {connected_model}. Nhập lại cổng của Cisco {selected_model}."
            )
        if actual == "xrv" and prompt is not PROMPT:
            raise DeviceError("Thiết bị báo IOS XR nhưng dấu nhắc console không đúng định dạng IOS XR")
        if not complete:
            # Serial consoles may omit the final prompt while the node finishes booting or prints syslog.
            # Once the platform is verified, Enter can redraw the prompt without changing the configuration.
            self.conn.write(b"\r")
            index, _, data = self.conn.expect([prompt, *LOGIN_PROMPTS[1:3]], timeout=PROMPT_REDRAW_TIMEOUT)
            if index in (1, 2):
                raise DeviceError("Console yêu cầu đăng nhập lại sau `show version`; thử kết nối lại")
            if index != 0:
                raise DeviceError(
                    "Đã xác định đúng loại thiết bị nhưng console chưa sẵn sàng. "
                    "Đợi node khởi động xong, đóng console PNETLab đang mở rồi thử lại."
                )
        if CONSOLE_CONFIG.search(data):
            raise DeviceError("Console đang có phiên cấu hình; cần kiểm tra thủ công")

    def command(self, command):
        self.conn.write(command.encode("ascii") + b"\r")
        deadline = time.monotonic() + 20
        index, _, data = self.conn.expect([PROMPT], timeout=20)
        # A shared serial console can deliver an idle prompt before the command output.
        if command == SHOW_INTERFACE and index >= 0 and PROMPT.fullmatch(data.lstrip(b"\r\n")):
            index, _, data = self.conn.expect([PROMPT], timeout=max(0, deadline - time.monotonic()))
        if index < 0:
            if command in ("terminal length 0", "show version", SHOW_INTERFACE):
                raise DeviceError(f"Không nhận được dấu nhắc IOS XR sau lệnh `{command}` trong 20 giây")
            raise DeviceError("Không nhận được dấu nhắc sau lệnh; kết quả chưa rõ")
        text = data.decode("utf-8", errors="replace")
        if ERROR.search(text):
            raise DeviceError("Thiết bị từ chối lệnh hoặc commit")
        return text

    def state(self):
        text = self.command(SHOW_INTERFACE)
        state = r"(administratively\s+down|not\s+ready|up|down)"
        match = re.search(re.escape(INTERFACE) + r" is " + state + r",\s*line protocol is " + state, text)
        if not match:
            raise DeviceError("Không xác định được trạng thái cổng IOS XR")
        return {"admin": " ".join(match[1].split()), "protocol": " ".join(match[2].split())}

    def configure(self, shutdown):
        self.command("configure")
        self.command("interface " + INTERFACE)
        self.command("shutdown" if shutdown else "no shutdown")
        self.command("commit")
        self.command("end")

    def verify(self, down=False):
        deadline = time.monotonic() + 15
        while True:
            state = self.state()
            expected = "administratively down" if down else "up"
            if state["admin"] == expected and state["protocol"] == expected:
                return state
            if time.monotonic() >= deadline:
                raise DeviceError("Trạng thái cổng chưa đạt kết quả mong đợi")
            time.sleep(1)

    def bgp_state(self, target):
        text = self.command(f'show bgp neighbors {target["peer"]}')
        peer = re.escape(target["peer"])
        header = re.search(rf"(?m)^[ \t]*BGP neighbor is {peer}(?=[,\s]|$)", text)
        if not header:
            raise DeviceError("Không tìm thấy peer BGP đã cấu hình trong VRF mặc định")
        block = re.split(r"(?m)^[ \t]*BGP neighbor is ", text[header.end() :], maxsplit=1)[0]
        asn = re.search(r"(?i)\blocal AS (\d+)\b", block)
        state = re.search(r"(?im)^\s*BGP state\s*=\s*(Established|Idle|Connect|Active|OpenSent|OpenConfirm)\b", block)
        if not asn or int(asn[1]) != target["asn"] or not state:
            raise DeviceError("Không xác nhận được AS cục bộ hoặc trạng thái của peer BGP")
        return {"session": state[1].lower()}

    def configure_bgp(self, target, shutdown):
        prompt = self.command("configure")
        if not re.search(r"\(config\)#\s*$", prompt):
            raise DeviceError("Console chưa vào chế độ cấu hình IOS XR")
        try:
            self.command(f'router bgp {target["asn"]}')
            prompt = self.command(f'neighbor {target["peer"]}')
            if not re.search(r"\(config-bgp-nbr\)#\s*$", prompt):
                raise DeviceError("Console chưa vào đúng chế độ cấu hình peer BGP")
            self.command("shutdown" if shutdown else "no shutdown")
            self.command("commit")
        except Exception:
            try:
                self.command("abort")
            except Exception:
                pass
            raise
        self.command("end")

    def verify_bgp(self, target, down=False):
        deadline = time.monotonic() + (15 if down else 45)
        while True:
            state = self.bgp_state(target)
            if (state["session"] == "established") != down:
                return state
            if time.monotonic() >= deadline:
                raise DeviceError("Phiên BGP chưa đạt trạng thái mong đợi")
            time.sleep(1)


@contextmanager
def device_lock(root):
    """OS lock released even on process exit; prevents two web processes controlling the lab."""
    with (root / "device.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("Thiết bị đang được tiến trình khác điều khiển") from None
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError("Thiết bị đang được tiến trình khác điều khiển") from None
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class ControlJobs:
    def __init__(self, root, factory=Console):
        self.root = Path(root) / "control"
        self.factory = factory
        self.lock = threading.RLock()
        self.worker = None
        self.active_run_id = None
        self.stop = threading.Event()
        self.connections = {}

    def connection_config(self, connection_id):
        if connection_id is None:
            return settings()
        if connection_id == "none":
            raise ValueError("Điền thông tin console rồi chọn Kết nối router.")
        with self.lock:
            connection = self.connections.get(connection_id)
            if connection is None:
                raise ValueError("Kết nối router đã hết hạn hoặc đã đóng. Hãy kết nối lại.")
            return connection[0]

    def disconnect(self, connection_id):
        with self.lock:
            connection = self.connections.pop(connection_id, None)
            if connection:
                connection[1].cancel()

    def connect(self, body, previous_id=None):
        config = browser_settings(body)
        self.root.mkdir(parents=True, exist_ok=True)
        with device_lock(self.root):
            with self.lock:
                if len(self.connections) >= MAX_CONNECTIONS and previous_id not in self.connections:
                    raise ValueError("Đã đạt số kết nối console tối đa")
            try:
                with self.factory(config) as console:
                    if config["device_type"] == "xrv":
                        console.state()
            except Exception as exc:
                raise ValueError(failure_reason(exc)[1]) from None
            with self.lock:
                self.disconnect(previous_id)
                connection_id = uuid4().hex
                timer = threading.Timer(CONNECTION_TTL_SECONDS, self.disconnect, args=(connection_id,))
                timer.daemon = True
                self.connections[connection_id] = (config, timer)
                timer.start()
        return {
            "connection_id": connection_id,
            "device": f'{config["host"]}:{config["port"]}',
            "profile": DEVICE_PROFILES[config["device_type"]],
        }

    def history(self, limit=30):
        records = []
        with self.lock:
            for path in self.root.glob("*.json"):
                record = json.loads(path.read_text(encoding="utf-8"))
                running_here = record["run_id"] == self.active_run_id and self.worker and self.worker.is_alive()
                if record["status"] not in TERMINAL and not running_here:
                    if record.get("device_restored"):
                        record["status"] = "failed"
                        record["phase"] = "Thiết bị đã khôi phục, quá trình xuất syslog bị gián đoạn"
                    else:
                        record["status"] = "restore_required" if record["touched"] else "failed"
                        record["phase"] = "Backend bị gián đoạn; cần kiểm tra thiết bị"
                records.append(record)
        # The latest run in this process is known independently of wall-clock
        # adjustments or equal timestamp precision. Callers (including cancel)
        # must not mistake an older completed run for the current one.
        return sorted(records, key=lambda r: (r["run_id"] == self.active_run_id, r["started_at"]), reverse=True)[:limit]

    def catalog(self, connection_id=None):
        syslog_tag = None
        device_type = "xrv"
        try:
            config = self.connection_config(connection_id)
            device_type = config.get("device_type", "xrv")
            syslog_tag = config.get("syslog_tag")
            device = f'{config["host"]}:{config["port"]}'
            ready, reason = True, ""
        except ValueError as exc:
            device, ready = "Chưa kết nối", False
            reason = str(exc) if connection_id is not None else "Điền thông tin console rồi chọn Kết nối router."
        try:
            bgp = bgp_target() if ready and device_type == "xrv" else None
        except ValueError:
            bgp = None
        outputs = {}
        rest_urls = configured_rest_urls()
        for channel in OUTPUT_CHANNELS:
            try:
                output_settings(channel, syslog_tag=syslog_tag, rest_url=next(iter(rest_urls), None))
            except ValueError as exc:
                outputs[channel] = {"ready": False, "reason": str(exc)}
            else:
                outputs[channel] = {"ready": True}
        outputs["rest"]["default_url"] = next(iter(rest_urls), "")
        return {
            "ready": ready,
            "reason": reason,
            "device": device,
            "interface": INTERFACE if device_type == "xrv" else None,
            "bgp": bgp,
            "profile": DEVICE_PROFILES[device_type],
            "actions": sorted(SUPPORTED_ACTIONS) if device_type == "xrv" else [],
            "outputs": outputs,
        }

    def write(self, record, **changes):
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            record.update(changes)
            record["updated_at"] = now()
            path = self.root / (record["run_id"] + ".json")
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)

    def start(self, body, connection_id=None):
        if set(body) - {
            "action",
            "hold_seconds",
            "acknowledged",
            "channel",
            "file_group",
            "rest_url",
            "udp_host",
            "udp_port",
            "link_flap_rule",
        }:
            raise ValueError("Chỉ chấp nhận thao tác định sẵn")
        action = body.get("action")
        hold = body.get("hold_seconds", 10)
        channel = body.get("channel", "udp")
        file_group = body.get("file_group")
        if not isinstance(action, str) or action not in SUPPORTED_ACTIONS:
            raise ValueError("Thao tác không hợp lệ")
        if type(hold) is not int or not 1 <= hold <= 30:
            raise ValueError("Thời gian giữ gián đoạn phải từ 1 đến 30 giây")
        if "link_flap_rule" in body and action != "link_flap":
            raise ValueError("Cấu hình Link Flap chỉ dùng cho action Link Flap")
        flap = link_flap_plan(body) if action == "link_flap" else None
        if channel not in OUTPUT_CHANNELS or (channel != "udp" and action not in OUTPUT_ACTIONS):
            raise ValueError("Kênh đầu ra không hợp lệ cho thao tác đã chọn")
        destination_fields = body.keys() & {"rest_url", "udp_host", "udp_port"}
        if destination_fields and (
            action not in OUTPUT_ACTIONS
            or (channel, destination_fields) not in (("rest", {"rest_url"}), ("udp", {"udp_host", "udp_port"}))
            or any(body[key] is None for key in destination_fields)
        ):
            raise ValueError("Đích BE1 không phù hợp với kênh đầu ra đã chọn")
        if file_group is not None and (
            channel != "file"
            or not isinstance(file_group, str)
            or (file_group != "new" and not re.fullmatch(r"[a-f0-9]{32}", file_group))
        ):
            raise ValueError("Nhóm file log không hợp lệ")
        if action not in CHECK_ACTIONS and body.get("acknowledged") is not True:
            raise ValueError("Cần xác nhận quyền thao tác trên lab")
        bgp = bgp_target() if action in BGP_ACTIONS else None
        with self.lock:
            config = self.connection_config(connection_id)
            if config.get("device_type", "xrv") != "xrv":
                raise ValueError("Các thao tác KB-01 và KB-05 hiện chỉ hỗ trợ Cisco XRv")
            output_config = output_settings(
                channel,
                syslog_tag=config.get("syslog_tag"),
                rest_url=body.get("rest_url"),
                udp_host=body.get("udp_host"),
                udp_port=body.get("udp_port"),
            )
            if flap and not output_config:
                raise ValueError("Link Flap cần thu log qua relay; hãy nhập đích UDP BE1 được phép")
            device = f'{config["host"]}:{config["port"]}'
            if self.worker and self.worker.is_alive():
                raise ValueError("Đang có một lần điều khiển thiết bị")
            self.root.mkdir(parents=True, exist_ok=True)
            guard = device_lock(self.root)
            guard.__enter__()
            try:
                run_id = uuid4().hex
                if file_group == "new":
                    file_group = run_id
                elif file_group is not None:
                    try:
                        anchor = json.loads((self.root / (file_group + ".json")).read_text(encoding="utf-8"))
                    except FileNotFoundError:
                        raise ValueError("Không tìm thấy nhóm file log. Hãy bắt đầu nhóm mới.") from None
                    if anchor.get("file_group") != file_group or anchor.get("channel") != "file":
                        raise ValueError("Nhóm file log không hợp lệ. Hãy bắt đầu nhóm mới.")
                pending = [r for r in self.history(limit=None) if r["status"] == "restore_required"]
                if action not in RECOVERY_ACTIONS and pending:
                    raise ValueError("Cần khôi phục thiết bị trước khi chạy tiếp")
                if action == "bgp_recover" and not any(r["device"] == device and r.get("bgp") == bgp for r in pending):
                    raise ValueError("Không có lần chạy KB-05 cần khôi phục cho peer này")
                if (
                    action == "recover"
                    and pending
                    and not any(r["device"] == device and not r.get("bgp") for r in pending)
                ):
                    raise ValueError("Hãy kết nối đúng thiết bị cần khôi phục cổng")
                record = {
                    "run_id": run_id,
                    "action": action,
                    "hold_seconds": hold,
                    "started_at": now(),
                    "status": "queued",
                    "phase": "Đang chờ",
                    "touched": False,
                    "interface": INTERFACE,
                    "device": device,
                    "bgp": bgp,
                    "before": None,
                    "after": None,
                    "be1": "Chưa đối soát",
                    "channel": channel,
                    "file_group": file_group,
                    "events": [],
                }
                if flap:
                    record["link_flap"] = flap
                self.stop = threading.Event()
                self.write(record)
                self.active_run_id = record["run_id"]
                self.worker = threading.Thread(
                    target=self.run, args=(record, config, guard, output_config), daemon=False
                )
                self.worker.start()
                return dict(record)
            except Exception:
                guard.__exit__(None, None, None)
                raise

    def event(self, record, phase):
        record["events"].append({"at": now(), "message": phase})
        self.write(record, phase=phase)

    def run(self, record, config, guard, output_config):
        bgp = record.get("bgp")
        try:
            with ExitStack() as stack:
                self.perform(record, config, stack, output_config)
        except Exception as exc:
            # Avoid leaking login credentials or arbitrary console output through exceptions.
            code, reason = failure_reason(exc)
            self.write(record, error_code=code)
            self.event(record, reason)
            if record.get("device_restored"):
                self.write(record, status="failed", phase="Đã khôi phục thiết bị, đầu ra syslog gặp lỗi")
            elif record["touched"]:
                try:
                    self.restore(record, config)
                    restored = "Established" if bgp else "up/up"
                    self.write(record, status="failed", phase=f"Lần chạy lỗi, đã xác nhận khôi phục {restored}")
                except Exception:
                    self.write(
                        record,
                        status="restore_required",
                        phase="Chưa xác nhận khôi phục. Kiểm tra console và chọn thao tác khôi phục tương ứng.",
                    )
            else:
                self.write(record, status="failed", phase=reason + "; chưa gửi lệnh thay đổi")
        finally:
            guard.__exit__(None, None, None)

    def perform(self, record, config, stack, output_config):
        action = record["action"]
        if action == "link_flap":
            return self.perform_link_flap(record, config, stack, output_config)
        bgp = record.get("bgp")
        cycle = action in CYCLE_ACTIONS
        manual_down = action in DOWN_ACTIONS
        manual_up = action in UP_ACTIONS
        captured = None
        self.write(record, status="running")
        self.event(record, "Đang kết nối Cisco IOS XR")
        if action in RECOVERY_ACTIONS:
            self.write(record, touched=True)
            self.restore(record, config)
        else:
            with self.factory(config) as console:
                before = console.bgp_state(bgp) if bgp else console.state()
                self.write(record, before=before)
                if action in OUTPUT_ACTIONS:
                    expected = {"session": "established"} if bgp else {"admin": "up", "protocol": "up"}
                    target_state = "Established" if bgp else "up/up"
                    if (manual_up and before == expected) or (
                        manual_down and not bgp and before["admin"] == "administratively down"
                    ):
                        state = target_state if manual_up else "admin-down"
                        self.write(record, after=before, status="completed")
                        self.event(record, f"Thiết bị đã ở trạng thái {state}")
                        return
                    if not manual_up and before != expected:
                        raise DeviceError(
                            "Peer BGP phải Established trước khi chạy" if bgp else "Cổng phải up/up trước khi chạy"
                        )
                    if output_config and not self.stop.is_set():
                        self.event(record, "Đang đăng ký nhận syslog từ relay")
                        try:
                            target = bgp["peer"] if bgp else INTERFACE
                            captured = stack.enter_context(capture_output(output_config, target, bool(bgp)))
                        except ValueError as exc:
                            raise DeviceError(str(exc)) from None
                        except OSError:
                            raise DeviceError("Không kết nối được relay syslog hoặc đích nhận BE1") from None
                    if self.stop.is_set():
                        self.write(record, status="stopped")
                        return
                    self.write(record, touched=True)
                    if manual_up:
                        self.event(record, "Đang bật lại peer BGP" if bgp else "Đang bật lại cổng nội bộ")
                        if bgp:
                            console.configure_bgp(bgp, False)
                            after = console.verify_bgp(bgp)
                        else:
                            console.configure(False)
                            after = console.verify()
                        self.write(record, after=after, device_restored=True)
                    else:
                        if bgp:
                            self.event(record, "Đang tạm dừng peer BGP thử nghiệm")
                            console.configure_bgp(bgp, True)
                            down = console.verify_bgp(bgp, down=True)
                        else:
                            self.event(record, "Đang shutdown cổng nội bộ")
                            console.configure(True)
                            down = console.verify(down=True)
                        self.write(record, **({"down": down} if cycle else {"after": down}))
                        if cycle:
                            self.event(
                                record,
                                (
                                    "Phiên BGP đã xuống, đang chờ khôi phục"
                                    if bgp
                                    else "Cổng admin-down; đang chờ khôi phục"
                                ),
                            )
                            self.stop.wait(record["hold_seconds"])
            if cycle and record["touched"]:
                self.restore(record, config)
            elif action in CHECK_ACTIONS:
                self.write(record, after=before)

        state_message = "Đã kiểm tra thiết bị"
        expected_logs = ("down", "up")
        if manual_down:
            state_message = "Đã tạm dừng peer BGP" if bgp else "Cổng đang admin-down"
            expected_logs = ("down",)
        elif manual_up:
            state_message = "Peer BGP đã Established" if bgp else "Cổng đã up/up"
            expected_logs = ("up",)
        if captured:
            result = self.finish_output(
                record, *captured, "Đã khôi phục thiết bị" if cycle else state_message, expected_logs
            )
        else:
            phase = f"{state_message}; BE1 chưa được đối soát"
            self.event(record, phase)
            result = {"status": "completed", "phase": phase}
        with self.lock:
            if not (manual_down and self.stop.is_set()):
                if self.stop.is_set() and result["status"] == "completed":
                    result["status"] = "stopped"
                self.write(record, **result)
                return
        self.restore(record, config)
        result.update(status="stopped", phase="Đã dừng thao tác và khôi phục thiết bị")
        self.write(record, **result)

    def perform_link_flap(self, record, config, stack, output_config):
        plan = record["link_flap"]
        expected = ["down", "up"] + ["down", "up"] * plan["cycles"]
        self.write(record, status="running", cycles_completed=0, cycles_total=plan["cycles"])
        self.event(
            record,
            f'Rule do người vận hành đối chiếu: {plan["min_transitions"]} chuyển / '
            f'{plan["window_seconds"]} giây, physical; chưa xác minh cảnh báo',
        )
        captured = None
        failure = None
        started = None
        elapsed = None
        try:
            with self.factory(config) as console:
                before = console.state()
                self.write(record, before=before)
                if before != {"admin": "up", "protocol": "up"}:
                    raise DeviceError("Cổng phải up/up trước khi chạy Link Flap")
                if self.stop.is_set():
                    self.write(record, status="stopped")
                    return
                captured = stack.enter_context(capture_output(output_config, INTERFACE, False))
                capture, _ = captured
                for index, state in enumerate(expected):
                    if self.stop.is_set():
                        break
                    if started is not None and time.monotonic() - started >= plan["window_seconds"]:
                        raise DeviceError("Không đủ cửa sổ rule khi tính cả lệnh và thời gian chờ router")
                    if index < 2:
                        self.event(record, "Chuẩn bị baseline: thu log vật lý " + state.upper() + " thật từ router")
                    else:
                        self.event(record, f'Chu kỳ {(index - 2) // 2 + 1}/{plan["cycles"]}: {state.upper()}')
                    if index == 1:
                        started = time.monotonic()
                    self.write(record, touched=True, device_restored=False)
                    console.configure(state == "down")
                    observed = console.verify(down=state == "down")
                    wanted = "administratively down" if state == "down" else "up"
                    if observed != {"admin": wanted, "protocol": wanted}:
                        raise DeviceError("Router chưa đạt trạng thái cổng mong đợi")
                    self.write(
                        record,
                        **({"down": observed} if state == "down" else {"after": observed, "device_restored": True}),
                    )
                    # Wait for each real physical event before issuing the next command.
                    deadline = time.monotonic() + 3
                    observed_log = False
                    while not self.stop.is_set():
                        sequence = capture.physical_sequence()
                        states = [item[0] for item in sequence]
                        if states != expected[: len(states)] or len(states) > index + 1:
                            raise DeviceError("Log vật lý không đúng thứ tự chuỗi Link Flap")
                        if len(states) == index + 1:
                            observed_log = True
                            break
                        if capture.error or capture.overflow or time.monotonic() >= deadline:
                            raise DeviceError("Thiếu log chuyển trạng thái vật lý từ relay; không bù bằng log giả")
                        if started is not None and time.monotonic() - started >= plan["window_seconds"]:
                            raise DeviceError("Thời gian thu log đã vượt cửa sổ rule")
                        self.stop.wait(0.05)
                    if observed_log and index >= 3 and state == "up":
                        self.write(record, cycles_completed=(index - 1) // 2)
                    # Include the preparation DOWN -> UP pair in the pacing.
                    if index < len(expected) - 1:
                        self.stop.wait(record["hold_seconds"])
                if started is not None:
                    elapsed = time.monotonic() - started
                    self.write(record, sequence_elapsed_seconds=round(elapsed, 3))
        except Exception as exc:
            failure = exc
        # Restore while the relay is still subscribed, including ambiguous commit failures.
        if record["touched"] and (failure or self.stop.is_set() or not record.get("device_restored")):
            try:
                self.restore(record, config)
            except Exception as exc:
                failure = failure or exc
                self.write(record, device_restored=False)
        if captured:
            result = self.finish_output(record, *captured, "Đã kết thúc thao tác Link Flap", ("down", "up"))
            try:
                sequence = captured[0].physical_sequence()
                if [item[0] for item in sequence] != expected:
                    raise DeviceError("Chưa thu đủ baseline UP và toàn bộ chuỗi vật lý Link Flap")
                observations = captured[0].physical_observations()
                stamps = link_flap_source_times(observations)
                if any(
                    b < a or (b == a and previous[0] != current[0])
                    for previous, current, a, b in zip(observations, observations[1:], stamps, stamps[1:])
                ):
                    raise DeviceError("Thời gian nguồn không tăng rõ ràng; chưa xác minh thứ tự chuyển trạng thái")
                # The rule's target window starts at the preparation UP baseline,
                # but ordering above covers every physical log actually delivered.
                span = (stamps[-1] - link_flap_source_times(sequence)[1]).total_seconds()
                self.write(record, source_span_seconds=span)
                if elapsed is None or elapsed >= plan["window_seconds"] or span >= plan["window_seconds"]:
                    raise DeviceError("Chuỗi chuyển trạng thái vượt cửa sổ rule khi tính cả lệnh/chờ router")
            except (DeviceError, ValueError) as exc:
                failure = failure or (
                    exc if isinstance(exc, DeviceError) else DeviceError("Thời gian log không hợp lệ")
                )
            if failure or self.stop.is_set():
                if "output" in result:
                    result["output"]["complete"] = False
                result.update(
                    status="stopped" if self.stop.is_set() else "failed",
                    phase="Đã dừng Link Flap" if self.stop.is_set() else failure_reason(failure)[1],
                )
            result["phase"] += "; chưa xác minh cảnh báo Link Flap ở hệ thống nhận"
            if record.get("device_restored"):
                result["phase"] += "; đã xác nhận cổng up/up"
            self.write(record, **result)
        if failure:
            code, _ = failure_reason(failure)
            self.write(record, error_code=code)
            if not record["touched"] or not record.get("device_restored"):
                raise failure
        if record["touched"] and not record.get("device_restored"):
            raise DeviceError("Chưa xác nhận khôi phục cổng về up/up")

    def finish_output(self, record, capture, transport, state_message, expected_logs):
        self.event(record, f"{state_message}; đang hoàn tất thu syslog")
        self.stop.wait(TAIL_SECONDS)
        capture.finish()
        try:
            result = deliver(capture, transport, self.root / (record["run_id"] + ".log"), self.stop, expected_logs)
        except OSError:
            return {"status": "failed", "phase": f"{state_message}; không ghi được file syslog"}
        if record["channel"] == "udp":
            result["unsent"] = result["captured"] - result["sent"] - result["failed"]
            delivered = result["sent"] == result["captured"]
            be1 = "UDP chưa xác nhận BE1 nhận" if result["sent"] else "Chưa gửi syslog UDP đến BE1"
        elif transport:
            result["unsent"] = result["captured"] - result["accepted"] - result["failed"] - result["unknown"]
            delivered = result["accepted"] == result["captured"]
            be1 = "REST đã tiếp nhận; chưa đối soát parse/lưu" if result["accepted"] else "REST chưa xác nhận tiếp nhận"
        else:
            delivered = result["file_ready"]
            be1 = "File chưa được nhập vào BE1"
        complete = delivered and result["complete"]
        phase = f"{state_message} và hoàn tất đầu ra syslog" if complete else f"{state_message}; đầu ra syslog chưa đủ"
        status = "completed" if complete else "failed"
        if self.stop.is_set():
            status = "stopped"
        return {"output": result, "be1": be1, "status": status, "phase": phase}

    def log_file(self, run_id):
        with self.lock:
            record = json.loads((self.root / (run_id + ".json")).read_text(encoding="utf-8"))
            if record["status"] not in TERMINAL or not record.get("output", {}).get("file_ready"):
                raise FileNotFoundError()
            return (self.root / (run_id + ".log")).read_bytes()

    def grouped_log(self, group_id):
        with self.lock:
            runs = [
                run
                for run in reversed(self.history(limit=None))
                if run.get("file_group") == group_id
                and run["status"] in TERMINAL
                and run.get("output", {}).get("file_ready")
            ]
            if not runs:
                raise FileNotFoundError()
            return b"".join(self.log_file(run["run_id"]) for run in runs)

    def restore(self, record, config):
        bgp = record.get("bgp")
        self.event(record, "Đang kết nối lại để khôi phục peer BGP" if bgp else "Đang kết nối lại để khôi phục cổng")
        with self.factory(config) as console:
            if bgp:
                before = console.bgp_state(bgp)
                if before["session"] != "established":
                    console.configure_bgp(bgp, False)
                self.write(record, after=console.verify_bgp(bgp), device_restored=True)
            else:
                console.configure(False)
                self.write(record, after=console.verify(), device_restored=True)
        for old in self.history(limit=None):
            if old["status"] == "restore_required" and old["device"] == record["device"] and old.get("bgp") == bgp:
                self.write(old, status="failed", phase="Đã khôi phục trong lần " + record["run_id"])

    def cancel(self, run_id):
        with self.lock:
            if not self.worker or not self.worker.is_alive():
                raise ValueError("Không có lần chạy đang hoạt động")
            active = self.history()
            if not active or active[0]["run_id"] != run_id or active[0]["status"] in TERMINAL:
                raise ValueError("Không đúng lần chạy đang hoạt động")
            self.stop.set()
