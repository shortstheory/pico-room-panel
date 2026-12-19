"""SEN54 dashboard with calibrated previous/next controls."""
import framebuf
import hashlib
import json
import network
import socket
import select
import struct
import time
from machine import Pin, SPI


def run():
    touch = Pin(22, Pin.OUT, value=1)
    irq = Pin(15, Pin.IN, Pin.PULL_UP)
    lcd = Pin(17, Pin.OUT, value=1)
    mode = Pin(20, Pin.OUT, value=1)
    display_rate = 40000000
    bus = SPI(0, baudrate=display_rate, polarity=0, phase=0,
              sck=Pin(18), mosi=Pin(19), miso=Pin(16))

    def command(op, data=None):
        lcd.off()
        try:
            mode.off()
            bus.write(bytes([op]))
            mode.on()
            if data:
                bus.write(data)
        finally:
            lcd.on()

    rst = Pin(21, Pin.OUT, value=0)
    time.sleep_ms(20)
    rst.on()
    time.sleep_ms(150)
    command(0x01)
    time.sleep_ms(150)
    command(0x36, b"\x28")
    command(0x3A, b"\x55")
    command(0x11)
    time.sleep_ms(150)
    command(0x29)

    pixels = bytearray(320 * 240 * 2)
    screen = framebuf.FrameBuffer(pixels, 320, 240, framebuf.RGB565)

    rows = memoryview(pixels)

    def show(top=0, bottom=240):
        command(0x2A, struct.pack(">HH", 0, 319))
        command(0x2B, struct.pack(">HH", top, bottom - 1))
        command(0x2C, rows[top*640:bottom*640])

    glyph = framebuf.FrameBuffer(bytearray(8), 8, 8, framebuf.MONO_HLSB)
    digits = {}

    def number(text, x, y, color):
        for ch in text:
            if ch not in digits:
                tile = framebuf.FrameBuffer(bytearray(512), 16, 16, framebuf.RGB565)
                glyph.fill(0)
                glyph.text(ch, 0, 0, 1)
                for row in range(8):
                    for col in range(8):
                        if glyph.pixel(col, row):
                            tile.fill_rect(col * 2, row * 2, 2, 2, color)
                digits[ch] = tile
            screen.blit(digits[ch], x, y, 0)
            x += 16

    white, cyan, green, amber = 0xffff, 0xff55, 0x6e57, 0x40fe
    labels = ("PM1", "PM2.5", "PM4", "PM10", "Humidity", "Temp", "VOC index")
    units = ("ug/m3",) * 4 + ("% RH", "C", "")
    scales = (10, 10, 10, 10, 100, 200, 10)

    def fmt(i, v):
        if v == (65535 if i < 4 else 32767) or (i == 6 and not v):
            return "--"
        return ("%.2f" if i in (4, 5) else "%.1f") % (v / scales[i])

    pages = ((), (0, 1, 2, 3), (4,), (5,), (6,), ())
    lights = len(pages) - 1
    peer = ("192.168.0.235", 5455)
    with open("lights.key", "rb") as f:
        key = f.read() + bytes(32)
    inner = bytes(v ^ 0x36 for v in key)
    outer = bytes(v ^ 0x5c for v in key)

    def sign(msg):
        return hashlib.sha256(outer + hashlib.sha256(inner + msg).digest()).digest()

    # x, y, width, height, label, level
    controls = ((58, 50, 125, 80, "ON", None), (189, 50, 125, 80, "OFF", 0),
                (58, 139, 81, 92, "LOW", 20), (145, 139, 81, 92, "MED", 50),
                (232, 139, 82, 92, "HIGH", 100))

    def position(point):
        a, b = targets
        y = 0 if abs(a[0] - b[0]) > abs(a[1] - b[1]) else 1
        edge = (a[1-y] + b[1-y]) // 2
        col = 28 + (edge - point[1-y]) * 132 // (edge - 2048)
        row = 78 + (point[y] - a[y]) * 106 // (b[y] - a[y])
        return col, row

    def light_button(point):
        col, row = position(point)
        for n, (x, y, w, h, _, _) in enumerate(controls):
            if x <= col < x+w and y <= row < y+h:
                return n

    def draw_lights():
        screen.text("ROOM LIGHTS", 100, 10, cyan)
        screen.text(message, 62, 32, white)
        for x, y, w, h, label, level in controls:
            active = brightness == level if level is not None else 0 < brightness <= 100
            screen.fill_rect(x, y, w, h, 0x4932 if active else 0x0821)
            screen.rect(x, y, w, h, green if active else cyan)
            number(label, x + w//2 - 8*len(label), y+31, white)
            if level:
                screen.text(str(level)+"%", x+24, y+60, cyan)
    colors = (cyan, amber, 0x9ffc, green)

    def sample(op):
        bus.write(bytes([op]))
        a, b = bus.read(2, 0)
        return ((a << 8) | b) >> 3 & 4095

    def read_touch():
        bus.init(baudrate=1000000)
        touch.off()
        try:
            if 100 < sample(0xB0) < 4095:
                point = tuple(sorted(sample(op) for _ in range(5))[2] for op in (0xd0, 0x90))
                if all(0 < v < 4095 for v in point):
                    return point
        finally:
            touch.on()
            bus.init(baudrate=display_rate)

    try:
        with open("buttons.json") as f:
            targets = json.load(f)
    except OSError as error:
        if error.errno != 2:
            raise
        targets = []

    def navigate(page, point, held):
        if len(targets) < 2:
            # Both targets are near the same edge, about 105 pixels apart.
            if min(abs(v - 2048) for v in point) > 1300 or max(abs(v - 2048) for v in point) < 1100:
                return page
            if targets:
                dx, dy = sorted(abs(point[k] - targets[0][k]) for k in (0, 1))
                if dx > 450 or not 850 < dy < 2450:
                    targets.clear()
                    return page
            targets.append(point)
            if len(targets) == 2:
                with open("buttons.json", "w") as f:
                    json.dump(targets, f)
            return page
        if held:
            return 0
        col, row = position(point)
        if col < 55 and row >= 28:
            if row < 81:
                return lights
            if row < 134:
                return 0
            return (page + (-1 if row < 187 else 1)) % len(pages)
        return page

    def graph(page, data, values):
        i = pages[page][0]
        if page == 1:
            screen.text("PM ug/m3", 100, 10, white)
            for k, color in enumerate(colors):
                x = 59 + 65 * k
                screen.fill_rect(x, 28, 10, 4, color)
                screen.text(labels[k], x + 14, 26, color)
                screen.text(fmt(k, values[k]), x + 4, 39, white)
        else:
            screen.text(labels[i] + " " + units[i], 100, 10, cyan)
            number(fmt(i, values[i]), 62, 30, white)
        screen.text("3h / 1 min avg    Hold: home", 64, 220, cyan)
        series = [struct.unpack(">180H" if i < 4 else ">180h", block) if block else ()
                  for block in data]
        missing = 65535 if i < 4 else 32767
        valid = [v for samples in series for v in samples if v != missing]
        if not valid:
            screen.text("No samples" if all(data) else "Waiting for history", 80, 116, amber)
            return
        lo, hi = min(valid), max(valid)
        for x, label in ((112, "-3h"), (176, "-2h"), (240, "-1h"), (304, "now")):
            screen.vline(x, 60, 129, 0x4932)
            screen.text(label, x - 12, 196, white)
        for y in (60, 124, 188):
            screen.hline(112, y, 193, 0x4932)
        if hi == lo:
            screen.text(fmt(i, hi), 55, 120, white)
        else:
            screen.text(fmt(i, hi), 55, 56, white)
            screen.text(fmt(i, lo), 55, 184, white)
        prev = [None] * len(series)
        for j in range(180):
            x = 112 + j * 192 // 179
            # Rotate the top stroke so coincident PM traces share the same pixels.
            for offset in range(len(series)):
                k = (offset + j // 4) % len(series)
                if not series[k] or series[k][j] == missing:
                    prev[k] = None
                    continue
                color = colors[k] if page == 1 else green
                v = series[k][j]
                y = 124 if hi == lo else 188 - (v - lo) * 128 // (hi - lo)
                if prev[k]:
                    screen.line(prev[k][0], prev[k][1], x, y, color)
                else:
                    screen.pixel(x, y, color)
                prev[k] = (x, y)

    def wifi_icon(connected):
        color = green if connected else amber
        for width, y in ((9, 7), (6, 11), (3, 15)):
            for dx in range(-width, width + 1):
                screen.vline(300 + dx, y + dx * dx // (3 * width), 2, color)
        screen.fill_rect(299, 19, 3, 3, color)
        if not connected:
            screen.line(291, 5, 309, 22, amber)

    def draw(status, values, page, data, clock):
        same_panel = previous and previous[2] == page and previous[5] == len(targets)
        if same_panel and not page and previous[0] == status and previous[4] == clock:
            for i, v in enumerate(values):
                if v == previous[1][i]:
                    continue
                x = 66 + (i % 2) * 131
                y = 51 + (i // 2) * 53
                screen.fill_rect(x, y, 116, 16, 0x0821)
                number(fmt(i, v), x, y, white)
                if i % 2 or i == 6 or values[i+1] == previous[1][i+1]:
                    show(y, y+16)
            return
        screen.fill(0x8408)
        number(clock, 6, 6, white)
        if len(targets) < 2:
            for k, label in enumerate(("PREV", "NEXT")):
                y = 28 + 106 * k
                screen.fill_rect(3, y, 49, 101, 0x4932)
                screen.text(label, 12, y + 46, white)
                if k == len(targets):
                    screen.rect(3, y, 49, 101, amber)
                    screen.text("Tap " + label, 100, 10, amber)
        else:
            for y in (28, 81, 134, 187):
                screen.fill_rect(3, y, 49, 49, 0x4932)
            if page == lights:
                screen.rect(3, 28, 49, 49, amber)
            elif page == 0:
                screen.rect(3, 81, 49, 49, cyan)
            screen.ellipse(27, 48, 10, 10, amber, True)
            screen.fill_rect(22, 55, 11, 5, amber)
            screen.fill_rect(23, 62, 9, 3, white)
            for x in (14, 29):
                for y in (92, 107):
                    screen.fill_rect(x, y, 12, 12, cyan)
            for y, direction in ((158, -1), (211, 1)):
                screen.fill_rect(14, y - 2, 27, 5, white)
                for dy in range(-11, 12):
                    screen.hline(25 + direction * (12 - abs(dy)), y + dy, 5, white)
        wifi_icon(status != "NO WI-FI")
        screen.text(status, 282 - 8 * len(status), 10, green if status == "LIVE" else amber)
        if page == lights:
            draw_lights()
            show()
            return
        if page:
            graph(page, data, values)
            show(0, 50 if same_panel and data == previous[3] else 240)
            return
        for i, label in enumerate(labels):
            x = 57 + (i % 2) * 131 if i < 6 else 57
            y = 28 + (i // 2) * 53
            screen.fill_rect(x, y, 126 if i < 6 else 257, 48, 0x0821)
            screen.text(label + " " + units[i], x + 9, y + 7, cyan)
            number(fmt(i, values[i]), x + 9, y + 23, white)
        show()

    wlan = network.WLAN(network.STA_IF)
    wlan.config(pm=network.WLAN.PM_NONE)
    retry_at = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 5454))
    poll = select.poll()
    poll.register(sock, select.POLLIN)
    last = None
    values = None
    previous = None
    history = [None] * 7
    page = 0
    clock = "--:--"
    clock_at = None
    point = None
    pressed = None
    released = None
    nonce = pending = queued = None
    brightness = -1
    message = "Checking lights..."
    refresh = time.ticks_ms()
    while True:
        if poll.poll(5):
            packet, source = sock.recvfrom(512)
            if source == peer and len(packet) in (52, 53) and sign(packet[:-32]) == packet[-32:]:
                if len(packet) == 52 and packet[:4] == b"LGT1":
                    nonce = packet[4:20]
                    received = time.ticks_ms()
                elif len(packet) == 53 and packet[:4] == b"LGA1" and packet[4:20] == pending:
                    pending = None
                    brightness = packet[20]
                    if queued is None:
                        message = {0:"Off", 254:"Mixed levels", 255:"Control failed"}.get(
                            brightness, "On  %d%%" % brightness)
                    refresh = time.ticks_add(time.ticks_ms(), 10000)
            if source[0] == "192.168.0.235" and len(packet) == 9 and packet[:4] == b"S54T":
                if packet[6] == 58 and packet[4:6].isdigit() and packet[7:].isdigit():
                    clock = packet[4:].decode()
                    clock_at = time.ticks_ms()
            if source[0] == "192.168.0.235" and len(packet) == 365 and packet[:4] == b"S54H" and packet[4] < 7:
                history[packet[4]] = (time.ticks_ms(), packet[5:])
            if source[0] == "192.168.0.235" and len(packet) == 18 and packet[:4] == b"S54A":
                values = struct.unpack(">4H3h", packet[4:])
                last = time.ticks_ms()
        now = time.ticks_ms()
        if clock_at is not None and time.ticks_diff(now, clock_at) > 60000:
            clock = "--:--"
            clock_at = None
        if not irq.value():
            released = None
            if pressed is None:
                pressed = now
            if point is None:
                point = read_touch()
        elif pressed is not None:
            if released is None:
                released = now
            elif time.ticks_diff(now, released) >= 15:
                if point is not None:
                    held = time.ticks_diff(released, pressed) >= 700
                    old_page = page
                    page = navigate(page, point, held)
                    if page == lights and old_page != lights:
                        refresh = now
                    elif page == lights and not held:
                        action = light_button(point)
                        if action is not None:
                            queued = action
                            message = ("Turning on...", "Turning off...", "Setting low...",
                                       "Setting medium...", "Setting high...")[action]
                            started = now
                    elif page != lights:
                        queued = None
                point = None
                pressed = None
        if pending is not None or queued is not None:
            if time.ticks_diff(now, started) > 9000:
                pending = queued = None
                message = "No confirmation"
                brightness = -1
                refresh = time.ticks_add(now, 3000)
        elif page == lights and time.ticks_diff(now, refresh) >= 0:
            queued = 5
            started = now
        if queued is not None and pending is None and nonce and time.ticks_diff(now, received) < 750:
            msg = nonce + bytes([queued])
            try:
                sock.sendto(msg + sign(msg), peer)
                pending = nonce
            except OSError:
                message = "Send failed"
                refresh = time.ticks_add(now, 3000)
            nonce = queued = None
        status = "LIVE"
        if not wlan.isconnected():
            last = None
            status = "NO WI-FI"
            if retry_at is None:
                retry_at = time.ticks_add(now, 3000)
            elif time.ticks_diff(now, retry_at) >= 0:
                retry_at = time.ticks_add(now, 30000)
                try:
                    wlan.disconnect()
                    with open("wifi.json") as config:
                        settings = json.load(config)
                    wlan.connect(settings["ssid"], settings["password"])
                    del settings
                except (OSError, ValueError, KeyError) as error:
                    print("Wi-Fi retry failed:", type(error).__name__)
        elif last is None:
            status = "WAITING"
        elif values is None or time.ticks_diff(time.ticks_ms(), last) > 6000:
            status = "STALE"
        if status != "NO WI-FI":
            retry_at = None
        if status != "LIVE":
            values = None
        data = tuple(history[i][1] if history[i] and time.ticks_diff(now, history[i][0]) < 75000
                     else None for i in pages[page])
        readings = values or (65535,) * 4 + (32767,) * 3
        visible = readings if not page else (message, brightness) if page == lights else tuple(readings[i] for i in pages[page])
        state = (status, visible, page, data, clock, len(targets))
        if previous != state:
            draw(status, readings, page, data, clock)
            if not previous or status != previous[0]:
                print("LCD", status, values)
            previous = state


run()
