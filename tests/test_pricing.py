from __future__ import annotations

import json

import pytest

from beam import usage


@pytest.fixture
def pricing_file(tmp_path, monkeypatch):
    """Point pricing persistence at a temp file so tests never touch ~/.beam."""
    path = tmp_path / "pricing.json"
    monkeypatch.setenv("BEAM_PRICING", str(path))
    return path


def test_load_defaults_when_no_file(pricing_file):
    pricing = usage.load_pricing()
    assert pricing == usage.DEFAULT_PRICING
    # returns a copy — callers must not be able to mutate the module defaults
    pricing["claude-opus-4-8"]["input"] = 999.0
    assert usage.DEFAULT_PRICING["claude-opus-4-8"]["input"] == 15.0


def test_save_then_load_roundtrips_custom_model(pricing_file):
    rules = {m: dict(r) for m, r in usage.DEFAULT_PRICING.items()}
    rules["my-model"] = {"input": 2.0, "output": 4.0, "cacheWrite": 1.0, "cacheRead": 0.5}
    result = usage.save_pricing(rules)
    assert result["saved"] == len(rules)

    loaded = usage.load_pricing()
    assert loaded["my-model"] == {"input": 2.0, "output": 4.0, "cacheWrite": 1.0, "cacheRead": 0.5}
    # a purely custom model is not in DEFAULT_PRICING, so it needs no _removed entry
    assert "_removed" not in json.loads(pricing_file.read_text())


def test_deleting_a_default_model_sticks(pricing_file):
    # submit every default except gpt-5 -> gpt-5 is treated as deleted
    rules = {m: dict(r) for m, r in usage.DEFAULT_PRICING.items() if m != "gpt-5"}
    usage.save_pricing(rules)

    saved = json.loads(pricing_file.read_text())
    assert "gpt-5" in saved["_removed"]

    loaded = usage.load_pricing()
    assert "gpt-5" not in loaded            # does not resurrect from DEFAULT_PRICING
    assert "claude-opus-4-8" in loaded      # untouched defaults remain


def test_readding_a_deleted_default_clears_removed(pricing_file):
    # delete gpt-5 ...
    usage.save_pricing({m: dict(r) for m, r in usage.DEFAULT_PRICING.items() if m != "gpt-5"})
    assert "gpt-5" not in usage.load_pricing()

    # ... then add it back with custom rates
    rules = {m: dict(r) for m, r in usage.load_pricing().items()}
    rules["gpt-5"] = {"input": 9.0, "output": 9.0, "cacheWrite": 9.0, "cacheRead": 9.0}
    usage.save_pricing(rules)

    saved = json.loads(pricing_file.read_text())
    assert "gpt-5" not in saved.get("_removed", [])
    assert usage.load_pricing()["gpt-5"]["input"] == 9.0


def test_default_rate_can_never_be_removed(pricing_file):
    # submit nothing -> _default must survive as the fallback rate
    usage.save_pricing({})
    saved = json.loads(pricing_file.read_text())
    assert "_default" not in saved.get("_removed", [])
    assert "_default" in usage.load_pricing()


def test_save_ignores_blank_and_reserved_ids(pricing_file):
    rules = {
        "  ": {"input": 1.0},                 # blank id
        "_removed": {"input": 1.0},           # reserved key, not a model
        "good": {"input": 1.0, "output": 2.0},
    }
    result = usage.save_pricing(rules)
    assert result["saved"] == 1
    loaded = usage.load_pricing()
    assert loaded["good"]["output"] == 2.0
    assert "_removed" not in loaded
