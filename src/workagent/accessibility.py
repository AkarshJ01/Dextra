"""Find interactable elements through the macOS Accessibility (AX) API.

The AX tree gives *exact* frames and real labels for native controls (buttons,
text fields, menus, Dock items, Safari/Chrome web content, ...).  We walk the
tree of every app that has a window on the captured display, plus the menu bar,
status-bar extras and the Dock, then drop anything that is clipped away or
hidden behind another window.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import AppKit
import ApplicationServices as AX

from .elements import Box, Display, Element, area, intersection, iou
from .screen import WindowInfo

# PyObjC resolves framework symbols lazily and that lookup is not thread-safe; the scan runs one
# thread per app, so resolve everything we use up front, on the importing thread.
for _name in (
    "AXIsProcessTrusted", "AXUIElementCopyActionNames", "AXUIElementCopyAttributeValue",
    "AXUIElementCopyMultipleAttributeValues", "AXUIElementCreateApplication", "AXUIElementCreateSystemWide",
    "AXUIElementIsAttributeSettable", "AXUIElementPerformAction", "AXUIElementSetAttributeValue", "AXUIElementSetMessagingTimeout",
    "AXValueGetType", "AXValueGetValue", "kAXValueAXErrorType", "kAXValueCGPointType", "kAXValueCGSizeType",
):
    getattr(AX, _name)
for _name in ("NSRunningApplication", "NSWorkspace", "NSApplicationActivationPolicyRegular",
              "NSApplicationActivationPolicyAccessory"):
    getattr(AppKit, _name)

# ----------------------------------------------------------------------------- role tables

STRONG_ROLES = {
    "AXButton": "button",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radio button",
    "AXPopUpButton": "pop-up button",
    "AXMenuButton": "menu button",
    "AXComboBox": "combo box",
    "AXTextField": "text field",
    "AXTextArea": "text area",
    "AXSearchField": "search field",
    "AXSlider": "slider",
    "AXIncrementor": "stepper",
    "AXStepper": "stepper",
    "AXLink": "link",
    "AXMenuItem": "menu item",
    "AXMenuBarItem": "menu",
    "AXDisclosureTriangle": "disclosure triangle",
    "AXColorWell": "color well",
    "AXDateField": "date field",
    "AXTimeField": "time field",
    "AXDockItem": "Dock item",
    "AXSwitch": "switch",
    "AXToggle": "toggle",
    "AXTab": "tab",
    "AXSegment": "segment",
}

SUBROLE_KINDS = {
    "AXSearchField": "search field",
    "AXSecureTextField": "password field",
    "AXSwitch": "switch",
    "AXToggle": "toggle",
    "AXTabButton": "tab",
    "AXCloseButton": "close button",
    "AXMinimizeButton": "minimize button",
    "AXZoomButton": "zoom button",
    "AXFullScreenButton": "full-screen button",
    "AXToolbarButton": "toolbar button",
    "AXSortButton": "sort button",
    "AXMenuExtra": "menu bar extra",
    "AXApplicationDockItem": "app (Dock)",
    "AXFolderDockItem": "folder (Dock)",
    "AXTrashDockItem": "Trash (Dock)",
    "AXMinimizedWindowDockItem": "window (Dock)",
    "AXDocumentDockItem": "document (Dock)",
    "AXURLDockItem": "link (Dock)",
    "AXDockExtraDockItem": "Dock item",
    "AXSegment": "segment",
    "AXOutlineRow": "row",
    "AXTableRow": "row",
}

NOT_INTERACTIVE_SUBROLES = {"AXSeparatorDockItem", "AXDecrementPage", "AXIncrementPage"}

# Interactive roles whose children are not worth visiting (labels/images inside a button, closed menus, ...)
LEAF_ROLES = set(STRONG_ROLES) - {"AXMenuBarItem"}

# Roles that may be clickable when they expose a press-like action
MAYBE_ROLES = {"AXGroup", "AXImage", "AXStaticText", "AXCell", "AXUnknown", "AXLayoutItem", "AXGenericElement", "AXRow", "AXHeading", "AXListItem"}
PRESS_ACTIONS = {"AXPress", "AXConfirm", "AXPick", "AXOpen"}

# Non-interactive leaves we remember so the vision model's false positives on plain text can be filtered
PASSIVE_ROLES = {"AXStaticText", "AXImage", "AXHeading"}

# Containers that visually clip their children
CLIP_ROLES = {"AXWindow", "AXSheet", "AXScrollArea", "AXWebArea", "AXDrawer", "AXPopover", "AXBrowser"}

ROW_CONTAINERS = {"AXOutline", "AXTable", "AXList", "AXBrowser", "AXGrid"}

CHROMIUM_BUNDLES = {
    "com.google.Chrome",
    "com.google.Chrome.beta",
    "com.google.Chrome.dev",
    "com.google.Chrome.canary",
    "org.chromium.Chromium",
    "com.brave.Browser",
    "com.brave.Browser.beta",
    "com.brave.Browser.nightly",
    "com.microsoft.edgemac",
    "com.microsoft.edgemac.Beta",
    "com.microsoft.edgemac.Dev",
    "com.vivaldi.Vivaldi",
    "com.operasoftware.Opera",
    "company.thebrowser.Browser",
    "company.thebrowser.dia",
    "ai.perplexity.comet",
}

BATCH_ATTRS = [
    "AXRole",
    "AXSubrole",
    "AXPosition",
    "AXSize",
    "AXTitle",
    "AXDescription",
    "AXEnabled",
    "AXChildren",
    "AXRoleDescription",
    "AXHelp",
    "AXPlaceholderValue",
    "AXSelected",
]
(I_ROLE, I_SUBROLE, I_POS, I_SIZE, I_TITLE, I_DESC, I_ENABLED, I_CHILDREN, I_ROLEDESC, I_HELP, I_PLACEHOLDER, I_SELECTED) = range(
    len(BATCH_ATTRS)
)

# Extra attributes fetched only for interactable elements; they describe what the control does.
DETAIL_ATTRS = [
    "AXValue",
    "AXURL",
    "AXIdentifier",
    "AXExpanded",
    "AXMenuItemCmdChar",
    "AXMenuItemCmdModifiers",
    "AXMenuItemCmdGlyph",
    "AXIsApplicationRunning",
    "AXMinValue",
    "AXMaxValue",
    "AXValueDescription",
    "AXDOMIdentifier",
    "AXDOMClassList",
]
# Never read the value of text inputs: it can be long, and it is the user's private content.
DETAIL_ATTRS_NO_VALUE = DETAIL_ATTRS[1:]
TEXT_INPUT_ROLES = {"AXTextField", "AXTextArea", "AXSecureTextField", "AXSearchField", "AXComboBox"}

MENU_ITEM_ATTRS = ["AXTitle", "AXEnabled", "AXMenuItemCmdChar", "AXMenuItemCmdModifiers", "AXMenuItemCmdGlyph", "AXChildren"]
MAX_MENU_ITEMS = 40

# Carbon menu glyph codes (AXMenuItemCmdGlyph) for keys that have no character
MENU_GLYPHS = {
    0x02: "⇥", 0x03: "⇤", 0x04: "⌤", 0x09: "Space", 0x0A: "⌦", 0x0B: "↩", 0x0D: "↩", 0x17: "⌫",
    0x1B: "⎋", 0x1C: "⌧", 0x62: "⇞", 0x63: "⇪", 0x64: "←", 0x65: "→", 0x68: "↑", 0x6A: "↓", 0x6B: "⇟",
    0x6F: "F1", 0x70: "F2", 0x71: "F3", 0x72: "F4", 0x73: "F5", 0x74: "F6", 0x75: "F7", 0x76: "F8",
    0x77: "F9", 0x78: "F10", 0x79: "F11", 0x7A: "F12", 0x8C: "⏏",
}

# Containers whose label/role tells us where an element lives
SECTION_ROLES = {"AXGroup", "AXToolbar", "AXTabGroup", "AXScrollArea", "AXSplitGroup", "AXOutline", "AXTable",
                 "AXList", "AXRadioGroup", "AXSheet", "AXWebArea", "AXPopover", "AXDrawer", "AXMenu"}

ERR_SUCCESS = 0
ERR_API_DISABLED = -25211
ERR_INVALID_ELEMENT = -25202
ERR_CANNOT_COMPLETE = -25204

MAX_NODES_PER_APP = 8000
MAX_CHILDREN = 1500
MESSAGING_TIMEOUT = 0.35  # seconds per AX request (the default is 6s, far too long for hung apps)

_web_enabled_pids: set[int] = set()
_web_lock = threading.Lock()

# Private but long-stable HIServices call (used by yabai, Rectangle, AeroSpace, ...) that maps an
# AX window to its CGWindowID, so we know exactly which AX windows are on screen right now.
try:
    _hiservices = ctypes.CDLL(
        "/System/Library/Frameworks/ApplicationServices.framework/Frameworks/HIServices.framework/HIServices"
    )
    _AXUIElementGetWindow = _hiservices._AXUIElementGetWindow
    _AXUIElementGetWindow.restype = ctypes.c_int32
    _AXUIElementGetWindow.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
except (OSError, AttributeError):  # pragma: no cover
    _AXUIElementGetWindow = None


def _ax_window_id(el) -> int | None:
    if _AXUIElementGetWindow is None:
        return None
    try:
        out = ctypes.c_uint32(0)
        err = _AXUIElementGetWindow(ctypes.c_void_p(el.__c_void_p__().value), ctypes.byref(out))
        return int(out.value) if err == ERR_SUCCESS and out.value else None
    except Exception:
        return None


class AXPermissionError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- value helpers


def _is_axvalue(v) -> bool:
    return v is not None and type(v).__name__ == "AXValueRef"


def _axvalue(v, wanted):
    if not _is_axvalue(v):
        return None
    try:
        if AX.AXValueGetType(v) != wanted:
            return None
        ok, out = AX.AXValueGetValue(v, wanted, None)
        return out if ok else None
    except Exception:
        return None


def _frame(pos, size, empty_ok: bool = False) -> Box | None:
    p = _axvalue(pos, AX.kAXValueCGPointType)
    s = _axvalue(size, AX.kAXValueCGSizeType)
    if p is None or s is None:
        return None
    x, y, w, h = float(p.x), float(p.y), float(s.width), float(s.height)
    if w != w or h != h or ((w <= 0 or h <= 0) and not empty_ok):  # NaN or zero-size
        return None
    return (x, y, x + w, y + h)


def _str(v) -> str:
    if isinstance(v, str):
        return " ".join(v.split())
    return ""


def _children(v) -> list:
    if v is None or _is_axvalue(v):
        return []
    try:
        return list(v)
    except TypeError:
        return []


def _copy(el, attr):
    try:
        err, val = AX.AXUIElementCopyAttributeValue(el, attr, None)
    except Exception:
        return None
    if err != ERR_SUCCESS:
        if err == ERR_API_DISABLED:
            raise AXPermissionError("Accessibility permission not granted")
        return None
    return val


def _batch(el, attrs: list[str] = BATCH_ATTRS) -> list | None:
    try:
        err, vals = AX.AXUIElementCopyMultipleAttributeValues(el, attrs, 0, None)
    except Exception:
        err, vals = ERR_CANNOT_COMPLETE, None
    if err == ERR_API_DISABLED:
        raise AXPermissionError("Accessibility permission not granted")
    if err == ERR_SUCCESS and vals is not None and len(vals) == len(attrs):
        return [None if _is_axvalue(v) and AX.AXValueGetType(v) == AX.kAXValueAXErrorType else v for v in vals]
    if err == ERR_INVALID_ELEMENT:
        return None
    # Some apps don't implement the batch call: fall back to one request per attribute.
    first = _copy(el, attrs[0])
    if first is None and attrs is BATCH_ATTRS:
        return None
    return [first] + [_copy(el, a) for a in attrs[1:]]


def _action_names(el) -> list[str]:
    try:
        err, names = AX.AXUIElementCopyActionNames(el, None)
    except Exception:
        return []
    if err != ERR_SUCCESS or not names:
        return []
    out = []
    for n in names:
        n = str(n)
        if n.startswith("Name:"):  # custom action: "Name:Remove from Menu Bar\nTarget:...\nSelector:..."
            n = n[5:].split("\n", 1)[0].strip()
        if n and n not in out:
            out.append(n)
    return out


def _has_press_action(el) -> bool:
    return any(n in PRESS_ACTIONS for n in _action_names(el))


def _attr_settable(el, attr) -> bool:
    try:
        err, ok = AX.AXUIElementIsAttributeSettable(el, attr, None)
        return err == ERR_SUCCESS and bool(ok)
    except Exception:
        return False


def _label(vals: list) -> str:
    for i in (I_TITLE, I_DESC, I_PLACEHOLDER):
        s = _str(vals[i])
        if s:
            return s[:120]
    return ""


def _num(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def format_shortcut(char, modifiers, glyph) -> str:
    """Render AXMenuItemCmd* attributes as ⌃⌥⇧⌘X."""
    key = _str(char).upper() if _str(char) else ""
    if not key and isinstance(glyph, int) and glyph:
        key = MENU_GLYPHS.get(glyph, "")
    if not key:
        return ""
    mods = int(modifiers) if isinstance(modifiers, int) else 0
    out = ""
    if mods & 4:
        out += "⌃"
    if mods & 2:
        out += "⌥"
    if mods & 1:
        out += "⇧"
    if not mods & 8:
        out += "⌘"
    return out + key


def _menu_items(el, children: list) -> list[str]:
    """Titles (and shortcuts) of the menu a menu-bar item / pop-up / menu button opens."""
    out: list[str] = []
    for m in children[:3]:
        if _str(_copy(m, "AXRole")) != "AXMenu":
            continue
        for it in _children(_copy(m, "AXChildren"))[:80]:
            v = _batch(it, MENU_ITEM_ATTRS)
            if not v:
                continue
            title = _str(v[0])
            if not title:
                continue  # separator
            sc = format_shortcut(v[2], v[3], v[4])
            sub = bool(_children(v[5]))
            entry = title + (f"  {sc}" if sc else "") + ("  ▸" if sub else "")
            if v[1] is False:
                entry += "  (disabled)"
            out.append(entry)
            if len(out) >= MAX_MENU_ITEMS:
                return out
        break
    return out


# ----------------------------------------------------------------------------- scanning


@dataclass
class AXResult:
    elements: list[Element] = field(default_factory=list)
    passive: list[Element] = field(default_factory=list)
    nodes: int = 0
    apps: list[str] = field(default_factory=list)
    truncated: bool = False
    error: str = ""
    seconds: float = 0.0


@dataclass(slots=True)
class _Ctx:
    clip: Box
    parent_role: str
    in_interactive: bool
    in_web: bool
    in_row: bool
    window_number: int | None
    context: str
    window_title: str = ""
    window_box: Box | None = None
    section: str = ""
    container: str = ""
    row_idx: int = -1  # index (in scanner.elements) of the enclosing table/list row


def _root(clip: Box, context: str, window_number: int | None = None, title: str = "", box: Box | None = None,
          container: str = "") -> _Ctx:
    return _Ctx(clip, "AXApplication", False, False, False, window_number, context, title, box, "", container)


@dataclass
class _AppTarget:
    pid: int
    name: str
    bundle: str
    path: str
    want_windows: bool
    want_menubar: bool
    want_extras: bool
    want_menus: bool
    is_dock: bool


class _AppScanner:
    def __init__(self, target: _AppTarget, display: Display, windows: list[WindowInfo], deadline: float, web_mode: str):
        self.t = target
        self.display = display
        self.display_area = display.w * display.h
        self.cg_windows = [w for w in windows if w.pid == target.pid]
        self.onscreen_numbers = {w.number for w in self.cg_windows if w.alpha >= 0.05 and w.layer < 1000}
        self.deadline = deadline
        self.web_mode = web_mode
        self.nodes = 0
        self.truncated = False
        self.elements: list[Element] = []
        self.passive: list[Element] = []
        self.known_window_numbers: set[int] = set()
        self.row_texts: dict[int, list[str]] = {}
        self.whole_pages = False  # also report web content that is scrolled out of view
        self.loading = False  # the browser says the page is not complete yet
        self.front = None  # this window counts even when it is on another Space
        self.page: tuple[float, str, object] = (0.0, "", None)  # the largest web page: area, address, window

    # -- helpers
    def _match_cg_window(self, frame: Box) -> int | None:
        """The on-screen CG window this AX window is, or None (minimized / other Space / hidden)."""
        best, best_iou = None, 0.9
        for w in self.cg_windows:
            if w.alpha < 0.05 or w.layer >= 1000:
                continue
            v = iou(frame, w.box)
            if v > best_iou:
                best, best_iou = w.number, v
        return best

    def _enable_web_accessibility(self, app_el) -> None:
        if self.web_mode == "off":
            return
        is_chromium = self.t.bundle in CHROMIUM_BUNDLES
        is_electron = bool(self.t.path) and os.path.isdir(
            os.path.join(self.t.path, "Contents", "Frameworks", "Electron Framework.framework")
        )
        if not (is_chromium or (is_electron and self.web_mode == "all")):
            return
        with _web_lock:
            if self.t.pid in _web_enabled_pids:
                return
            _web_enabled_pids.add(self.t.pid)
        AX.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)
        if is_chromium:
            AX.AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)

    # -- main
    def run(self) -> None:
        app_el = AX.AXUIElementCreateApplication(self.t.pid)
        self._enable_web_accessibility(app_el)
        disp_box = self.display.box
        roots: list[tuple[object, _Ctx]] = []

        menubar_strip_done = False
        if self.t.want_windows or self.t.want_extras:
            app_windows = list(_children(_copy(app_el, "AXWindows")))
            front_id = _ax_window_id(self.front) if self.front is not None else None
            if front_id is not None and front_id not in [_ax_window_id(w) for w in app_windows]:
                app_windows.append(self.front)  # an app only lists its windows on the current Space
            for w in app_windows:
                vals = _batch(w)
                if not vals:
                    continue
                frame = _frame(vals[I_POS], vals[I_SIZE])
                if frame is None:
                    continue
                wid = _ax_window_id(w)
                is_front = wid is not None and wid == front_id
                clip = intersection(frame, disp_box) or (frame if is_front else None)
                if clip is None:
                    continue
                if wid is not None:
                    num = wid if is_front or wid in self.onscreen_numbers else None
                else:
                    num = self._match_cg_window(frame)
                if num is None:
                    # Newer macOS draws status items from MenuBarAgent windows that the window
                    # server reports as off-screen; treat such a strip along the top as menu bar.
                    if self.t.want_extras and frame[1] <= disp_box[1] + 1 and frame[3] - frame[1] <= 44:
                        if not menubar_strip_done:
                            menubar_strip_done = True
                            roots.append((w, _root(clip, "menubar", container="menu bar")))
                    continue  # otherwise: minimized, on another Space, or not on screen right now
                self.known_window_numbers.add(num)
                sub = _str(vals[I_SUBROLE])
                container = "dialog" if sub in ("AXDialog", "AXSystemDialog", "AXFloatingWindow") else ""
                roots.append((w, _root(clip, "window", num, _str(vals[I_TITLE]), frame, container)))

        if self.t.want_menus:  # open context / pop-up menus hang off the application element
            for c in _children(_copy(app_el, "AXChildren")):
                if _str(_copy(c, "AXRole")) == "AXMenu":
                    roots.append((c, _root(disp_box, "window", container="menu")))

        if self.t.want_menubar:
            mb = _copy(app_el, "AXMenuBar")
            if mb is not None:
                roots.append((mb, _root(disp_box, "menubar", container="menu bar")))

        if self.t.want_extras:
            ex = _copy(app_el, "AXExtrasMenuBar")
            if ex is not None:
                roots.append((ex, _root(disp_box, "menubar", container="menu bar")))

        if self.t.is_dock:
            for c in _children(_copy(app_el, "AXChildren")):
                roots.append((c, _root(disp_box, "dock", container="Dock")))

        for el, ctx in roots:
            self._walk(el, ctx)

        # Rows rarely carry a label of their own: name them after the text in their cells.
        for idx, texts in self.row_texts.items():
            e = self.elements[idx]
            if not e.label and texts:
                e.label = texts[0][:120]
                if len(texts) > 1:
                    e.notes.append("Row text: " + " · ".join(texts[:6]))

    @staticmethod
    def _written(el, vals: list, role: str) -> str:
        """The words of a text. Its value is what is shown; a label only says what it is ("Last Expression")."""
        label = _label(vals)
        value = _str(_copy(el, "AXValue"))[:300] if role != "AXImage" else ""
        return f"{label}: {value}" if label and value and label != value else value or label

    def _walk(self, root, ctx: _Ctx) -> None:
        stack = [(root, ctx)]
        while stack:
            if self.nodes >= MAX_NODES_PER_APP or time.monotonic() > self.deadline:
                self.truncated = True
                return
            el, ctx = stack.pop()
            vals = _batch(el)
            self.nodes += 1
            if not vals:
                continue
            role = _str(vals[I_ROLE])
            subrole = _str(vals[I_SUBROLE])
            # Chrome reports everything below the fold with a height of 0; it can still be pressed.
            beyond = self.whole_pages and ctx.in_web
            frame = _frame(vals[I_POS], vals[I_SIZE], empty_ok=beyond)

            visible = None
            if frame is not None:
                visible = frame if beyond else intersection(frame, ctx.clip)
                if visible is None:
                    continue  # clipped away / scrolled off-screen: skip the whole subtree

            if role == "AXWebArea" and visible is not None and not ctx.in_web and area(visible) > self.page[0]:
                self.loading = _copy(el, "AXLoaded") is False
                url = _copy(el, "AXURL")
                self.page = (area(visible), str(url.absoluteString()) if hasattr(url, "absoluteString") else str(url or ""), ctx.window_number)

            # Text inside a table/list row names the row; it is not a control of its own.
            if ctx.row_idx >= 0 and role in ("AXStaticText", "AXTextField", "AXTextArea") and not ctx.in_web:
                text = _str(vals[I_TITLE]) or _str(vals[I_DESC]) or _str(_copy(el, "AXValue"))
                texts = self.row_texts.setdefault(ctx.row_idx, [])
                if text and len(texts) < 8 and text not in texts:
                    texts.append(text[:120])
                if role != "AXStaticText" and _copy(el, "AXFocused") is not True:
                    continue

            kind, strong = self._classify(el, vals, role, subrole, ctx, visible)
            enabled = vals[I_ENABLED]
            row_idx = ctx.row_idx
            if kind and visible is not None and enabled is not False:
                vw, vh = visible[2] - visible[0], visible[3] - visible[1]
                if (vw >= 3 and vh >= 3) or (beyond and strong):
                    e = self._make_element(el, vals, role, subrole, kind, strong, ctx, visible)
                    self.elements.append(e)
                    if role == "AXRow":
                        row_idx = len(self.elements) - 1
            elif (
                not kind
                and role in PASSIVE_ROLES
                and visible is not None
                and not ctx.in_interactive
            ):
                self.passive.append(
                    Element(
                        x=visible[0],
                        y=visible[1],
                        w=visible[2] - visible[0],
                        h=visible[3] - visible[1],
                        source="ax",
                        kind="text" if role != "AXImage" else "image",
                        role=role,
                        label=self._written(el, vals, role) if self.whole_pages else "",
                        in_web=ctx.in_web,
                        order=self.nodes,
                        app=self.t.name,
                        pid=self.t.pid,
                        window_number=ctx.window_number,
                        context=ctx.context,
                    )
                )

            # ---- descend?
            if kind and role in LEAF_ROLES:
                continue
            if role == "AXApplication":
                continue  # an embedded app reference (e.g. a status-item host): its tree is not drawn here
            if role == "AXMenuBarItem" and vals[I_SELECTED] is not True:
                continue  # closed menu: its items are not on screen
            children = self._children_of(el, role, vals)
            if not children:
                continue
            clip = ctx.clip
            if role in CLIP_ROLES and frame is not None:
                clip = intersection(frame, ctx.clip) or ctx.clip
            section, container = ctx.section, ctx.container
            if role in SECTION_ROLES:
                section = _label(vals) or section
                container = self._container_of(role, subrole, frame, ctx) or container
            child_ctx = _Ctx(
                clip=clip,
                parent_role=role,
                in_interactive=ctx.in_interactive or bool(kind),
                in_web=ctx.in_web or role == "AXWebArea",
                in_row=ctx.in_row or role == "AXRow",
                window_number=ctx.window_number,
                context=ctx.context,
                window_title=ctx.window_title,
                window_box=ctx.window_box,
                section=section,
                container=container,
                row_idx=row_idx,
            )
            for c in reversed(children[:MAX_CHILDREN]):
                stack.append((c, child_ctx))

    @staticmethod
    def _container_of(role: str, subrole: str, frame: Box | None, ctx: _Ctx) -> str:
        if role == "AXToolbar":
            return "toolbar"
        if role in ("AXSheet", "AXPopover", "AXDrawer"):
            return "dialog"
        if role == "AXWebArea":
            return "web page"
        if role == "AXTabGroup":
            return "tabs"
        if role == "AXMenu":
            return "menu"
        if role in ("AXOutline", "AXTable", "AXList", "AXBrowser", "AXGrid"):
            wb = ctx.window_box
            if subrole == "AXSourceList" or (
                frame is not None and wb is not None and role in ("AXOutline", "AXList", "AXTable")
                and frame[0] - wb[0] < 40 and (frame[2] - frame[0]) < 0.4 * (wb[2] - wb[0])
            ):
                return "sidebar"
            return "table" if role in ("AXTable", "AXOutline", "AXGrid") else "list"
        return ""

    def _make_element(self, el, vals, role, subrole, kind, strong, ctx: _Ctx, visible: Box) -> Element:
        label = _label(vals)
        is_text_input = role in TEXT_INPUT_ROLES or subrole in ("AXSecureTextField", "AXSearchField")
        det = _batch(el, DETAIL_ATTRS_NO_VALUE if is_text_input else DETAIL_ATTRS) or []
        d = dict(zip(DETAIL_ATTRS_NO_VALUE if is_text_input else DETAIL_ATTRS, det))
        raw_value = d.get("AXValue")
        value = self._value_text(role, subrole, raw_value, vals, d)
        if not label and role in ("AXMenuButton",) and isinstance(raw_value, str):
            label = _str(raw_value)[:120]
        if not label and role == "AXStaticText" and isinstance(raw_value, str):
            label = _str(raw_value)[:120]
        if not label and ctx.context == "menubar" and role == "AXGroup":
            label = self._embedded_app_name(vals)
        if not label and is_text_input:
            title_el = _copy(el, "AXTitleUIElement")
            if title_el is not None:
                label = (_str(_copy(title_el, "AXValue")) or _str(_copy(title_el, "AXTitle")))[:120]

        url = d.get("AXURL")
        url_s = ""
        if url is not None:
            try:
                url_s = str(url.absoluteString()) if hasattr(url, "absoluteString") else str(url)
            except Exception:
                url_s = ""
        ident = _str(d.get("AXIdentifier")) or _str(d.get("AXDOMIdentifier"))
        classes = d.get("AXDOMClassList")
        if classes is not None and not isinstance(classes, str):
            try:
                classes = " ".join(str(c) for c in list(classes)[:8])
            except TypeError:
                classes = ""
        if _str(classes):
            ident = (ident + " " + _str(classes)).strip()

        children = _children(vals[I_CHILDREN])
        menu: list[str] = []
        if role in ("AXMenuBarItem", "AXPopUpButton", "AXMenuButton", "AXMenuItem") and children:
            menu = _menu_items(el, children)

        expanded = d.get("AXExpanded")
        running = d.get("AXIsApplicationRunning")
        e = Element(
            x=visible[0],
            y=visible[1],
            w=visible[2] - visible[0],
            h=visible[3] - visible[1],
            source="ax",
            kind=kind,
            label=label,
            role=role + (f"/{subrole}" if subrole else ""),
            app=self.t.name,
            pid=self.t.pid,
            score=1.0,
            help=_str(vals[I_HELP])[:300],
            value=value,
            url=url_s[:500],
            identifier=ident[:160],
            shortcut=format_shortcut(d.get("AXMenuItemCmdChar"), d.get("AXMenuItemCmdModifiers"), d.get("AXMenuItemCmdGlyph"))
            if role == "AXMenuItem"
            else "",
            menu_items=menu,
            ax_actions=_action_names(el),
            expanded=expanded if isinstance(expanded, bool) else None,
            running=bool(running) if isinstance(running, (bool, int)) and role == "AXDockItem" else None,
            window_title=ctx.window_title[:160],
            section=ctx.section[:120],
            container=ctx.container or ("menu bar" if ctx.context == "menubar" else ""),
            bundle=self.t.bundle,
            window_number=ctx.window_number,
            context=ctx.context,
            strong=strong,
            in_web=ctx.in_web,
            order=self.nodes,
            ref=el,
        )
        return e

    @staticmethod
    def _value_text(role: str, subrole: str, raw, vals: list, d: dict) -> str:
        """Human-readable current state of a control."""
        n = _num(raw)
        if role in ("AXCheckBox", "AXSwitch", "AXToggle") or subrole in ("AXSwitch", "AXToggle"):
            return {0: "off", 1: "on", 2: "mixed"}.get(int(n), "") if n is not None else ""
        if role in ("AXRadioButton", "AXTab") or subrole in ("AXTabButton", "AXSegment"):
            if vals[I_SELECTED] is True or n == 1:
                return "selected"
            return "not selected" if n == 0 or vals[I_SELECTED] is False else ""
        if role == "AXDisclosureTriangle":
            if d.get("AXExpanded") is not None:
                return "expanded" if d.get("AXExpanded") else "collapsed"
            return {0: "collapsed", 1: "expanded"}.get(int(n), "") if n is not None else ""
        if role in ("AXSlider", "AXIncrementor", "AXStepper", "AXProgressIndicator"):
            desc = _str(d.get("AXValueDescription"))
            if desc:
                return desc
            if n is not None:
                lo, hi = _num(d.get("AXMinValue")), _num(d.get("AXMaxValue"))
                fmt = (lambda x: f"{x:g}")
                return fmt(n) + (f" (range {fmt(lo)}–{fmt(hi)})" if lo is not None and hi is not None else "")
            return ""
        if role in ("AXPopUpButton", "AXMenuButton", "AXComboBox", "AXDateField", "AXTimeField"):
            return _str(raw)[:80] if isinstance(raw, str) else ""
        if role == "AXRow" and vals[I_SELECTED] is True:
            return "selected"
        return ""

    @staticmethod
    def _embedded_app_name(vals: list) -> str:
        """A status-item host group names its app through an embedded AXApplication child."""
        for c in _children(vals[I_CHILDREN])[:3]:
            if _str(_copy(c, "AXRole")) == "AXApplication":
                name = _str(_copy(c, "AXTitle"))
                return {"TextInputMenuAgent": "Input menu"}.get(name, name)
        return ""

    def _children_of(self, el, role: str, vals: list) -> list:
        if role in ("AXTable", "AXOutline", "AXGrid"):
            rows = _children(_copy(el, "AXVisibleRows"))
            if rows:
                header = _copy(el, "AXHeader")
                return ([header] if header is not None else []) + rows
        elif role in ("AXList", "AXBrowser"):
            vis = _children(_copy(el, "AXVisibleChildren"))
            if vis:
                return vis
        return _children(vals[I_CHILDREN])

    def _classify(self, el, vals, role: str, subrole: str, ctx: _Ctx, visible: Box | None) -> tuple[str, bool]:
        """Return (kind, strong) if the element is interactable, else ("", False)."""
        if subrole in NOT_INTERACTIVE_SUBROLES:
            return "", False
        if role in STRONG_ROLES:
            if ctx.in_row and role in ("AXTextField", "AXTextArea"):
                if not _attr_settable(el, "AXValue"):
                    return "", False  # a cell's label, not an editable field
            kind = SUBROLE_KINDS.get(subrole) or STRONG_ROLES[role]
            if role == "AXRadioButton" and ctx.parent_role == "AXTabGroup":
                kind = "tab"
            if role == "AXTextField" and subrole == "AXSearchField":
                kind = "search field"
            return kind, True
        if role == "AXRow" and not ctx.in_web and ctx.parent_role in ROW_CONTAINERS | {"AXGroup", "AXScrollArea"}:
            return SUBROLE_KINDS.get(subrole, "row"), True
        if role in MAYBE_ROLES and not ctx.in_interactive and visible is not None:
            a = area(visible)
            w, h = visible[2] - visible[0], visible[3] - visible[1]
            if w < 6 or h < 6 or a > 0.25 * self.display_area:
                return "", False
            if _has_press_action(el):
                rd = _str(vals[I_ROLEDESC])
                kind = "clickable " + (rd if rd and rd not in ("group", "text", "cell") else "element")
                if role == "AXImage":
                    kind = "clickable image"
                elif role == "AXStaticText":
                    kind = "clickable text"
                if ctx.context == "menubar":
                    kind = "menu bar extra"
                return kind, False
        return "", False


# ----------------------------------------------------------------------------- occlusion


def _topmost_window_at(x: float, y: float, windows: list[WindowInfo], own_pid: int) -> WindowInfo | None:
    for w in windows:  # front-to-back
        if w.pid == own_pid or w.alpha < 0.05 or w.layer >= 1000:
            continue
        if w.contains(x, y):
            return w
    return None


def _is_visible(el: Element, windows: list[WindowInfo], own_pid: int, known: dict[int, set[int]]) -> bool:
    top = _topmost_window_at(el.cx, el.cy, windows, own_pid)
    if el.context == "menubar":
        return top is None or top.layer >= 24 or top.pid == el.pid
    if top is None:
        return False  # its own window (or the Dock) would have to be there
    if top.pid != el.pid:
        return False
    if el.window_number is None or top.number == el.window_number:
        return True
    # Same app, different window: hidden only if that window is another of its top-level windows
    return top.number not in known.get(el.pid, set())


# ----------------------------------------------------------------------------- public API


def _app_meta(pid: int) -> tuple[str, str, str]:
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        return "", "", ""
    name = str(app.localizedName() or "")
    bundle = str(app.bundleIdentifier() or "")
    url = app.bundleURL()
    path = str(url.path()) if url is not None else ""
    return name, bundle, path


def scan(display: Display, windows: list[WindowInfo], time_budget: float = 3.0, web_mode: str = "browsers") -> AXResult:
    """Collect interactable elements visible on ``display``.

    ``windows`` must be the on-screen window list (front-to-back) captured at the
    same moment as the screenshot.
    """
    t0 = time.monotonic()
    res = AXResult()
    if not AX.AXIsProcessTrusted():
        res.error = "Accessibility permission not granted"
        return res
    AX.AXUIElementSetMessagingTimeout(AX.AXUIElementCreateSystemWide(), MESSAGING_TIMEOUT)

    own_pid = os.getpid()
    disp_box = display.box
    ws = AppKit.NSWorkspace.sharedWorkspace()
    front = ws.frontmostApplication()
    front_pid = int(front.processIdentifier()) if front is not None else -1

    window_pids: set[int] = set()
    menu_pids: set[int] = set()
    status_pids: set[int] = set()
    menubar_on_display = False
    for w in windows:
        if w.pid == own_pid or w.alpha < 0.05 or w.layer >= 1000:
            continue
        if intersection(w.box, disp_box) is None:
            continue
        if w.layer in (24, 25):
            menubar_on_display = True
            if w.layer == 25 and w.owner != "Window Server":
                status_pids.add(w.pid)  # status-item host (e.g. MenuBarAgent on newer macOS)
        if w.owner == "Window Server":
            continue
        if w.layer == 101:  # kCGPopUpMenuWindowLevel: an open menu
            menu_pids.add(w.pid)
        if w.w >= 4 and w.h >= 4:
            window_pids.add(w.pid)

    targets: dict[int, _AppTarget] = {}

    def target(pid: int) -> _AppTarget:
        if pid not in targets:
            name, bundle, path = _app_meta(pid)
            targets[pid] = _AppTarget(pid, name or str(pid), bundle, path, False, False, False, False, bundle == "com.apple.dock")
        return targets[pid]

    for pid in window_pids:
        target(pid).want_windows = True
    for pid in menu_pids:
        target(pid).want_menus = True
    if menubar_on_display:
        for pid in status_pids:
            target(pid).want_extras = True
    if menubar_on_display and front_pid > 0 and front_pid != own_pid:
        target(front_pid).want_menubar = True
        target(front_pid).want_menus = True
    for app in ws.runningApplications():
        pid = int(app.processIdentifier())
        if pid == own_pid:
            continue
        if str(app.bundleIdentifier() or "") == "com.apple.dock":
            target(pid).is_dock = True
        elif menubar_on_display and app.activationPolicy() in (
            AppKit.NSApplicationActivationPolicyRegular,
            AppKit.NSApplicationActivationPolicyAccessory,
        ):
            target(pid).want_extras = True

    deadline = t0 + time_budget
    scanners = [_AppScanner(t, display, windows, deadline, web_mode) for t in targets.values()]

    def run(s: _AppScanner):
        try:
            s.run()
        except AXPermissionError as e:
            res.error = str(e)
        except Exception as e:  # one misbehaving app must not break the scan
            s.truncated = True
            print(f"[ax] {s.t.name}: {type(e).__name__}: {e}")

    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="ax") as pool:
        list(pool.map(run, scanners))

    known = {}
    for s in scanners:
        known.setdefault(s.t.pid, set()).update(s.known_window_numbers)
    for s in scanners:
        res.nodes += s.nodes
        res.truncated |= s.truncated
        if s.elements or s.passive:
            res.apps.append(s.t.name)
        res.elements.extend(e for e in s.elements if _is_visible(e, windows, own_pid, known))
        res.passive.extend(e for e in s.passive if _is_visible(e, windows, own_pid, known))
    res.seconds = time.monotonic() - t0
    return res


# ----------------------------------------------------------------------------- one app, for acting on it


@dataclass
class AppView:
    """What is in an app's front window right now. The elements carry live references to act on."""

    pid: int
    app: str = ""
    title: str = ""
    url: str = ""  # address of the web page, if there is one
    window_number: int | None = None
    window_box: Box | None = None
    elements: list[Element] = field(default_factory=list)
    texts: list[Element] = field(default_factory=list)  # what is written there, apart from the controls
    loading: bool = False
    on_screen: bool = True  # False: the window is on another Space, so there is nothing to point at


