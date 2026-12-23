"""System-wide hotkeys via Carbon's RegisterEventHotKey (called through ctypes).

Why Carbon: it is the API macOS itself uses for global shortcuts. It needs no
Accessibility / Input Monitoring permission, and it *consumes* the keystroke, so
the front app (e.g. Chrome, where ⌘⇧C opens DevTools) never sees it.
Events are delivered on the main thread while the NSApplication run loop runs.
"""

from __future__ import annotations

import ctypes
import traceback
from typing import Callable

_carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("mac_roman"), "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_EventHandlerProc = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

_carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
_carbon.GetApplicationEventTarget.argtypes = []
_carbon.InstallEventHandler.restype = ctypes.c_int32
_carbon.InstallEventHandler.argtypes = [
    ctypes.c_void_p,
    _EventHandlerProc,
    ctypes.c_ulong,
    ctypes.POINTER(_EventTypeSpec),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
]
_carbon.RegisterEventHotKey.restype = ctypes.c_int32
_carbon.RegisterEventHotKey.argtypes = [
    ctypes.c_uint32,
    ctypes.c_uint32,
    _EventHotKeyID,
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_void_p),
]
_carbon.UnregisterEventHotKey.restype = ctypes.c_int32
_carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
_carbon.GetEventParameter.restype = ctypes.c_int32
_carbon.GetEventParameter.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.c_void_p,
    ctypes.c_void_p,
]

_kEventClassKeyboard = _fourcc("keyb")
_kEventHotKeyPressed = 5
_kEventParamDirectObject = _fourcc("----")
_typeEventHotKeyID = _fourcc("hkid")
_SIGNATURE = _fourcc("WAgt")
_eventHotKeyExistsErr = -9878

MODIFIERS = {
    "cmd": 0x0100,
    "command": 0x0100,
    "⌘": 0x0100,
    "shift": 0x0200,
    "⇧": 0x0200,
    "alt": 0x0800,
    "opt": 0x0800,
    "option": 0x0800,
    "⌥": 0x0800,
    "ctrl": 0x1000,
    "control": 0x1000,
    "⌃": 0x1000,
}

# ANSI virtual key codes (Carbon/HIToolbox/Events.h)
KEYCODES = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
    "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
    "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
    "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
    "[": 0x21, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
    "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32,
    "space": 0x31, "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
    "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
}


class HotKeyError(RuntimeError):
    pass


def parse_hotkey(spec: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise HotKeyError(f"empty hotkey: {spec!r}")
    *mods, key = parts
    mask = 0
    for m in mods:
        if m not in MODIFIERS:
            raise HotKeyError(f"unknown modifier {m!r} in {spec!r}")
        mask |= MODIFIERS[m]
    if key not in KEYCODES:
        raise HotKeyError(f"unsupported key {key!r} in {spec!r}")
    if mask == 0:
        raise HotKeyError("a global hotkey needs at least one modifier (cmd/ctrl/alt/shift)")
    return KEYCODES[key], mask


def pretty_hotkey(spec: str) -> str:
    symbols = {0x1000: "⌃", 0x0800: "⌥", 0x0200: "⇧", 0x0100: "⌘"}
    keycode, mask = parse_hotkey(spec)
    key = next(k for k, v in KEYCODES.items() if v == keycode)
    return "".join(s for bit, s in symbols.items() if mask & bit) + (key.capitalize() if key == "space" else key.upper())


def menu_key(spec: str) -> tuple[str, int]:
    """The hotkey as an NSMenuItem key equivalent: (character, NSEventModifierFlags)."""
    flags = {0x1000: 1 << 18, 0x0800: 1 << 19, 0x0200: 1 << 17, 0x0100: 1 << 20}  # ctrl, option, shift, command
    keycode, mask = parse_hotkey(spec)
    key = next(k for k, v in KEYCODES.items() if v == keycode)
    if key == "space":
        key = " "
    elif len(key) > 1:
        key = chr(0xF704 + int(key[1:]) - 1)  # NSF1FunctionKey and up
    return key, sum(flag for bit, flag in flags.items() if mask & bit)


class HotKeyManager:
    """Registers global hotkeys; callbacks run on the main thread."""

    def __init__(self) -> None:
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._refs: dict[int, ctypes.c_void_p] = {}
        self._next_id = 1
        self._proc = _EventHandlerProc(self._on_event)  # keep a reference: ctypes callbacks must not be GC'd
        self._handler_ref = ctypes.c_void_p()
        spec = _EventTypeSpec(_kEventClassKeyboard, _kEventHotKeyPressed)
        err = _carbon.InstallEventHandler(
            _carbon.GetApplicationEventTarget(), self._proc, 1, ctypes.byref(spec), None, ctypes.byref(self._handler_ref)
        )
        if err != 0:
            raise HotKeyError(f"InstallEventHandler failed (OSStatus {err})")

    def register(self, spec: str, callback: Callable[[], None]) -> int:
        keycode, mask = parse_hotkey(spec)
        hk_id = self._next_id
        self._next_id += 1
        ref = ctypes.c_void_p()
        err = _carbon.RegisterEventHotKey(
            keycode, mask, _EventHotKeyID(_SIGNATURE, hk_id), _carbon.GetApplicationEventTarget(), 0, ctypes.byref(ref)
        )
        if err == _eventHotKeyExistsErr:
            raise HotKeyError(f"{spec} is already registered as a global shortcut by another app")
        if err != 0:
            raise HotKeyError(f"RegisterEventHotKey({spec}) failed (OSStatus {err})")
        self._callbacks[hk_id] = callback
        self._refs[hk_id] = ref
        return hk_id

    def unregister(self, hk_id: int) -> None:
        ref = self._refs.pop(hk_id, None)
        self._callbacks.pop(hk_id, None)
        if ref is not None:
            _carbon.UnregisterEventHotKey(ref)

    def unregister_all(self) -> None:
        for ref in self._refs.values():
            _carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        self._callbacks.clear()

    def _on_event(self, _call_ref, event, _user_data) -> int:
        try:
            hk = _EventHotKeyID()
            err = _carbon.GetEventParameter(
                event, _kEventParamDirectObject, _typeEventHotKeyID, None, ctypes.sizeof(hk), None, ctypes.byref(hk)
            )
            if err == 0 and hk.signature == _SIGNATURE and hk.id in self._callbacks:
                self._callbacks[hk.id]()
        except Exception:
            traceback.print_exc()
        return 0
