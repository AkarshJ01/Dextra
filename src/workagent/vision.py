"""Vision-based detection: an ensemble of two YOLO UI-element detectors, plus Apple Vision OCR.

Detectors (downloaded from Hugging Face on first run, ~90 MB total):

* **OmniParser v2** ``icon_detect`` (Microsoft) — YOLOv8 fine-tuned to find
  *interactable* regions in screenshots. Very good on web-style UIs.
* **MacPaw Screen2AX** ``yolov11l-ui-elements-detection`` — YOLO11 trained on
  macOS app screenshots; classes AXButton / AXLink / AXTextArea / AXImage /
  AXDisclosureTriangle. Better at native macOS controls.

A box that both models agree on is kept even at low confidence; a box only one
model sees must clear that model's own (higher) threshold.
"""

from __future__ import annotations

import os

os.environ.setdefault("YOLO_OFFLINE", "1")  # no ultralytics telemetry / online checks
os.environ.setdefault("YOLO_VERBOSE", "False")
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from .elements import Box, area, covered_fraction, iou

MODEL_SPECS = {
    "omniparser": {
        "repo": "microsoft/OmniParser-v2.0",
        "file": "icon_detect/model.pt",
        "threshold": 0.25,  # needed when the other model does not agree
        "name": "OmniParser v2 icon_detect",
    },
    "macpaw": {
        "repo": "macpaw-research/yolov11l-ui-elements-detection",
        "file": "ui-elements-detection.pt",
        "threshold": 0.45,
        "name": "MacPaw Screen2AX YOLO11",
    },
}
RAW_CONF = 0.05  # what we ask each model for; the ensemble decides what survives
AGREE_IOU = 0.5
AGREE_MIN = 0.10

MACPAW_KINDS = {
    "AXButton": "button",
    "AXDisclosureTriangle": "disclosure triangle",
    "AXImage": "icon",
    "AXLink": "link",
    "AXTextArea": "text field",
}


@dataclass
class Detection:
    box: Box  # image pixels
    score: float
    kind: str
    model: str


@dataclass
class TextBox:
    box: Box  # image pixels
    text: str
    confidence: float


def pick_device(pref: str = "auto") -> str:
    if pref != "auto":
        return pref
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


class UIDetector:
    def __init__(
        self,
        models: tuple[str, ...] = ("omniparser", "macpaw"),
        imgsz: int = 1280,
        device: str = "auto",
        warmup_size: tuple[int, int] = (1440, 900),
    ):
        self.model_names = [m for m in models if m in MODEL_SPECS]
        self.warmup_size = warmup_size
        self.imgsz = imgsz
        self.device_pref = device
        self.device = "cpu"
        self._models: dict[str, object] = {}
        self._lock = threading.Lock()
        self.ready = threading.Event()
        self.error: Exception | None = None
        self.load_seconds = 0.0

    def load(self) -> None:
        """Download (first run only) and load the models, then warm them up. Safe to call from a thread."""
        t0 = time.monotonic()
        try:
            from huggingface_hub import hf_hub_download
            from ultralytics import YOLO

            self.device = pick_device(self.device_pref)
            for name in self.model_names:
                spec = MODEL_SPECS[name]
                path = hf_hub_download(repo_id=spec["repo"], filename=spec["file"])
                self._models[name] = YOLO(path)
            # The first inference at a given input shape compiles GPU kernels (~seconds), so warm up
            # with the real screen's aspect ratio.
            # It must contain button-like shapes: the first inference that yields boxes also compiles
            # the NMS/post-processing kernels.
            dummy = _warmup_image(*self.warmup_size)
            for m in self._models.values():
                m.predict(dummy, imgsz=self.imgsz, conf=RAW_CONF, iou=0.5, device=self.device, verbose=False)
        except Exception as e:
            self.error = e
        finally:
            self.load_seconds = time.monotonic() - t0
            self.ready.set()

    def _predict(self, name: str, image: Image.Image) -> list[Detection]:
        model = self._models[name]
        r = model.predict(image, imgsz=self.imgsz, conf=RAW_CONF, iou=0.5, device=self.device, verbose=False)[0]
        if r.boxes is None or len(r.boxes) == 0:
            return []
        xyxy = r.boxes.xyxy.cpu().numpy().tolist()
        conf = r.boxes.conf.cpu().numpy().tolist()
        cls = r.boxes.cls.cpu().numpy().astype(int).tolist()
        names = model.names
        out = []
        for b, c, k in zip(xyxy, conf, cls):
            raw = str(names.get(k, k)) if isinstance(names, dict) else str(names[k])
            kind = MACPAW_KINDS.get(raw, "element") if name == "macpaw" else "element"
            out.append(Detection(tuple(float(v) for v in b), float(c), kind, name))
        return out

    def detect(self, image: Image.Image) -> list[Detection]:
        self.ready.wait()
        if self.error is not None:
            raise RuntimeError(f"detector failed to load: {self.error}") from self.error
        with self._lock:
            raw = {name: self._predict(name, image) for name in self._models}
        return ensemble(raw, image.size)


