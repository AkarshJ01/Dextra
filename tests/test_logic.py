"""Unit tests for the permission-free logic: occlusion, merging, the detector ensemble, hotkeys."""

import pytest

from workagent.accessibility import _is_visible
from workagent.elements import Display, Element
from workagent.hotkey import HotKeyError, parse_hotkey, pretty_hotkey
from workagent.merge import dedupe_ax, merge
from workagent.screen import WindowInfo
from workagent.vision import Detection, TextBox, ensemble

DISPLAY = Display(1, 0, 0, 1000, 800, 2.0, "test")


def el(x, y, w, h, **kw):
    kw.setdefault("source", "ax")
    kw.setdefault("kind", "button")
    return Element(x, y, w, h, **kw)


def win(number, pid, x, y, w, h, layer=0, alpha=1.0):
    return WindowInfo(number, pid, f"app{pid}", layer, alpha, x, y, w, h)


# ----------------------------------------------------------------------------- occlusion

def test_element_hidden_behind_other_app_window():
    front = win(10, 200, 0, 0, 500, 500)
    back = win(20, 100, 0, 0, 900, 700)
    windows = [front, back]  # front-to-back
    covered = el(100, 100, 50, 20, pid=100, window_number=20)
    exposed = el(700, 100, 50, 20, pid=100, window_number=20)
    assert not _is_visible(covered, windows, own_pid=1, known={100: {20}})
    assert _is_visible(exposed, windows, own_pid=1, known={100: {20}})


def test_same_app_sheet_or_popover_does_not_hide_parent_controls():
    popover = win(11, 100, 80, 80, 200, 200)  # child window, not a known top-level window
    main = win(20, 100, 0, 0, 900, 700)
    e = el(100, 100, 50, 20, pid=100, window_number=20)
    assert _is_visible(e, [popover, main], own_pid=1, known={100: {20}})


def test_other_top_level_window_of_same_app_hides():
    w1 = win(11, 100, 0, 0, 400, 400)
    w2 = win(20, 100, 0, 0, 900, 700)
    e = el(100, 100, 50, 20, pid=100, window_number=20)
    assert not _is_visible(e, [w1, w2], own_pid=1, known={100: {11, 20}})


def test_own_and_transparent_windows_are_ignored():
    mine = win(5, 1, 0, 0, 1000, 800)
    ghost = win(6, 300, 0, 0, 1000, 800, alpha=0.0)
    main = win(20, 100, 0, 0, 900, 700)
    e = el(100, 100, 50, 20, pid=100, window_number=20)
    assert _is_visible(e, [mine, ghost, main], own_pid=1, known={100: {20}})


def test_menubar_and_dock_rules():
    menubar = win(1, 50, 0, 0, 1000, 30, layer=24)
    app = win(20, 100, 0, 0, 900, 700)
    item = el(10, 5, 40, 20, pid=100, context="menubar")
    assert _is_visible(item, [menubar, app], own_pid=1, known={})
    # full-screen app: no menubar window in front -> the app's own menu bar is hidden
    full = win(30, 300, 0, 0, 1000, 800)
    assert not _is_visible(item, [full], own_pid=1, known={})
    # auto-hidden Dock: nothing at that point -> not visible
    dock_item = el(400, 780, 40, 20, pid=77, context="dock")
    assert not _is_visible(dock_item, [], own_pid=1, known={})


# ----------------------------------------------------------------------------- merge

def test_vision_duplicate_of_ax_is_dropped_and_new_one_kept():
    ax = [el(100, 100, 80, 24, label="Save")]
    dets = [
        Detection((202, 198, 362, 250), 0.9, "button", "both"),  # same as the AX button (pixels = 2x points)
        Detection((600, 600, 640, 640), 0.8, "element", "omniparser"),  # something AX missed
    ]
    out = merge(DISPLAY, ax, [], dets, [])
    assert [e.source for e in out] == ["ax", "vision"]
    assert out[1].x == pytest.approx(300) and out[1].w == pytest.approx(20)


def test_vision_box_on_plain_text_is_dropped():
    passive = [el(100, 300, 200, 20, kind="text", role="AXStaticText")]
    dets = [Detection((200, 600, 600, 640), 0.5, "button", "macpaw")]
    assert merge(DISPLAY, [], passive, dets, []) == []


def test_vision_box_around_a_group_of_ax_controls_is_dropped():
    ax = [el(100, 100, 30, 20), el(140, 100, 30, 20)]
    dets = [Detection((190, 190, 360, 250), 0.6, "element", "omniparser")]
    out = merge(DISPLAY, ax, [], dets, [])
    assert all(e.source == "ax" for e in out)


def test_ax_dedupe_prefers_real_controls():
    weak = el(10, 10, 100, 30, strong=False, kind="clickable element")
    strong = el(11, 10, 99, 30, strong=True, kind="link", label="Home")
    out = dedupe_ax([weak, strong])
    assert out == [strong]


def test_ocr_labels_and_reading_order():
    dets = [
        Detection((1000, 100, 1200, 160), 0.9, "button", "both"),  # right, top row
        Detection((100, 110, 300, 170), 0.9, "button", "both"),  # left, same row
        Detection((100, 400, 300, 460), 0.9, "button", "both"),  # second row
    ]
    texts = [TextBox((1040, 115, 1160, 145), "Save", 1.0), TextBox((140, 125, 260, 155), "Cancel", 1.0)]
    out = merge(DISPLAY, [], [], dets, texts)
    assert [(e.id, e.label) for e in out] == [(1, "Cancel"), (2, "Save"), (3, "")]


# ----------------------------------------------------------------------------- ensemble

def test_ensemble_agreement_rescues_low_confidence_boxes():
    raw = {
        "omniparser": [Detection((0, 0, 100, 40), 0.15, "element", "omniparser")],
        "macpaw": [Detection((2, 1, 101, 41), 0.2, "button", "macpaw")],
    }
    out = ensemble(raw, (2000, 1000))
    assert len(out) == 1 and out[0].model == "both" and out[0].score > 0.3


def test_ensemble_single_model_needs_its_threshold():
    raw = {
        "omniparser": [Detection((0, 0, 100, 40), 0.2, "element", "omniparser")],
        "macpaw": [Detection((500, 500, 600, 540), 0.4, "button", "macpaw")],
    }
    assert ensemble(raw, (2000, 1000)) == []


def test_ensemble_drops_giant_and_nested_duplicates():
    raw = {
        "omniparser": [
            Detection((0, 0, 1500, 900), 0.9, "element", "omniparser"),  # container
            Detection((10, 10, 60, 50), 0.8, "element", "omniparser"),  # button
            Detection((20, 18, 50, 44), 0.7, "element", "omniparser"),  # its icon
        ],
        "macpaw": [],
    }
    out = ensemble(raw, (2000, 1000))
    assert [d.box for d in out] == [(10, 10, 60, 50)]


# ----------------------------------------------------------------------------- hotkeys

def test_hotkey_parsing():
    assert parse_hotkey("cmd+shift+c") == (0x08, 0x0100 | 0x0200)
    assert pretty_hotkey("ctrl+alt+f8") == "⌃⌥F8"
    with pytest.raises(HotKeyError):
        parse_hotkey("c")
    with pytest.raises(HotKeyError):
        parse_hotkey("cmd+hyper+c")
