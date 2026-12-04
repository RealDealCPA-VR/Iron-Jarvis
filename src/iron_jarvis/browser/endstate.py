"""The three end-state checks, as pure functions (next leaps 07-b).

Lifted from ``computeruse/harness.py`` (its ``_verify``) so the computer-use
harness and a recorded task's proof (``browser/replay.py``) judge "it worked"
by ONE rule:

* :func:`address_contains`: the page's address contains a piece of text;
* :func:`text_present`: the page's words contain a piece of text;
* :func:`element_present`: an element with this role and (part of) this name
  is on the page.

Each takes what was READ from the page (an address, its words, its element
rows) and never touches a page. A blank wanted value never passes: a check
that names nothing proves nothing.

A recorded task's proof is a list of checks, each ``{"kind", "value"}`` (and
``role`` for an element check), cleaned by :func:`clean_proof`; the page words
in it are data, compared as text, never instructions.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

#: The check kinds a recorded task's proof may hold, in the review's order.
ADDRESS = "address_contains"
TEXT = "text_present"
ELEMENT = "element_present"
PROOF_KINDS: tuple[str, ...] = (ADDRESS, TEXT, ELEMENT)
#: At most this many checks, each value at most this long.
PROOF_MAX = 5
PROOF_VALUE_CHARS = 200


def address_contains(url: Any, wanted: Any) -> bool:
    """The page's address contains ``wanted`` (case as written)."""
    want = str(wanted or "")
    return bool(want.strip()) and want in str(url or "")


def text_present(text: Any, wanted: Any) -> bool:
    """The page's words contain ``wanted`` (case as written)."""
    want = str(wanted or "")
    return bool(want.strip()) and want in str(text or "")


def element_present(elements: Iterable[Any], wanted: Any) -> bool:
    """An element matching ``wanted`` is on the page.

    ``wanted`` is ``{"role", "name"}`` (either may be left out: a role compares
    exactly, a name as a part of the element's name, both ignoring case) or a
    plain string looked for in each element's "role name"."""
    if isinstance(wanted, Mapping):
        role = str(wanted.get("role") or "").strip().lower()
        name = str(wanted.get("name") or "").strip().lower()
        if not role and not name:
            return False
    else:
        needle = str(wanted or "").strip().lower()
        if not needle:
            return False
    for el in elements or ():
        if not isinstance(el, Mapping):
            continue
        if isinstance(wanted, Mapping):
            role_ok = not role or str(el.get("role") or "").lower() == role
            name_ok = not name or name in str(el.get("name") or "").lower()
            if role_ok and name_ok:
                return True
        else:
            hay = f"{el.get('role', '')} {el.get('name', '')}".lower()
            if needle in hay:
                return True
    return False


def clean_proof(raw: Any) -> list[dict[str, str]]:
    """A recorded task's proof checks, each field bounded; anything else is
    dropped (an unknown kind, a blank value). Never raises."""
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "")
        value = " ".join(str(item.get("value") or "").split())[:PROOF_VALUE_CHARS]
        if kind not in PROOF_KINDS or not value:
            continue
        check = {"kind": kind, "value": value}
        if kind == ELEMENT:
            role = " ".join(str(item.get("role") or "").split()).lower()[:40]
            if role:
                check["role"] = role
        if check not in out:
            out.append(check)
        if len(out) >= PROOF_MAX:
            break
    return out


def run_checks(proof: Iterable[Mapping[str, Any]], *, url: str, text: str, elements: Any) -> list[dict[str, Any]]:
    """Each proof check against one read of the page: ``{kind, value, passed}``."""
    rows: list[dict[str, Any]] = []
    for check in proof or ():
        kind = str(check.get("kind") or "")
        value = str(check.get("value") or "")
        if kind == ADDRESS:
            passed = address_contains(url, value)
        elif kind == TEXT:
            passed = text_present(text, value)
        elif kind == ELEMENT:
            passed = element_present(elements or (), {"role": check.get("role") or "", "name": value})
        else:
            passed = False
        row: dict[str, Any] = {"kind": kind, "value": value, "passed": bool(passed)}
        if check.get("role"):
            row["role"] = str(check.get("role"))
        rows.append(row)
    return rows


def check_words(row: Mapping[str, Any]) -> str:
    """One check as a person reads it: 'the address contains "/done"'."""
    kind = str(row.get("kind") or "")
    value = str(row.get("value") or "")
    if kind == ADDRESS:
        return f"the address contains “{value}”"
    if kind == TEXT:
        return f"the page says “{value}”"
    role = str(row.get("role") or "").strip()
    return f"the page shows the {role} “{value}”" if role else f"the page shows “{value}”"


__all__ = [
    "ADDRESS",
    "ELEMENT",
    "PROOF_KINDS",
    "TEXT",
    "address_contains",
    "check_words",
    "clean_proof",
    "element_present",
    "run_checks",
    "text_present",
]
