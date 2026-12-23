"""Shared chat-turn phase engines used by both the POST and streaming chat lanes.

Submodules (imported explicitly by name — never re-exported as shadowed functions):
* :mod:`.context` — context-window discovery, transcript fitting, overflow refitting, reply accounting
* :mod:`.sections` — prompt section builders (profile, browser, page, Excel/Office, canvas, workflows)
* :mod:`.prep` — shared turn-prep context placement & trust/arming state helpers
* :mod:`.tool_bookkeeping` — shared per-tool-result bookkeeping and terminal usage row assembly
* :mod:`.post_checks` — shared 5-way post-reply notices, note evaluation, and reply-envelope builder
"""

from __future__ import annotations