def scan_app(pid: int, display: Display, windows: list[WindowInfo], time_budget: float = 2.0, web_mode: str = "browsers") -> AppView:
    """Only this app's front window and open menus. Other apps on top don't matter: nothing is clicked by position."""
    if not AX.AXIsProcessTrusted():
        raise AXPermissionError("Accessibility permission not granted")
    name, bundle, path = _app_meta(pid)
    view = AppView(pid, name)
    mine = [w for w in windows if w.pid == pid and w.alpha >= 0.05 and w.layer < 1000]
    app_el = AX.AXUIElementCreateApplication(pid)
    # On the system-wide element it holds for every element; on app_el it would only hold for app_el itself.
    AX.AXUIElementSetMessagingTimeout(AX.AXUIElementCreateSystemWide(), MESSAGING_TIMEOUT)
    front = _copy(app_el, "AXFocusedWindow") or _copy(app_el, "AXMainWindow")
    if front is not None:
        view.window_number, view.title = _ax_window_id(front), _str(_copy(front, "AXTitle"))
    s = _AppScanner(_AppTarget(pid, name, bundle, path, want_windows=True, want_menubar=False, want_extras=False, want_menus=True, is_dock=False), display, windows, time.monotonic() + time_budget, web_mode)
    s.whole_pages = True
    s.front = front
    s.run()
    if view.window_number not in s.known_window_numbers:  # e.g. an app that has no focused window in the background
        big = max((w for w in mine if w.number in s.known_window_numbers), key=lambda w: w.w * w.h, default=None)
        view.window_number = big.number if big else None
        view.title = next((e.window_title for e in s.elements if e.window_number == view.window_number), view.title)
    view.window_box = next((w.box for w in mine if w.number == view.window_number), None)
    view.on_screen = view.window_box is not None
    if not view.on_screen and front is not None:
        view.window_box = _frame(_copy(front, "AXPosition"), _copy(front, "AXSize"))
    view.elements = [e for e in s.elements if e.window_number in (view.window_number, None) or e.container in ("dialog", "menu")]
    if s.page[2] == view.window_number:
        view.url, view.loading = s.page[1], s.loading
    view.texts = [t for t in s.passive if t.label and t.window_number in (view.window_number, None)]
    texts = [t for t in view.texts if not t.in_web]
    for e in view.elements:  # "Dark mode ........ [switch]": the words are in a text next to the control
        if not e.label and not e.in_web:
            row = [t for t in texts if abs(t.cy - e.cy) < 14 and t.x + t.w <= e.x + 4]
            if row:
                e.near_label = max(row, key=lambda t: t.x).label
    return view


