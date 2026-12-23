"""Tests for 'what happens if I click it': action inference, icon rules, labels, the capture document."""

import json

from workagent import render
from workagent.accessibility import format_shortcut
from workagent.actions import _clean_label, app_family, from_label, infer, looks_like_code
from workagent.claude import _element_lines, resized_size
from workagent.elements import Display, Element
from workagent.icons import _is_symbol_name, candidate
from workagent.merge import assign_windows, attach_near_labels, filter_vision, strip_icon_glyph
from workagent.screen import WindowInfo
from workagent.vision import TextBox

DISPLAY = Display(1, 0, 0, 1000, 800, 2.0, "test")


def el(x=10, y=10, w=60, h=22, **kw):
    kw.setdefault("source", "ax")
    kw.setdefault("kind", "button")
    return Element(x, y, w, h, **kw)


def act(**kw) -> Element:
    e = el(**kw)
    infer(e)
    return e


# ----------------------------------------------------------------------------- label words


def test_from_label_lexicon_and_verbs():
    assert from_label("Save")[0].startswith("Saves")
    assert from_label("Move to Trash")[1] == "destructive"
    assert "asks where to save" in from_label("Export…")[0]
    assert "dialog" in from_label("Rename…")[0]  # the "…" means a dialog asks for details first
    assert from_label("Debug Console") is None or "Debugs" not in from_label("Debug Console")[0]


def test_label_cleanup_and_code_detection():
    assert _clean_label("v src") == ("src", "folder")
    assert _clean_label("README.md M") == ("README.md", "file")
    assert looks_like_code('bg = "<linearGradient id="ibg">')
    assert not looks_like_code("Open Settings")


def test_ocr_icon_glyph_is_stripped():
    assert strip_icon_glyph("9 Connect") == "Connect"
    assert strip_icon_glyph("Q Search") == "Search"
    assert strip_icon_glyph("3 files") == "3 files"
    assert strip_icon_glyph("L") == "L"


def test_shortcut_formatting():
    assert format_shortcut("S", 0, 0) == "⌘S"
    assert format_shortcut("N", 1, 0) == "⇧⌘N"
    assert format_shortcut("Q", 8, 0) == "Q"  # bit 8 = no ⌘


# ----------------------------------------------------------------------------- accessibility rules


def test_tooltip_beats_guess_and_state_is_reported():
    gear = act(label="", kind="button", role="AXButton", help="Open the advanced settings", icon="settings", icon_score=0.9)
    assert gear.action.startswith("Open the advanced settings")
    assert gear.action_source == "tooltip"
    box = act(kind="checkbox", role="AXCheckBox", label="Wrap lines", value="on")
    assert "off" in box.action and "currently on" in box.action


def test_destructive_actions_are_flagged():
    e = act(label="Reset to Defaults")
    assert e.effect == "destructive"
    assert any(n.startswith("Careful") for n in e.notes)


def test_menu_bar_item_lists_its_menu():
    e = act(kind="menu", role="AXMenuBarItem", label="File", menu_items=["New Text File  ⌘N", "Save  ⌘S"], container="menu bar")
    assert "File" in e.action and "New Text File" in e.action


# ----------------------------------------------------------------------------- icons


def test_icon_meaning_depends_on_the_app():
    in_editor = act(source="vision", kind="icon button", icon="play", icon_score=0.8, app="Code")
    in_music = act(source="vision", kind="icon button", icon="play", icon_score=0.8, app="Music")
    assert "Runs" in in_editor.action
    assert "playback" in in_music.action.lower()
    assert in_editor.action_source == "icon"
    assert app_family("Google Chrome") == "browser"


def test_icon_name_and_candidates():
    assert act(source="vision", kind="icon button", icon="more", icon_score=0.8).name == "More button"
    assert el(icon="app_icon").name == "App icon"
    assert candidate(el(w=24, h=24, label=""))
    assert not candidate(el(w=300, h=24, label="A long button title"))
    assert _is_symbol_name("gearshape")
    assert not _is_symbol_name("Terminal")  # a menu title, not an SF Symbol name


# ----------------------------------------------------------------------------- merging


def test_vision_box_inside_an_ax_row_is_dropped():
    row = el(0, 100, 400, 24, kind="row", role="AXRow")
    inner = el(5, 102, 80, 20, source="vision", kind="element")
    assert filter_vision([inner], [row], [], DISPLAY.w * DISPLAY.h) == []


def test_near_label_names_an_unlabeled_switch():
    sw = el(300, 100, 40, 22, kind="switch", role="AXCheckBox")
    texts = [TextBox((200, 205, 360, 235), "Dark mode", 0.99)]  # image pixels (2x)
    attach_near_labels([sw], texts, DISPLAY)
    assert sw.near_label == "Dark mode"


def test_vision_elements_get_the_window_they_sit_in():
    front = WindowInfo(1, 200, "Code", 0, 1.0, 0, 0, 500, 500)
    back = WindowInfo(2, 100, "Finder", 0, 1.0, 0, 0, 900, 700)
    ax = [el(20, 20, 40, 20, pid=200, window_title="main.py — WorkAgent")]
    v1 = el(100, 100, 20, 20, source="vision", kind="icon")
    v2 = el(700, 600, 20, 20, source="vision", kind="icon")
    assign_windows([v1, v2], ax, [front, back])
    assert (v1.app, v1.window_title) == ("Code", "main.py — WorkAgent")
    assert v2.app == "Finder"


# ----------------------------------------------------------------------------- output


def test_capture_document_and_claude_prompt():
    e = act(label="Save", app="TextEdit")
    e.id = 1
    doc = render.capture_doc([e], DISPLAY, {"id": "2026-12-21_10-00-00"})
    d = doc["elements"][0]
    assert d["category"] == "button" and d["action"] and d["image_bbox_px"]["width"] == 120
    json.dumps(doc)  # serialisable
    line = _element_lines(doc["elements"])
    assert line.startswith("#1 | button") and "local guess:" in line


def test_claude_image_size_limits():
    assert resized_size(1000, 700) == (1000, 700)
    w, h = resized_size(2880, 1800)
    assert w <= 2576 and h <= 2576 and (-(-w // 28)) * (-(-h // 28)) <= 4784
    assert abs(w / h - 1.6) < 0.01
