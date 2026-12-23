"""The WorkAgent cursor on the real screen: a transparent, click-through window above everything.

The drawing and physics live in ``ui/cursors.js``. The window is left out of screenshots
(``NSWindowSharingNone``), so the agent never sees its own cursor. The methods the agent uses can be
called from any thread; the ones that animate return once the cursor has arrived.

``ask`` unfolds the cursor into a chat bubble. Only then does the window take the keyboard, without
activating WorkAgent (like Spotlight), so the app in front stays in front and is the one the task starts in.
"""

from __future__ import annotations

import json
import math
import time
from typing import Callable

import AppKit
import Foundation
import WebKit
from PyObjCTools import AppHelper

from .config import read_prefs
from .elements import Display
from .screen import mouse_location
from .webui import UI_DIR, _MessageHandler


def travel_time(distance: float) -> float:
    """Fitts's law as in assets/cursor/README.md, at about half the time: the app is waiting for the click."""
    return 0.14 + 0.075 * math.log2(1 + distance / 36)


FADE = 0.7  # seconds until a cursor told to go has folded up and faded out


class _Panel(AppKit.NSPanel):
    """Takes the keyboard only while the chat is open."""

    takes_keys = False

    def canBecomeKeyWindow(self):
        return self.takes_keys

    def canBecomeMainWindow(self):
        return False


class _PanelDelegate(AppKit.NSObject):
    def windowDidResignKey_(self, notification):
        if self.on_resign is not None:
            self.on_resign()


