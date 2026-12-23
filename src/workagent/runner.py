"""Runs an agent task inside the app: worker thread, cursor overlay, stop shortcut, and the questions to the user."""

from __future__ import annotations

import threading
import time
import traceback
from typing import Callable

import AppKit
import Foundation
import objc
from PyObjCTools import AppHelper

from . import control
from .agent import CONTEXT, Agent, Outcome
from .config import Settings
from .control import Mac
from .hotkey import HotKeyError, HotKeyManager, pretty_hotkey
from .models import choose_model
from .overlay import CursorOverlay
from .pipeline import Pipeline
from .screen import display_under_mouse


def _dialog(title: str, text: str, buttons: list[str], field: bool = False, placeholder: str = "") -> tuple[int, str]:
    """A modal dialog on the main thread; focus goes back to the app that was in front. → (button index, text)"""
    previous = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(text)
    for b in buttons:
        alert.addButtonWithTitle_(b)
    entry = None
    if field:
        entry = AppKit.NSTextField.alloc().initWithFrame_(Foundation.NSMakeRect(0, 0, 360, 24))
        entry.setPlaceholderString_(placeholder)
        alert.setAccessoryView_(entry)
        alert.window().setInitialFirstResponder_(entry)
    alert.window().setLevel_(AppKit.NSModalPanelWindowLevel)
    AppKit.NSApp.activateIgnoringOtherApps_(True)
    index = int(alert.runModal()) - int(AppKit.NSAlertFirstButtonReturn)
    alert.window().orderOut_(None)
    if previous is not None and previous.processIdentifier() != AppKit.NSRunningApplication.currentApplication().processIdentifier():
        if hasattr(AppKit.NSApp, "yieldActivationToApplication_"):
            AppKit.NSApp.yieldActivationToApplication_(previous)
        previous.activateWithOptions_(0)
    return index, str(entry.stringValue()) if entry is not None else ""


class TaskRunner:
    def __init__(self, pipeline: Pipeline, settings: Settings, hotkeys: HotKeyManager, log: Callable[[str], None]):
        self.pipeline, self.s, self.hotkeys, self.log = pipeline, settings, hotkeys, log
        self.overlay = CursorOverlay()
        self.agent: Agent | None = None
        self._stop_id: int | None = None

    @property
    def running(self) -> bool:
        return self.agent is not None

    def ask(self, on_request: Callable[[str], None], on_cancel: Callable[[], None]) -> None:
        """Main thread. The cursor appears as a chat, on the display the mouse is on, and asks what to do."""
        self.overlay.ask(display_under_mouse(), on_request, on_cancel)

    def start(self, request: str, on_done: Callable[[Outcome], None]) -> None:
        """Main thread. ``on_done`` is called on the main thread."""
        hint = ""
        try:
            self._stop_id = self.hotkeys.register(self.s.stop_hotkey, self.stop)
            hint = f"{pretty_hotkey(self.s.stop_hotkey)} to stop"
        except HotKeyError as e:
            self.log(f"⚠️  No stop shortcut: {e}")
        self.agent = Agent(
            Mac(self.s.web_mode), self.overlay, self._confirm, self._ask, self.s.out_dir, self.log, self.pipeline,
            max_steps=self.s.max_steps, stop_hint=hint,
        )
        threading.Thread(target=self._work, args=(self.agent, request, on_done), name="agent", daemon=True).start()

    def warm_up(self) -> None:
        """Load the model in the background, with the context size the agent uses, so the first step doesn't wait."""
        def work():
            try:
                import ollama

                ollama.generate(model=choose_model(self.s.model)[0], options={"num_ctx": CONTEXT}, keep_alive="15m")
            except Exception:
                pass  # start() reports what is wrong

        threading.Thread(target=work, name="warm-up", daemon=True).start()

    def stop(self) -> None:
        if self.agent is not None:
            self.log("Stopping…")
            self.agent.stop()
            self.overlay.needs("Stopping")  # at once, even if the step under way needs a moment to end
            if AppKit.NSApp.modalWindow() is not None:
                AppKit.NSApp.abortModal()  # a question to the user is open: it no longer matters

    def _work(self, agent: Agent, request: str, on_done) -> None:
        try:
            with objc.autorelease_pool():
                if not control.can_post_events():
                    raise RuntimeError("Accessibility permission is needed to click and type.")
                agent.model, caps = choose_model(self.s.model)
                agent.sees, agent.can_think = "vision" in caps, "thinking" in caps
                self.log(f"Using {agent.model}" + ("" if agent.sees else " (it can't see images; it gets the element list only)"))
                asked_on = self.overlay.display if self.overlay.visible else None  # stay on the display it was called on
                out = agent.run(request, asked_on or display_under_mouse())
        except Exception as e:
            traceback.print_exc()
            out = Outcome(False, str(e))
        AppHelper.callAfter(self._finished, out, on_done)

    def _finished(self, out: Outcome, on_done) -> None:
        stopped = self.agent is not None and self.agent.stopped
        self.agent = None
        if self._stop_id is not None:
            self.hotkeys.unregister(self._stop_id)
            self._stop_id = None
        self.overlay.hide(after=0.6 if stopped else 4.0)  # a result needs time to be read
        on_done(out)

    # ------------------------------------------------------------------ questions (called on the worker thread)
    def _on_main(self, fn):
        done, box = threading.Event(), []

        def run():
            try:
                box.append(fn())
            finally:
                done.set()

        AppHelper.callAfter(run)
        done.wait()
        time.sleep(0.2)
        return box[0] if box else None

    def _confirm(self, what: str, why: str) -> bool:
        # "Don't Allow" is the default button, so a stray Return never approves anything.
        res = self._on_main(lambda: _dialog(f"{what}?", f"WorkAgent is asking first because {why}.", ["Don’t Allow", "Allow"]))
        return res is not None and res[0] == 1

    def _ask(self, question: str) -> str:
        res = self._on_main(lambda: _dialog("WorkAgent needs you", question, ["Continue", "Stop"], field=True, placeholder="Your answer"))
        if res is None or res[0] == 1:
            self.stop()
            return ""
        return res[1] or "Done, continue."