def _warmup_image(w: int, h: int) -> Image.Image:
    from PIL import ImageDraw

    img = Image.new("RGB", (w, h), (236, 236, 236))
    d = ImageDraw.Draw(img)
    bw, bh = max(60, w // 16), max(24, h // 30)
    for row in range(6):
        for col in range(6):
            x, y = 40 + col * (bw + 40), 40 + row * (bh + 40)
            d.rounded_rectangle((x, y, x + bw, y + bh), radius=bh // 4, fill=(255, 255, 255), outline=(160, 160, 160), width=2)
            d.text((x + 10, y + bh // 3), "Button", fill=(20, 20, 20))
    return img


def _nms(dets: list[Detection], iou_thr: float = 0.55) -> list[Detection]:
    kept: list[Detection] = []
    for d in sorted(dets, key=lambda d: d.score, reverse=True):
        dup = False
        for k in kept:
            if iou(d.box, k.box) > iou_thr:
                dup = True
                break
            # the same control boxed twice, e.g. an icon and the button around it
            a_d, a_k = area(d.box), area(k.box)
            if min(a_d, a_k) / max(a_d, a_k, 1e-6) > 0.3 and (
                covered_fraction(d.box, k.box) > 0.85 or covered_fraction(k.box, d.box) > 0.85
            ):
                dup = True
                break
        if not dup:
            kept.append(d)
    return kept


def ensemble(raw: dict[str, list[Detection]], size: tuple[int, int]) -> list[Detection]:
    W, H = size
    img_area = float(W * H)
    names = [n for n in raw if raw[n] is not None]
    out: list[Detection] = []

    if len(names) == 2 and "omniparser" in raw and "macpaw" in raw:
        omni, mac = raw["omniparser"], raw["macpaw"]
        used: set[int] = set()
        for o in sorted(omni, key=lambda d: d.score, reverse=True):
            best_j, best = -1, 0.0
            for j, m in enumerate(mac):
                if j in used:
                    continue
                v = iou(o.box, m.box)
                if v > best:
                    best_j, best = j, v
            if best >= AGREE_IOU and max(o.score, mac[best_j].score) >= AGREE_MIN:
                m = mac[best_j]
                used.add(best_j)
                box = o.box if o.score >= m.score else m.box
                score = 1.0 - (1.0 - o.score) * (1.0 - m.score)  # agreement boosts confidence
                kind = m.kind if m.score >= 0.35 else "element"  # MacPaw's class is only reliable when confident
                out.append(Detection(box, score, kind, "both"))
            elif o.score >= MODEL_SPECS["omniparser"]["threshold"]:
                out.append(o)
        for j, m in enumerate(mac):
            if j not in used and m.score >= MODEL_SPECS["macpaw"]["threshold"]:
                out.append(m)
    else:
        for n in names:
            thr = MODEL_SPECS[n]["threshold"]
            out.extend(d for d in raw[n] if d.score >= thr)

    filtered = []
    for d in out:
        x1, y1, x2, y2 = d.box
        w, h = x2 - x1, y2 - y1
        if w < 6 or h < 6:
            continue
        if w * h > 0.2 * img_area:  # giant regions are containers, not controls
            continue
        filtered.append(d)
    return _nms(filtered)


# ----------------------------------------------------------------------------- OCR


def recognize_text(image_path: Path, size: tuple[int, int]) -> list[TextBox]:
    """Apple Vision text recognition (on-device). Returns line boxes in image pixels."""
    import objc
    import Vision
    from Foundation import NSURL, NSRange

    W, H = size
    out: list[TextBox] = []
    with objc.autorelease_pool():
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(image_path)), None)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(False)
        ok, err = handler.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError(f"Vision OCR failed: {err}")
        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            c = cands[0]
            line = str(c.string())
            conf = float(c.confidence())
            # Split each line into words with their own boxes, so a label is not
            # borrowed from a neighbouring control on the same text line.
            for m in re.finditer(r"\S+", line):
                word = m.group(0)
                if not _meaningful(word):
                    continue
                box = None
                try:
                    r, _err = c.boundingBoxForRange_error_(NSRange(m.start(), len(word)), None)
                    if r is not None:
                        box = _to_px(r.boundingBox(), W, H)
                except Exception:
                    box = None
                if box is None:  # fall back to slicing the line box proportionally
                    lb = _to_px(obs.boundingBox(), W, H)
                    n = max(1, len(line))
                    x1 = lb[0] + (lb[2] - lb[0]) * m.start() / n
                    x2 = lb[0] + (lb[2] - lb[0]) * m.end() / n
                    box = (x1, lb[1], x2, lb[3])
                out.append(TextBox(box, word, conf))
    return out


def _to_px(bb, W: int, H: int) -> Box:
    """Vision normalized rect (origin bottom-left) -> pixel box (origin top-left)."""
    x1 = bb.origin.x * W
    y1 = (1.0 - bb.origin.y - bb.size.height) * H
    return (x1, y1, x1 + bb.size.width * W, y1 + bb.size.height * H)


def _meaningful(word: str) -> bool:
    """Drop OCR noise from checkbox/radio glyphs such as '•', '+O', '•O'."""
    alnum = sum(ch.isalnum() for ch in word)
    if alnum == 0:
        return False
    if len(word) <= 2 and alnum < len(word):
        return False
    return True


def warm_up_ocr() -> None:
    """The first Vision text request in a process loads its model (can take seconds); do it early."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "warmup.png"
        img = Image.new("RGB", (320, 80), "white")
        from PIL import ImageDraw

        ImageDraw.Draw(img).text((10, 30), "Warm up", fill="black")
        img.save(p)
        try:
            recognize_text(p, img.size)
        except Exception:
            pass
