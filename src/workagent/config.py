"""Runtime settings and command-line parsing."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_OUT = Path.home() / "Pictures" / "WorkAgent"
PREFS = Path.home() / "Library" / "Application Support" / "WorkAgent" / "preferences.json"
AVAILABLE_MODELS = ("omniparser", "macpaw")


@dataclass
class Settings:
    hotkey: str = "cmd+shift+space"
    use_ax: bool = True
    use_vision: bool = True
    use_ocr: bool = True
    use_icons: bool = True
    models: tuple[str, ...] = AVAILABLE_MODELS
    imgsz: int = 1280
    device: str = "auto"
    ax_time_budget: float = 3.0
    web_mode: str = "browsers"  # browsers | all | off
    out_dir: Path = DEFAULT_OUT
    keep: int = 20
    image: Path | None = None
    image_scale: float | None = None
    capture_now: bool = False
    # Computer use with a local model
    task: str = ""
    model: str = ""  # Ollama model; "" = the one chosen in the window, else an installed one that can see
    max_steps: int = 30
    task_hotkey: str = "cmd+shift+c"
    stop_hotkey: str = "cmd+shift+."


def read_prefs() -> dict:
    """What was chosen in the window and is kept between runs, e.g. {"cursor": "ember"}."""
    try:
        prefs = json.loads(PREFS.read_text())
    except (OSError, ValueError):
        return {}
    return prefs if isinstance(prefs, dict) else {}


def write_prefs(**changes) -> None:
    PREFS.parent.mkdir(parents=True, exist_ok=True)
    PREFS.write_text(json.dumps(read_prefs() | changes, indent=2))


def parse_args(argv: list[str] | None = None) -> Settings:
    p = argparse.ArgumentParser(
        prog="workagent",
        description=(
            "Press ⌘⇧C and tell the WorkAgent cursor what to do; it carries it out without using your mouse. "
            "Press ⌘⇧Space to screenshot the display under the mouse, box every interactable element, and "
            "open a viewer where clicking an element gives its screen coordinates."
        ),
    )
    p.add_argument("--hotkey", default="cmd+shift+space", help="global hotkey that captures the screen, e.g. 'cmd+shift+c', 'ctrl+alt+u', 'cmd+shift+f8'")
    p.add_argument("--no-ax", action="store_true", help="don't use the macOS Accessibility tree")
    p.add_argument("--no-vision", action="store_true", help="don't run the YOLO UI-element detectors")
    p.add_argument("--no-ocr", action="store_true", help="don't run Apple Vision OCR (used to label vision boxes)")
    p.add_argument("--no-icons", action="store_true", help="don't classify icons with the image model (MobileCLIP2)")
    p.add_argument(
        "--models",
        default=",".join(AVAILABLE_MODELS),
        help="comma-separated detectors to ensemble: omniparser, macpaw (default: both)",
    )
    p.add_argument("--imgsz", type=int, default=1280, help="detector input size (default 1280)")
    p.add_argument("--device", default="auto", help="torch device: auto, mps, cpu (default auto)")
    p.add_argument("--ax-timeout", type=float, default=3.0, help="time budget in seconds for the accessibility scan")
    p.add_argument(
        "--web-ax",
        choices=("browsers", "all", "off"),
        default="browsers",
        help=(
            "ask Chromium browsers ('browsers', default) or also Electron apps ('all') to expose their web "
            "accessibility tree; 'all' can switch apps like VS Code into screen-reader mode"
        ),
    )
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"where captures are saved (default {DEFAULT_OUT})")
    p.add_argument("--keep", type=int, default=20, help="number of captures to keep on disk (0 = keep all)")
    p.add_argument(
        "--image",
        type=Path,
        help="analyze an existing screenshot file instead of running in the background (vision only)",
    )
    p.add_argument(
        "--image-scale",
        type=float,
        help="pixels per point for --image (default: the main display's scale)",
    )
    p.add_argument("--now", action="store_true", help="also take one capture right after startup")
    g = p.add_argument_group("computer use (a local Ollama model operates the Mac)")
    g.add_argument("--do", metavar="REQUEST", default="", help="carry out one request, e.g. --do 'open YouTube and find MrBeast', then exit")
    g.add_argument("--model", default="", help="Ollama model for this run (default: the one chosen in the window, else an installed one that can see images)")
    g.add_argument("--max-steps", type=int, default=30, help="give up after this many steps (default 30)")
    g.add_argument("--task-hotkey", default="cmd+shift+c", help="global hotkey that calls the cursor and asks what to do")
    g.add_argument("--stop-hotkey", default="cmd+shift+.", help="global hotkey that stops the agent")
    a = p.parse_args(argv)

    models = tuple(m.strip().lower() for m in a.models.split(",") if m.strip())
    bad = [m for m in models if m not in AVAILABLE_MODELS]
    if bad:
        p.error(f"unknown model(s) {bad}; choose from {list(AVAILABLE_MODELS)}")

    return Settings(
        hotkey=a.hotkey,
        use_ax=not a.no_ax,
        use_vision=not a.no_vision,
        use_ocr=not a.no_ocr,
        use_icons=not a.no_icons,
        models=models,
        imgsz=a.imgsz,
        device=a.device,
        ax_time_budget=a.ax_timeout,
        web_mode=a.web_ax,
        out_dir=a.out.expanduser(),
        keep=a.keep,
        image=a.image.expanduser() if a.image else None,
        image_scale=a.image_scale,
        capture_now=a.now,
        task=a.do.strip(),
        model=a.model,
        max_steps=a.max_steps,
        task_hotkey=a.task_hotkey,
        stop_hotkey=a.stop_hotkey,
    )
