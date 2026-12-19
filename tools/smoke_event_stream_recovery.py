"""Loopback-only lab smoke check for SSE recovery and a synthetic UDP burst."""

import argparse
import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

BASE = "http://127.0.0.1:18080"
UDP = ("127.0.0.1", 15514)


def frame(response):
    fields = {}
    while True:
        line = response.readline().decode("utf-8")
        if not line:
            raise RuntimeError("SSE closed before expected events arrived")
        line = line.rstrip("\r\n")
        if not line:
            if fields:
                return fields
            continue
        if line.startswith(":"):
            continue
        key, _, value = line.partition(":")
        fields[key] = value.lstrip()


def stream(start, hostname, after=None):
    query = {"from": start, "hostname": hostname}
    if after:
        query["after"] = after
    return urlopen(f"{BASE}/api/v1/events/stream?{urlencode(query)}", timeout=8)


def catch_up(start, hostname, after, limit=100):
    query = urlencode({"from": start, "hostname": hostname, "after": after, "limit": limit})
    with urlopen(f"{BASE}/api/v1/events?{query}", timeout=8) as response:
        return json.load(response)


def send(hostname, number, sent_at, pace):
    stamp = datetime.now(timezone.utc).strftime("%b %d %H:%M:%S")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        for index in range(number):
            message = (
                f"<134>{stamp} {hostname} %LINK-3-UPDOWN: Interface " f"GigabitEthernet0/{index}, changed state to down"
            ).encode()
            sent_at[index] = time.monotonic()
            udp.sendto(message, UDP)
            if pace:
                time.sleep(pace)


def receive_items(response, number, timeout):
    deadline = time.monotonic() + timeout
    items = {}
    arrivals = {}
    while len(items) < number and time.monotonic() < deadline:
        try:
            incoming = frame(response)
        except TimeoutError:
            continue
        if incoming.get("event") == "events":
            for item in json.loads(incoming["data"])["items"]:
                interface = item["interface"]
                if interface in items and items[interface]["id"] != item["id"]:
                    raise AssertionError(f"duplicate interface with different event: {interface}")
                items[interface] = item
                arrivals[interface] = time.monotonic()
        elif incoming.get("event") == "reset":
            raise AssertionError(f"unexpected SSE reset: {incoming['data']}")
    if len(items) != number:
        raise AssertionError(f"SSE received {len(items)}/{number} events")
    return items, arrivals


def all_catch_up(start, hostname, after, number, timeout):
    deadline = time.monotonic() + timeout
    items = {}
    pages = 0
    while len(items) < number and time.monotonic() < deadline:
        result = catch_up(start, hostname, after, limit=2 if number <= 5 else 100)
        pages += 1
        for item in result["items"]:
            items[item["interface"]] = item
        after = result["next_after"]
        if not result["has_more"] and len(items) < number:
            time.sleep(0.2)
    if len(items) != number:
        raise AssertionError(f"REST catch-up received {len(items)}/{number} events")
    return items, pages


def run_reconnect(start):
    hostname = f"labrec{int(time.time())}"
    with stream(start, hostname) as response:
        ready = frame(response)
        assert ready["event"] == "ready"
        cursor = json.loads(ready["data"])["cursor"]
    sent_at = {}
    send(hostname, 5, sent_at, 0.02)
    rest, pages = all_catch_up(start, hostname, cursor, 5, 20)
    with stream(start, hostname, cursor) as response:
        assert frame(response)["event"] == "ready"
        sse, _ = receive_items(response, 5, 20)
    assert {item["id"] for item in rest.values()} == {item["id"] for item in sse.values()}
    try:
        with stream(start, hostname + "other", cursor):
            raise AssertionError("filter mismatch was accepted")
    except HTTPError as error:
        assert error.code == 422, error.code
    print(f"reconnect=PASS count=5 rest_pages={pages} overlap_ids=5 filter_mismatch=422")


def run_burst(start, count, pace):
    hostname = f"labburst{int(time.time())}"
    sent_at = {}
    with stream(start, hostname) as response:
        ready = frame(response)
        cursor = json.loads(ready["data"])["cursor"]
        sender = threading.Thread(target=send, args=(hostname, count, sent_at, pace), daemon=True)
        sender.start()
        items, arrivals = receive_items(response, count, max(30, count * pace + 30))
        sender.join(timeout=5)
    rest, pages = all_catch_up(start, hostname, cursor, count, 30)
    assert {item["id"] for item in rest.values()} == {item["id"] for item in items.values()}
    latencies = sorted(arrivals[f"GigabitEthernet0/{index}"] - sent_at[index] for index in range(count))
    p95 = latencies[min(count - 1, int(count * 0.95 + 0.999) - 1)]
    print(f"burst=PASS count={count} rest_pages={pages} udp_to_sse_p95_ms={p95 * 1000:.0f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--burst", type=int, default=300)
    parser.add_argument("--pace", type=float, default=0.005)
    args = parser.parse_args()
    start = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    run_reconnect(start)
    run_burst(start, args.burst, args.pace)


if __name__ == "__main__":
    main()
