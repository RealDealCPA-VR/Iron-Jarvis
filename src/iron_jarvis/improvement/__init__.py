"""Compatibility shim: ``ImprovementEngine`` and its models now live in ``iron_jarvis.improve``.

Importing :mod:`iron_jarvis.improvement.engine` or :mod:`iron_jarvis.improvement.models`
aliases straight to the real modules via ``sys.modules`` so existing imports and
``monkeypatch.setattr`` targets keep pointing at the exact same module objects.
"""

from __future__ import annotations

from .engine import ImprovementEngine
from .models import AgentStatRecord, LessonStatRecord, OutcomeRecord

__all__ = [
    "ImprovementEngine",
    "OutcomeRecord",
    "LessonStatRecord",
    "AgentStatRecord",
]
