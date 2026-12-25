"""Run inside the cisco001 simulator; synthetic lab data only."""

import json
import socket
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
vrf = "bgp-review-" + str(int(time.time()))
interface = "Ethernet1/" + str(int(time.time()) % 10000)


def send(message):
    stamp = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%b %d %H:%M:%S")
    payload = f"<189>{stamp} cisco001 {message}"
    sock.sendto(payload.encode(), ("n42-pipeline-app-1", 5514))
    print(json.dumps({"vrf": vrf, "message": message, "sent_at": datetime.now().isoformat()}), flush=True)


def lab(peer, state):
    send(f"%BGP-5-ADJCHANGE: VRF {vrf} neighbor 192.0.2.{peer} {state}")


def xrv(peer, state):
    send(f"%ROUTING-BGP-5-ADJCHANGE: neighbor 192.0.2.{peer} {state} (VRF: {vrf}) (AS: 65002)")


lab(68, "Down")
lab(69, "Down")
xrv(70, "Down")
time.sleep(10)
xrv(69, "Up")
xrv(70, "Up")
for index in range(6):
    send(f"%LINK-3-UPDOWN: Interface {interface}, changed state to {'down' if index % 2 == 0 else 'up'}")
    time.sleep(1)
time.sleep(49)
lab(68, "Established")
lab(69, "Down")  # A new DOWN must not erase the unresolved Up guard.
time.sleep(15)
