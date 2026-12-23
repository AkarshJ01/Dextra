"""macOS privacy permissions (TCC): Accessibility and Screen Recording.

Permissions are granted to the *app that launched Python* (Terminal, iTerm,
VS Code, ...), not to Python itself.
"""

from __future__ import annotations

import os
import subprocess

import ApplicationServices as AX
import Quartz


def accessibility_trusted(prompt: bool = False) -> bool:
    try:
        return bool(AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: prompt}))
    except Exception:
        return bool(AX.AXIsProcessTrusted())


def screen_recording_granted(prompt: bool = False) -> bool:
    try:
        if Quartz.CGPreflightScreenCaptureAccess():
            return True
        if prompt:
            Quartz.CGRequestScreenCaptureAccess()
        return False
    except AttributeError:  # very old macOS: no preflight API, assume OK
        return True


def host_app_name() -> str:
    """Best guess at the GUI app that owns this process (the one that needs the permissions)."""
    pid = os.getpid()
    for _ in range(12):
        try:
            out = subprocess.run(
                ["/bin/ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=2
            ).stdout.strip()
        except Exception:
            break
        if not out:
            break
        ppid_s, _, comm = out.partition(" ")
        if ".app/" in comm:
            app = comm.split(".app/")[0].rsplit("/", 1)[-1]
            return app
        try:
            pid = int(ppid_s)
        except ValueError:
            break
        if pid <= 1:
            break
    return "your terminal app"


def open_settings_pane(pane: str) -> None:
    urls = {
        "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
        "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    }
    subprocess.run(["/usr/bin/open", urls[pane]], check=False)


def check_and_report(need_ax: bool, need_screen: bool = True, prompt: bool = True) -> tuple[bool, bool]:
    """Check permissions, trigger the system prompts, and print instructions. Returns (ax_ok, screen_ok)."""
    app = host_app_name()
    ax_ok = accessibility_trusted(prompt=prompt) if need_ax else True
    sc_ok = screen_recording_granted(prompt=prompt) if need_screen else True
    if not sc_ok:
        print(
            f"\n⚠️  Screen Recording permission is missing for “{app}”.\n"
            f"   System Settings → Privacy & Security → Screen & System Audio Recording → enable “{app}”,\n"
            f"   then QUIT and reopen {app} and run workagent again. (Without it, screenshots only show the wallpaper.)"
        )
    if not ax_ok:
        print(
            f"\n⚠️  Accessibility permission is missing for “{app}”.\n"
            f"   System Settings → Privacy & Security → Accessibility → enable “{app}”.\n"
            f"   Until then only the vision model is used (no exact native-control boxes)."
        )
    return ax_ok, sc_ok
