"""Collect IOS XR datagrams during one control run and deliver the chosen output."""

from contextlib import contextmanager
from http.client import HTTPException
from ipaddress import IPv4Address
import os
import re
import socket
from threading import Event, Lock, Thread
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

from .transport import HTTPOutcomeUnknown, Output, lab_address

HELLO_ACK = b"DA_KET_NOI_SYSLOG_THANH_CONG"
MAX_MESSAGES = 64
TAIL_SECONDS = 2


def rest_target(url):
    if not isinstance(url, str) or any(c.isspace() or not c.isprintable() for c in url):
        raise ValueError("URL REST của BE1 không hợp lệ")
    try:
        parts = urlsplit(url)
        port_valid = parts.port is None or parts.port > 0
    except ValueError:
        raise ValueError("URL REST của BE1 không hợp lệ") from None
    if (
        not port_valid
        or parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.path != "/api/v1/events/ingest"
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Cần URL REST nội bộ của BE1 kết thúc bằng /api/v1/events/ingest")
    return url


def configured_rest_urls():
    candidates = [os.getenv("QA_CONTROL_REST_URL", ""), *os.getenv("QA_CONTROL_REST_ALLOWED_URLS", "").split(",")]
    urls = []
    for candidate in candidates:
        try:
            urls.append(rest_target(candidate.strip()))
        except ValueError:
            continue
    return urls


def udp_target(host, port):
    if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Cần điền cả IPv4 và cổng UDP của BE1")
    try:
        address = IPv4Address(host.strip())
    except ValueError:
        raise ValueError("Đích UDP của BE1 phải là IPv4") from None
    endpoint = f"{address}:{port}"
    allowed = {entry.strip() for entry in os.getenv("QA_CONTROL_UDP_ALLOWED_ENDPOINTS", "").split(",")}
    if endpoint not in allowed or not lab_address(address, allow_shared=True):
        raise ValueError("Đích UDP chưa được phép trong QA_CONTROL_UDP_ALLOWED_ENDPOINTS")
    return SimpleNamespace(mode="udp", host=str(address), port=port)


def output_settings(channel, *, syslog_tag=None, rest_url=None, udp_host=None, udp_port=None):
    if channel == "udp" and udp_host is None and udp_port is None:
        return None
    transport = None
    if channel == "udp":
        transport = udp_target(udp_host, udp_port)
    elif channel == "rest":
        url = os.getenv("QA_CONTROL_REST_URL", "").strip() if rest_url is None else rest_url
        if rest_target(url) not in configured_rest_urls():
            raise ValueError("URL BE1 chưa được phép trong QA_CONTROL_REST_ALLOWED_URLS")
        transport = SimpleNamespace(mode="http", api_url=url)
    host = os.getenv("QA_CONTROL_RELAY_HOST", "")
    tag = os.getenv("QA_CONTROL_SYSLOG_TAG", "") if syslog_tag is None else syslog_tag
    if syslog_tag == "":
        raise ValueError("Cần khai báo dấu syslog cho đích console này để thu log từ relay")
    if not host or not tag:
        raise ValueError("Cần IP relay và dấu nhận diện syslog riêng của XRv")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{2,62}", tag):
        raise ValueError(
            "Dấu nhận diện syslog phải dài 3–63 ký tự, chỉ dùng chữ, số, dấu chấm, gạch ngang hoặc gạch dưới"
        )
    try:
        address = IPv4Address(host)
        port = int(os.getenv("QA_CONTROL_RELAY_PORT") or "5514")
    except ValueError:
        raise ValueError("Cấu hình IP hoặc cổng relay không hợp lệ") from None
    if not 1 <= port <= 65535 or not lab_address(address, allow_shared=True):
        raise ValueError("Relay phải là địa chỉ nội bộ lab hoặc Tailscale với cổng UDP hợp lệ")
    return (str(address), port), tag, transport


def matching_state(payload, tag, target, bgp):
    """Match the configured header identifier and only the requested interface or peer."""
    if not re.match(r"^<\d{1,3}>", payload) or "\n" in payload or "\r" in payload or "\0" in payload:
        return None
    header, sep, message = payload.partition("%")
    if not sep or not re.search(rf"(?<![\w.-]){re.escape(tag)}(?![\w.-])", header):
        return None
    if bgp:
        pattern = rf"ROUTING-BGP-5-ADJCHANGE\s*:\s*neighbor\s+{re.escape(target)}\s+(Down|Up)\b"
    else:
        pattern = (
            rf"PKT_INFRA-(?:LINK|LINEPROTO)-\d+-(?:CHANGED|UPDOWN)\s*:\s*"
            rf"(?:Line protocol on )?Interface\s+{re.escape(target)},\s*"
            r"changed state to (?:Administratively )?(Down|Up)\b"
        )
    match = re.match(pattern, message, re.IGNORECASE)
    return match[1].lower() if match else None


class RelayCapture:
    def __init__(self, sock, tag, target, bgp):
        self.sock = sock
        self.tag = tag
        self.target = target
        self.bgp = bgp
        self.stop = Event()
        self.messages = {}
        self.message_lock = Lock()
        self.error = False
        self.overflow = False
        self.worker = Thread(target=self.collect, daemon=True)

    def collect(self):
        next_hello = monotonic() + 20
        try:
            while not self.stop.is_set():
                if monotonic() >= next_hello:
                    self.sock.send(b"HELLO")
                    next_hello = monotonic() + 20
                try:
                    data = self.sock.recv(65535)
                except TimeoutError:
                    continue
                try:
                    payload = data.decode("utf-8").rstrip("\r\n")
                except UnicodeDecodeError:
                    continue
                state = matching_state(payload, self.tag, self.target, self.bgp)
                if state is None or payload in self.messages:
                    continue
                if len(self.messages) >= MAX_MESSAGES:
                    self.overflow = True
                    return
                with self.message_lock:
                    self.messages[payload] = (state, data)
        except OSError:
            self.error = True

    def finish(self):
        self.stop.set()
        self.worker.join()

    def physical_observations(self):
        """Snapshot every physical log, including repeated states sent to the receiver."""
        with self.message_lock:
            messages = list(self.messages.items())
        return [
            (state, payload)
            for payload, (state, _) in messages
            if re.search(r"%PKT_INFRA-LINK-", payload, re.IGNORECASE)
        ]

    def physical_sequence(self):
        """Collapse repeated physical states; protocol logs never count as transitions."""
        sequence = []
        for state, payload in self.physical_observations():
            if not sequence or sequence[-1][0] != state:
                sequence.append((state, payload))
        return sequence


@contextmanager
def capture_output(settings, target, bgp):
    relay, tag, config = settings
    transport = Output(config, allow_shared=True) if config else None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(relay)
            sock.settimeout(0.2)
            sock.send(b"HELLO")
            deadline = monotonic() + 4
            while monotonic() < deadline:
                try:
                    if sock.recv(65535).strip() == HELLO_ACK:
                        break
                except TimeoutError:
                    continue
            else:
                raise ValueError("Relay chưa xác nhận HELLO")
            capture = RelayCapture(sock, tag, target, bgp)
            capture.worker.start()
            try:
                yield capture, transport
            finally:
                capture.finish()
    finally:
        if transport:
            transport.close()


def deliver(capture, transport, file_path, cancelled, expected_logs):
    messages = list(capture.messages)
    result = {
        "captured": len(messages),
        "accepted": 0,
        "failed": 0,
        "unknown": 0,
        "complete": set(expected_logs).issubset(state for state, _ in capture.messages.values())
        and not capture.error
        and not capture.overflow,
        "file_ready": False,
    }
    if transport:
        udp = transport.config.mode == "udp"
        if udp:
            result["sent"] = 0
        for message in messages:
            if cancelled.is_set():
                break
            try:
                transport.send(capture.messages[message][1] if udp else message)
            except HTTPOutcomeUnknown:
                result["unknown"] += 1
            except (OSError, RuntimeError, HTTPException):
                result["failed"] += 1
            else:
                result["sent" if udp else "accepted"] += 1
    elif messages:
        temp = file_path.with_suffix(".log.tmp")
        temp.write_text("\n".join(messages) + "\n", encoding="utf-8", newline="\n")
        temp.replace(file_path)
        result["file_ready"] = True
    return result
