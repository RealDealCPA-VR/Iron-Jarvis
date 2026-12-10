"""Names compared the way this Windows compares them (H-15, for 35-b).

Proven, below U+10000, equal to this Windows' own name comparison
(``CompareStringOrdinal`` ignoring case). A volume keeps its own upcase
table, written when it was formatted: one formatted by an older Windows may
keep apart letters added to Unicode later that this table merges (not tested
against such a volume).

Windows' file systems (NTFS, and exFAT and FAT with Windows) find a name by
upper-casing it with an upcase table that covers only the Basic Multilingual
Plane (code points below U+10000): ``A`` and ``a`` are one name, but the 40
Deseret capital and small letter pairs (U+10400 to U+1044F) are two. Two
other foldings read MORE names as one than the disk does, so neither may say
"the same place":

* ``os.path.normcase`` (Windows' own ``LCMapStringEx`` lower-casing) merges
  the Deseret pairs (and, in the Basic Multilingual Plane, nothing the disk
  keeps apart: every code point was walked when this was written);
* ``pathlib``'s comparison of Windows paths (``str.lower``) also merges the
  Kelvin sign with ``k``, the Ohm sign with omega, the Greek theta symbol
  with theta, the capital sharp s with the sharp s, and many letters past
  U+10000, so ``Path.is_relative_to`` takes a look-alike sibling folder for
  the folder itself.

:func:`fold` is the ONE folding: ``os.path.normcase`` on every run of
characters below U+10000 (one letter for one letter, as before), every
character past it as written. Off Windows, where only the tests run, no
case is folded (the disk there tells the cases apart). :func:`within` is
the ONE folder-inside test: pathlib's AND, part by part, :func:`fold`, so
it never takes in more than pathlib did. Pure.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import PurePath

#: A run of characters past the Basic Multilingual Plane, kept as written.
_PAST_BMP = re.compile("([\U00010000-\U0010ffff]+)")


def _fold_with(text: str, lower: Callable[[str], str]) -> str:
    """``text`` with ``lower`` applied to every run of characters below
    U+10000 and every character past it kept as written. The tests' seam
    (``lower`` is ``os.path.normcase`` in :func:`fold`)."""
    parts = _PAST_BMP.split(text)
    # re.split with one group: even indexes are the runs below U+10000.
    return "".join(lower(p) if i % 2 == 0 and p else p for i, p in enumerate(parts))


def fold(text: str) -> str:
    """``text`` folded as the disk compares names: Windows' own lower case
    for every letter below U+10000, every letter past it as written; off
    Windows unchanged. Pure."""
    text = str(text)
    if os.name != "nt":
        return text
    return _fold_with(text, os.path.normcase)


def same(a: "str | PurePath", b: "str | PurePath") -> bool:
    """Whether two names or paths, as written, are one by :func:`fold`."""
    return fold(str(a)) == fold(str(b))


def within(path: PurePath, base: PurePath) -> bool:
    """Whether ``path`` is ``base`` or inside it, as the disk reads names:
    pathlib says so (so never more than before) AND each of ``base``'s parts
    is the same name as ``path``'s part in its place by :func:`fold` (so a
    look-alike sibling, such as a Kelvin sign for ``k`` or a Deseret capital
    for its small letter, is outside). Pure."""
    if not (path == base or path.is_relative_to(base)):
        return False
    have, want = path.parts, base.parts
    if len(have) < len(want):
        return False
    return all(same(a, b) for a, b in zip(have, want))


__all__ = ["fold", "same", "within"]
