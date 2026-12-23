"""Compatibility shim: moved to ``iron_jarvis.improve.outcome_models``."""

from __future__ import annotations

import sys

from ..improve import outcome_models as _real

sys.modules[__name__] = _real
