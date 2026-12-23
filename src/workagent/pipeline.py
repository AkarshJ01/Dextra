"""Capture → detect → merge → save."""

from __future__ import annotations

import os
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import objc
from PIL import Image

from . import accessibility, render
from .actions import infer_all
from .config import Settings
from .elements import Display, Element
from .icons import NEGATIVE_CLASSES, IconClassifier
from .merge import merge
from .screen import capture_display, display_under_mouse, main_display, onscreen_windows
from .vision import UIDetector, recognize_text, warm_up_ocr


@dataclass
class CaptureResult:
    display: Display
    screenshot_path: Path
    image_size: tuple[int, int]
    elements: list[Element]
    folder: Path
    timings: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    annotated_path: Path | None = None
    json_path: Path | None = None
    created: float = field(default_factory=time.time)

    @property
    def counts(self) -> tuple[int, int]:
        ax = sum(1 for e in self.elements if e.source == "ax")
        return ax, len(self.elements) - ax

    @property
    def capture_id(self) -> str:
        return self.folder.name


def refine_kinds(elements: list[Element]) -> None:
    """Use the image classification to name vision-only element types better."""
    for e in elements:
        if e.source != "vision" or not e.icon:
            continue
        if e.icon == "app_icon":
            e.kind = "app icon"
        elif e.icon == "file_icon":
            e.kind = "file icon"
        elif e.icon == "dot":
            e.kind = "colour dot"
        elif e.icon not in NEGATIVE_CLASSES and e.kind in ("element", "icon", "button", "clickable image"):
            e.kind = "icon button"


