# Pico room panel

A Pico 2 W touchscreen for live SEN54 measurements, three-hour graphs and
two Homebridge room lights. The bulb and grid shortcuts open lighting and
sensor views. The arrows cycle panels. Hold to return home.

## Raspberry Pi

Run `sen54.py` with Python 3.13 as the sensor user. It needs `/dev/i2c-1`
(SEN54 at 0x69), a writable `/run/pi-metrics` directory and a node exporter
textfile collector watching that directory. Prometheus on localhost:9090
provides the 180 one-minute averages per graph. Do not run two sensor readers.

Lighting uses the existing `~/pi-home-services/voice/lighting.py`
`LightingController` and `~/.config/vosk/config.json` on the Pi. Those external
Homebridge dependencies are not bundled. On restores brightness; Low, Med and
High set 20%, 50% and 100%. Keep the Pi's local timezone correct for the clock.

## Pico

Use MicroPython for Pico 2 W. Connect the ILI9341 and XPT2046 on SPI0:
GP18 clock, GP19 MOSI, GP16 touch MISO, GP17 LCD CS, GP20 DC, GP21 reset,
GP22 touch CS and GP15 touch IRQ. Leave LCD MISO disconnected.

Reserve LAN addresses or adjust them in both scripts. The Pi sends sensor
and clock packets to Pico UDP 5454. Light commands go to Pi UDP 5455.
Use a trusted LAN: telemetry and WebREPL are unencrypted.

Provision privately before copying `boot.py` and `main.py` to the Pico root:

- `wifi.json` with `ssid` and `password` strings and `webrepl.pass` containing
  a unique eight-character WebREPL password without a newline.
- `lights.key`: the same 32 random binary bytes as `~/.config/pico-lights.key`
  on the Pi (mode 0600). Transfer over USB and SSH. Never commit these files.

On first boot tap the highlighted calibration targets. To recalibrate, remove
`buttons.json` and reset. For code updates on an already provisioned board:

```sh
mpremote fs cp boot.py main.py : + reset
```
