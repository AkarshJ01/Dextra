"""Optional: ask Claude what each element does ("Explain with Claude" in the viewer).

WorkAgent's own analysis runs entirely on your Mac.  This module is used only when you press
"Explain with Claude": it sends the annotated screenshot (numbered boxes) and the element list to
Anthropic's API and asks for one sentence per element.  Text-field contents are never included (the
scanner does not read them), but the screenshot itself shows whatever is on screen.

Credentials are resolved by the Anthropic SDK in its usual order (ANTHROPIC_API_KEY, then an
``ant auth login`` sign-in), with an API key saved from WorkAgent's settings (kept in the macOS
Keychain) taking precedence.
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import time
from dataclasses import dataclass, field

from PIL import Image


MODEL = "claude-opus-5-5"
EFFORT = "medium"
KEYCHAIN_SERVICE = "WorkAgent"
KEYCHAIN_ACCOUNT = "anthropic-api-key"
# Claude Opus 5.5 reads images up to a 2576 px long edge / 4784 visual tokens; resize to exactly that.
MAX_EDGE, MAX_VISUAL_TOKENS = 2576, 4784

SCHEMA = {
    "type": "object",
    "properties": {
        "screen_summary": {"type": "string"},
        "elements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "action": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["id", "action", "confidence"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["screen_summary", "elements"],
    "additionalProperties": False,
}

SYSTEM = """You explain macOS user interfaces. You get a screenshot in which every clickable element has a \
coloured box with a numbered tag, plus a list describing each numbered element (type, name, app, and a guess \
made by a local tool).

For every element in the list, write one short sentence (at most 20 words) saying what happens when the user \
clicks it. Be specific: name the setting, page, file, menu or command involved, as far as the screenshot shows. \
The local guess is often right; keep it when the screenshot agrees and correct it when it does not. If an element \
is not really clickable (plain text, a picture) say so. Use confidence "low" when you are guessing.

Also write a one-sentence summary of what is on the screen."""


# --------------------------------------------------------------------------- credentials


def _kc_query() -> dict:
    import Security

    return {
        Security.kSecClass: Security.kSecClassGenericPassword,
        Security.kSecAttrService: KEYCHAIN_SERVICE,
        Security.kSecAttrAccount: KEYCHAIN_ACCOUNT,
    }


def saved_key() -> str:
    try:
        import Security

        q = _kc_query()
        q[Security.kSecReturnData] = True
        q[Security.kSecMatchLimit] = Security.kSecMatchLimitOne
        err, data = Security.SecItemCopyMatching(q, None)
        if err == 0 and data is not None:
            return bytes(data).decode().strip()
    except Exception:
        pass
    return ""


def save_key(key: str) -> bool:
    """Store (or with an empty key, delete) the API key in the login Keychain."""
    import Security

    Security.SecItemDelete(_kc_query())
    key = key.strip()
    if not key:
        return True
    q = _kc_query()
    q[Security.kSecValueData] = key.encode()
    q[Security.kSecAttrLabel] = "WorkAgent – Anthropic API key"
    err, _ = Security.SecItemAdd(q, None)
    return err == 0


def credential_source() -> str:
    """Where the client will get credentials from: keychain | env | profile | ''."""
    if saved_key():
        return "keychain"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "env"
    cfg = os.path.expanduser(os.environ.get("ANTHROPIC_CONFIG_DIR", "~/.config/anthropic"))
    if os.path.isdir(cfg) and any(os.scandir(cfg)):
        return "profile"
    return ""


def _client():
    import anthropic

    key = saved_key()
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


# --------------------------------------------------------------------------- request


@dataclass
class Explanation:
    summary: str = ""
    actions: dict[int, tuple[str, str]] = field(default_factory=dict)  # id -> (action, confidence)
    model: str = MODEL
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str = ""


def resized_size(width: int, height: int, max_edge: int = MAX_EDGE, max_tokens: int = MAX_VISUAL_TOKENS) -> tuple[int, int]:
    """The size Claude would resize an image to (so we send exactly that and nothing larger)."""

    def fits(w, h):
        return (
            math.ceil(w / 28) * 28 <= max_edge
            and math.ceil(h / 28) * 28 <= max_edge
            and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens
        )

    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def _image_block(annotated: Image.Image) -> dict:
    w, h = resized_size(*annotated.size)
    img = annotated.convert("RGB")
    if (w, h) != img.size:
        img = img.resize((w, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(buf.getvalue()).decode()},
    }


def _element_lines(elements: list[dict]) -> str:
    """One line per element from the capture document (elements.json)."""
    lines = []
    for e in elements:
        parts = [f"#{e['id']}", e.get("kind", "")]
        name = e.get("name") or e.get("label")
        if name:
            parts.append(f'"{name[:60]}"')
        for key, title, n in (("app", "app", 40), ("window_title", "window", 50), ("value", "state", 40), ("help", "tooltip", 80)):
            if e.get(key):
                parts.append(f"{title}: {str(e[key])[:n]}")
        parts.append(f"local guess: {e.get('action', '')}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def explain(annotated: Image.Image, elements: list[dict]) -> Explanation:
    import anthropic

    out = Explanation()
    t0 = time.monotonic()
    try:
        client = _client()
        content = [
            _image_block(annotated),
            {"type": "text", "text": "Elements (numbers match the tags in the screenshot):\n" + _element_lines(elements)},
        ]
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=64000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if Claude declines for policy reasons, the server retries on its default fallback model
            system=SYSTEM,
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": content}],
        ) as stream:
            msg = stream.get_final_message()
        out.model = msg.model
        out.input_tokens = msg.usage.input_tokens
        out.output_tokens = msg.usage.output_tokens
        if msg.stop_reason == "refusal":
            out.error = "Claude declined to describe this screenshot."
            return out
        if msg.stop_reason == "max_tokens":
            out.error = "Claude's answer was cut off (too many elements)."
            return out
        text = next((b.text for b in msg.content if b.type == "text"), "")
        data = json.loads(text)
        out.summary = data.get("screen_summary", "")
        for item in data.get("elements", []):
            try:
                out.actions[int(item["id"])] = (str(item["action"]).strip(), str(item.get("confidence", "medium")))
            except (KeyError, TypeError, ValueError):
                continue
    except anthropic.AuthenticationError:
        out.error = "No valid Anthropic credentials. Add an API key in WorkAgent settings, or run `ant auth login`."
    except anthropic.PermissionDeniedError as e:
        out.error = f"The API key is not allowed to use {MODEL}: {e.message}"
    except anthropic.RateLimitError:
        out.error = "Rate limited by the Anthropic API – try again in a minute."
    except anthropic.APIStatusError as e:
        if "credit balance" in str(e.message).lower():
            out.error = "Your Anthropic account has no API credits left (add some under Billing in the Claude Console)."
        else:
            out.error = f"Anthropic API error {e.status_code}: {e.message}"
    except anthropic.APIConnectionError:
        out.error = "Could not reach the Anthropic API (network error)."
    except json.JSONDecodeError:
        out.error = "Claude's answer could not be parsed."
    except Exception as e:  # e.g. no credentials configured at all
        msg = str(e)
        if "api_key" in msg.lower() or "auth" in msg.lower() or "credential" in msg.lower():
            out.error = "No Anthropic credentials found. Add an API key in WorkAgent settings, or run `ant auth login`."
        else:
            out.error = f"{type(e).__name__}: {msg}"
    finally:
        out.seconds = time.monotonic() - t0
    return out
