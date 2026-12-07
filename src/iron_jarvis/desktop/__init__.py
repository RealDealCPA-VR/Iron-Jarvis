"""Hands for any window (next leaps 35): Jarvis reads other programs' windows
on this PC, through their own buttons and fields, after the user allows each
program once.

* :mod:`.never`     the fixed list of things it never touches (D-35.1), by code,
                    before any read. Pure: the child imports it too.
* :mod:`.programs`  the ``desktopapp`` table: one row per program and what
                    Jarvis may do there (D-35.2).
* :mod:`.client`    ONE short-lived child per question (``desktop_worker.py``),
                    through ``core/procs``, killed at its deadline.
* :mod:`.tools`     ``desktop_windows``, ``desktop_look``, ``desktop_programs``.
* :mod:`.acting`    35-b: ``desktop_press``, ``desktop_type``, ``desktop_choose``,
                    ``desktop_key``, and Stop.
* :mod:`.dialogs`   35-b: what Jarvis may do in a Save dialog, by code. Pure:
                    the acting child imports it too.

Keep this file light: the children import :mod:`.never` and :mod:`.dialogs`
through it.
"""
