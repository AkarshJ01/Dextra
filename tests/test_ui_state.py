"""What the window is told to show: titles, menu shortcuts, recent captures, toolbar state."""

import json
import signal
import subprocess
import sys
from datetime import date

import pytest

from workagent import render
from workagent.app import Controller, _subtitle
from workagent.config import Settings
from workagent.hotkey import HotKeyError, menu_key

SHIFT, CTRL, OPT, CMD = 1 << 17, 1 << 18, 1 << 19, 1 << 20


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("cmd+shift+c", ("c", CMD | SHIFT)),
        ("ctrl+alt+u", ("u", CTRL | OPT)),
        ("cmd+f8", ("\uf70b", CMD)),
        ("ctrl+space", (" ", CTRL)),
    ],
)
def test_menu_key(spec, expected):
    assert menu_key(spec) == expected


def test_menu_key_rejects_what_the_hotkey_rejects():
    with pytest.raises(HotKeyError):
        menu_key("c")


def test_subtitle_names_the_day():
    doc = {"captured_at": "2026-12-22T02:34:55+0530", "elements": [{}] * 65}
    assert _subtitle(doc, date(2026, 12, 22)) == "65 elements, today at 2:34 AM"
    assert _subtitle(doc, date(2026, 12, 23)) == "65 elements, yesterday at 2:34 AM"
    assert _subtitle(doc, date(2026, 12, 30)) == "65 elements, 22 Dec at 2:34 AM"
    assert _subtitle({"elements": [{}]}) == "1 element"


def _write_capture(root, name, elements):
    d = root / name
    d.mkdir()
    (d / "elements.json").write_text(json.dumps({"captured_at": "2026-12-22T02:34:55+0530", "elements": elements}))


def test_recent_captures_name_the_front_app(tmp_path):
    _write_capture(tmp_path, "2026-12-22_02-34-54", [
        {"kind": "menu bar extra", "app": "Claude"}, {"kind": "menu", "app": "Google Chrome"}, {"kind": "button", "app": "Finder"},
    ])
    _write_capture(tmp_path, "2026-12-21_22-37-20", [{"kind": "element", "app": ""}])
    assert [(c["app"], c["count"]) for c in render.list_captures(tmp_path)] == [("Google Chrome", 3), ("", 1)]


class FakeUI:
    def __init__(self):
        self.sent, self.enabled, self.titles, self.subtitle = [], {}, {}, None

    def send(self, msg):
        self.sent.append(msg)

    def set_subtitle(self, text):
        self.subtitle = text

    def set_item_enabled(self, ident, on):
        self.enabled[ident] = on

    def set_item_title(self, ident, title):
        self.titles[ident] = title


@pytest.fixture
def controller(tmp_path):
    c = Controller.alloc().init()
    c.settings = Settings(out_dir=tmp_path)
    c.ui = FakeUI()
    c.push_state = lambda: None
    return c


def test_toolbar_follows_the_view(controller, tmp_path):
    c, ui = controller, controller.ui
    _write_capture(tmp_path, "2026-12-22_02-34-54", [{"kind": "button", "source": "ax"}])

    c._show_home()
    assert ui.enabled == {"home": False, "explain": False}

    c.load_capture("2026-12-22_02-34-54")
    assert ui.enabled == {"home": True, "explain": True}

    c.explaining.add("2026-12-22_02-34-54")
    c._sync_toolbar()
    assert ui.enabled["explain"] is False and ui.titles["explain"] == "Explaining…"

    c.on_toolbar("home")  # a capture is still loaded, but it is not on screen
    assert ui.enabled == {"home": False, "explain": False}
    assert ui.titles["explain"] == "Explain with Claude" and ui.subtitle == ""


def test_older_captures_get_categories(controller, tmp_path):
    _write_capture(tmp_path, "2026-12-21_22-48-15", [
        {"kind": "sort button", "source": "ax"}, {"kind": "element", "source": "vision"}, {"kind": "row", "source": "ax", "category": "row"},
    ])
    controller.load_capture("2026-12-21_22-48-15")
    doc = next(m["doc"] for m in controller.ui.sent if m["type"] == "capture")
    assert [e["category"] for e in doc["elements"]] == ["button", "vision", "row"]


def test_ctrl_c_ends_the_app():
    code = ("import AppKit; from PyObjCTools import AppHelper; from workagent.app import _run_loop\n"
            "AppKit.NSApplication.sharedApplication().setActivationPolicy_(2)\n"
            "AppHelper.callLater(0.1, lambda: print('up', flush=True)); _run_loop()")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "up\n"
        p.send_signal(signal.SIGINT)
        assert p.wait(5) == -signal.SIGINT
    finally:
        p.kill()
