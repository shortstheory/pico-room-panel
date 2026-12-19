import json
import network
import time
import webrepl


def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        with open("wifi.json") as config:
            settings = json.load(config)
        wlan.connect(settings["ssid"], settings["password"])
        for _ in range(60):
            if wlan.isconnected() or wlan.status() < 0:
                break
            time.sleep_ms(250)


connect_wifi()
with open("webrepl.pass") as password_file:
    webrepl.start(password=password_file.read())
