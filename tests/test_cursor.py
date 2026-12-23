"""Calling the cursor: the chat's way in and out, the saved design, and the shortcuts."""

import re

import pytest

from workagent import app as app_module
from workagent import config, overlay
from workagent.app import Controller
from workagent.config import Settings, parse_args
from workagent.elements import Display
from workagent.hotkey import pretty_hotkey
from workagent.overlay import CursorOverlay
from workagent.webui import UI_DIR

SCREEN = Display(display_id=1, x=100, y=50, w=1000, h=800, scale=2.0, name="")
OTHER = Display(display_id=2, x=1100, y=50, w=1000, h=800, scale=2.0, name="")


# ----------------------------------------------------------------------------- preferences and shortcuts
@pytest.fixture
def prefs(tmp_path, monkeypatch):
    path = tmp_path / "WorkAgent" / "preferences.json"
    monkeypatch.setattr(config, "PREFS", path)
    return path


def test_the_design_is_remembered(prefs):
    assert config.read_prefs() == {}
    config.write_prefs(cursor="ember")
    config.write_prefs(other=1)
    assert config.read_prefs() == {"cursor": "ember", "other": 1}


@pytest.mark.parametrize("text", ["", "{", "[1]"])
def test_a_broken_preferences_file_is_ignored(prefs, text):
    prefs.parent.mkdir()
    prefs.write_text(text)
    assert config.read_prefs() == {}
    config.write_prefs(cursor="neon")
    assert config.read_prefs() == {"cursor": "neon"}


def test_the_main_shortcut_calls_the_cursor():
    for s in (Settings(), parse_args([])):
        assert (pretty_hotkey(s.task_hotkey), pretty_hotkey(s.hotkey)) == ("⇧⌘C", "⇧⌘Space")


def test_every_design_has_its_own_type_and_colours():
    ids = re.findall(r'^    id: "(\w+)"', (UI_DIR / "cursors.js").read_text(), re.M)
    assert len(ids) == len(set(ids)) == 5
    css = (UI_DIR / "cursors.css").read_text()
    assert [i for i in ids if f'.wac[data-cursor="{i}"] {{' not in css] == [ids[0]]  # the first one is the default


# ----------------------------------------------------------------------------- the overlay
class FakeWindow:
    def __init__(self):
        self.takes_keys, self.key, self.on_screen, self.click_through = False, False, False, True

    def makeKeyWindow(self):
        self.key = self.takes_keys

    def isKeyWindow(self):
        return self.key

    def makeFirstResponder_(self, view):
        pass

    def orderOut_(self, sender):
        self.on_screen = self.key = False

    def ignoresMouseEvents(self):
        return self.click_through

    def setIgnoresMouseEvents_(self, on):
        self.click_through = on


class Clock:
    """Stands in for AppHelper: runs things at once, and delayed ones when asked."""

    def __init__(self):
        self.later = []

    def callAfter(self, fn, *args):
        fn(*args)

    def callLater(self, delay, fn, *args):
        self.later.append((delay, fn, args))

    def run(self):
        while self.later:
            _, fn, args = self.later.pop(0)
            fn(*args)


@pytest.fixture
def cursor(monkeypatch):
    clock, o = Clock(), CursorOverlay()
    monkeypatch.setattr(overlay, "AppHelper", clock)
    o.clock, o.window, o.calls, o.answers = clock, FakeWindow(), [], []

    def show(display):
        o.window.on_screen = True

    def deactivate():
        o.window.key = False
        o.dismiss()  # AppKit says the window lost the keyboard

    class App:
        pass

    App.deactivate = staticmethod(deactivate)
    monkeypatch.setattr(overlay.AppKit, "NSApp", App, raising=False)
    o._show = show
    o._js = lambda call, *args: o.calls.append((call, *args))
    o.call = lambda display=SCREEN: o.ask(display, o.answers.append, lambda: o.answers.append(None))
    yield o
    if o._timer is not None:
        o._timer.invalidate()


def test_return_hands_over_the_request_and_the_keyboard(cursor):
    cursor.call()
    assert cursor.calls == [("chat", 1000, 800)]
    assert cursor.asking and cursor.window.key
    cursor._on_message({"type": "chat", "x": 212, "y": 116, "w": 440, "h": 50})
    cursor._on_message({"type": "submit", "text": " open my calendar "})
    assert cursor.answers == ["open my calendar"]  # once, although the window lost the keyboard
    assert not cursor.asking and not cursor.window.key and not cursor.window.takes_keys
    cursor.clock.run()
    assert cursor.window.on_screen  # the chat is the cursor now

    # The agent starts: the cursor stays where the chat was, and moves from there.
    cursor.show(SCREEN, 600, 450)
    assert cursor.pos == (312, 166) and "place" not in [c[0] for c in cursor.calls]


