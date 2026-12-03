"""
esp32_alert.py - tells the ESP32 to beep when a Smart Wait alert fires (USB serial).

The ESP32 sketch is in esp32/smart_wait_buzzer/. Volume comes from "buzzer_volume" in settings.json
(percent, decimals allowed: 1, 0.5, 0.05 ... default 1).
Test it alone:   venv\\Scripts\\python.exe esp32_alert.py          (volume from settings.json)
                 venv\\Scripts\\python.exe esp32_alert.py 20       (try 20% volume, or 0.1 for very quiet)
"""

import json
import sys
import time
from pathlib import Path

DEFAULT_PORT = "COM3"
DEFAULT_VOLUME = 1


def _settings(settings_file="settings.json"):
    try:
        return json.loads((Path(__file__).resolve().parent / settings_file).read_text(encoding="utf-8"))
    except Exception:
        return {}


def port_from_settings(settings_file: str = "settings.json") -> str:
    """Read "esp32_port" from a settings file, falling back to COM3."""
    return _settings(settings_file).get("esp32_port") or DEFAULT_PORT


def clamp_volume(volume) -> float:
    """Percent, 0 to 100, decimals allowed down to 0.01 (e.g. 0.05 = very quiet)."""
    try:
        return round(max(0.0, min(100.0, float(volume))), 2)
    except (TypeError, ValueError):
        return DEFAULT_VOLUME


def volume_from_settings(settings_file: str = "settings.json") -> float:
    return clamp_volume(_settings(settings_file).get("buzzer_volume", DEFAULT_VOLUME))


def alert_bytes(volume=DEFAULT_VOLUME) -> bytes:
    """What is sent: the volume first ("V1"), then "2" = 3-second beep."""
    return f"V{clamp_volume(volume):g}\n2".encode("ascii")


def trigger_smart_wait_alert(port: str = DEFAULT_PORT, baudrate: int = 115200, volume=DEFAULT_VOLUME) -> bool:
    """Sends the volume and "2" to the ESP32. Returns False (never raises) if it is unplugged or busy."""
    try:
        import serial  # inside the try so a missing pyserial can't crash the app

        with serial.Serial(port=port, baudrate=baudrate, timeout=1, write_timeout=1) as ser:
            time.sleep(0.2)
            ser.write(alert_bytes(volume))
            ser.flush()
        return True
    except Exception:
        return False


if __name__ == "__main__":
    level = clamp_volume(sys.argv[1]) if len(sys.argv) > 1 else volume_from_settings()
    ok = trigger_smart_wait_alert(port_from_settings(), volume=level)
    print(f"Beep sent at {level}% volume." if ok else f"ESP32 not found on {port_from_settings()}.")
