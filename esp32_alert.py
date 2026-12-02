import json
import time
from pathlib import Path

DEFAULT_PORT = "COM3"


def port_from_settings(settings_file: str = "settings.json") -> str:
    """Read "esp32_port" from a settings file, falling back to COM3."""
    try:
        path = Path(__file__).resolve().parent / settings_file
        return json.loads(path.read_text(encoding="utf-8")).get("esp32_port") or DEFAULT_PORT
    except Exception:
        return DEFAULT_PORT


def trigger_smart_wait_alert(port: str = DEFAULT_PORT, baudrate: int = 115200) -> bool:
    """Send "2" to the ESP32. Returns False (never raises) if it is unplugged or busy."""
    try:
        import serial  # inside the try so a missing pyserial can't crash the app

        with serial.Serial(port=port, baudrate=baudrate, timeout=1, write_timeout=1) as ser:
            time.sleep(0.2)
            ser.write(b"2")
            ser.flush()
        return True
    except Exception:
        return False


if __name__ == "__main__":
    trigger_smart_wait_alert(port_from_settings())
