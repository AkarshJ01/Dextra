"""Which local Ollama model carries out tasks: what is installed, and which one to use."""

from __future__ import annotations

import os

SUGGESTED = "gemma4:12b-it-q4_K_M"
NOT_RUNNING = "Ollama isn't running. Open the Ollama app and try again."


def _runs_here(name: str) -> bool:
    """Ollama also lists models that run on its servers ("gpt-oss:120b-cloud"); those would send the screen away."""
    return not name.endswith(("-cloud", ":cloud"))


def _capabilities(client, names: list[str]) -> dict[str, set[str]]:
    return {n: set(client.show(n).capabilities or []) for n in names}


def _memory() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def _ranked(caps: dict[str, set[str]], sizes: dict[str, int]) -> list[str]:
    """Best first: one that fits in memory (with room for everything else), then one that can see, then a Gemma."""
    room = _memory() * 0.75
    return sorted(caps, key=lambda n: ("completion" not in caps[n], sizes[n] > room, "vision" not in caps[n], "gemma" not in n.lower(), n.lower()))


def choose_model(wanted: str = "") -> tuple[str, set[str]]:
    """(name, capabilities) of the Ollama model to use. Without ``wanted``: the best one for this Mac."""
    import ollama

    try:
        sizes = {m.model: int(m.size or 0) for m in ollama.list().models if m.model}
        names = list(sizes)
    except Exception as e:
        raise RuntimeError(NOT_RUNNING) from e
    if wanted:
        found = next((n for n in names if n == wanted or n.removesuffix(":latest") == wanted), None)
        if found is None:
            raise RuntimeError(f"Ollama has no model “{wanted}”. Installed: {', '.join(names) or 'none'}")
        names = [found]
    else:
        names = [n for n in names if _runs_here(n)]
    if not names:
        raise RuntimeError(f"Ollama has no models yet. Run: ollama pull {SUGGESTED}")
    caps = _capabilities(ollama, names)
    best = _ranked(caps, sizes)[0]
    return best, caps[best]


def model_choices() -> dict:
    """For the window: the installed models that can do tasks, and the one used when none is chosen. Talks to Ollama."""
    import ollama

    out = {"models": [], "auto": "", "error": "", "suggested": SUGGESTED, "memory": _memory()}
    try:
        client = ollama.Client(timeout=10)
        sizes = {m.model: int(m.size or 0) for m in client.list().models if m.model and _runs_here(m.model)}
        caps = {n: c for n, c in _capabilities(client, list(sizes)).items() if "completion" in c}  # not embedding models
    except ConnectionError:
        return out | {"error": NOT_RUNNING}
    except Exception as e:
        return out | {"error": f"Couldn't get the models from Ollama: {e}"}
    ranked = _ranked(caps, sizes)
    out["models"] = [{"name": n, "size": sizes[n], "sees": "vision" in caps[n]} for n in ranked]
    out["auto"] = ranked[0] if ranked else ""
    return out