def _plain(s: str) -> str:
    return " ".join(s.lower().replace("…", "").replace("...", "").split())


def menu_titles(pid: int) -> list[str]:
    bar = _copy(AX.AXUIElementCreateApplication(pid), "AXMenuBar")
    return [t for k in _children(_copy(bar, "AXChildren")) if (t := _str(_copy(k, "AXTitle")))] if bar is not None else []


def menu_command(pid: int, path: list[str]) -> tuple[object | None, str, list[str]]:
    """A command in an app's menu bar, e.g. ["File", "New Folder"]. → (its element or None, its full name, what there is instead)"""
    def entries(el) -> list[tuple[str, object]]:
        kids = _children(_copy(el, "AXChildren"))
        if len(kids) == 1 and _str(_copy(kids[0], "AXRole")) == "AXMenu":
            kids = _children(_copy(kids[0], "AXChildren"))
        return [(t, k) for k in kids if (t := _str(_copy(k, "AXTitle")))]

    def choose(options, want):
        want = _plain(want)
        for fits in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n):
            found = [o for o in options if fits(_plain(o[0]))]
            if found:
                return min(found, key=lambda o: len(o[0]))
        return None

    bar = _copy(AX.AXUIElementCreateApplication(pid), "AXMenuBar")
    level = entries(bar) if bar is not None else []
    if len(path) == 1 and choose(level, path[0]) is None:  # only the command was named: look in every menu
        level = [(n, el) for _, top in level[1:] for n, el in entries(top)]
    done: list[str] = []
    el = None
    for want in path:
        hit = choose(level, want)
        if hit is None:
            return None, " > ".join(done), [n for n, _ in level][:40]
        done.append(hit[0])
        el, level = hit[1], entries(hit[1])
    if level:  # it is a menu, not a command
        return None, " > ".join(done), [n for n, _ in level][:40]
    if _copy(el, "AXEnabled") is False:
        return None, " > ".join(done) + " (greyed out right now)", []
    return el, " > ".join(done), []


