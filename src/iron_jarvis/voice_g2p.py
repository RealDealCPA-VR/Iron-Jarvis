"""Words to sounds for the natural voice (next leaps 37-a): English text to
the phoneme symbols Kokoro was trained on, in plain Python.

The sounds of each word come from the misaki pronunciation lists (the
"gold" list first, then "silver"; Apache-2.0, downloaded with the voice,
``voice_model.SOURCE``), the lists Kokoro's own front end uses. What those
lists do not hold is handled here, in order: a possessive or a plural,
past or -ing form of a listed word; a hyphenated or joined word whose parts
are listed; a number (said in words); and, last, a word spelled letter by
letter. Nothing calls espeak-ng (GPL): a word no list holds is spelled, never
sent anywhere or guessed by another program.

Pure and stdlib-only: :mod:`iron_jarvis.tts_worker` imports it in the child.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

#: Kokoro's own symbol table (the publisher's ``tokenizer.json``, revision
#: ``voice_model.KOKORO_REVISION``): symbol -> id. 0 (``$``) is the pad.
VOCAB: dict[str, int] = {
    "$": 0, ";": 1, ":": 2, ",": 3, ".": 4, "!": 5, "?": 6, "—": 9, "…": 10, "\"": 11, "(": 12,
    ")": 13, "“": 14, "”": 15, " ": 16, "̃": 17, "ʣ": 18, "ʥ": 19, "ʦ": 20, "ʨ": 21, "ᵝ": 22,
    "ꭧ": 23, "A": 24, "I": 25, "O": 31, "Q": 33, "S": 35, "T": 36, "W": 39, "Y": 41, "ᵊ": 42,
    "a": 43, "b": 44, "c": 45, "d": 46, "e": 47, "f": 48, "h": 50, "i": 51, "j": 52, "k": 53,
    "l": 54, "m": 55, "n": 56, "o": 57, "p": 58, "q": 59, "r": 60, "s": 61, "t": 62, "u": 63,
    "v": 64, "w": 65, "x": 66, "y": 67, "z": 68, "ɑ": 69, "ɐ": 70, "ɒ": 71, "æ": 72, "β": 75,
    "ɔ": 76, "ɕ": 77, "ç": 78, "ɖ": 80, "ð": 81, "ʤ": 82, "ə": 83, "ɚ": 85, "ɛ": 86, "ɜ": 87,
    "ɟ": 90, "ɡ": 92, "ɥ": 99, "ɨ": 101, "ɪ": 102, "ʝ": 103, "ɯ": 110, "ɰ": 111, "ŋ": 112,
    "ɳ": 113, "ɲ": 114, "ɴ": 115, "ø": 116, "ɸ": 118, "θ": 119, "œ": 120, "ɹ": 123, "ɾ": 125,
    "ɻ": 126, "ʁ": 128, "ɽ": 129, "ʂ": 130, "ʃ": 131, "ʈ": 132, "ʧ": 133, "ʊ": 135, "ʋ": 136,
    "ʌ": 138, "ɣ": 139, "ɤ": 140, "χ": 142, "ʎ": 143, "ʒ": 147, "ʔ": 148, "ˈ": 156, "ˌ": 157,
    "ː": 158, "ʰ": 162, "ʲ": 164, "↓": 169, "→": 171, "↗": 172, "↘": 173, "ᵻ": 177,
}
#: The model reads at most 512 ids, two of them the pads.
MAX_IDS = 510
#: A piece is cut at a space or a mark before this many symbols.
PIECE_IDS = 400

#: Marks that are read as pauses (kept as they are).
PUNCT = set(";:,.!?—…\"()“”")

#: A letter said on its own (spelling a word no list holds), in Kokoro's
#: symbols. American, then the British differences.
LETTERS_US: dict[str, str] = {
    "a": "ˈA", "b": "bˈi", "c": "sˈi", "d": "dˈi", "e": "ˈi", "f": "ˈɛf", "g": "ʤˈi", "h": "ˈAʧ",
    "i": "ˈI", "j": "ʤˈA", "k": "kˈA", "l": "ˈɛl", "m": "ˈɛm", "n": "ˈɛn", "o": "ˈO", "p": "pˈi",
    "q": "kjˈu", "r": "ˈɑɹ", "s": "ˈɛs", "t": "tˈi", "u": "jˈu", "v": "vˈi", "w": "dˈʌbᵊlju",
    "x": "ˈɛks", "y": "wˈI", "z": "zˈi",
}
LETTERS_GB: dict[str, str] = {**LETTERS_US, "o": "ˈQ", "r": "ˈɑː", "z": "zˈɛd"}

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"))


def number_words(n: int) -> str:
    """An integer in words ("one thousand two hundred fifty")."""
    if n < 0:
        return "minus " + number_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else " " + _ONES[n % 10])
    if n < 1000:
        rest = n % 100
        return _ONES[n // 100] + " hundred" + ("" if rest == 0 else " " + number_words(rest))
    if n >= 10 ** 15:
        return " ".join(_ONES[int(d)] for d in str(n))
    for size, name in _SCALES:
        if n >= size:
            rest = n % size
            return number_words(n // size) + " " + name + ("" if rest == 0 else " " + number_words(rest))
    return str(n)  # pragma: no cover


_NUMBER = re.compile(r"(?<![\w.])([-−]?)([$£€]?)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(%?)")


def _say_number(m: "re.Match[str]") -> str:
    sign, money, whole, frac, pct = m.groups()
    words = number_words(int(whole.replace(",", "")))
    if frac:
        words += " point " + " ".join(_ONES[int(d)] for d in frac)
    if sign:
        words = "minus " + words
    if pct:
        words += " percent"
    if money:
        words += {"$": " dollars", "£": " pounds", "€": " euros"}[money]
    return " " + words + " "


_SYMBOLS = {"&": " and ", "+": " plus ", "=": " equals ", "@": " at ", "%": " percent ", "#": " number "}
_TOKEN = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)*|[;:,.!?—…\"()“”]")


def normalize(text: str) -> str:
    t = str(text or "")
    t = t.replace("’", "'").replace("‘", "'").replace("–", "—").replace("...", "…")
    t = re.sub(r"\s+-\s+", " — ", t)
    t = _NUMBER.sub(_say_number, t)
    for sym, words in _SYMBOLS.items():
        t = t.replace(sym, words)
    return t


def _entry(value: Any) -> "str | None":
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("DEFAULT", "NOUN", "None", "VERB", "ADJ"):
            v = value.get(key)
            if isinstance(v, str) and v:
                return v
        for v in value.values():
            if isinstance(v, str) and v:
                return v
    return None


_VOICELESS = set("ptkfθ")
_SIBILANT = set("szʃʒʧʤ")


def _ends_in(ph: str) -> str:
    stripped = ph.rstrip("ˈˌː")
    return stripped[-1] if stripped else ""


class Lexicon:
    """The gold list first, then the silver one, for one accent."""

    def __init__(self, gold: dict[str, Any], silver: "dict[str, Any] | None" = None, *, british: bool = False) -> None:
        self.gold = gold
        self.silver = silver or {}
        self.british = british
        self.letters = LETTERS_GB if british else LETTERS_US

    @classmethod
    def load(cls, where: "str | Path", *, british: bool = False) -> "Lexicon":
        pre = "gb" if british else "us"
        base = Path(where)
        gold = json.loads((base / f"{pre}_gold.json").read_text(encoding="utf-8"))
        silver = json.loads((base / f"{pre}_silver.json").read_text(encoding="utf-8"))
        return cls(gold, silver, british=british)

    def _raw(self, word: str) -> "str | None":
        for form in (word, word.lower(), word[:1].upper() + word[1:].lower()):
            for table in (self.gold, self.silver):
                if form in table:
                    got = _entry(table[form])
                    if got:
                        return got
        return None

    def _stemmed(self, word: str) -> "str | None":
        low = word.lower()
        if low.endswith("'s") and len(low) > 2:
            base = self._raw(word[:-2])
            if base:
                return base + self._s(base)
        if low.endswith("s") and len(low) > 3:
            for cut in (1, 2) if low.endswith("es") else (1,):
                base = self._raw(word[:-cut])
                if base:
                    return base + self._s(base)
        if low.endswith("ed") and len(low) > 4:
            for stem in (word[:-2], word[:-1]):
                base = self._raw(stem)
                if base:
                    last = _ends_in(base)
                    return base + ("ᵻd" if last in "td" else "t" if last in _VOICELESS | {"s", "ʃ", "ʧ"} else "d")
        if low.endswith("ing") and len(low) > 5:
            for stem in (word[:-3], word[:-3] + "e"):
                base = self._raw(stem)
                if base:
                    return base + "ɪŋ"
        return None

    @staticmethod
    def _s(base: str) -> str:
        last = _ends_in(base)
        if last in _SIBILANT:
            return "ᵻz"
        return "s" if last in _VOICELESS else "z"

    def _joined(self, word: str) -> "str | None":
        low = word.lower()
        for cut in range(len(low) - 3, 2, -1):
            head, tail = self._raw(low[:cut]), self._raw(low[cut:])
            if head and tail:
                return head + tail
        return None

    def spell(self, word: str) -> str:
        return " ".join(self.letters.get(c.lower(), "") for c in word if c.isalpha())

    def word(self, word: str) -> str:
        """One word's sounds: listed, then a form of a listed word, then its
        parts, then spelled."""
        if len(word) > 1 and word.isupper() and self._raw(word) is None:
            return self.spell(word)
        got = self._raw(word) or self._stemmed(word) or self._joined(word)
        return got if got else self.spell(word)


def phonemes(text: str, lex: Lexicon) -> str:
    """The text as Kokoro's symbols: words joined by spaces, marks kept."""
    out: list[str] = []
    for m in _TOKEN.finditer(normalize(text)):
        tok = m.group(0)
        if tok in PUNCT:
            if out and out[-1] == " ":
                out.pop()
            out.append(tok)
            out.append(" ")
            continue
        for part in tok.split("-"):
            if part:
                out.append(lex.word(part))
                out.append(" ")
    joined = "".join(out).strip()
    return "".join(c for c in joined if c in VOCAB)


def pieces(ph: str, limit: int = PIECE_IDS) -> list[str]:
    """Cut a long string of symbols at a mark or a space so each piece is at
    most ``limit`` symbols (the model reads 510)."""
    out: list[str] = []
    rest = ph.strip()
    while len(rest) > limit:
        cut = max((rest.rfind(ch, 0, limit) for ch in ".!?;:,—… "), default=-1)
        if cut <= 0:
            cut = limit
        out.append(rest[: cut + 1].strip())
        rest = rest[cut + 1:].strip()
    if rest:
        out.append(rest)
    return [p for p in out if p]


def ids(piece: str) -> list[int]:
    return [VOCAB[c] for c in piece if c in VOCAB][:MAX_IDS]
