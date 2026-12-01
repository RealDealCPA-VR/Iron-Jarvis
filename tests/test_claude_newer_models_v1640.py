"""v1.640.0: an out-of-date Claude Code is spotted from its own model list.

The owner signed in to Claude on a second PC and the chat menu offered
"Opus 4.8 with 1M context", Sonnet 5 and Haiku 4.5 beside a current Fable 5.2:
that PC's Claude Code keeps an old built-in list. ``newer_than_offered`` names
the newest model of each family Iron Jarvis knows that the live picker offers
only an older version of, and ``/models`` hands it to the menu on every
claude-cli row (``cli_newer``), which offers the update.
"""

from __future__ import annotations

from iron_jarvis.daemon.routes.connections import _claude_rows
from iron_jarvis.providers import claude_models as cm


def _cat(*ids: str, error: str | None = None) -> dict:
    return {"models": [{"id": i, "label": i} for i in ids], "subscription": "Claude Pro", "error": error}


def test_an_old_claude_code_list_names_the_newer_models():
    old = _cat("claude-opus-4-8", "claude-fable-5-2", "claude-sonnet-5", "claude-haiku-4-5-20251001")
    assert cm.newer_than_offered(old) == ["Opus 5.5", "Sonnet 5.5", "Haiku 5.5"]


def test_a_current_list_names_nothing():
    now = _cat("claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5")
    assert cm.newer_than_offered(now) == []


def test_a_family_the_plan_does_not_offer_says_nothing():
    # No Fable at all (the plan may not include it): never "out of date" for it.
    assert cm.newer_than_offered(_cat("claude-opus-5-5", "claude-sonnet-5-5")) == []


def test_the_pinned_fallback_never_claims_out_of_date():
    assert cm.newer_than_offered(cm.pinned_catalog("not discovered yet")) == []
    assert cm.newer_than_offered(_cat("claude-opus-4-8", error="the CLI did not answer")) == []


def test_ids_with_a_window_suffix_or_a_date_read_as_their_version():
    assert cm._family_version("claude-opus-4-8[1m]") == ("opus", (4, 8))
    assert cm._family_version("claude-haiku-4-5-20251001") == ("haiku", (4, 5))
    assert cm._family_version("claude-sonnet-5") == ("sonnet", (5, 0))
    assert cm._family_version("gpt-5.5") is None


def test_models_rows_carry_the_newer_names_only_when_there_are_some():
    old = _claude_rows("claude-cli", _cat("claude-opus-4-8", "claude-sonnet-5"))
    assert old and all(r["cli_newer"] == ["Opus 5.5", "Sonnet 5.5"] for r in old)
    now = _claude_rows("claude-cli", _cat("claude-opus-5-5", "claude-sonnet-5-5"))
    assert now and all("cli_newer" not in r for r in now)
