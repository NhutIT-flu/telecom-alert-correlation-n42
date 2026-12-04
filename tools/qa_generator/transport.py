"""N42-11 outputs; HTTP uses the transitional N42-14 raw_message profile."""

import http.client
import ipaddress
import json
import socket
from urllib.parse import urlsplit


class HTTPOutcomeUnknown(RuntimeError):
    pass


def lab_address(value):
    address = ipaddress.ip_address(value)
    networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128")
    return any(address in ipaddress.ip_network(net) for net in networks)


def shared_ipv4_address(address):
    """ipaddress classifies RFC 6598 shared space as neither private nor global."""
    return isinstance(address, ipaddress.IPv4Address) and not (address.is_private or address.is_global)


def resolve_lab(host, port, *, allow_shared=False):
    """Resolve once and pin the address; reject any answer outside the lab."""
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    shared = ipaddress.ip_network("100.64.0.0/10")
    if not addresses or any(
        not (lab_address(row[4][0]) or (allow_shared and ipaddress.ip_address(row[4][0]) in shared))
        for row in addresses
    ):
        raise ValueError("Đích gửi phải thuộc loopback hoặc mạng lab RFC1918")
    return addresses[0][4][0]


class Output:
    def __init__(self, config, *, allow_shared=False):
        self.config = config
        self.sock = None
        self.connection = None
        if config.mode == "udp":
            address = resolve_lab(config.host, config.port, allow_shared=allow_shared)
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            self.sock = socket.socket(family, socket.SOCK_DGRAM)
            self.target = (address, config.port)
        elif config.mode == "http":
            parts = urlsplit(config.api_url)
            if (
                parts.scheme not in ("http", "https")
                or not parts.hostname
                or parts.username
                or parts.password
                or parts.fragment
            ):
                raise ValueError("URL HTTP không hợp lệ")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            address = resolve_lab(parts.hostname, port, allow_shared=allow_shared)
            cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            self.connection = cls(parts.hostname, port, timeout=3)

            def connect_pinned(_host, timeout, source_address=None):
                return socket.create_connection((address, port), timeout, source_address)

            self.connection._create_connection = connect_pinned
            self.path = (parts.path or "/") + ("?" + parts.query if parts.query else "")

    def send(self, message):
        if self.sock:
            self.sock.sendto(message if isinstance(message, bytes) else message.encode("utf-8"), self.target)
        elif self.connection:
            conn = self.connection
            if conn.sock is None:
                try:
                    conn.connect()  # Failure before POST is an ordinary error.
                except (OSError, http.client.HTTPException):
                    conn.close()
                    raise
            try:
                # Recognition downstream must inspect raw log, not generator hints.
                payload = json.dumps({"raw_message": message, "source": "REST_CLIENT"}).encode("utf-8")
                conn.request("POST", self.path, payload, {"Content-Type": "application/json"})
                response = conn.getresponse()
                response.read()
                status = response.status
                if response.will_close:
                    conn.close()
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                raise HTTPOutcomeUnknown("Mất phản hồi; không tự gửi lại POST") from exc
            if not 200 <= status < 300:
                raise RuntimeError(f"HTTP {status}")
            return status

    def close(self):
        if self.sock:
            self.sock.close()
        if self.connection:
            self.connection.close()
