import fcntl
import hmac
import secrets
import sys
from types import SimpleNamespace
import json
import socket
import struct
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

output = Path("/run/pi-metrics/sen54.prom")
fields = [
    ("pm1_ug_m3", 10), ("pm2_5_ug_m3", 10), ("pm4_ug_m3", 10),
    ("pm10_ug_m3", 10), ("humidity_percent", 100),
    ("temperature_celsius", 200), ("voc_index", 10),
]
display = ("192.168.0.135", 5454)


def history_packet(index, end):
    name, scale = fields[index]
    start = end - 179 * 60
    params = urlencode(dict(query=f"avg_over_time(rpi_sen54_{name}[1m])",
                            start=start, end=end, step=60))
    with urlopen("http://127.0.0.1:9090/api/v1/query_range?" + params, timeout=5) as response:
        result = json.load(response)["data"]["result"]
    # Keep empty minutes in place so outages appear as gaps.
    samples = [65535 if index < 4 else 32767] * 180
    if result:
        for timestamp, value in result[0]["values"]:
            samples[(int(timestamp) - start) // 60] = round(float(value) * scale)
    return struct.pack(">4sB180" + ("H" if index < 4 else "h"), b"S54H", index, *samples)


def send_history():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        cache = {}
        while True:
            end = int(time.time()) // 60 * 60
            for index in range(len(fields)):
                try:
                    if index not in cache or cache[index][0] != end:
                        cache[index] = end, history_packet(index, end)
                    sock.sendto(cache[index][1], display)
                except (OSError, HTTPException, ValueError, KeyError, struct.error) as error:
                    print("SEN54 history:", error, flush=True)
                time.sleep(1)


def read(bus, command, words):
    bus.write(bytes.fromhex(command))
    time.sleep(0.03)
    raw = bus.read(3 * words)
    if len(raw) != 3 * words:
        raise IOError("Short SEN54 response")
    data = bytearray()
    for i in range(0, len(raw), 3):
        word = raw[i:i+2]
        crc = 255
        for byte in word:
            crc ^= byte
            for _ in range(8):
                crc = ((crc << 1) ^ (0x31 if crc & 128 else 0)) & 255
        if crc != raw[i+2]:
            raise IOError("SEN54 checksum mismatch")
        data.extend(word)
    return data


def collect(bus):
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.setblocking(False)
    send_failed = False
    if read(bus, "d014", 16).rstrip(b"\0") != b"SEN54":
        raise IOError("Expected SEN54")
    if read(bus, "0202", 1) != b"\0\1":
        time.sleep(1.2)
        if read(bus, "0202", 1) != b"\0\1":
            bus.write(bytes.fromhex("0021"))
            time.sleep(1.2)
    last = time.monotonic()
    while True:
        if read(bus, "0202", 1) != b"\0\1":
            if time.monotonic() - last > 5:
                raise IOError("SEN54 stopped producing samples")
            time.sleep(0.15)
            continue
        values = struct.unpack(">4H4h", read(bus, "03c4", 8))
        last = time.monotonic()
        lines = [f"rpi_sen54_timestamp_seconds {time.time()}\n"]
        for i, (name, scale) in enumerate(fields):
            value = values[i]
            if value == (65535 if i < 4 else 32767) or (name == "voc_index" and value == 0):
                continue
            lines.append(f"rpi_sen54_{name} {value / scale}\n")
        tmp = output.with_suffix(".tmp")
        tmp.write_text("".join(lines))
        tmp.replace(output)
        try:
            packet = struct.pack(">4s4H3h", b"S54A", *values[:7])
            sender.sendto(packet, display)
            sender.sendto(time.strftime("S54T%H:%M").encode("ascii"), display)
            send_failed = False
        except OSError as error:
            if not send_failed:
                print("Pico display unavailable:", error, flush=True)
            send_failed = True
        time.sleep(0.85)


def room_lights():
    sys.path.insert(0, str(Path.home() / "pi-home-services/voice"))
    from lighting import LightingController
    config = json.loads((Path.home() / ".config/vosk/config.json").read_text())
    controller = LightingController(config, SimpleNamespace(lock=threading.Lock()))
    if not controller.enabled:
        raise RuntimeError("Room light control disabled")
    key = (Path.home() / ".config/pico-lights.key").read_bytes()
    actions = ("on", "off", "brightness:20", "brightness:50", "brightness:100")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", 5455))
        recent = {}
        while True:
            try:
                now = time.monotonic()
                recent = {n: expiry for n, expiry in recent.items() if expiry > now}
                nonce = secrets.token_bytes(16)
                recent[nonce] = now + 1.5
                beacon = b"LGT1" + nonce
                sock.sendto(beacon + hmac.digest(key, beacon, "sha256"), display)
                deadline = now + 0.4
                while time.monotonic() < deadline:
                    sock.settimeout(max(.01, deadline - time.monotonic()))
                    msg, peer = sock.recvfrom(128)
                    if peer != display or len(msg) != 49 or msg[16] > 5:
                        continue
                    if recent.get(msg[:16], 0) <= time.monotonic():
                        continue
                    if not hmac.compare_digest(msg[17:], hmac.digest(key, msg[:17], "sha256")):
                        continue
                    recent.clear()
                    level = 255
                    try:
                        if msg[16] < 5:
                            controller.apply(actions[msg[16]])
                        levels = {int(v["brightness"]) if v["on"] else 0
                                  for v in controller.bridge.levels().values()}
                        level = levels.pop() if len(levels) == 1 else 254
                    except (RuntimeError, ValueError, KeyError, OSError, HTTPException) as error:
                        print("Room lights:", type(error).__name__, flush=True)
                    ack = b"LGA1" + msg[:16] + bytes([level])
                    sock.sendto(ack + hmac.digest(key, ack, "sha256"), display)
                    break
            except TimeoutError:
                continue
            except OSError as error:
                print("Light socket:", error, flush=True)
                time.sleep(2)


with open("/dev/i2c-1", "r+b", buffering=0) as bus:
    fcntl.ioctl(bus, 0x703, 0x69)
    threading.Thread(target=send_history, daemon=True).start()
    threading.Thread(target=room_lights, daemon=True).start()
    collect(bus)
