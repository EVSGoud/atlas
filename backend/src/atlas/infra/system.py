"""Facts about the computer Atlas runs on (local mode): battery and power."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def battery() -> dict[str, Any] | None:
    """{"percent", "plugged_in", "minutes_left"}, or None on machines without a battery."""
    try:
        if sys.platform == "win32":
            return _windows()
        if sys.platform == "darwin":
            return _mac()
        return _linux()
    except Exception:  # noqa: BLE001  power info is best effort
        return None


def on_battery() -> bool:
    """Whether this computer is running on battery (False when there's no battery, or it's unknown)."""
    b = battery()
    return bool(b and b["plugged_in"] is False)


def _windows() -> dict[str, Any] | None:
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                    ("saver", ctypes.c_ubyte), ("life", ctypes.c_ulong), ("full_life", ctypes.c_ulong)]
    s = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) or s.flag == 128:   # 128: no battery
        return None
    return {"percent": None if s.percent == 255 else s.percent, "plugged_in": s.ac == 1,
            "minutes_left": None if s.life == 0xFFFFFFFF else s.life // 60}


def _mac() -> dict[str, Any] | None:
    out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout  # noqa: S603, S607
    m = re.search(r"(\d+)%", out)
    if not m:
        return None
    return {"percent": int(m.group(1)), "plugged_in": "AC Power" in out, "minutes_left": None}


def _linux() -> dict[str, Any] | None:
    supplies = list(Path("/sys/class/power_supply").glob("*"))
    bats = [p for p in supplies if (p / "type").read_text().strip() == "Battery"]
    if not bats:
        return None
    ac = [p for p in supplies if (p / "type").read_text().strip() == "Mains"]
    plugged = any((p / "online").read_text().strip() == "1" for p in ac) if ac else None
    cap = bats[0] / "capacity"
    return {"percent": int(cap.read_text()) if cap.exists() else None, "plugged_in": plugged, "minutes_left": None}