@pytest.mark.parametrize("way_out", [lambda o: o._on_message({"type": "cancel"}), lambda o: o.dismiss(), lambda o: overlay.AppKit.NSApp.deactivate()])
def test_closing_the_chat_asks_for_nothing(cursor, way_out):
    cursor.call()
    way_out(cursor)
    assert cursor.answers == [None] and cursor.calls[-1] == ("dismiss",)
    assert cursor.window.on_screen  # still fading
    cursor.clock.run()
    assert not cursor.window.on_screen


def test_calling_it_again_cancels_the_goodbye(cursor):
    cursor.show(SCREEN, 600, 450)
    cursor.hide(after=4)
    cursor.call()
    cursor.clock.run()
    assert cursor.window.on_screen and ("hide",) not in cursor.calls


def test_on_another_display_it_starts_afresh(cursor):
    cursor.show(SCREEN, 600, 450)
    cursor.call(OTHER)
    assert cursor.calls[-2:] == [("hide",), ("chat", 1000, 800)]
    cursor.dismiss()
    cursor.show(SCREEN, 600, 450)
    assert cursor.calls[-1] == ("place", 500, 400)


def test_clicks_reach_only_the_chat(cursor, monkeypatch):
    cursor.call()
    cursor._on_message({"type": "chat", "x": 212, "y": 116, "w": 440, "h": 50})
    for at, through in (((320, 170), False), ((320, 400), True), ((751, 215), False), ((90, 60), True)):
        monkeypatch.setattr(overlay, "mouse_location", lambda: at)
        cursor._follow_mouse()
        assert cursor.window.click_through is through
    monkeypatch.setattr(overlay, "mouse_location", lambda: (320, 170))
    cursor._follow_mouse()
    cursor.dismiss()
    assert cursor.window.click_through


# ----------------------------------------------------------------------------- the app
class FakeOverlay:
    def __init__(self):
        self.asking, self.design = False, None

    def dismiss(self):
        self.asking = False
        self.on_cancel()

    def set_design(self, name):
        self.design = name


class FakeRunner:
    def __init__(self):
        self.overlay, self.running, self.started, self.stopped = FakeOverlay(), False, [], 0

    def ask(self, on_request, on_cancel):
        self.overlay.asking, self.on_request, self.overlay.on_cancel = True, on_request, on_cancel

    def start(self, request, on_done):
        self.overlay.asking, self.running = False, True
        self.started.append(request)

    def stop(self):
        self.stopped += 1


@pytest.fixture
def controller(monkeypatch, prefs, tmp_path):
    c = Controller.alloc().init()
    c.settings, c.runner, c.sent, c.enabled = Settings(out_dir=tmp_path), FakeRunner(), [], {}

    class UI:
        hide = staticmethod(lambda: None)
        send = staticmethod(c.sent.append)
        set_subtitle = staticmethod(lambda text: None)
        set_item_title = staticmethod(lambda ident, title: None)
        set_item_enabled = staticmethod(c.enabled.__setitem__)

    class Item:
        setTitle_ = staticmethod(lambda title: None)

    class App:
        isActive = staticmethod(lambda: False)

    c.ui, c.task_item = UI, Item
    c.push_state = lambda: None
    c._set_icon = lambda busy: None
    monkeypatch.setattr(app_module, "AppHelper", type("Now", (), {"callLater": staticmethod(lambda delay, fn: fn())}))
    monkeypatch.setattr(app_module, "NSApp", App)
    monkeypatch.setattr(app_module, "_log", lambda msg: None)
    return c


def test_the_shortcut_opens_closes_and_stops(controller):
    c, r = controller, controller.runner
    c.task_or_stop()
    assert r.overlay.asking and c.busy
    c.task_or_stop()  # again: never mind
    assert not r.overlay.asking and not c.busy and not r.started

    c.task_or_stop()
    r.on_request("open my calendar")
    assert r.started == ["open my calendar"] and c.busy
    c.task_or_stop()  # while it works: stop
    assert r.stopped == 1


def test_choosing_a_cursor(controller):
    c = controller
    c.on_toolbar("cursor")
    assert c.sent[-1] == {"type": "view", "name": "cursors"}
    assert c.enabled == {"home": True, "explain": False}
    c.on_message({"type": "cursor", "id": "airmail"})
    assert c.runner.overlay.design == "airmail" and config.read_prefs() == {"cursor": "airmail"}
