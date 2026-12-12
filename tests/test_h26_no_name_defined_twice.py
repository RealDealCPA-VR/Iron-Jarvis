"""H-26 closes a KIND: a module whose top level defines the same function or
class name twice.

Python keeps the LAST definition and says nothing. v1.722.0 (idea 32-b) added
``_part(obj, attr)`` to ``office_worker.py``, which already had ``_part(read)``
(idea 32-a, the "In front" answer): the later one replaced the earlier, every
call of the earlier one raised TypeError, and the daemon's "In front" answer
refused Excel, Word and PowerPoint whenever Word or PowerPoint ran (the chat's
line, which reads Excel and Word, was gone while Word ran). Nothing in the gate
caught it: ruff's F811 ("redefinition of unused name") stays quiet because the
earlier ``_part`` IS used (by ``op_now``), and no workflow runs ruff anyway. So
this test reads every Python file under ``src/iron_jarvis/`` with ``ast``.

Left out, on purpose (each is a repeat that is meant):

* a name bound under an ``if`` or a ``try`` at the top level: a fallback such
  as ``try: from x import f`` / ``except ImportError: def f``. Only the
  module's own top-level statements are read. Today there is one:
  ``memory/steward.py`` ``_defang``.
* a function marked ``@overload`` (``typing.overload``): its stubs repeat by
  design. Today there are none.
* names inside a class body (a property's getter and setter share one name).
  Only a module's top level is read.

A repeat that is harmless (the same code twice) can go in ``ALLOWED`` with its
reason; today it is empty, and an entry that no longer matches a repeat is red.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "iron_jarvis"

#: ``(file relative to src/iron_jarvis, as posix, name) -> why the repeat is
#: harmless``. Empty: the one repeat found (office_worker.py ``_part``) changed
#: behaviour and was renamed in H-26.
ALLOWED: "dict[tuple[str, str], str]" = {}


def _text(path: Path) -> str:
    # Normalised at the reader: CI's Windows runners check out with CRLF.
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _is_overload(node: ast.AST) -> bool:
    for d in getattr(node, "decorator_list", []):
        target = d.func if isinstance(d, ast.Call) else d
        if (isinstance(target, ast.Name) and target.id == "overload") or (
            isinstance(target, ast.Attribute) and target.attr == "overload"
        ):
            return True
    return False


def defined_twice(source: str) -> "dict[str, list[int]]":
    """Each function or class name the module's top level defines more than
    once, with the line of every definition. Pure."""
    seen: dict[str, list[int]] = {}
    for st in ast.parse(source).body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not _is_overload(st):
            seen.setdefault(st.name, []).append(st.lineno)
    return {name: lines for name, lines in seen.items() if len(lines) > 1}


def _all_repeats() -> "dict[tuple[str, str], list[int]]":
    out: dict[tuple[str, str], list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        for name, lines in defined_twice(_text(path)).items():
            out[(path.relative_to(SRC).as_posix(), name)] = lines
    return out


def test_the_reader_finds_a_repeat_and_leaves_out_what_is_meant_to_repeat():
    src = (
        "def a(x):\n    return x\n\n"
        "class B:\n    pass\n\n"
        "def a(x, y):\n    return y\n\n"
        "async def c():\n    pass\n\n"
        "class B:\n    pass\n\n"
        "async def c():\n    pass\n\n"
        "try:\n    from os import sep as d\nexcept ImportError:\n    def d():\n        pass\n\n"
        "def d():\n    pass\n\n"
        "if True:\n    def e():\n        pass\nelse:\n    def e():\n        pass\n\n"
        "from typing import overload\n\n"
        "@overload\ndef f(x: int) -> int: ...\n\n"
        "@overload\ndef f(x: str) -> str: ...\n\n"
        "def f(x):\n    return x\n\n"
        "class G:\n    @property\n    def h(self):\n        return 1\n\n    @h.setter\n    def h(self, v):\n        pass\n"
    )
    assert defined_twice(src) == {"a": [1, 7], "B": [4, 13], "c": [10, 16]}


def test_no_module_defines_the_same_function_or_class_name_twice():
    repeats = _all_repeats()
    assert len(list(SRC.rglob("*.py"))) > 1000, "the whole package is read"
    found = {key: lines for key, lines in repeats.items() if key not in ALLOWED}
    assert not found, "a later definition silently replaces the earlier one: " + "; ".join(
        f"src/iron_jarvis/{file} defines {name} at lines {', '.join(map(str, lines))}" for (file, name), lines in sorted(found.items())
    )
    stale = sorted(key for key in ALLOWED if key not in repeats)
    assert not stale, f"these allowed repeats are gone; take them off ALLOWED: {stale}"
