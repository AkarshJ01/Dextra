"""Acting on apps without the user's cursor or keyboard focus.

Clicks are accessibility actions on the element itself. Keys, and the rare click by position, are sent to
the one app they are meant for (``CGEventPostToPid``), so the pointer never moves and nothing lands in
another app. There is deliberately no function here that moves the real cursor.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import AppKit
import objc
import Quartz

from . import accessibility
from .accessibility import AppView
from .elements import Display, Element
from .hotkey import KEYCODES
from .screen import onscreen_windows

# PyObjC resolves symbols lazily and not thread-safely; the agent runs on a worker thread.
for _name in (
    "CGEventCreateKeyboardEvent", "CGEventCreateMouseEvent", "CGEventCreateScrollWheelEvent", "CGEventSetLocation",
    "CGEventKeyboardSetUnicodeString", "CGEventPostToPid", "CGEventSetFlags", "CGEventSetIntegerValueField",
    "CGPreflightPostEventAccess", "kCGMouseEventClickState",
):
    getattr(Quartz, _name)

_FLAGS = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
}
_MODIFIER_NAMES = {
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "⌘": "cmd",
    "shift": "shift", "⇧": "shift",
    "alt": "alt", "opt": "alt", "option": "alt", "⌥": "alt",
    "ctrl": "ctrl", "control": "ctrl", "⌃": "ctrl",
}
_KEYS = {
    **KEYCODES,
    "enter": 0x24, "return": 0x24, "tab": 0x30, "escape": 0x35, "esc": 0x35,
    "delete": 0x33, "backspace": 0x33, "forwarddelete": 0x75,
    "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "arrowleft": 0x7B, "arrowright": 0x7C, "arrowdown": 0x7D, "arrowup": 0x7E,
    "home": 0x73, "end": 0x77, "pageup": 0x74, "pagedown": 0x79,
}
_WINDOW_FIELDS = (91, 92)  # kCGMouseEventWindowUnderMousePointer(ThatCanHandleThisEvent): which window a posted click is for


class ControlError(RuntimeError):
    pass


def can_post_events() -> bool:
    return bool(Quartz.CGPreflightPostEventAccess())


def parse_keys(spec: str) -> tuple[int, int, str]:
    """'cmd+t' → (key code, event flags, normalised name)."""
    raw = spec.strip().lower().replace(" ", "")
    parts = [p for p in raw.replace("-", "+").split("+") if p] if raw not in ("+", "-") else [raw]
    if not parts:
        raise ControlError("no key given")
    *mods, key = parts
    names = []
    for m in mods:
        if m not in _MODIFIER_NAMES:
            raise ControlError(f"unknown modifier {m!r}")
        names.append(_MODIFIER_NAMES[m])
    key = {"return": "enter", "esc": "escape", "backspace": "delete"}.get(key, key.replace("_", ""))
    if key not in _KEYS:
        raise ControlError(f"unknown key {key!r}")
    flags = 0
    for m in names:
        flags |= _FLAGS[m]
    ordered = [m for m in ("ctrl", "alt", "shift", "cmd") if m in names]
    return _KEYS[key], flags, "+".join([*ordered, key])


# --------------------------------------------------------------------------- web addresses

_COUNTRY_SHOPS = {"IN": "in", "GB": "co.uk", "DE": "de", "FR": "fr", "JP": "co.jp", "CA": "ca", "AU": "com.au", "IT": "it", "ES": "es"}
SEARCH = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "googleimages": "https://www.google.com/search?udm=2&q={q}",
    "googlemaps": "https://www.google.com/maps/search/{q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "github": "https://github.com/search?type=repositories&q={q}",
    "amazon": "https://www.amazon.{shop}/s?k={q}",
    "ebay": "https://www.ebay.com/sch/i.html?_nkw={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "x": "https://x.com/search?q={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords={q}",
    "gmail": "https://mail.google.com/mail/u/0/#search/{q}",
    "googledrive": "https://drive.google.com/drive/search?q={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
    "imdb": "https://www.imdb.com/find/?q={q}",
    "pypi": "https://pypi.org/search/?q={q}",
    "npm": "https://www.npmjs.com/search?q={q}",
}
_SITE_NAMES = {"maps": "googlemaps", "images": "googleimages", "twitter": "x", "drive": "googledrive", "yt": "youtube", "web": "google", "": "google"}


def search_url(site: str, query: str) -> str:
    """The address of a site's own search results."""
    key = re.sub(r"^(https?://)?(www\.)?", "", site.strip().lower()).split("/")[0]
    domain = key if "." in key else ""
    key = re.sub(r"\.(com|org|net|in|co\.\w+)$", "", key)
    key = "".join(c for c in key if c.isalnum())
    key = _SITE_NAMES.get(key, key)
    if key not in SEARCH:  # an unknown site: let Google search inside it
        return SEARCH["google"].format(q=quote(f"site:{domain} {query}" if domain else f"{query} {site}".strip()))
    country = str(AppKit.NSLocale.currentLocale().countryCode() or "") if key == "amazon" else ""
    return SEARCH[key].format(q=quote(query), shop=_COUNTRY_SHOPS.get(country, "com"))