def focused_ref(pid: int):
    return _copy(AX.AXUIElementCreateApplication(pid), "AXFocusedUIElement")


def perform(ref, action: str) -> bool:
    """Run an accessibility action. "Cannot complete" also means yes: a menu that opened keeps the call waiting."""
    return AX.AXUIElementPerformAction(ref, action) in (ERR_SUCCESS, ERR_CANNOT_COMPLETE)


def set_attribute(ref, name: str, value) -> bool:
    AX.AXUIElementSetMessagingTimeout(ref, 2.0)  # a busy app may need longer than a scan waits
    return AX.AXUIElementSetAttributeValue(ref, name, value) == ERR_SUCCESS


def reveal(e: Element) -> None:
    """Scroll the element into view and note where it is now."""
    if perform(e.ref, "AXScrollToVisible"):
        time.sleep(0.15)
        box = _frame(_copy(e.ref, "AXPosition"), _copy(e.ref, "AXSize"))
        if box is not None:
            e.x, e.y, e.w, e.h = box[0], box[1], box[2] - box[0], box[3] - box[1]


def window_title(pid: int) -> str:
    app_el = AX.AXUIElementCreateApplication(pid)
    w = _copy(app_el, "AXFocusedWindow") or _copy(app_el, "AXMainWindow")
    return _str(_copy(w, "AXTitle")) if w is not None else ""
