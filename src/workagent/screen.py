"""Display geometry, the on-screen window list, and screenshot capture."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import AppKit
import Quartz

from .elements import Box, Display


def mouse_location() -> tuple[float, float]:
    """Mouse position in global screen points (top-left origin)."""
    loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return float(loc.x), float(loc.y)


def _display_name(display_id: int) -> str:
    for screen in AppKit.NSScreen.screens():
        num = screen.deviceDescription().get("NSScreenNumber")
        if num is not None and int(num) == int(display_id):
            try:
                return str(screen.localizedName())
            except Exception:  # pragma: no cover - very old macOS
                return ""
    return ""


def display_info(display_id: int) -> Display:
    b = Quartz.CGDisplayBounds(display_id)
    scale = 2.0
    mode = Quartz.CGDisplayCopyDisplayMode(display_id)
    if mode is not None:
        pw = Quartz.CGDisplayModeGetPixelWidth(mode)
        w = Quartz.CGDisplayModeGetWidth(mode)
        if w:
            scale = pw / w
    return Display(
        display_id=int(display_id),
        x=float(b.origin.x),
        y=float(b.origin.y),
        w=float(b.size.width),
        h=float(b.size.height),
        scale=float(scale),
        name=_display_name(display_id),
    )


def display_under_mouse() -> Display:
    x, y = mouse_location()
    err, ids, count = Quartz.CGGetDisplaysWithPoint(Quartz.CGPoint(x, y), 8, None, None)
    did = ids[0] if (err == 0 and count) else Quartz.CGMainDisplayID()
    return display_info(did)


def main_display() -> Display:
    return display_info(Quartz.CGMainDisplayID())


# --------------------------------------------------------------------------- windows


@dataclass
class WindowInfo:
    number: int
    pid: int
    owner: str
    layer: int
    alpha: float
    x: float
    y: float
    w: float
    h: float

    @property
    def box(self) -> Box:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    def contains(self, sx: float, sy: float) -> bool:
        return self.x <= sx < self.x + self.w and self.y <= sy < self.y + self.h


def onscreen_windows() -> list[WindowInfo]:
    """All on-screen windows, front-most first. Needs no special permission."""
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    raw = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    out: list[WindowInfo] = []
    for w in raw:
        b = w.get("kCGWindowBounds")
        if not b:
            continue
        out.append(
            WindowInfo(
                number=int(w.get("kCGWindowNumber", 0)),
                pid=int(w.get("kCGWindowOwnerPID", 0)),
                owner=str(w.get("kCGWindowOwnerName", "") or ""),
                layer=int(w.get("kCGWindowLayer", 0)),
                alpha=float(w.get("kCGWindowAlpha", 1.0)),
                x=float(b["X"]),
                y=float(b["Y"]),
                w=float(b["Width"]),
                h=float(b["Height"]),
            )
        )
    return out


# --------------------------------------------------------------------------- capture


class CaptureError(RuntimeError):
    pass


def capture_display(display: Display, path: Path) -> Path:
    """Screenshot one display (at native Retina resolution) to a PNG file.

    Uses Apple's ``screencapture`` tool, which needs the Screen Recording
    permission for the app that launched us (Terminal, iTerm, VS Code, ...).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rect = f"{int(round(display.x))},{int(round(display.y))},{int(round(display.w))},{int(round(display.h))}"
    cmd = ["/usr/sbin/screencapture", "-x", "-t", "png", "-R", rect, str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode != 0 or not path.exists() or os.path.getsize(path) == 0:
        raise CaptureError(
            f"screencapture failed (exit {proc.returncode}): {proc.stderr.strip() or 'no output file'}"
        )
    return path
