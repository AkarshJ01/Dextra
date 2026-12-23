"""Which Ollama model does the tasks: the Model page, the automatic choice, and remembering what was chosen."""

import json
from types import SimpleNamespace as NS

import ollama
import pytest

from workagent import app, config, models
from workagent.config import Settings

INSTALLED = {
    "nomic-embed-text:latest": {"embedding"},
    "gpt-oss:20b": {"completion", "tools"},
    "llava:latest": {"completion", "vision"},
    "gemma4:12b": {"completion", "vision", "tools"},
    "gemma9:big-cloud": {"completion", "vision", "tools"},
}


@pytest.fixture
def installed(monkeypatch):
    have = dict(INSTALLED)
    fake = NS(list=lambda: NS(models=[NS(model=n, size=5) for n in have]), show=lambda n: NS(capabilities=list(have[n])))
    monkeypatch.setattr(ollama, "list", fake.list)
    monkeypatch.setattr(ollama, "show", fake.show)
    monkeypatch.setattr(ollama, "Client", lambda **kw: fake)
    return have


def test_choices_are_local_models_that_can_chat(installed):
    c = models.model_choices()
    assert [(m["name"], m["sees"]) for m in c["models"]] == [("gemma4:12b", True), ("llava:latest", True), ("gpt-oss:20b", False)]
    assert c["auto"] == "gemma4:12b" == models.choose_model()[0] and not c["error"]


def test_any_model_will_do(installed):
    assert models.choose_model("gpt-oss:20b")[0] == "gpt-oss:20b"
    assert models.choose_model("llava")[0] == "llava:latest"
    del installed["gemma4:12b"]
    assert models.choose_model()[0] == "llava:latest"
    with pytest.raises(RuntimeError, match="no model"):
        models.choose_model("gemma4:12b")


def test_automatic_fits_in_memory(installed, monkeypatch):
    monkeypatch.setattr(models, "_memory", lambda: 16)
    monkeypatch.setattr(ollama, "list", lambda: NS(models=[NS(model="gemma4:12b", size=36), NS(model="gpt-oss:20b", size=8)]))
    assert models.choose_model()[0] == "gpt-oss:20b"


def test_no_models_and_no_ollama(installed, monkeypatch):
    installed.clear()
    assert models.model_choices()["models"] == [] and not models.model_choices()["error"]

    def down():
        raise ConnectionError("refused")

    monkeypatch.setattr(ollama, "Client", lambda **kw: NS(list=down))
    assert models.model_choices()["error"] == models.NOT_RUNNING


def test_choice_is_used_and_kept(tmp_path, monkeypatch):
    prefs = tmp_path / "preferences.json"
    prefs.write_text('{"cursor": "ember"}')
    monkeypatch.setattr(config, "PREFS", prefs)
    c = app.Controller.alloc().init()
    c.settings = Settings()
    c.on_message({"type": "taskModel", "name": "gpt-oss:20b"})
    assert c.settings.model == "gpt-oss:20b"
    assert json.loads(prefs.read_text()) == {"cursor": "ember", "model": "gpt-oss:20b"}

    used = []
    monkeypatch.setattr(app, "_run_task_mode", lambda s: used.append(s.model))
    app.main(["--do", "x"])
    app.main(["--do", "x", "--model", "llava"])
    assert used == ["gpt-oss:20b", "llava"]