class CursorOverlay:
    def __init__(self) -> None:
        self.window = None
        self.web = None
        self.display: Display | None = None
        self.pos = (0.0, 0.0)  # global screen points
        self.visible = False
        self._goodbye = 0  # which hide() is still wanted
        self._answer: tuple[Callable[[str], None], Callable[[], None]] | None = None  # while the chat is open
        self._chat = (0.0, 0.0, 0.0, 0.0)  # where it is: x, y, width, height in global screen points
        self._timer = None
        self._delegate = _PanelDelegate.alloc().init()
        self._delegate.on_resign = self.dismiss
        self._loaded = False
        self._queue: list[str] = []
        self._messages = _MessageHandler.alloc().init()
        self._messages.callback = self._on_message

    # ------------------------------------------------------------------ window (main thread)
    def _on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "ready":
            self._loaded = True
            for js in self._queue:
                self.web.evaluateJavaScript_completionHandler_(js, None)
            self._queue.clear()
        elif kind == "chat" and self.display is not None:
            x, y = self.display.x + float(msg["x"]), self.display.y + float(msg["y"])
            self.pos = (x, y)  # the bubble's corner is the cursor's tip
            self._chat = (x, y, float(msg["w"]), float(msg["h"]))
        elif kind == "submit":
            self._close(str(msg.get("text", "")).strip())
        elif kind == "cancel":
            self.dismiss()

    def _build(self) -> None:
        win = _Panel.alloc().initWithContentRect_styleMask_backing_defer_(
            Foundation.NSMakeRect(0, 0, 100, 100),
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        win.setOpaque_(False)
        win.setBackgroundColor_(AppKit.NSColor.clearColor())
        win.setHasShadow_(False)
        win.setIgnoresMouseEvents_(True)
        win.setCanHide_(False)  # it stays when WorkAgent hides to give the focus back
        win.setDelegate_(self._delegate)
        win.setHidesOnDeactivate_(False)
        win.setReleasedWhenClosed_(False)
        win.setLevel_(AppKit.NSScreenSaverWindowLevel)
        win.setSharingType_(AppKit.NSWindowSharingNone)
        win.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
        )
        config = WebKit.WKWebViewConfiguration.alloc().init()
        config.userContentController().addScriptMessageHandler_name_(self._messages, "wa")
        web = WebKit.WKWebView.alloc().initWithFrame_configuration_(win.contentView().bounds(), config)
        web.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        web.setValue_forKey_(False, "drawsBackground")
        win.contentView().addSubview_(web)
        page = Foundation.NSURL.fileURLWithPath_(str(UI_DIR / "cursor.html"))
        web.loadFileURL_allowingReadAccessToURL_(page, Foundation.NSURL.fileURLWithPath_(str(UI_DIR)))
        self.window, self.web = win, web
        self.set_design(read_prefs().get("cursor", ""))

    def prepare(self) -> None:
        """Main thread. Load the page now, so that the first call opens at once."""
        if self.window is None:
            self._build()

    def _show(self, display: Display) -> None:
        if self.window is None:
            self._build()
        main_h = AppKit.NSScreen.screens()[0].frame().size.height  # AppKit's y axis grows upward from the main display
        self.window.setFrame_display_(
            Foundation.NSMakeRect(display.x, main_h - display.y - display.h, display.w, display.h), True
        )
        self.window.orderFrontRegardless()

    def _js(self, call: str, *args) -> None:
        js = f"window.WA.{call}({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"

        def run():
            if self.web is None or not self._loaded:
                self._queue.append(js)
            else:
                self.web.evaluateJavaScript_completionHandler_(js, None)

        AppHelper.callAfter(run)

    def _local(self, x: float, y: float) -> tuple[float, float]:
        return round(x - self.display.x, 1), round(y - self.display.y, 1)

    # ------------------------------------------------------------------ the chat (main thread)
    @property
    def asking(self) -> bool:
        return self._answer is not None

    def ask(self, display: Display, on_request: Callable[[str], None], on_cancel: Callable[[], None]) -> None:
        """Unfold the cursor into a chat bubble, centred in the lower half of the display. Return folds it back into the cursor and calls
        ``on_request``; Esc, a click elsewhere or ``dismiss`` make it go away and call ``on_cancel``."""
        self._goodbye += 1
        moved = self.display is not None and self.display.display_id != display.display_id
        if self.visible and moved:
            self._js("hide")  # it can't fly from one display to another: it starts afresh there
        self.display, self.visible = display, True
        self._answer = (on_request, on_cancel)
        self._show(display)
        self.window.takes_keys = True
        self.window.makeKeyWindow()
        self.window.makeFirstResponder_(self.web)
        self._js("chat", display.w, display.h)
        self._timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(1 / 30, True, lambda _: self._follow_mouse())

    def _follow_mouse(self) -> None:
        """Clicks reach the bubble only; everywhere else they go to the app below."""
        (mx, my), (x, y, w, h) = mouse_location(), self._chat
        over = self.asking and x - 4 <= mx <= x + w + 4 and y - 4 <= my <= y + h + 4
        if over == self.window.ignoresMouseEvents():
            self.window.setIgnoresMouseEvents_(not over)

    def dismiss(self) -> None:
        if self.asking:
            self._close("")

    def _close(self, request: str) -> None:
        if not self.asking:
            return
        (on_request, on_cancel), self._answer = self._answer, None
        self._timer.invalidate()
        self._timer = None
        self.window.setIgnoresMouseEvents_(True)
        self._give_keys_back()
        if request:
            on_request(request)
        else:
            self._js("dismiss")
            self._order_out(FADE)
            on_cancel()

    def _give_keys_back(self) -> None:
        """The app in front gets the keyboard again. The window stays on screen: the cursor is about to work."""
        self.window.takes_keys = False
        if self.window.isKeyWindow():
            AppKit.NSApp.deactivate()

    def _order_out(self, after: float) -> None:
        self.visible = False
        self._goodbye += 1
        this = self._goodbye
        AppHelper.callLater(after, lambda: self.window.orderOut_(None) if this == self._goodbye else None)

    # ------------------------------------------------------------------ driving it (any thread)
    def set_design(self, name: str) -> None:
        self._js("design", name)

    def show(self, display: Display, x: float, y: float) -> None:
        """Appear at x, y. A cursor that is already there (it has just been the chat) stays where it is."""
        self._goodbye += 1
        if self.visible and self.display is not None and self.display.display_id == display.display_id:
            return
        self.display, self.visible = display, True
        self.pos = (x, y)
        AppHelper.callAfter(self._show, display)
        self._js("place", *self._local(x, y))

    def hide(self, after: float = 0.0) -> None:
        """Main thread. Fade out ``after`` seconds from now, unless it is needed again before that."""
        self._goodbye += 1
        this = self._goodbye

        def go():
            if this == self._goodbye and self.window is not None:
                self._js("hide")
                self._order_out(FADE)

        AppHelper.callLater(after, go)

    def move(self, x: float, y: float, text: str = "") -> None:
        dur = travel_time(math.dist(self.pos, (x, y)))
        self._js("move", *self._local(x, y), round(dur, 3), text)
        self.pos = (x, y)
        time.sleep(dur + 0.06)  # the tip's spring needs a moment to land

    def click(self, kind: str = "single") -> None:
        self._js("click", kind)

    def key(self, text: str = "") -> None:
        self._js("key", text)

    def scroll(self, direction: int, text: str = "") -> None:
        self._js("scroll", direction, text)

    def think(self) -> None:
        self._js("think")

    def done(self, text: str) -> None:
        self._js("done", text)

    def needs(self, text: str) -> None:
        self._js("needs", text)

    def idle(self) -> None:
        self._js("idle")

    def caption(self, text: str, stop: str = "") -> None:
        self._js("caption", text, stop)
