"""The WorkAgent window: a native NSWindow + toolbar hosting the HTML interface in ``ui/`` (WKWebView).

* ``workagent://app/ui/<file>`` serves the interface files;
* ``workagent://app/capture/<id>/<image>`` serves a capture's screenshot / thumbnail (nothing else);
* the page sends JSON messages through ``window.webkit.messageHandlers.wa`` and receives them via
  ``window.WA.receive(...)``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

import AppKit
import Foundation
import objc
import WebKit

UI_DIR = Path(__file__).parent / "ui"
SCHEME = "workagent"
_CAPTURE_ID = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(-\d+)?$")
_CAPTURE_FILES = {"screenshot.png": "image/png", "annotated.png": "image/png", "thumb.jpg": "image/jpeg"}
_UI_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
             ".svg": "image/svg+xml", ".png": "image/png"}

TOOLBAR_ITEMS = [
    # identifier, label, SF Symbol, tooltip
    ("home", "Captures", "square.grid.2x2", "All captures"),
    ("cursor", "Cursor", "cursorarrow", "Choose how the WorkAgent cursor looks"),
    ("model", "Model", "cpu", "Choose the model that carries out tasks"),
    ("capture", "Capture", "viewfinder", "Capture the screen (the window hides first)"),
    ("delay", "Capture in 3 seconds", "timer", "Capture in 3 seconds, so you can open a menu first"),
    ("explain", "Explain with Claude", "sparkles", "Ask Claude what every element does (sends the screenshot to Anthropic)"),
    ("settings", "Settings", "gearshape", "Settings"),
]


def _symbol(name: str, desc: str):
    try:
        return AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, desc)
    except Exception:
        return None


class _SchemeHandler(AppKit.NSObject, protocols=[objc.protocolNamed("WKURLSchemeHandler")]):
    def init(self):
        self = objc.super(_SchemeHandler, self).init()
        if self is None:
            return None
        self.captures_dir = Path.home()
        return self

    @objc.python_method
    def _resolve(self, path: str) -> tuple[Path | None, str]:
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] == "ui":
            f = UI_DIR / parts[1]
            if f.suffix in _UI_TYPES and f.parent == UI_DIR:
                return f, _UI_TYPES[f.suffix]
        if len(parts) == 3 and parts[0] == "capture" and _CAPTURE_ID.match(parts[1]) and parts[2] in _CAPTURE_FILES:
            return self.captures_dir / parts[1] / parts[2], _CAPTURE_FILES[parts[2]]
        return None, ""

    def webView_startURLSchemeTask_(self, webview, task):
        url = task.request().URL()
        f, mime = self._resolve(str(url.path() or ""))
        try:
            data = f.read_bytes() if f is not None else None
        except OSError:
            data = None
        if data is None:
            body = b"not found"
            resp = Foundation.NSHTTPURLResponse.alloc().initWithURL_statusCode_HTTPVersion_headerFields_(
                url, 404, "HTTP/1.1", {"Content-Type": "text/plain"}
            )
            task.didReceiveResponse_(resp)
            task.didReceiveData_(Foundation.NSData.dataWithBytes_length_(body, len(body)))
            task.didFinish()
            return
        resp = Foundation.NSHTTPURLResponse.alloc().initWithURL_statusCode_HTTPVersion_headerFields_(
            url, 200, "HTTP/1.1", {"Content-Type": mime, "Content-Length": str(len(data)), "Cache-Control": "no-store"}
        )
        task.didReceiveResponse_(resp)
        task.didReceiveData_(Foundation.NSData.dataWithBytes_length_(data, len(data)))
        task.didFinish()

    def webView_stopURLSchemeTask_(self, webview, task):
        pass


class _MessageHandler(AppKit.NSObject, protocols=[objc.protocolNamed("WKScriptMessageHandler")]):
    def init(self):
        self = objc.super(_MessageHandler, self).init()
        if self is None:
            return None
        self.callback = None
        return self

    def userContentController_didReceiveScriptMessage_(self, controller, message):
        try:
            msg = json.loads(str(message.body()))
        except (TypeError, ValueError):
            return
        if isinstance(msg, dict) and self.callback is not None:
            self.callback(msg)


class _ToolbarDelegate(AppKit.NSObject, protocols=[objc.protocolNamed("NSToolbarDelegate")]):
    def init(self):
        self = objc.super(_ToolbarDelegate, self).init()
        if self is None:
            return None
        self.on_item = None
        self.items = {}
        return self

    def toolbarAllowedItemIdentifiers_(self, toolbar):
        return self._ids()

    def toolbarDefaultItemIdentifiers_(self, toolbar):
        return self._ids()

    @objc.python_method
    def _ids(self):
        return ["home", AppKit.NSToolbarFlexibleSpaceItemIdentifier, "capture", "delay",
                AppKit.NSToolbarSpaceItemIdentifier, "explain", "cursor", "model", "settings"]

    def toolbar_itemForItemIdentifier_willBeInsertedIntoToolbar_(self, toolbar, ident, flag):
        spec = next((t for t in TOOLBAR_ITEMS if t[0] == ident), None)
        if spec is None:
            return None
        _, label, sym, tip = spec
        item = AppKit.NSToolbarItem.alloc().initWithItemIdentifier_(ident)
        item.setLabel_(label)
        item.setPaletteLabel_(label)
        item.setToolTip_(tip)
        img = _symbol(sym, label)
        if img is not None:
            item.setImage_(img)
        if ident in ("capture", "explain"):
            item.setTitle_(label)  # labelled buttons for the main actions; "Explain" sends data off the Mac
        if ident == "home":
            item.setNavigational_(True)  # sits before the title, where a Back button would be
        item.setBordered_(True)
        item.setAutovalidates_(False)
        item.setTarget_(self)
        item.setAction_("itemClicked:")
        self.items[str(ident)] = item
        return item

    def itemClicked_(self, sender):
        if self.on_item is not None:
            self.on_item(str(sender.itemIdentifier()))


class _WindowDelegate(AppKit.NSObject):
    def windowShouldClose_(self, window):
        window.orderOut_(None)
        return False


class WebUI:
    def __init__(self, captures_dir: Path, on_message: Callable[[dict], None], on_toolbar: Callable[[str], None]):
        self.loaded = False
        self._queue: list[str] = []
        self._schemes = _SchemeHandler.alloc().init()
        self._schemes.captures_dir = captures_dir
        self._messages = _MessageHandler.alloc().init()

        def on_msg(msg: dict) -> None:
            if msg.get("type") == "ready":
                self.loaded = True
                for js in self._queue:
                    self._eval(js)
                self._queue.clear()
            on_message(msg)

        self._messages.callback = on_msg
        self._toolbar_delegate = _ToolbarDelegate.alloc().init()
        self._toolbar_delegate.on_item = on_toolbar
        self._window_delegate = _WindowDelegate.alloc().init()
        self.window = None
        self.web = None

    # ------------------------------------------------------------------ window
    def _build(self) -> None:
        screen = AppKit.NSScreen.mainScreen().visibleFrame()
        w, h = min(1500, screen.size.width * 0.86), min(980, screen.size.height * 0.88)
        rect = Foundation.NSMakeRect(screen.origin.x + (screen.size.width - w) / 2,
                                     screen.origin.y + (screen.size.height - h) / 2, w, h)
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
                 | AppKit.NSWindowStyleMaskMiniaturizable | AppKit.NSWindowStyleMaskResizable)
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(rect, style, AppKit.NSBackingStoreBuffered, False)
        win.setTitle_("WorkAgent")
        win.setReleasedWhenClosed_(False)
        win.setMinSize_((760, 480))
        win.setDelegate_(self._window_delegate)
        toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_("WorkAgentToolbar")
        toolbar.setDelegate_(self._toolbar_delegate)
        toolbar.setDisplayMode_(AppKit.NSToolbarDisplayModeIconOnly)
        toolbar.setAllowsUserCustomization_(False)
        win.setToolbar_(toolbar)
        if hasattr(win, "setToolbarStyle_"):
            win.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnified)
        win.setFrameAutosaveName_("WorkAgentWindow")

        config = WebKit.WKWebViewConfiguration.alloc().init()
        config.setURLSchemeHandler_forURLScheme_(self._schemes, SCHEME)
        config.userContentController().addScriptMessageHandler_name_(self._messages, "wa")
        web = WebKit.WKWebView.alloc().initWithFrame_configuration_(win.contentView().bounds(), config)
        web.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        try:
            web.setValue_forKey_(False, "drawsBackground")  # no white flash before the page paints
        except Exception:
            pass
        if hasattr(web, "setInspectable_"):
            web.setInspectable_(True)  # Safari ▸ Develop menu can inspect the viewer
        win.contentView().addSubview_(web)
        url = Foundation.NSURL.URLWithString_(f"{SCHEME}://app/ui/index.html")
        web.loadRequest_(Foundation.NSURLRequest.requestWithURL_(url))
        self.window, self.web = win, web

    def show(self) -> None:
        if self.window is None:
            self._build()
        app = AppKit.NSApp
        if hasattr(app, "activate"):
            app.activate()
        else:  # pragma: no cover - older macOS
            app.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def hide(self) -> None:
        if self.window is not None:
            self.window.orderOut_(None)

    @property
    def visible(self) -> bool:
        return self.window is not None and bool(self.window.isVisible())

    def set_subtitle(self, text: str) -> None:
        if self.window is not None and hasattr(self.window, "setSubtitle_"):
            self.window.setSubtitle_(text)

    def set_item_enabled(self, ident: str, enabled: bool) -> None:
        item = self._toolbar_delegate.items.get(ident)
        if item is not None:
            item.setEnabled_(enabled)

    def set_item_title(self, ident: str, title: str) -> None:
        item = self._toolbar_delegate.items.get(ident)
        if item is not None:
            item.setTitle_(title)

    # ------------------------------------------------------------------ messaging
    def send(self, msg: dict) -> None:
        js = f"window.WA && window.WA.receive({json.dumps(msg, ensure_ascii=False)})"
        if self.window is None:
            self._build()
        if not self.loaded:
            self._queue.append(js)
            return
        self._eval(js)

    def _eval(self, js: str) -> None:
        self.web.evaluateJavaScript_completionHandler_(js, None)


def install_main_menu(on_quit_title: str = "Quit WorkAgent") -> None:
    """A minimal main menu so standard shortcuts (⌘C/⌘V in text fields, ⌘W, ⌘Q) work in the window."""
    menubar = AppKit.NSMenu.alloc().init()

    def submenu(title, items):
        top = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        m = AppKit.NSMenu.alloc().initWithTitle_(title)
        for t, action, key in items:
            if t == "-":
                m.addItem_(AppKit.NSMenuItem.separatorItem())
                continue
            m.addItem_(AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(t, action, key))
        top.setSubmenu_(m)
        menubar.addItem_(top)

    submenu("WorkAgent", [("Hide WorkAgent", "hide:", "h"), ("-", None, ""), (on_quit_title, "terminate:", "q")])
    submenu("Edit", [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"), ("-", None, ""), ("Cut", "cut:", "x"),
                     ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")])
    submenu("Window", [("Close", "performClose:", "w"), ("Minimize", "performMiniaturize:", "m")])
    AppKit.NSApp.setMainMenu_(menubar)
