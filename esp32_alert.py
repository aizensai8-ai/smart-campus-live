"""
esp32_alert.py - tells the ESP32 to beep when a Smart Wait alert fires (USB serial).

The ESP32 sketch is in esp32/smart_wait_buzzer/. Settings in settings.json:
  "buzzer_volume": percent, decimals allowed: 1, 0.5, 0.05 ... (default 1)
  "buzzer_relay":  false = the blue relay does not click during alerts (default), true = it switches too
You can also change both on the admin page (Buzzer card) and press "Save as default".
Test it alone:   venv\\Scripts\\python.exe esp32_alert.py          (volume from settings.json)
                 venv\\Scripts\\python.exe esp32_alert.py 20       (try 20% volume, or 0.1 for very quiet)
"""

import json
import re
import sys
import time
from pathlib import Path

DEFAULT_PORT = "COM3"
DEFAULT_VOLUME = 1
DEFAULT_RELAY = False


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
        value = float(volume)
    except (TypeError, ValueError):
        return DEFAULT_VOLUME
    if value != value:  # NaN
        return DEFAULT_VOLUME
    return round(max(0.0, min(100.0, value)), 2)


def volume_from_settings(settings_file: str = "settings.json") -> float:
    return clamp_volume(_settings(settings_file).get("buzzer_volume", DEFAULT_VOLUME))


def relay_from_settings(settings_file: str = "settings.json") -> bool:
    return _settings(settings_file).get("buzzer_relay", DEFAULT_RELAY) is True


def _key_line(key: str):
    return re.compile(r'^(\s*"' + re.escape(key) + r'"\s*:\s*)[^,\n]*(,?)[ \t]*$', re.M)


def _set_line(text: str, key: str, value_json: str, after: str = "") -> str:
    """Changes one "key": value line in the settings text. If the key is missing, adds it below the
    `after` key's line (when that line ends with a comma), otherwise right after the first "{"."""
    pattern = _key_line(key)
    if pattern.search(text):
        return pattern.sub(lambda m: m.group(1) + value_json + m.group(2), text, count=1)
    anchor = _key_line(after).search(text) if after else None
    if anchor and anchor.group(2) == ",":
        indent = re.match(r"\s*", anchor.group(1)).group(0)
        return text[:anchor.end()] + "\n" + indent + "\"" + key + "\": " + value_json + "," + text[anchor.end():]
    return text.replace("{", "{\n  \"" + key + "\": " + value_json + ",", 1)


def save_to_settings(settings_path, volume, relay) -> dict:
    """Saves "buzzer_volume" and "buzzer_relay" into the settings file, changing only those two lines
    (the rest of the file, its order and spacing stay exactly as they were). Returns the saved values."""
    path = Path(settings_path)
    volume = clamp_volume(volume)
    relay = relay is True
    text = path.read_text(encoding="utf-8")
    text = _set_line(text, "buzzer_volume", f"{volume:g}")
    text = _set_line(text, "buzzer_relay", "true" if relay else "false", after="buzzer_volume")
    json.loads(text)  # never write a broken settings file: raises before writing if something went wrong
    path.write_text(text, encoding="utf-8")
    return {"volume": volume, "relay": relay}


def alert_bytes(volume=DEFAULT_VOLUME, relay=DEFAULT_RELAY) -> bytes:
    """What is sent: relay on/off ("R0"), the volume ("V1"), then "2" = 3-second beep."""
    return f"R{1 if relay is True else 0}\nV{clamp_volume(volume):g}\n2".encode("ascii")


def trigger_smart_wait_alert(port: str = DEFAULT_PORT, baudrate: int = 115200, volume=DEFAULT_VOLUME,
                             relay=DEFAULT_RELAY) -> bool:
    """Sends relay, volume and "2" to the ESP32. Returns False (never raises) if it is unplugged or busy."""
    try:
        import serial  # inside the try so a missing pyserial can't crash the app

        with serial.Serial(port=port, baudrate=baudrate, timeout=1, write_timeout=1) as ser:
            time.sleep(0.2)
            ser.write(alert_bytes(volume, relay))
            ser.flush()
        return True
    except Exception:
        return False


if __name__ == "__main__":
    level = clamp_volume(sys.argv[1]) if len(sys.argv) > 1 else volume_from_settings()
    ok = trigger_smart_wait_alert(port_from_settings(), volume=level, relay=relay_from_settings())
    print(f"Beep sent at {level}% volume." if ok else f"ESP32 not found on {port_from_settings()}.")
