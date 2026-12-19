"""Send synthetic logs through three adapters and verify their durable raw receipts.

Run against an already initialized isolated lab. N42_SMOKE_DB_DSN is read only;
the tool neither seeds nor migrates the database. It sends three synthetic logs.
"""

import argparse
from datetime import datetime, timezone
import json
import os
import socket
import time
from uuid import uuid4

import httpx
import psycopg2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:18080")
    parser.add_argument("--udp-port", type=int, default=15514)
    parser.add_argument(
        "--register-device", action="store_true", help="Register an isolated lab device for the smoke run"
    )
    args = parser.parse_args()
    marker = "pipeline-smoke-" + uuid4().hex
    stamp = datetime.now(timezone.utc).strftime("%b %d %H:%M:%S")
    hostname = "lab-smoke-" + uuid4().hex[:12] if args.register_device else "lab-smoke"
    message = f"<134>{stamp} {hostname} kernel: {marker}"
    with httpx.Client(base_url=args.api, timeout=5) as client:
        token = None
        if args.register_device:
            response = client.post(
                "/api/v1/devices",
                json={
                    "hostname": hostname,
                    "allowed_ips": ["127.0.0.1"],
                    "channels": ["api", "file", "udp"],
                    "timezone_name": "UTC",
                    "clock_verified": True,
                },
            )
            response.raise_for_status()
            token = response.json()["device_token"]
        client.post(
            "/api/v1/events/ingest",
            json={"raw_message": message},
            headers={"X-Device-Token": token} if token else None,
        ).raise_for_status()
        client.post("/api/v1/events/import-file", files={"file": ("smoke.log", message.encode())}).raise_for_status()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(message.encode(), ("127.0.0.1", args.udp_port))
    with psycopg2.connect(os.environ["N42_SMOKE_DB_DSN"], connect_timeout=5) as conn:
        for _ in range(100):
            with conn.cursor() as cursor:
                cursor.execute(
                    """SELECT ingest_source,parse_status FROM raw_syslogs
                                  WHERE raw_payload LIKE %s ORDER BY ingest_source""",
                    ("%" + marker + "%",),
                )
                rows = cursor.fetchall()
            conn.commit()
            if len(rows) == 3 and all(status in ("success", "partial") for _, status in rows):
                assert [source for source, _ in rows] == ["api", "file", "udp"]
                print(json.dumps({"marker": marker, "receipts": rows, "passed": True}))
                return
            time.sleep(0.1)
    raise SystemExit("Smoke failed: three terminal raw receipts not found")


if __name__ == "__main__":
    main()
