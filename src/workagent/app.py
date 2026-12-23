"""The background app: menu-bar icon + global hotkey → capture pipeline → WorkAgent window."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from datetime import date, datetime
from pathlib import Path

import AppKit
import objc
from AppKit import NSApp, NSApplication, NSMenu, NSMenuItem, NSStatusBar
from PIL import Image
from PyObjCTools import AppHelper

from . import claude, permissions, render
from .config import Settings, parse_args, read_prefs, write_prefs
from .hotkey import HotKeyError, HotKeyManager, menu_key, pretty_hotkey
from .models import model_choices
from .pipeline import CaptureResult, Pipeline
from .runner import TaskRunner
from .webui import WebUI, install_main_menu


def _symbol(name: str, fallback: str):
    img = None
    try:
        img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, fallback)
    except Exception:
        pass
    if img is not None:
        img.setTemplate_(True)
    return img


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _subtitle(doc: dict, today: date | None = None) -> str:
    """ "65 elements, today at 2:34 AM" """
    n = len(doc.get("elements", []))
    count = "1 element" if n == 1 else f"{n} elements"
    try:
        t = datetime.strptime(doc.get("captured_at", "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return count
    days = ((today or date.today()) - t.date()).days
    day = {0: "today", 1: "yesterday"}.get(days) or t.strftime("%-d %b")
    return f"{count}, {day} at {t.strftime('%-I:%M %p')}"


class Controller(AppKit.NSObject):
    def init(self):
        self = objc.super(Controller, self).init()
        if self is None:
            return None
        self.settings: Settings | None = None
        self.pipeline: Pipeline | None = None
        self.ui: WebUI | None = None
        self.hotkeys: HotKeyManager | None = None
        self.runner: TaskRunner | None = None
        self.task_item = None
        self.item = None
        self.status_line = None
        self.busy = False
        self.last: CaptureResult | None = None
        self.current_doc: dict | None = None
        self.view = "home"  # what the window shows: home, viewer (a capture), cursors or model
        self.explaining: set[str] = set()
        self.models = {"status": "loading", "text": "Loading the detection and icon models…"}
        self.hotkey_error = ""
        self.ax_ok = False
        self.screen_ok = False
        return self

    # ------------------------------------------------------------------ setup
    @objc.python_method
    def setup(self, settings: Settings) -> None:
        self.settings = settings
        self.pipeline = Pipeline(settings)
        self.ui = WebUI(settings.out_dir, self.on_message, self.on_toolbar)
        self.pretty = pretty_hotkey(settings.hotkey)
        self.pretty_task = pretty_hotkey(settings.task_hotkey)
        self._build_status_item()

        self.ax_ok, self.screen_ok = permissions.check_and_report(need_ax=settings.use_ax, need_screen=True, prompt=True)

        self.hotkeys = HotKeyManager()
        try:
            self.hotkeys.register(settings.hotkey, self.trigger)
        except HotKeyError as e:
            self.hotkey_error = f"Could not register {self.pretty}: {e}. Use the menu-bar icon or start with --hotkey."
            _log(f"⚠️  {self.hotkey_error}")
        self.runner = TaskRunner(self.pipeline, settings, self.hotkeys, _log)
        try:
            self.hotkeys.register(settings.task_hotkey, self.task_or_stop)
        except HotKeyError as e:
            problem = f"Could not register {self.pretty_task}: {e}. Use the menu-bar icon or start with --task-hotkey."
            self.hotkey_error = f"{self.hotkey_error} {problem}".strip()
            _log(f"⚠️  {problem}")
        AppHelper.callLater(0.5, self.runner.overlay.prepare)

        t0 = time.monotonic()
        _log("Loading models (the first run downloads ~500 MB of model weights)…")

        def loaded():
            det, icons = self.pipeline.detector, self.pipeline.icons
            problems = [f"{n}: {m.error}" for n, m in (("detectors", det), ("icon classifier", icons)) if m is not None and m.error]
            if problems:
                text = "Some models failed to load (" + "; ".join(problems) + "). Accessibility still works."
                status = "error"
            else:
                dev = det.device if det is not None else (icons.device if icons is not None else "cpu")
                where = "the Apple GPU" if dev == "mps" else dev
                text = f"Models ready on {where} ({time.monotonic() - t0:.0f} s)."
                status = "ready"
            _log(text + f" Press {self.pretty} to capture.")
            AppHelper.callAfter(self._models_loaded, status, text)

        self.pipeline.start_loading(on_done=loaded)
        if settings.capture_now:
            AppHelper.callLater(1.0, self.trigger)

    @objc.python_method
    def _models_loaded(self, status: str, text: str) -> None:
        self.models = {"status": status, "text": text}
        self._set_status("Ready" if status == "ready" else "Ready (some models missing)")
        self.push_state()

    @objc.python_method
    def _build_status_item(self) -> None:
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        self._set_icon(busy=False)
        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def add(title, action, key=""):
            mi = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
            if action:
                mi.setTarget_(self)
            else:
                mi.setEnabled_(False)
            menu.addItem_(mi)
            return mi

        key, modifiers = menu_key(self.settings.task_hotkey)
        self.task_item = add("Give WorkAgent a Task…", "giveTask:", key)
        self.task_item.setKeyEquivalentModifierMask_(modifiers)
        add("Choose Cursor…", "chooseCursor:")
        add("Choose Model…", "chooseModel:")
        menu.addItem_(NSMenuItem.separatorItem())
        key, modifiers = menu_key(self.settings.hotkey)
        add("Capture Screen", "captureNow:", key).setKeyEquivalentModifierMask_(modifiers)
        add("Capture in 3 Seconds", "captureDelayed:")
        menu.addItem_(NSMenuItem.separatorItem())
        add("Open WorkAgent", "openWindow:")
        add("Open Captures Folder", "openFolder:")
        menu.addItem_(NSMenuItem.separatorItem())
        self.status_line = add("Loading models…", None)
        menu.addItem_(NSMenuItem.separatorItem())
        add("Quit WorkAgent", "quit:", "q")
        self.item.setMenu_(menu)

    @objc.python_method
    def _set_icon(self, busy: bool) -> None:
        button = self.item.button()
        img = _symbol("hourglass" if busy else "viewfinder", "WorkAgent")
        if img is not None:
            button.setImage_(img)
            button.setTitle_("")
        else:
            button.setTitle_("⏳" if busy else "◎")
        button.setToolTip_("WorkAgent – working…" if busy else f"WorkAgent – {self.pretty_task} to give it a task")

    @objc.python_method
    def _set_status(self, text: str) -> None:
        if self.status_line is not None:
            self.status_line.setTitle_(text)

    # ------------------------------------------------------------------ state for the window
    @objc.python_method
    def push_state(self) -> None:
        self.ax_ok = permissions.accessibility_trusted(False)
        self.screen_ok = permissions.screen_recording_granted(False)
        self.ui.send(
            {
                "type": "state",
                "hotkey": self.pretty,
                "taskHotkey": self.pretty_task,
                "cursor": read_prefs().get("cursor", ""),
                "ax": self.ax_ok,
                "screen": self.screen_ok,
                "models": self.models,
                "hotkeyError": self.hotkey_error,
                "credentials": claude.credential_source(),
                "recents": render.list_captures(self.settings.out_dir),
            }
        )

    # ------------------------------------------------------------------ menu actions
    def captureNow_(self, sender):
        self.trigger()

    def captureDelayed_(self, sender):
        self.trigger(delay=3.0)

    def giveTask_(self, sender):
        self.task_or_stop()

    def chooseCursor_(self, sender):
        self.ui.show()
        self.push_state()
        self._show_page("cursors")

    def chooseModel_(self, sender):
        self.ui.show()
        self.push_state()
        self._show_page("model")

    def openWindow_(self, sender):
        self.open_window()

    def openFolder_(self, sender):
        self._open_folder()

    def quit_(self, sender):
        if self.hotkeys is not None:
            self.hotkeys.unregister_all()
        NSApp.terminate_(None)

    @objc.python_method
    def _open_folder(self) -> None:
        self.settings.out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["/usr/bin/open", str(self.settings.out_dir)], check=False)

    @objc.python_method
    def open_window(self) -> None:
        self.ui.show()
        self.push_state()
        if self.current_doc is None:
            self._show_home()
        self._sync_toolbar()

    @objc.python_method
    def _show_home(self) -> None:
        self.view = "home"
        self.ui.send({"type": "view", "name": "home"})
        self.ui.set_subtitle("")
        self._sync_toolbar()

    @objc.python_method
    def _show_page(self, name: str) -> None:
        """cursors or model"""
        self.view = name
        self.ui.send({"type": "view", "name": name})
        self.ui.set_subtitle("")
        self._sync_toolbar()

    @objc.python_method
    def _sync_toolbar(self) -> None:
        """Captures only leads somewhere from a capture; Explain needs one that isn't being explained already."""
        busy = self.current_doc is not None and self.current_doc["id"] in self.explaining
        viewing = self.view == "viewer"
        self.ui.set_item_enabled("home", self.view != "home")
        self.ui.set_item_enabled("explain", viewing and not busy)
        self.ui.set_item_title("explain", "Explaining…" if busy and viewing else "Explain with Claude")

    # ------------------------------------------------------------------ toolbar & page messages
    @objc.python_method
    def on_toolbar(self, ident: str) -> None:
        if ident == "home":
            self.push_state()
            self._show_home()
        elif ident == "capture":
            self.trigger()
        elif ident == "delay":
            self.trigger(delay=3.0)
        elif ident == "explain":
            if self.current_doc is not None:
                self.explain(self.current_doc["id"])
        elif ident == "cursor":
            self.push_state()
            self._show_page("cursors")
        elif ident == "model":
            self._show_page("model")
        elif ident == "settings":
            self.push_state()
            self.ui.send({"type": "settings"})

    @objc.python_method
    def on_message(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "ready":
            self.push_state()
            if self.view in ("cursors", "model"):
                self._show_page(self.view)
            elif self.current_doc is not None:
                self._show_doc(self.current_doc)
            else:
                self._show_home()
        elif t == "capture":
            self.trigger()
        elif t == "captureDelayed":
            self.trigger(delay=3.0)
        elif t == "cursor":
            self.set_cursor(str(msg.get("id", "")))
        elif t == "taskModels":
            self.send_task_models()
        elif t == "taskModel":
            self.set_task_model(str(msg.get("name", "")))
        elif t == "giveTask":
            self.task_or_stop()
        elif t == "recents":
            self.push_state()
        elif t == "loadCapture":
            self.load_capture(str(msg.get("id", "")))
        elif t == "copy":
            text = str(msg.get("text", ""))
            pb = AppKit.NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
            what = msg.get("what", "")
            self.ui.send({"type": "toast", "text": f"Copied {text}" if what == "coordinates" else f"Copied {what}"})
        elif t == "openFolder":
            self._open_folder()
        elif t == "openPane":
            permissions.open_settings_pane(str(msg.get("pane", "")))
        elif t == "saveKey":
            ok = claude.save_key(str(msg.get("key", "")))
            self.push_state()
            self.ui.send({"type": "toast", "text": "API key saved to your Keychain" if ok else "Couldn't save the key to the Keychain"})
        elif t == "removeKey":
            claude.save_key("")
            self.push_state()
            self.ui.send({"type": "toast", "text": "API key removed"})
        elif t == "close":
            self.ui.hide()

    # ------------------------------------------------------------------ computer use
    @objc.python_method
    def task_or_stop(self) -> None:
        """Main thread: call the cursor and ask what to do. Pressed again it goes away; while a task runs, stop it."""
        if self.runner.running:
            self.runner.stop()
            return
        if self.runner.overlay.asking:
            self.runner.overlay.dismiss()
            return
        if self.busy:
            AppKit.NSBeep()
            return
        self.busy = True  # no captures meanwhile
        self.ui.hide()
        delay = 0.0
        if NSApp.isActive():
            NSApp.hide_(None)  # the app behind our window comes back to the front: the task starts there
            delay = 0.2
        AppHelper.callLater(delay, lambda: self.runner.ask(self._start_task, self._not_asked))

    @objc.python_method
    def _not_asked(self) -> None:
        self.busy = False

    @objc.python_method
    def _start_task(self, request: str) -> None:
        self._set_icon(busy=True)
        self.task_item.setTitle_("Stop the Task")
        self._set_status(f"Working on: {request[:50]}")
        _log(f"Task: {request}")
        self.runner.start(request, self._task_done)

    @objc.python_method
    def set_cursor(self, name: str) -> None:
        """Chosen in the window: use it from now on, also after a restart."""
        try:
            write_prefs(cursor=name)
        except OSError as e:
            self.ui.send({"type": "toast", "text": f"Couldn't save your choice: {e}"})
        self.runner.overlay.set_design(name)
        self.push_state()

    @objc.python_method
    def send_task_models(self) -> None:
        """Tell the window which models Ollama has. Ollama can take a moment, so it is asked on another thread."""
        def work():
            found = model_choices()
            AppHelper.callAfter(lambda: self.ui.send({"type": "taskModels", "chosen": self.settings.model, **found}))

        threading.Thread(target=work, name="task-models", daemon=True).start()

    @objc.python_method
    def set_task_model(self, name: str) -> None:
        """Chosen in the window ("" = automatic): the next task uses it, also after a restart."""
        self.settings.model = name
        try:
            write_prefs(model=name)
        except OSError as e:
            self.ui.send({"type": "toast", "text": f"Couldn't save your choice: {e}"})

    @objc.python_method
    def _task_done(self, out) -> None:
        self.busy = False
        self._set_icon(busy=False)
        self.task_item.setTitle_("Give WorkAgent a Task…")
        self._set_status(f"Task {'done' if out.ok else 'not finished'}: {out.summary[:60]}")
        _log(f"{'✅' if out.ok else '⚠️ '} {out.summary} ({out.steps} steps, {out.seconds:.0f} s)")

    # ------------------------------------------------------------------ capture flow
    @objc.python_method
    def trigger(self, delay: float = 0.0) -> None:
        """Called on the main thread by the hotkey, the menu, the toolbar or the page."""
        if self.busy:
            AppKit.NSBeep()
            return
        self.busy = True
        self._set_icon(busy=True)
        if delay:
            _log(f"Capturing in {delay:.0f} seconds…")
        self.ui.hide()  # never photograph our own window
        if NSApp.isActive():
            NSApp.hide_(None)  # hand focus back to the app being captured
        AppHelper.callLater(max(0.25, delay), self._start_worker)

    @objc.python_method
    def _start_worker(self) -> None:
        threading.Thread(target=self._work, name="capture", daemon=True).start()

    @objc.python_method
    def _work(self) -> None:
        try:
            with objc.autorelease_pool():
                res = self.pipeline.capture()
                doc = self.pipeline.document(res)
            AppHelper.callAfter(self._done, res, doc, None)
        except Exception as e:
            traceback.print_exc()
            AppHelper.callAfter(self._done, None, None, e)

    @objc.python_method
    def _done(self, res: CaptureResult | None, doc: dict | None, err: Exception | None) -> None:
        self.busy = False
        self._set_icon(busy=False)
        if err is not None or res is None:
            AppKit.NSBeep()
            _log(f"❌ Capture failed: {err}")
            self._set_status(f"Last capture failed: {str(err)[:50]}")
            self.ui.show()
            self.ui.send({"type": "toast", "text": f"Capture failed: {err}"})
            return
        self.last = res
        n_ax, n_vis = res.counts
        t = res.timings
        _log(
            f"Found {len(res.elements)} elements ({n_ax} accessibility, {n_vis} vision) in {t.get('total', 0):.2f}s "
            f"[screenshot {t.get('screenshot', 0):.2f}s · AX {t.get('accessibility', 0):.2f}s · "
            f"vision {t.get('vision', 0):.2f}s · OCR {t.get('ocr', 0):.2f}s · icons {t.get('icons', 0):.2f}s]"
        )
        for note in res.notes:
            _log(f"   note: {note}")
        self._set_status(f"Last: {len(res.elements)} elements at {time.strftime('%H:%M:%S')}")
        self.current_doc = doc
        self.ui.show()
        self._show_doc(doc)

        def save():
            try:
                with objc.autorelease_pool():
                    self.pipeline.save(res, doc)
                _log(f"Saved {res.folder}")
            except Exception:
                traceback.print_exc()

        threading.Thread(target=save, name="save", daemon=True).start()

    @objc.python_method
    def _show_doc(self, doc: dict) -> None:
        folder = self.settings.out_dir / doc["id"]
        cl = None
        try:
            if (folder / "claude.json").exists():
                cl = json.loads((folder / "claude.json").read_text())
        except (OSError, ValueError):
            cl = None
        self.view = "viewer"
        self.ui.send({"type": "capture", "doc": doc, "claude": cl, "explaining": doc["id"] in self.explaining})
        self.ui.set_subtitle(_subtitle(doc))
        self._sync_toolbar()

    @objc.python_method
    def load_capture(self, cid: str) -> None:
        folder = self.settings.out_dir / cid
        if "/" in cid or not (folder / "elements.json").exists():
            self.ui.send({"type": "toast", "text": "That capture is no longer on disk"})
            self.push_state()
            return
        try:
            doc = json.loads((folder / "elements.json").read_text())
        except (OSError, ValueError) as e:
            self.ui.send({"type": "toast", "text": f"Couldn't read that capture: {e}"})
            return
        doc["id"] = cid
        for e in doc.get("elements", []):  # captures from before elements had a category
            e.setdefault("category", render.category_of(e.get("kind", ""), e.get("source", "")))
        if "image_size" not in doc:
            try:
                with Image.open(folder / "screenshot.png") as im:
                    doc["image_size"] = list(im.size)
            except OSError:
                pass
        self.current_doc = doc
        self._show_doc(doc)

    # ------------------------------------------------------------------ Claude
    @objc.python_method
    def explain(self, cid: str) -> None:
        if cid in self.explaining:
            return
        if not claude.credential_source():
            self.push_state()
            self.ui.send({"type": "settings", "focus": "claude"})
            return
        doc = self.current_doc
        if doc is None or doc.get("id") != cid:
            return
        self.explaining.add(cid)
        self._sync_toolbar()
        self.ui.send({"type": "claude", "status": "working", "id": cid})
        folder = self.settings.out_dir / cid
        last = self.last if self.last is not None and self.last.capture_id == cid else None

        def work():
            try:
                with objc.autorelease_pool():
                    ann_path = folder / "annotated.png"
                    if last is not None:
                        annotated = render.annotate(Image.open(last.screenshot_path), last.elements, last.display)
                    elif ann_path.exists():
                        annotated = Image.open(ann_path)
                    else:
                        raise FileNotFoundError("the annotated screenshot is missing")
                    res = claude.explain(annotated, doc["elements"])
            except Exception as e:
                traceback.print_exc()
                res = claude.Explanation(error=f"{type(e).__name__}: {e}")
            AppHelper.callAfter(self._explained, cid, res)

        _log("Asking Claude to explain the capture (sends the annotated screenshot and element list to Anthropic)…")
        threading.Thread(target=work, name="claude", daemon=True).start()

    @objc.python_method
    def _explained(self, cid: str, res: claude.Explanation) -> None:
        self.explaining.discard(cid)
        self._sync_toolbar()
        if res.error:
            _log(f"Claude: {res.error}")
            self.ui.send({"type": "claude", "status": "error", "id": cid, "error": res.error})
            return
        result = {
            "summary": res.summary,
            "actions": {str(k): list(v) for k, v in res.actions.items()},
            "model": res.model,
            "seconds": round(res.seconds, 1),
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
        }
        try:
            (self.settings.out_dir / cid / "claude.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
        except OSError:
            pass
        _log(f"Claude described {len(res.actions)} elements in {res.seconds:.1f}s ({res.input_tokens} in / {res.output_tokens} out tokens)")
        self.ui.send({"type": "claude", "status": "done", "id": cid, "result": result})


# ---------------------------------------------------------------------- entry points


def _run_loop() -> None:
    """Run the app until it quits. Ctrl-C in the terminal ends it at once, whatever it is doing: PyObjC's own
    handler (installInterrupt) leaves the loop running with every timer and callback dead."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    AppHelper.runEventLoop(installInterrupt=False)


def _run_image_mode(settings: Settings) -> None:
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    install_main_menu()
    pipeline = Pipeline(settings)
    _log("Loading models…")
    done = threading.Event()
    pipeline.start_loading(on_done=done.set)
    done.wait()
    res = pipeline.analyze_image(settings.image)
    doc = pipeline.document(res)
    pipeline.save(res, doc)
    _log(f"Found {len(res.elements)} elements in {settings.image}. Saved {res.folder}")

    def on_message(msg):
        if msg.get("type") == "ready":
            ui.send({"type": "capture", "doc": doc, "claude": None})
        elif msg.get("type") == "copy":
            pb = AppKit.NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setString_forType_(str(msg.get("text", "")), AppKit.NSPasteboardTypeString)
            ui.send({"type": "toast", "text": "Copied"})
        elif msg.get("type") == "close":
            NSApp.terminate_(None)

    ui = WebUI(settings.out_dir, on_message, lambda ident: None)
    ui.show()
    ui.set_subtitle(_subtitle(doc))
    for ident in ("home", "cursor", "model", "capture", "delay", "explain", "settings"):  # nothing behind them in this mode
        ui.set_item_enabled(ident, False)
    _run_loop()


def _run_task_mode(settings: Settings) -> None:
    """--do: carry out one request, then exit (0 = done, 1 = not finished)."""
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    install_main_menu()
    ax_ok, _ = permissions.check_and_report(need_ax=True, need_screen=False, prompt=True)
    if not ax_ok:
        sys.exit(1)
    settings.use_icons = False  # the model sees the icons itself; the memory is better spent on the model
    pipeline = Pipeline(settings)
    runner = TaskRunner(pipeline, settings, HotKeyManager(), _log)

    def done(out):
        _log(f"{'✅' if out.ok else '⚠️ '} {out.summary} ({out.steps} steps, {out.seconds:.0f} s)")
        if out.folder:
            _log(f"What it saw and did: {out.folder}")

        def leave():
            sys.stdout.flush()
            os._exit(0 if out.ok else 1)

        AppHelper.callLater(3.0, leave)

    runner.warm_up()  # the detection models load only if an app needs them: the memory helps the language model
    AppHelper.callAfter(runner.start, settings.task, done)
    _run_loop()


def main(argv: list[str] | None = None) -> None:
    settings = parse_args(argv)
    if sys.platform != "darwin":
        sys.exit("workagent only runs on macOS")
    settings.model = settings.model or str(read_prefs().get("model") or "")
    if settings.image is not None:
        _run_image_mode(settings)
        return
    if settings.task:
        _run_task_mode(settings)
        return

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)  # no Dock icon
    install_main_menu()
    controller = Controller.alloc().init()
    controller.setup(settings)
    _log(
        f"WorkAgent is running in the background.\n"
        f"   • Press {controller.pretty_task} to call the cursor and give it a task; {pretty_hotkey(settings.stop_hotkey)} stops it.\n"
        f"   • Press {controller.pretty} to capture the display under the mouse.\n"
        f"   • Or use the viewfinder icon in the menu bar (give a task, choose a cursor, capture, open WorkAgent, quit).\n"
        f"   • Captures are saved to {settings.out_dir}\n"
        f"   • Ctrl-C here to quit."
    )
    _run_loop()