def clean_url(address: str) -> str:
    """An http(s) address, or an error. Other schemes (file:, javascript:, app links) are not for the model to open."""
    address = address.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*:", address, re.I) or re.match(r"^[\w.-]+:\d+(/|$)", address):
        address = "https://" + address
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not re.fullmatch(r"[\w-]+(\.[\w-]+)+|localhost", parts.hostname or "") or re.search(r"\s", address):
        raise ControlError(f"{address!r} is not a web address")
    if parts.username or len(address) > 300:
        raise ControlError("that address looks wrong")
    return address


# --------------------------------------------------------------------------- apps

_APP_DIRS = (
    Path("/Applications"), Path("/Applications/Utilities"), Path.home() / "Applications",
    Path("/System/Applications"), Path("/System/Applications/Utilities"), Path("/System/Cryptexes/App/System/Applications"),
)
_ALIASES = {
    "chrome": "Google Chrome", "google": "Google Chrome", "browser": "", "webbrowser": "",
    "vscode": "Visual Studio Code", "code": "Visual Studio Code", "settings": "System Settings",
    "systempreferences": "System Settings", "finder": "Finder",
}


def _squash(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


def default_browser() -> str:
    url = AppKit.NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(AppKit.NSURL.URLWithString_("https://example.com"))
    return Path(str(url.path())).stem if url is not None else "Safari"


def installed_apps() -> dict[str, Path]:
    apps = {"Finder": Path("/System/Library/CoreServices/Finder.app")}
    for d in _APP_DIRS:
        if d.is_dir():
            for p in d.glob("*.app"):
                apps.setdefault(p.stem, p)
    return apps


def find_app(name: str, apps: dict[str, Path] | None = None) -> Path | None:
    """The installed app that best matches what the model called it."""
    apps = installed_apps() if apps is None else apps
    want = _squash(name.removesuffix(".app"))
    if not want:
        return None
    if want in _ALIASES:
        want = _squash(_ALIASES[want] or default_browser())
    by_name = {_squash(k): v for k, v in apps.items()}
    if want in by_name:
        return by_name[want]
    close = sorted((k for k in by_name if k.startswith(want) or (len(want) > 3 and want in k)), key=len)
    return by_name[close[0]] if close else None


# --------------------------------------------------------------------------- files

_FOLDERS = {n: Path.home() / n.title() for n in ("downloads", "desktop", "documents", "pictures", "movies", "music")}
_FOLDERS |= {"home": Path.home(), "applications": Path("/Applications"), "screenshots": Path.home() / "Desktop"}
_RUNS_CODE = {".app", ".command", ".sh", ".tool", ".pkg", ".dmg", ".scpt", ".applescript", ".workflow", ".terminal", ".jar", ".py", ".rb", ".pl", ".shortcut", ".prefpane"}
_FILE_FILLER = {"the", "my", "a", "file", "files", "folder", "directory", "in", "from", "on", "called", "named", "newest", "latest", "last",
                "recent", "most", "oldest", "first", "document", "downloaded", "open"}


def runs_code(path: Path) -> bool:
    return path.suffix.lower() in _RUNS_CODE or (path.is_file() and os.access(path, os.X_OK))


def find_files(description: str) -> list[Path]:
    """Files and folders that fit, best first: a path, a folder of the user's, or words from the name (via Spotlight's index)."""
    text = description.strip().strip("\"'")
    if text.startswith(("~", "/")):
        p = Path(text).expanduser()
        return [p] if p.exists() else []
    words = re.findall(r"[\w.-]+", text.lower())
    folder = next((_FOLDERS[w] for w in words if w in _FOLDERS), None)
    want = [w for w in words if w not in _FILE_FILLER and w not in _FOLDERS]
    asks_for_file = bool(set(words) & {"newest", "latest", "last", "recent", "oldest", "file", "files"})
    if folder is not None and not want and not asks_for_file:
        return [folder]
    age = lambda p: -p.stat().st_mtime
    if folder is not None:
        found = [p for p in folder.iterdir() if not p.name.startswith(".")]
        fitting = [p for p in found if all(w in p.name.lower() for w in want)]
        return sorted(fitting or found, key=age)[:30]
    if not want:
        return []
    query = " && ".join(f'kMDItemFSName == "*{re.sub(r"[^A-Za-z0-9._-]", "", w)}*"cd' for w in want)
    try:
        out = subprocess.run(["/usr/bin/mdfind", "-onlyin", str(Path.home()), query], capture_output=True, text=True, timeout=6).stdout
    except subprocess.TimeoutExpired:
        return []
    home = len(Path.home().parts)
    found = [p for l in out.splitlines()[:3000] if (p := Path(l)).exists()
             and not any(x.startswith(".") or x in ("Library", "node_modules", "site-packages") for x in p.parts[home:])]
    exact = " ".join(want)
    return sorted(found, key=lambda p: (p.stem.lower() != exact and p.name.lower() != exact, len(p.parts) > home + 4, age(p)))[:30]


# --------------------------------------------------------------------------- the Mac, as the agent uses it


class Mac:
    """Everything the agent can see and do. Tests replace it with a fake."""

    def __init__(self, web_mode: str = "browsers"):
        self.web_mode = "browsers" if web_mode == "off" else web_mode  # pages can't be operated without their tree

    # -- looking
    def front(self) -> tuple[str, int]:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return (str(app.localizedName() or ""), int(app.processIdentifier())) if app is not None else ("", -1)

    def look(self, pid: int, display: Display) -> AppView:
        with objc.autorelease_pool():
            windows = [w for w in onscreen_windows() if w.pid != os.getpid()]
            return accessibility.scan_app(pid, display, windows, 2.0, self.web_mode)

    def title(self, pid: int) -> str:
        return accessibility.window_title(pid)

    # -- opening
    def _open(self, path: Path, *what: str) -> int:
        proc = subprocess.run(["/usr/bin/open", "-a", str(path), *what], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            raise ControlError(proc.stderr.strip() or f"could not open {path.stem}")
        for _ in range(60):  # until it runs and is in front
            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is not None and app.bundleURL() is not None and Path(str(app.bundleURL().path())).stem == path.stem:
                return int(app.processIdentifier())
            time.sleep(0.1)
        for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            if app.bundleURL() is not None and Path(str(app.bundleURL().path())).stem == path.stem:
                return int(app.processIdentifier())
        raise ControlError(f"{path.stem} did not start")

    def open_app(self, name: str) -> tuple[str, int]:
        path = find_app(name)
        if path is None:
            raise ControlError(f"no app called {name!r} is installed")
        return path.stem, self._open(path)

    def open_url(self, url: str) -> int:
        """In a new tab of the default browser, so nothing the user has open is replaced."""
        path = find_app(default_browser())
        if path is None:
            raise ControlError("no web browser found")
        return self._open(path, clean_url(url))

    def open_path(self, path: Path) -> int:
        url = AppKit.NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(AppKit.NSURL.fileURLWithPath_(str(path)))
        if url is None:
            raise ControlError(f"no app can open {path.name}")
        return self._open(Path(str(url.path())), str(path))

    def find_files(self, description: str) -> list[Path]:
        return find_files(description)

    # -- menus
    def menus(self, pid: int) -> list[str]:
        return accessibility.menu_titles(pid)

    def menu_command(self, pid: int, path: list[str]) -> tuple[object | None, str, list[str]]:
        return accessibility.menu_command(pid, path)

    def run_menu(self, ref: object) -> bool:
        return accessibility.perform(ref, "AXPress")

    # -- acting
    def set_slider(self, e: Element, text: str) -> bool:
        """Set a slider to a number, or to a percentage of its range."""
        m = re.search(r"-?\d+(\.\d+)?", text)
        if m is None or e.ref is None:
            return False
        lo, hi = (accessibility._num(accessibility._copy(e.ref, a)) for a in ("AXMinValue", "AXMaxValue"))
        value = float(m.group())
        if lo is not None and hi is not None and ("%" in text or not lo <= value <= hi):
            value = lo + (hi - lo) * min(max(value, 0), 100) / 100
        return accessibility.set_attribute(e.ref, "AXValue", value)

    def press(self, e: Element, view: AppView, kind: str = "single") -> None:
        """Click an element: its own action if it has one, otherwise a click sent to its app only."""
        wanted = {"single": ("AXPress", "AXConfirm", "AXPick", "AXOpen"), "double": ("AXOpen",), "right": ("AXShowMenu",)}[kind]
        if e.ref is not None:
            action = next((a for a in wanted if a in e.ax_actions), None)
            if action and accessibility.perform(e.ref, action):
                return
            if e.kind == "row" and accessibility.set_attribute(e.ref, "AXSelected", True):
                return
        self._click_at(e, view, kind)

    def _click_at(self, e: Element, view: AppView, kind: str) -> None:
        right = kind == "right"
        down = Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown
        up = Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp
        for n in range(1, (2 if kind == "double" else 1) + 1):
            for what in (down, up):
                ev = Quartz.CGEventCreateMouseEvent(None, what, (e.cx, e.cy), 1 if right else 0)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
                for f in _WINDOW_FIELDS:
                    Quartz.CGEventSetIntegerValueField(ev, f, e.window_number or view.window_number or 0)
                Quartz.CGEventSetFlags(ev, 0)
                Quartz.CGEventPostToPid(view.pid, ev)
                time.sleep(0.04)

    def reveal(self, e: Element, view: AppView) -> None:
        """Bring something further down the page into view (only so that you can see what happens)."""
        box = view.window_box
        if e.ref is not None and e.in_web and box is not None and not (box[1] + 90 < e.cy < box[3] - 20 and box[0] < e.cx < box[2]):
            accessibility.reveal(e)

    def focus(self, e: Element) -> bool:
        return e.ref is not None and accessibility.set_attribute(e.ref, "AXFocused", True)

    def set_text(self, e: Element, text: str) -> bool:
        """Replace a one-line field's text. → whether the field really has it now"""
        if e.ref is None or not accessibility.set_attribute(e.ref, "AXValue", text):
            return False
        time.sleep(0.15)
        return accessibility._str(accessibility._copy(e.ref, "AXValue")) == " ".join(text.split())

    def focused(self, view: AppView) -> Element | None:
        ref = accessibility.focused_ref(view.pid)
        return next((e for e in view.elements if ref is not None and e.ref == ref), None)

    def type_keys(self, pid: int, text: str) -> None:
        for ch in text:
            if ch == "\n":
                self.key(pid, "shift+enter")  # a new line, not "send"
                continue
            units = len(ch.encode("utf-16-le")) // 2
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                Quartz.CGEventSetFlags(ev, 0)
                Quartz.CGEventKeyboardSetUnicodeString(ev, units, ch)
                Quartz.CGEventPostToPid(pid, ev)
            time.sleep(0.008)

    def key(self, pid: int, spec: str) -> None:
        code, flags, _ = parse_keys(spec)
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
            Quartz.CGEventSetFlags(ev, flags)
            Quartz.CGEventPostToPid(pid, ev)
            time.sleep(0.02)

    def scroll(self, view: AppView, direction: str) -> None:
        if view.window_box is None:
            return
        x1, y1, x2, y2 = view.window_box
        # In a web page: bring what is a screen away into view. That also works for a window in the background.
        goal = y2 + (y2 - y1) * 0.6 if direction == "down" else y1 - (y2 - y1) * 0.6
        far = [e for e in view.elements if e.in_web and e.ref is not None and (e.cy > y2 if direction == "down" else e.cy < y1)]
        if far:
            accessibility.reveal(min(far, key=lambda e: abs(e.cy - goal)))
            return
        dy = int((y2 - y1) * 0.7) * (-1 if direction == "down" else 1)
        for _ in range(8):
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 1, dy // 8)
            Quartz.CGEventSetLocation(ev, ((x1 + x2) / 2, y1 + (y2 - y1) * 0.6))
            for f in _WINDOW_FIELDS:
                Quartz.CGEventSetIntegerValueField(ev, f, view.window_number or 0)
            Quartz.CGEventPostToPid(view.pid, ev)
            time.sleep(0.012)