class Pipeline:
    def __init__(self, settings: Settings):
        self.s = settings
        self.detector = None
        self.icons = IconClassifier(settings.device) if settings.use_icons else None
        if settings.use_vision:
            md = main_display()
            warmup = (int(md.w * md.scale), int(md.h * md.scale))
            self.detector = UIDetector(settings.models, settings.imgsz, settings.device, warmup)

    # ------------------------------------------------------------------ models
    def start_loading(self, on_done=None) -> None:
        def work():
            if self.s.use_ocr:
                with objc.autorelease_pool():
                    warm_up_ocr()
            if self.detector is not None:
                self.detector.load()
            if self.icons is not None:
                self.icons.load()
            if on_done:
                on_done()

        threading.Thread(target=work, name="model-loader", daemon=True).start()

    # ------------------------------------------------------------------ live capture
    def capture(self, display: Display | None = None, folder: Path | None = None) -> CaptureResult:
        """Capture one display (default: the one under the mouse) into ``folder`` (default: a new capture folder)."""
        t0 = time.monotonic()
        timings: dict[str, float] = {}
        notes: list[str] = []
        display = display or display_under_mouse()
        folder = folder or render.new_capture_dir(self.s.out_dir)
        shot_path = folder / "screenshot.png"
        windows = [w for w in onscreen_windows() if w.pid != os.getpid()]  # not our own cursor overlay

        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="pipeline") as pool:
            ax_future = None
            if self.s.use_ax:
                ax_future = pool.submit(self._ax_scan, display, windows)
            t = time.monotonic()
            capture_display(display, shot_path)
            timings["screenshot"] = time.monotonic() - t
            image = Image.open(shot_path).convert("RGB")
            display.scale = image.width / display.w  # exact pixels-per-point of this capture
            dets, texts = self._vision_and_ocr(pool, image, shot_path, timings, notes)
            ax_elems, ax_passive = [], []
            if ax_future is not None:
                ax = ax_future.result()
                timings["accessibility"] = ax.seconds
                if ax.error:
                    notes.append(f"accessibility: {ax.error}")
                if ax.truncated:
                    notes.append("accessibility scan hit its time budget (some elements may be vision-only)")
                ax_elems, ax_passive = ax.elements, ax.passive

        t = time.monotonic()
        elements = merge(display, ax_elems, ax_passive, dets, texts, windows)
        timings["merge"] = time.monotonic() - t
        self._understand(image, elements, display, timings, notes)
        timings["total"] = time.monotonic() - t0
        return CaptureResult(display, shot_path, image.size, elements, folder, timings, notes)

    def _understand(self, image, elements, display, timings, notes) -> None:
        """Image-classify icon-like elements, then infer what clicking each element does."""
        t = time.monotonic()
        if self.icons is not None and self.icons.ready.is_set() and self.icons.error is None:
            try:
                self.icons.classify(image, elements, display)
            except Exception as e:
                traceback.print_exc()
                notes.append(f"icon classification failed: {e}")
        elif self.icons is not None and not self.icons.ready.is_set():
            notes.append("icon classifier still loading – icons were not classified this time")
        timings["icons"] = time.monotonic() - t
        t = time.monotonic()
        refine_kinds(elements)
        infer_all(elements)
        timings["actions"] = time.monotonic() - t

    def _ax_scan(self, display: Display, windows) -> accessibility.AXResult:
        with objc.autorelease_pool():
            return accessibility.scan(display, windows, self.s.ax_time_budget, self.s.web_mode)

    def _vision_and_ocr(self, pool, image, path, timings, notes):
        def timed(name, fn, *args):
            t = time.monotonic()
            try:
                return fn(*args)
            except Exception as e:
                traceback.print_exc()
                notes.append(f"{name} failed: {e}")
                return []
            finally:
                timings[name] = time.monotonic() - t

        vis_f = pool.submit(timed, "vision", self.detector.detect, image) if self.detector else None
        ocr_f = pool.submit(timed, "ocr", recognize_text, path, image.size) if self.s.use_ocr else None
        dets = vis_f.result() if vis_f else []
        texts = ocr_f.result() if ocr_f else []
        return dets, texts

    # ------------------------------------------------------------------ offline image
    def analyze_image(self, path: Path) -> CaptureResult:
        t0 = time.monotonic()
        timings: dict[str, float] = {}
        notes = ["analyzed an image file: accessibility data unavailable; coordinates assume the image is the main display"]
        image = Image.open(path).convert("RGB")
        md = main_display()
        scale = self.s.image_scale or md.scale
        display = Display(md.display_id, 0.0, 0.0, image.width / scale, image.height / scale, scale, md.name)
        folder = render.new_capture_dir(self.s.out_dir)
        shot_path = folder / "screenshot.png"
        image.save(shot_path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            dets, texts = self._vision_and_ocr(pool, image, shot_path, timings, notes)
        elements = merge(display, [], [], dets, texts)
        self._understand(image, elements, display, timings, notes)
        timings["total"] = time.monotonic() - t0
        return CaptureResult(display, shot_path, image.size, elements, folder, timings, notes)

    # ------------------------------------------------------------------ persistence
    def document(self, res: CaptureResult) -> dict:
        res.annotated_path = res.folder / "annotated.png"
        res.json_path = res.folder / "elements.json"
        return render.capture_doc(
            res.elements,
            res.display,
            {
                "id": res.capture_id,
                "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(res.created)),
                "screenshot": str(res.screenshot_path),
                "annotated": str(res.annotated_path),
                "image_size": list(res.image_size),
                "timings_seconds": {k: round(v, 3) for k, v in res.timings.items()},
                "notes": res.notes,
            },
        )

    def save(self, res: CaptureResult, doc: dict | None = None) -> None:
        image = Image.open(res.screenshot_path)
        annotated = render.annotate(image, res.elements, res.display)
        res.annotated_path = res.folder / "annotated.png"
        annotated.save(res.annotated_path, compress_level=3)
        render.write_thumbnail(image, res.folder / "thumb.jpg")
        render.write_json(res.folder / "elements.json", doc or self.document(res))
        res.json_path = res.folder / "elements.json"
        render.prune_captures(self.s.out_dir, self.s.keep)
