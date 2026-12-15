"""Synthetic mouse / keyboard / media-key events on macOS (needs the Accessibility permission)."""

from __future__ import annotations

import ctypes
import logging
import time

try:
    import Quartz as Q
except ImportError:  # not macOS (e.g. CI on Linux); event functions are never called there
    Q = None

log = logging.getLogger(__name__)

_AX = None


def has_accessibility() -> bool:
    global _AX
    try:
        if _AX is None:
            _AX = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )
            _AX.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(_AX.AXIsProcessTrusted())
    except OSError:
        return False


def has_screen_recording() -> bool:
    try:
        return bool(Q.CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001
        return False


def request_accessibility() -> bool:
    """Shows macOS's Accessibility prompt (adds this binary to the list, switched off)."""
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )

        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
    except Exception as e:  # noqa: BLE001
        log.debug("accessibility request failed: %s", e)
        return has_accessibility()


def request_screen_recording() -> None:
    """Shows macOS's permission prompt (once); harmless if already granted."""
    try:
        Q.CGRequestScreenCaptureAccess()
    except Exception as e:  # noqa: BLE001
        log.debug("screen capture request failed: %s", e)


# ---------- mouse ----------
def _clamp(v: float) -> float:
    return min(max(float(v), 0.0), 0.9999)


def _point(nx: float, ny: float):
    b = Q.CGDisplayBounds(Q.CGMainDisplayID())
    return Q.CGPointMake(b.origin.x + _clamp(nx) * b.size.width, b.origin.y + _clamp(ny) * b.size.height)


def _post_mouse(kind: int, pt, button: int = 0, clicks: int = 1) -> None:  # 0 = kCGMouseButtonLeft
    ev = Q.CGEventCreateMouseEvent(None, kind, pt, button)
    Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, clicks)
    Q.CGEventPost(Q.kCGHIDEventTap, ev)


def move(nx: float, ny: float) -> None:
    _post_mouse(Q.kCGEventMouseMoved, _point(nx, ny))


def click(nx: float, ny: float, button: str = "left", count: int = 1) -> None:
    """One press + release. count is the click state: the viewer sends 1, then 2 for a double-click."""
    pt = _point(nx, ny)
    if button == "right":
        down, up, btn = Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight
    else:
        down, up, btn = Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft
    n = max(1, min(int(count), 3))
    if n == 1:
        _post_mouse(Q.kCGEventMouseMoved, pt)
    _post_mouse(down, pt, btn, n)
    _post_mouse(up, pt, btn, n)


def drag(phase: str, nx: float, ny: float) -> None:
    """phase: start | move | end"""
    pt = _point(nx, ny)
    kind = {
        "start": Q.kCGEventLeftMouseDown,
        "move": Q.kCGEventLeftMouseDragged,
        "end": Q.kCGEventLeftMouseUp,
    }[phase]
    if phase == "start":
        _post_mouse(Q.kCGEventMouseMoved, pt)
    _post_mouse(kind, pt)


def scroll(dx: float, dy: float) -> None:
    """Pixel scroll. Positive dy scrolls content down (like a finger dragging up)."""
    ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitPixel, 2, int(-dy), int(-dx))
    Q.CGEventPost(Q.kCGHIDEventTap, ev)


# ---------- keyboard ----------
KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31,
    "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116,
    "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# CGEventFlags values (kCGEventFlagMask*), literal so this module imports without Quartz.
MODS = {
    "cmd": 0x100000,
    "alt": 0x80000,
    "ctrl": 0x40000,
    "shift": 0x20000,
}


def key(name: str, mods: list[str] | tuple[str, ...] = ()) -> bool:
    code = KEYCODES.get(name.lower())
    if code is None:
        return False
    flags = 0
    for m in mods:
        flags |= MODS.get(m, 0)
    for down in (True, False):
        ev = Q.CGEventCreateKeyboardEvent(None, code, down)
        Q.CGEventSetFlags(ev, flags)
        Q.CGEventPost(Q.kCGHIDEventTap, ev)
    return True


def type_text(text: str) -> None:
    """Types any Unicode text, independent of the keyboard layout."""
    for line_no, line in enumerate(text.split("\n")):
        if line_no:
            key("return")
        for i in range(0, len(line), 16):
            chunk = line[i : i + 16]
            n = len(chunk.encode("utf-16-le")) // 2
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventKeyboardSetUnicodeString(ev, n, chunk)
                Q.CGEventPost(Q.kCGHIDEventTap, ev)
            time.sleep(0.005)


# ---------- media / hardware keys ----------
NX_KEYS = {
    "vol_up": 0, "vol_down": 1, "bright_up": 2, "bright_down": 3, "mute": 7,
    "play": 16, "next": 17, "prev": 18,
}


def media_key(name: str) -> bool:
    """Presses a hardware key (play/pause, volume, brightness...) like the Mac's own keyboard."""
    from AppKit import NSEvent

    code = NX_KEYS.get(name)
    if code is None:
        return False
    for down in (True, False):
        state = 0xA if down else 0xB
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14,  # NSEventTypeSystemDefined
            (0, 0),
            state << 8,
            0,
            0,
            None,
            8,  # NX_SUBTYPE_AUX_CONTROL_BUTTONS
            (code << 16) | (state << 8),
            -1,
        )
        Q.CGEventPost(Q.kCGHIDEventTap, ev.CGEvent())
    return True


def handle(ev: dict) -> None:
    """Dispatch one input event from the web viewer."""
    t = ev.get("t")
    x, y = float(ev.get("x", 0)), float(ev.get("y", 0))
    if t == "click":
        click(x, y, ev.get("button", "left"), int(ev.get("count", 1)))
    elif t == "move":
        move(x, y)
    elif t == "drag":
        drag(ev.get("phase", "move"), x, y)
    elif t == "scroll":
        scroll(float(ev.get("dx", 0)), float(ev.get("dy", 0)))
    elif t == "key":
        key(str(ev.get("key", "")), [m for m in ev.get("mods", []) if m in MODS])
    elif t == "text":
        type_text(str(ev.get("text", ""))[:2000])
    elif t == "media":
        media_key(str(ev.get("key", "")))
