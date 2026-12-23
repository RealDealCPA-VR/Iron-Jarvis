"""Compatibility shim: moved to ``iron_jarvis.improve.engine``."""

from __future__ import annotations

import sys

from ..improve import engine as _real

sys.modules[__name__] = _real
