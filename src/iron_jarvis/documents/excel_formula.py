"""Excel formula engine: parse and COMPUTE formulas without Excel.

openpyxl reads formulas but never computes them, and a formula a program wrote
has no saved result until real Excel opens the file. So "write a formula and
know what it comes to", "add up a column of formulas" and "check this total"
all need an evaluator of our own.

v1.90.0 built a small one for totals (SUM, AVERAGE, IF…). v1.465.0 rebuilt it
so a whole workbook can be worked out:

* RECALCULATION. :class:`Grid` answers a cell with its saved value, and when a
  formula cell has none it computes the formula, following references through
  other formulas and other sheets, remembering each result, and refusing a
  circular reference in words. (Before, such a cell read as blank, which
  arithmetic then treated as 0: a silently wrong number.)
* LAZY BRANCHES. The parser builds the formula first and evaluates after, so
  ``IF`` evaluates only the branch it takes and ``IFERROR`` can catch.
* THE FUNCTIONS OFFICE WORK USES (:data:`SUPPORTED`): conditional sums and
  counts, lookups, rounding, dates, text, and the loan, investment and
  depreciation functions.
* EXCEL'S OWN ARITHMETIC where it differs from Python's: ``ROUND`` rounds a
  half AWAY from zero (Python rounds to even: ``round(2.5)`` is 2, Excel's is
  3), blank cells are 0 in arithmetic, text is skipped by ``SUM`` over a
  range, comparisons of text ignore case, dates are day numbers.
* NAMES. A defined name ("TaxRate") resolves to its cell or range. Whole
  columns ("A:A") work, bounded by the sheet's used rows.

Anything outside the subset raises :class:`FormulaError` naming what it could
not do: an honest "I can't work that one out" beats a silently wrong number.
Every loop is bounded (:data:`_MAX_RANGE_CELLS`, :data:`_MAX_READS`,
:data:`_MAX_DEPTH`).
"""

from __future__ import annotations

import datetime as _dt
import math
import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

#: One range may hold at most this many cells.
_MAX_RANGE_CELLS = 200_000
#: One evaluation (a formula and everything it pulls in) may read this many.
_MAX_READS = 3_000_000
#: How deep a chain of formulas referring to formulas may go.
_MAX_DEPTH = 120

_EPOCH = _dt.datetime(1899, 12, 30)


class FormulaError(ValueError):
    """A formula this engine cannot parse or work out; the message is for the user."""


class ExcelError(FormulaError):
    """An Excel error VALUE (``#DIV/0!``, ``#N/A``…) a formula produced."""

    def __init__(self, code: str, why: str = "") -> None:
        super().__init__(f"{code}{': ' + why if why else ''}")
        self.code = code


_TOKEN_RX = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<sheet>(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)
  | (?P<func>[A-Za-z_][A-Za-z0-9_.]*)(?=\()
  | (?P<colrange>\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3})(?![A-Za-z0-9_(!])
  | (?P<cell>\$?[A-Za-z]{1,3}\$?[0-9]{1,7})(?![A-Za-z0-9_])
  | (?P<number>[0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<error>\#(?:N/A|REF!|DIV/0!|VALUE!|NAME\?|NUM!|NULL!))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><>|<=|>=|[-+*/^%&=<>(),:])
    """,
    re.VERBOSE,
)

_CELL_RX = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$")


def _col_num(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def _col_letters(n: int) -> str:
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def to_serial(v: Any) -> float:
    """A date or time as Excel's day number."""
    if isinstance(v, _dt.datetime):
        delta = v - _EPOCH
        return delta.days + delta.seconds / 86400.0
    if isinstance(v, _dt.date):
        return float((_dt.datetime(v.year, v.month, v.day) - _EPOCH).days)
    if isinstance(v, _dt.time):
        return (v.hour * 3600 + v.minute * 60 + v.second) / 86400.0
    if isinstance(v, _dt.timedelta):
        return v.total_seconds() / 86400.0
    raise FormulaError("not a date")


def from_serial(n: float) -> _dt.datetime:
    try:
        return _EPOCH + _dt.timedelta(days=float(n))
    except (OverflowError, ValueError):
        raise ExcelError("#NUM!", "not a valid date") from None


def _norm(v: Any) -> Any:
    """A cell value as the engine computes with it."""
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, int):
        return float(v)
    if isinstance(v, float):
        return v
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time, _dt.timedelta)):
        return to_serial(v)
    return str(v)


class Grid:
    """The cells of one workbook, COMPUTED where no result was saved.

    ``get(sheet, col, row)`` answers the saved value; for a formula cell with
    none it works the formula out (memoised). ``computed`` counts the cells it
    had to work out, ``failed`` maps ``Sheet!A1`` to why one could not be."""

    def __init__(self, path: "str | Path | None", *, _preloaded: Any = None) -> None:
        self._path = path
        self._wb: Any = None
        self._fwb: Any = None
        self._fast: Any = None
        self._memo: dict[tuple[str, int, int], Any] = {}
        self._stack: list[tuple[str, int, int]] = []
        self._reads = 0
        self.computed = 0
        self.failed: dict[str, str] = {}
        #: Names a caller defined (the calculator's labels), lower-cased.
        self.variables: dict[str, Any] = {}
        #: WHAT IF (v1.467.0, documents/excel_trace.py). ``overrides`` maps
        #: ``(sheet lower-cased, col, row)`` to a value used INSTEAD of the
        #: cell; ``fresh`` makes every formula cell be worked out even when
        #: Excel saved a result for it (a saved result does not know about an
        #: override). Both off: ``get`` behaves exactly as before.
        self.overrides: dict[tuple[str, int, int], Any] = {}
        self.fresh = False
        #: ARRAY FORMULAS under a what-if (v1.469.0 review). The engine does
        #: not work an array formula out: it uses the result Excel saved. Once
        #: ``overrides`` are in place that result may be OLD, so a cell an
        #: array formula holds or fills is refused (a FormulaError) unless the
        #: caller has shown the change cannot reach it. ``array_stale`` is the
        #: set of ``(sheet lower-cased, col, row)`` the change reaches; None
        #: means "not known", and then every such cell is refused.
        self.array_stale: "set[tuple[str, int, int]] | None" = None
        self._arrays: dict[str, dict[tuple[int, int], tuple[int, int, str]]] = {}
        self._array_fills: dict[str, dict[tuple[int, int], list[tuple[int, int]]]] = {}
        if path is None and _preloaded is None:  # the calculator: no workbook behind the formula
            self.sheetnames: list[str] = []
            self.active = ""
            return
        if _preloaded is not None:
            self._fast = _preloaded
        else:
            from ._xlsx_xml import load_xlsx
            from .readers import _check_ooxml_zip_bounds

            p = Path(path)  # type: ignore[arg-type]
            self._fast = load_xlsx(
                p,
                convert_dates=True,
                need_merges=False,
                check_zip=lambda zf: _check_ooxml_zip_bounds(zf, "XLSX"),
            )
        self.sheetnames = list(self._fast.sheetnames)
        self.active = self._fast.active

    # -- raw access ---------------------------------------------------------
    def _fast_sheet(self, sheet: str) -> Any:
        if self._fast is None:
            raise FormulaError("there is no workbook here, so a cell cannot be read")
        sd = self._fast.by_title.get(sheet)
        if sd is not None:
            return sd
        sd = self._fast.by_lower.get(sheet.lower())
        if sd is not None:
            return sd
        raise FormulaError(f"no sheet named {sheet!r}")

    def _sheet(self, wb: Any, sheet: str) -> Any:
        if wb is None:
            raise FormulaError("there is no workbook here, so a cell cannot be read")
        try:
            return wb[sheet]
        except KeyError:
            # Excel matches sheet names without regard to case.
            for name in wb.sheetnames:
                if name.lower() == sheet.lower():
                    return wb[name]
            raise FormulaError(f"no sheet named {sheet!r}") from None

    def _formulas(self) -> Any:
        if self._fwb is None and self._path is not None:
            from openpyxl import load_workbook

            from .readers import _check_ooxml_unpacked_size

            _check_ooxml_unpacked_size(Path(self._path), "XLSX")
            self._fwb = load_workbook(str(self._path), data_only=False, read_only=False)
        return self._fwb

    @staticmethod
    def _peek(ws: Any, row: int, col: int) -> Any:
        """A cell's value WITHOUT creating the cell. Asking the library for a
        cell that is not there makes one, so reading a far-away blank (=Z99999)
        grew the sheet, and every whole-column range after it walked 99,999
        rows."""
        held = getattr(ws, "_cells", None)
        if isinstance(held, dict):
            cell = held.get((row, col))
            return None if cell is None else cell.value
        return ws.cell(row=row, column=col).value

    def saved(self, sheet: str, col: int, row: int) -> Any:
        """The value Excel saved in the cell (None for a formula never saved)."""
        return self._fast_sheet(sheet).values.get((row, col))

    def formula(self, sheet: str, col: int, row: int) -> "str | None":
        """The cell's formula text, or None when it holds a plain value."""
        return self._fast_sheet(sheet).formulas.get((row, col))

    def is_date_cell(self, sheet: str, col: int, row: int) -> bool:
        """True when *(row, col)* carries a date/time number format."""
        return (row, col) in self._fast_sheet(sheet).date_cells

    def max_row(self, sheet: str) -> int:
        last = max(int(self._fast_sheet(sheet).max_row or 0), 1)
        if self.overrides:
            # A what-if may set a cell BELOW the data ("add an expense of 500"
            # in the first empty row). A whole-column range (B:B) is read as
            # far as this, so without the set cell =SUM(B:B) did not change.
            name = self.canon(sheet).lower()
            last = max([last] + [r for (s, _c, r) in self.overrides if s == name])
        return last

    def max_col(self, sheet: str) -> int:
        last = max(int(self._fast_sheet(sheet).max_col or 0), 1)
        if self.overrides:
            name = self.canon(sheet).lower()
            last = max([last] + [c for (s, c, _r) in self.overrides if s == name])
        return last

    def defined(self, name: str) -> "tuple[str, str] | None":
        """``(sheet, "A1" or "A1:B9")`` a defined name points at, or None."""
        if self._fast is None:
            return None
        dests = self._fast.defined_names.get(name.lower())
        if not dests:
            return None
        return dests[0]

    def canon(self, sheet: str) -> str:
        """The sheet's own name, whatever case it was written in."""
        return str(self._fast_sheet(sheet).title)

    def sheet_slice(self, start_sheet: str, end_sheet: str) -> "tuple[str, ...]":
        """Ordered sheet titles from *start_sheet* through *end_sheet* (3D range)."""
        s1 = self.canon(start_sheet)
        s2 = self.canon(end_sheet)
        i1 = self.sheetnames.index(s1)
        i2 = self.sheetnames.index(s2)
        lo, hi = (i1, i2) if i1 <= i2 else (i2, i1)
        return tuple(self.sheetnames[lo : hi + 1])

    #: An array formula's range is noted this many cells far (a whole-column
    #: spill is not walked to its end).
    _ARRAY_CELLS_NOTED = 5000

    def _array_cells(self, sheet: str) -> "dict[tuple[int, int], tuple[int, int, str]]":
        """``(col, row) -> (anchor col, anchor row, formula text)`` for every
        cell of *sheet* that an ARRAY formula holds or fills (a data table
        too). Read once per sheet from single-pass XML metadata; never raises."""
        if self._fast is None:
            return {}
        sd = self._fast_sheet(sheet)
        title = sd.title
        got = self._arrays.get(title)
        if got is not None:
            return got
        got = {}
        fills: dict[tuple[int, int], list[tuple[int, int]]] = {}
        try:
            from ._xlsx_xml import parse_range_ref

            for (r, c), (ref, text) in sd.array_formulas.items():
                parsed = parse_range_ref(ref)
                if parsed is not None:
                    r1, c1, r2, c2 = parsed
                else:
                    r1, c1, r2, c2 = r, c, r, c
                noted = 0
                others = fills.setdefault((c, r), [])
                for rr in range(r1, r2 + 1):
                    for cc in range(c1, c2 + 1):
                        got[(cc, rr)] = (c, r, text)
                        if (cc, rr) != (c, r):
                            others.append((cc, rr))
                        noted += 1
                    if noted >= self._ARRAY_CELLS_NOTED:
                        break
                got[(c, r)] = (c, r, text)
        except Exception:  # noqa: BLE001
            got, fills = {}, {}
        self._arrays[title] = got
        self._array_fills[title] = fills
        return got

    def array_formula(self, sheet: str, col: int, row: int) -> "tuple[int, int, str] | None":
        """``(anchor col, anchor row, text)`` when an array formula holds or
        fills this cell, else None."""
        return self._array_cells(sheet).get((col, row))

    def array_filled(self, sheet: str, col: int, row: int) -> "list[tuple[int, int]]":
        """The OTHER cells the array formula in this cell fills."""
        self._array_cells(sheet)
        return list(self._array_fills.get(self.canon(sheet), {}).get((col, row), ()))

    def has_arrays(self) -> bool:
        """Whether any sheet holds an array formula. BLOCKING on first use."""
        return any(self._array_cells(name) for name in self.sheetnames)

    def reset(self) -> None:
        """Forget every worked-out value (after ``overrides`` changed)."""
        self._memo.clear()
        self._stack.clear()
        self.failed.clear()
        self._reads = 0

    # -- computed access ----------------------------------------------------
    def get(self, sheet: str, col: int, row: int) -> Any:
        self._reads += 1
        if self._reads > _MAX_READS:
            raise FormulaError("this formula reads too many cells to work out here")
        if self.overrides:
            held = self.overrides.get((self.canon(sheet).lower(), col, row), _NO_OVERRIDE)
            if held is not _NO_OVERRIDE:
                return _norm(held)
            if self.fresh and (self.array_stale is None or self.array_stale):
                # An array formula is not worked out here, and the result
                # Excel saved for it does not know about the new values.
                arr = self.array_formula(sheet, col, row)
                if arr is not None and (
                    self.array_stale is None or (self.canon(sheet).lower(), col, row) in self.array_stale
                ):
                    here = f"{self.canon(sheet)}!{_col_letters(col)}{row}"
                    if (arr[0], arr[1]) == (col, row):
                        raise FormulaError(f"{here} holds an array formula, which Jarvis does not work out")
                    raise FormulaError(
                        f"{here} is filled by the array formula in {self.canon(sheet)}!{_col_letters(arr[0])}{arr[1]}, "
                        "which Jarvis does not work out"
                    )
        v = None if (self.fresh and self._is_formula(sheet, col, row)) else self.saved(sheet, col, row)
        if v is not None:
            if isinstance(v, str) and v.startswith("#") and v in _ERROR_CODES:
                raise ExcelError(v, f"saved in {sheet}!{_col_letters(col)}{row}")
            return _norm(v)
        key = (sheet, col, row)
        if key in self._memo:
            got = self._memo[key]
            if isinstance(got, FormulaError):
                raise got
            return got
        try:
            f = self.formula(sheet, col, row)
        except FormulaError:
            raise
        except Exception:  # noqa: BLE001 - no formula view: the cell is blank
            f = None
        if f is None:
            return None
        where = f"{sheet}!{_col_letters(col)}{row}"
        if key in self._stack:
            err = FormulaError(f"circular reference at {where}")
            self._memo[key] = err
            raise err
        if len(self._stack) >= _MAX_DEPTH:
            raise FormulaError(f"the chain of formulas behind {where} is too deep to work out here")
        self._stack.append(key)
        try:
            value = _evaluate(f, self, sheet)
        except FormulaError as exc:
            self._memo[key] = exc
            self.failed.setdefault(where, str(exc))
            raise
        finally:
            self._stack.pop()
        self._memo[key] = value
        self.computed += 1
        return value

    def _is_formula(self, sheet: str, col: int, row: int) -> bool:
        try:
            return self.formula(sheet, col, row) is not None
        except Exception:  # noqa: BLE001 - no formula view: read it as a value
            return False

    def close(self) -> None:
        for wb in (self._wb, self._fwb):
            try:
                if wb is not None:
                    wb.close()
            except Exception:  # noqa: BLE001
                pass


_ERROR_CODES = frozenset({"#N/A", "#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#NUM!", "#NULL!"})
_NO_OVERRIDE = object()


def _tokenize(src: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(src):
        m = _TOKEN_RX.match(src, pos)
        if m is None:
            raise FormulaError(f"cannot read the formula at {src[pos:pos + 12]!r}")
        pos = m.end()
        kind = m.lastgroup or ""
        if kind != "ws":
            tokens.append((kind, m.group(kind)))
    tokens.append(("end", ""))
    return tokens


class _Range:
    """A rectangle of cells; meaningful inside the functions that take one."""

    def __init__(self, grid: Grid, sheet: str, c1: int, r1: int, c2: int, r2: int) -> None:
        self.grid, self.sheet = grid, sheet
        self.c1, self.c2 = min(c1, c2), max(c1, c2)
        self.r1, self.r2 = min(r1, r2), max(r1, r2)
        if self.width * self.height > _MAX_RANGE_CELLS:
            raise FormulaError("range too large to evaluate")

    @property
    def width(self) -> int:
        return self.c2 - self.c1 + 1

    @property
    def height(self) -> int:
        return self.r2 - self.r1 + 1

    def cell(self, r: int, c: int) -> Any:
        """1-based within the range."""
        if not (1 <= r <= self.height and 1 <= c <= self.width):
            raise ExcelError("#REF!", "outside the range")
        return self.grid.get(self.sheet, self.c1 + c - 1, self.r1 + r - 1)

    def values(self) -> list[Any]:
        return [
            self.grid.get(self.sheet, c, r)
            for r in range(self.r1, self.r2 + 1)
            for c in range(self.c1, self.c2 + 1)
        ]

    def rows(self) -> list[list[Any]]:
        return [
            [self.grid.get(self.sheet, c, r) for c in range(self.c1, self.c2 + 1)]
            for r in range(self.r1, self.r2 + 1)
        ]


class _Range3D:
    """A 3D cross-sheet rectangle (e.g. ``Jan!B1:Mar!B1`` or ``Jan:Mar!B1``)."""

    def __init__(
        self,
        grid: Grid,
        sheets: tuple[str, ...],
        c1: int,
        r1: int,
        c2: int,
        r2: int,
    ) -> None:
        self.grid = grid
        self.sheets = sheets
        self.c1, self.c2 = min(c1, c2), max(c1, c2)
        self.r1, self.r2 = min(r1, r2), max(r1, r2)
        total = len(self.sheets) * (self.c2 - self.c1 + 1) * (self.r2 - self.r1 + 1)
        if total > _MAX_RANGE_CELLS:
            raise FormulaError("range too large to evaluate")

    def values(self) -> list[Any]:
        return [
            self.grid.get(s, c, r)
            for s in self.sheets
            for r in range(self.r1, self.r2 + 1)
            for c in range(self.c1, self.c2 + 1)
        ]


Thunk = Callable[[], Any]


class _Parser:
    """Recursive descent over the tokens. Every method returns a THUNK (a
    function that computes the value), so nothing is evaluated while parsing."""

    def __init__(self, tokens: list[tuple[str, str]], grid: Grid, sheet: str) -> None:
        self.tokens = tokens
        self.pos = 0
        self.grid = grid
        self.sheet = sheet

    def _peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def _take(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _expect(self, value: str) -> None:
        kind, val = self._take()
        if val != value:
            raise FormulaError(f"expected {value!r} but saw {val or 'the end of the formula'!r}")

    def parse(self) -> Thunk:
        node = self._comparison()
        if self._peek()[0] != "end":
            raise FormulaError(f"unexpected {self._peek()[1]!r} in the formula")
        return node

    def _comparison(self) -> Thunk:
        left = self._concat()
        while self._peek()[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self._take()[1]
            right = self._concat()
            left = (lambda a, b, o: lambda: _compare(o, a(), b()))(left, right, op)
        return left

    def _concat(self) -> Thunk:
        left = self._additive()
        while self._peek()[1] == "&":
            self._take()
            right = self._additive()
            left = (lambda a, b: lambda: _as_text(a()) + _as_text(b()))(left, right)
        return left

    def _additive(self) -> Thunk:
        left = self._multiplicative()
        while self._peek()[1] in ("+", "-"):
            op = self._take()[1]
            right = self._multiplicative()
            if op == "+":
                left = (lambda a, b: lambda: _finite(_as_num(a()) + _as_num(b())))(left, right)
            else:
                left = (lambda a, b: lambda: _finite(_as_num(a()) - _as_num(b())))(left, right)
        return left

    def _multiplicative(self) -> Thunk:
        left = self._power()
        while self._peek()[1] in ("*", "/"):
            op = self._take()[1]
            right = self._power()
            if op == "*":
                left = (lambda a, b: lambda: _finite(_as_num(a()) * _as_num(b())))(left, right)
            else:
                left = (lambda a, b: lambda: _divide(_as_num(a()), _as_num(b())))(left, right)
        return left

    def _unary(self) -> Thunk:
        if self._peek()[1] == "-":
            self._take()
            inner = self._unary()
            return lambda: -_as_num(inner())
        if self._peek()[1] == "+":
            self._take()
            return self._unary()
        return self._percent()

    def _power(self) -> Thunk:
        # EXCEL'S ORDER, measured against Excel itself (v1.465.0): a leading
        # minus binds TIGHTER than ^ (=-2^2 is 4, where most languages say -4)
        # and ^ runs LEFT to right (=2^3^2 is 64, not 512).
        left = self._unary()
        while self._peek()[1] == "^":
            self._take()
            exp = self._unary()
            left = (lambda a, b: lambda: _power(_as_num(a()), _as_num(b())))(left, exp)
        return left

    def _percent(self) -> Thunk:
        node = self._primary()
        while self._peek()[1] == "%":
            self._take()
            node = (lambda a: lambda: _as_num(a()) / 100.0)(node)
        return node

    def _primary(self) -> Thunk:
        kind, val = self._take()
        if kind == "number":
            n = float(val)
            return lambda: n
        if kind == "string":
            s = val[1:-1].replace('""', '"')
            return lambda: s
        if kind == "error":
            return lambda: _raise(ExcelError(val))
        if val == "(":
            inner = self._comparison()
            self._expect(")")
            return inner
        if kind == "sheet":
            name = _unquote_sheet_token(val)
            ck, cv = self._take()
            if ":" in name and not self._has_sheet(name):
                s1, s2 = name.split(":", 1)
                if ck != "cell":
                    raise FormulaError(f"expected a cell after {name!r}!")
                return self._ref_3d(s1, s2, cv)
            if ck == "colrange":
                return self._colrange(name, cv)
            if ck != "cell":
                raise FormulaError(f"expected a cell after {name!r}!")
            return self._ref(name, cv)
        if kind == "colrange":
            return self._colrange(self.sheet, val)
        if kind == "cell":
            # Excel native 3D range with cell-like sheet names (e.g. Q1:Q4!B2, FY1:FY4!A1:C1)
            if (
                self._peek() == ("op", ":")
                and self.pos + 1 < len(self.tokens)
                and self.tokens[self.pos + 1][0] == "sheet"
            ):
                self._take()  # :
                _, sheet2_tok = self._take()
                s2 = _unquote_sheet_token(sheet2_tok)
                ck, cv = self._take()
                if ck != "cell":
                    raise FormulaError(f"expected a cell after {val}:{s2}!")
                return self._ref_3d(val, s2, cv)
            return self._ref(self.sheet, val)
        if kind == "func":
            self._take()  # (
            args: list[Thunk] = []
            if self._peek()[1] != ")":
                args.append(self._argument())
                while self._peek()[1] == ",":
                    self._take()
                    args.append(self._argument())
            self._expect(")")
            name = val.upper()
            if name.startswith("_XLFN."):
                name = name[6:]
            return lambda: _call(name, args, self.grid)
        if kind == "ident":
            # Excel native 3D range syntax: Jan:Mar!B1 or Jan:Mar!B1:C5
            if (
                self._peek() == ("op", ":")
                and self.pos + 1 < len(self.tokens)
                and self.tokens[self.pos + 1][0] == "sheet"
            ):
                self._take()  # :
                _, sheet2_tok = self._take()
                s2 = _unquote_sheet_token(sheet2_tok)
                ck, cv = self._take()
                if ck != "cell":
                    raise FormulaError(f"expected a cell after {val}:{s2}!")
                return self._ref_3d(val, s2, cv)
            upper = val.upper()
            if upper == "TRUE":
                return lambda: True
            if upper == "FALSE":
                return lambda: False
            if val.lower() in self.grid.variables:
                held = self.grid.variables[val.lower()]
                return lambda: held
            target = self.grid.defined(val)
            if target is None:
                raise FormulaError(
                    f"{val!r} is not a cell, a function or a name this workbook defines"
                )
            sheet, coord = target
            return self._named(sheet, coord)
        raise FormulaError(f"unexpected {val or 'end of formula'!r}")

    def _has_sheet(self, name: str) -> bool:
        low = name.lower()
        return any(s.lower() == low for s in self.grid.sheetnames)

    def _argument(self) -> Thunk:
        # An omitted argument ("IF(A1,,0)") is a blank.
        if self._peek()[1] in (",", ")"):
            return lambda: None
        return self._comparison()

    def _named(self, sheet: str, coord: str) -> Thunk:
        parts = coord.split(":")
        ma = _CELL_RX.match(parts[0])
        if ma is None:
            raise FormulaError(f"the name points at {coord!r}, which is not a cell or a range")
        c1, r1 = _col_num(ma.group(1)), int(ma.group(2))
        if len(parts) == 1:
            grid = self.grid
            return lambda: grid.get(sheet, c1, r1)
        mb = _CELL_RX.match(parts[1])
        if mb is None:
            raise FormulaError(f"the name points at {coord!r}, which is not a cell or a range")
        rng = _Range(self.grid, sheet, c1, r1, _col_num(mb.group(1)), int(mb.group(2)))
        return lambda: rng

    def _colrange(self, sheet: str, text: str) -> Thunk:
        a, b = text.replace("$", "").split(":")
        grid = self.grid

        def build() -> _Range:
            return _Range(grid, sheet, _col_num(a), 1, _col_num(b), max(1, grid.max_row(sheet)))

        return build

    def _ref_3d(self, sheet1: str, sheet2: str, first: str) -> Thunk:
        ma = _CELL_RX.match(first)
        assert ma is not None
        c1, r1 = _col_num(ma.group(1)), int(ma.group(2))
        c2, r2 = c1, r1
        if self._peek()[1] == ":":
            self._take()
            nk, nv = self._take()
            if nk != "cell":
                raise FormulaError("expected a cell after ':' in a 3D range")
            mb = _CELL_RX.match(nv)
            assert mb is not None
            c2, r2 = _col_num(mb.group(1)), int(mb.group(2))
        grid = self.grid

        def build() -> _Range3D:
            sheets = grid.sheet_slice(sheet1, sheet2)
            return _Range3D(grid, sheets, c1, r1, c2, r2)

        return build

    def _ref(self, sheet: str, first: str) -> Thunk:
        """A cell's value, or a range (2D or 3D cross-sheet) when a ':' follows."""
        ma = _CELL_RX.match(first)
        assert ma is not None  # the tokenizer only produces valid cells
        c1, r1 = _col_num(ma.group(1)), int(ma.group(2))
        grid = self.grid
        if self._peek()[1] == ":":
            self._take()
            nk, nv = self._take()
            sheet2: str | None = None
            if nk == "sheet":
                sheet2 = _unquote_sheet_token(nv)
                nk, nv = self._take()
            if nk != "cell":
                raise FormulaError("expected a cell after ':' in a range")
            mb = _CELL_RX.match(nv)
            assert mb is not None
            c2, r2 = _col_num(mb.group(1)), int(mb.group(2))
            if sheet2 is not None and sheet2.lower() != sheet.lower():
                def build_3d() -> _Range3D:
                    sheets = grid.sheet_slice(sheet, sheet2)
                    return _Range3D(grid, sheets, c1, r1, c2, r2)

                return build_3d
            rng = _Range(grid, sheet, c1, r1, c2, r2)
            return lambda: rng
        return lambda: grid.get(sheet, c1, r1)


def _unquote_sheet_token(token_val: str) -> str:
    name = token_val[:-1]
    if name.startswith("'") and name.endswith("'"):
        return name[1:-1].replace("''", "'")
    return name


def _raise(exc: Exception) -> Any:
    raise exc


# ----------------------------------------------------------------- values ----


_NUMBER_TEXT_RX = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_UNSIGNED_NUMBER_RX = re.compile(r"^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_UNSIGNED_COMMA_NUMBER_RX = re.compile(r"^(?:\d{1,3}(?:,\d{3})+(?:\.\d*)?)$")
_ISO_DATE_RX = re.compile(
    r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$"
)
_US_DATE_RX = re.compile(r"^(\d{1,2})([/-])(\d{1,2})\2(\d{4})$")
_MONTH_NAME_FMTS = ("%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d-%B-%Y", "%b %d %Y", "%B %d %Y")
_CURRENCY_SYMS = ("$", "€", "£", "¥")


def _parse_numeric_text(s: str) -> "float | None":
    """Parse plain, comma-grouped, currency (``$8,000``), accounting negative
    (``($1,234.50)``, ``(500.00)``), or percent (``7.25%``) text into a finite
    float, or return ``None`` when *s* is not a valid spreadsheet number."""
    text = s.strip()
    if not text:
        return None
    neg_paren = False
    has_currency = False
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if not inner or inner[0] in ("+", "-"):
            return None
        neg_paren = True
        text = inner
    elif text[0] in _CURRENCY_SYMS and len(text) > 3 and text[1:].strip().startswith("(") and text.endswith(")"):
        # e.g. "$(1,234.50)"
        inner = text[1:].strip()[1:-1].strip()
        if not inner or inner[0] in ("+", "-"):
            return None
        neg_paren = True
        has_currency = True
        text = inner

    percent = text.endswith("%")
    if percent:
        if has_currency:
            return None
        text = text[:-1].strip()
        if not text:
            return None

    sign = -1.0 if neg_paren else 1.0
    has_sign = neg_paren
    if not has_sign and text[0] in ("+", "-"):
        if text[0] == "-":
            sign = -1.0
        has_sign = True
        text = text[1:].strip()
        if not text:
            return None

    if text[0] in _CURRENCY_SYMS:
        if has_currency or percent:
            return None
        has_currency = True
        text = text[1:].strip()
        if not text:
            return None
        if not has_sign and text[0] in ("+", "-"):
            if text[0] == "-":
                sign = -1.0
            has_sign = True
            text = text[1:].strip()
            if not text:
                return None

    if "," in text:
        if _UNSIGNED_COMMA_NUMBER_RX.match(text) is None:
            return None
        digits = text.replace(",", "")
    else:
        if _UNSIGNED_NUMBER_RX.match(text) is None:
            return None
        digits = text
    try:
        val = float(digits)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    val = sign * val
    if percent:
        val /= 100.0
    if not math.isfinite(val):
        return None
    return 0.0 if val == 0 else val


def _parse_date_text(s: str) -> "float | None":
    """Parse ISO (``2026-01-01``), US (``1/1/2026``), or month-name date text
    into an Excel 1900 date serial float, or return ``None``."""
    text = s.strip()
    if not text or len(text) > 40:
        return None
    m = _ISO_DATE_RX.match(text)
    if m is not None:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1900 <= y <= 9999):
            return None
        try:
            if m.group(4) is not None:
                dt = _dt.datetime(y, mo, d, int(m.group(4)), int(m.group(5)), int(m.group(6) or 0))
                return to_serial(dt)
            return to_serial(_dt.date(y, mo, d))
        except ValueError:
            return None
    m_us = _US_DATE_RX.match(text)
    if m_us is not None:
        mo, d, y = int(m_us.group(1)), int(m_us.group(3)), int(m_us.group(4))
        if not (1900 <= y <= 9999):
            return None
        try:
            return to_serial(_dt.date(y, mo, d))
        except ValueError:
            return None
    if any(ch.isalpha() for ch in text):
        for fmt in _MONTH_NAME_FMTS:
            try:
                dt = _dt.datetime.strptime(text, fmt)
                if 1900 <= dt.year <= 9999:
                    return to_serial(dt.date())
            except ValueError:
                continue
    return None


def _parse_numeric_or_date_text(s: str) -> "float | None":
    """Parse numeric, currency, accounting, percent, or date text into a float."""
    num = _parse_numeric_text(s)
    if num is not None:
        return num
    return _parse_date_text(s)


def _as_num(v: Any) -> float:
    if isinstance(v, _Range3D):
        raise FormulaError("a 3D cross-sheet range can only be used inside aggregate functions")
    if isinstance(v, _Range):
        if v.width == 1 and v.height == 1:
            return _as_num(v.cell(1, 1))
        raise FormulaError("a range can only be used inside SUM/AVERAGE/… functions")
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        if not math.isfinite(v):
            # A cell that holds NaN or infinity: no spreadsheet number at all.
            raise FormulaError("a cell holds a number that is not a number, so this cannot be worked out")
        return float(v)
    text = str(v).strip()
    parsed = _parse_numeric_text(text)
    if parsed is None:
        raise ExcelError("#VALUE!", f"cannot use text {text[:40]!r} as a number")
    return parsed


def _as_date_serial(v: Any) -> float:
    """Convert a serial number, date object, or ISO/US date string to a serial."""
    v = _scalar(v)
    if isinstance(v, str):
        ds = _parse_date_text(v)
        if ds is not None:
            return ds
    return _as_num(v)


def _as_text(v: Any) -> str:
    if isinstance(v, _Range3D):
        raise FormulaError("a 3D cross-sheet range cannot be used as text")
    if isinstance(v, _Range):
        if v.width == 1 and v.height == 1:
            return _as_text(v.cell(1, 1))
        raise FormulaError("a range cannot be used as text")
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return _number_text(v)
    return str(v)


def _finite(v: Any, why: str = "the number is out of range") -> float:
    """Require a finite real float; raise Excel ``#NUM!`` on complex/inf/nan."""
    if isinstance(v, complex):
        raise ExcelError("#NUM!", why)
    f = float(v)
    if not math.isfinite(f):
        raise ExcelError("#NUM!", why)
    return f


def _fsum(items: Any) -> float:
    try:
        return _finite(math.fsum(items))
    except OverflowError:
        raise ExcelError("#NUM!", "the number is out of range") from None


def _number_text(v: float) -> str:
    if not math.isfinite(v):
        raise ExcelError("#NUM!", "the number is out of range")
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(round(v, 10)).rstrip("0").rstrip(".") if "e" not in repr(v) else repr(v)


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        low = v.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
        raise ExcelError("#VALUE!", f"cannot use text {v[:40]!r} as true or false")
    return _as_num(v) != 0


def _scalar(v: Any) -> Any:
    if isinstance(v, _Range3D):
        raise FormulaError("a 3D cross-sheet range was given where one value is needed")
    if isinstance(v, _Range):
        if v.width == 1 and v.height == 1:
            return v.cell(1, 1)
        raise FormulaError("a range was given where one value is needed")
    return v


def _divide(a: float, b: float) -> float:
    if b == 0:
        raise ExcelError("#DIV/0!", "division by zero")
    return _finite(a / b)


def _power(a: float, b: float) -> float:
    if a == 0 and b == 0:
        raise ExcelError("#NUM!", "0 to the power 0")      # Excel: =0^0 is #NUM!
    if a == 0 and b < 0:
        raise ExcelError("#DIV/0!", "0 to a negative power")
    try:
        out = a ** b
    except (OverflowError, ZeroDivisionError):
        raise ExcelError("#NUM!", "the power is out of range") from None
    if isinstance(out, complex):
        # A negative number to a power that is not whole. Excel works some
        # of these out (=(-8)^(1/3) is -2) and refuses others (#NUM!): which
        # is not worked out here, so no clean number and no error is claimed.
        raise FormulaError("a negative number to a power that is not whole cannot be worked out here")
    return _finite(out, "the power is out of range")


def _rank(v: Any) -> tuple[int, Any]:
    """Excel's order across kinds: numbers, then text, then TRUE/FALSE."""
    v = _scalar(v)
    if isinstance(v, bool):
        return (2, v)
    if isinstance(v, str):
        return (1, v.lower())
    # Excel compares numbers at the 15 significant digits it keeps, so
    # 0.1+0.2=0.3 is TRUE there. (Measured against Excel.)
    return (0, float(f"{_as_num(v):.15g}"))


def _compare(op: str, a: Any, b: Any) -> bool:
    a, b = _scalar(a), _scalar(b)
    # A blank compares as 0 to a number and as "" to text.
    if a is None:
        a = "" if isinstance(b, str) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else 0.0
    ka, kb = _rank(a), _rank(b)
    if op == "=":
        return ka == kb
    if op == "<>":
        return ka != kb
    return {"<": ka < kb, ">": ka > kb, "<=": ka <= kb, ">=": ka >= kb}[op]


def excel_round(value: float, digits: int = 0, mode: str = ROUND_HALF_UP) -> float:
    """ROUND as Excel does it: a half goes AWAY from zero, and the number is
    read as the decimal a person sees (2.675 rounds to 2.68, not 2.67)."""
    try:
        # Excel keeps 15 significant digits, and rounds what those say:
        # 750*7.25% is 54.37499999999999 in binary and 54.375 to Excel, so
        # ROUND(...,2) is 54.38 there. (Measured against Excel.)
        d = Decimal(f"{float(value):.15g}")
        quantum = Decimal(1).scaleb(-int(digits))
        return _finite(d.quantize(quantum, rounding=mode), "cannot round that number")
    except (InvalidOperation, ValueError, OverflowError):
        raise ExcelError("#NUM!", "cannot round that number") from None


def _flat(args: list[Any]) -> list[Any]:
    out: list[Any] = []
    for a in args:
        if isinstance(a, (_Range, _Range3D)):
            out.extend(a.values())
        else:
            out.append(a)
    return out


def _count(args: list[Any], *, numbers_only: bool) -> float:
    """COUNT and COUNTA. A cell of a range that holds an ERROR does not make
    the count an error (Excel: COUNT skips it, COUNTA counts it); every
    other function over that range still gives the error."""
    n = 0
    for a in args:
        if isinstance(a, _Range3D):
            for s in a.sheets:
                for r in range(a.r1, a.r2 + 1):
                    for c in range(a.c1, a.c2 + 1):
                        try:
                            v = a.grid.get(s, c, r)
                        except ExcelError:
                            n += 0 if numbers_only else 1
                            continue
                        if numbers_only:
                            n += isinstance(v, (int, float)) and not isinstance(v, bool)
                        else:
                            n += v is not None and v != ""
        elif isinstance(a, _Range):
            for r in range(a.r1, a.r2 + 1):
                for c in range(a.c1, a.c2 + 1):
                    try:
                        v = a.grid.get(a.sheet, c, r)
                    except ExcelError:
                        n += 0 if numbers_only else 1
                        continue
                    if numbers_only:
                        n += isinstance(v, (int, float)) and not isinstance(v, bool)
                    else:
                        n += v is not None and v != ""
        elif numbers_only:
            if a is not None:
                _as_num(a)      # a literal argument must be a number, as before
                n += 1
        else:
            n += a is not None and a != ""
    return float(n)


def _numeric_items(args: list[Any]) -> list[float]:
    """The NUMERIC items of the arguments, Excel-style: inside a range, text,
    blanks and TRUE/FALSE are skipped; a literal argument must be a number."""
    out: list[float] = []
    for a in args:
        if isinstance(a, (_Range, _Range3D)):
            for v in a.values():
                if isinstance(v, bool) or v is None or isinstance(v, str):
                    continue
                if isinstance(v, (int, float)):
                    out.append(float(v))
        elif a is not None:
            out.append(_as_num(a))
    return out


def _criterion(crit: Any) -> Callable[[Any], bool]:
    """A SUMIF/COUNTIF criterion as a test: ">=100", ">=2026-01-01", ">=$8,000", "west*", 5."""
    crit = _scalar(crit)
    op, want = "=", crit
    if isinstance(crit, str):
        m = re.match(r"^(<>|<=|>=|=|<|>)(.*)$", crit, re.S)
        if m:
            op, want = m.group(1), m.group(2)
        if str(want).strip() != "":
            parsed_want = _parse_numeric_or_date_text(str(want))
            if parsed_want is not None and math.isfinite(parsed_want):
                want = parsed_want
    if isinstance(want, bool):
        return lambda v: (v is want) if op == "=" else (v is not want)
    if isinstance(want, (int, float)) and math.isfinite(float(want)):
        target = float(f"{float(want):.15g}")

        def num_test(v: Any) -> bool:
            if isinstance(v, bool) or v is None or isinstance(v, str):
                if isinstance(v, str):
                    parsed_v = _parse_numeric_or_date_text(v)
                    if parsed_v is None or not math.isfinite(parsed_v):
                        return op == "<>"
                    v = parsed_v
                else:
                    return op == "<>"
            elif not math.isfinite(float(v)):
                return op == "<>"
            val = float(f"{float(v):.15g}")
            return {"=": val == target, "<>": val != target, "<": val < target,
                    ">": val > target, "<=": val <= target, ">=": val >= target}[op]

        return num_test
    text = str(want if want is not None else "").lower()
    if op in ("=", "<>") and ("*" in text or "?" in text or "~*" in text or "~?" in text or "~~" in text):
        tokens = _compile_excel_wildcard(text)
        return lambda v: _match_excel_wildcard(tokens, _as_text(v).lower()) is (op == "=")

    def text_test(v: Any) -> bool:
        s = "" if v is None else _as_text(v).lower()
        return {"=": s == text, "<>": s != text, "<": s < text,
                ">": s > text, "<=": s <= text, ">=": s >= text}[op]

    return text_test


def _compile_excel_wildcard(pattern: str) -> list[tuple[str, str]]:
    """Compile an Excel wildcard criterion (``*``, ``?``, and ``~`` escapes)
    into a collapsed token stream for linear/quadratic matching without regex
    backtracking (C13-B11)."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "~" and i + 1 < n and pattern[i + 1] in ("*", "?", "~"):
            tokens.append(("lit", pattern[i + 1]))
            i += 2
        elif ch == "*":
            if not tokens or tokens[-1][0] != "star":
                tokens.append(("star", ""))
            i += 1
        elif ch == "?":
            tokens.append(("qmark", ""))
            i += 1
        else:
            tokens.append(("lit", ch))
            i += 1
    return tokens


def _match_excel_wildcard(tokens: list[tuple[str, str]], s: str) -> bool:
    """Two-pointer O(len(s) * len(tokens)) worst-case Excel wildcard matcher
    (zero exponential backtracking, C13-B11)."""
    ti = 0
    si = 0
    tn = len(tokens)
    sn = len(s)
    star_ti = -1
    star_si = -1
    while si < sn:
        if ti < tn:
            kind, lit = tokens[ti]
            if kind == "star":
                star_ti = ti
                star_si = si
                ti += 1
                continue
            if kind == "qmark" or (kind == "lit" and s[si] == lit):
                ti += 1
                si += 1
                continue
        if star_ti != -1:
            ti = star_ti + 1
            star_si += 1
            si = star_si
            continue
        return False
    while ti < tn and tokens[ti][0] == "star":
        ti += 1
    return ti == tn


def _need_range(v: Any, what: str) -> _Range:
    if isinstance(v, _Range3D):
        raise FormulaError(f"{what} does not support 3D cross-sheet ranges")
    if not isinstance(v, _Range):
        raise FormulaError(f"{what} needs a range of cells")
    return v


def _ifs_mask(pairs: list[Any]) -> list[bool]:
    if len(pairs) % 2:
        raise FormulaError("the ranges and criteria must come in pairs")
    mask: "list[bool] | None" = None
    for i in range(0, len(pairs), 2):
        values = _need_range(pairs[i], "a criteria range").values()
        test = _criterion(pairs[i + 1])
        hits = [test(v) for v in values]
        if mask is None:
            mask = hits
        elif len(hits) != len(mask):
            raise ExcelError("#VALUE!", "the ranges are not the same size")
        else:
            mask = [a and b for a, b in zip(mask, hits)]
    return mask or []


def _date_of(v: Any) -> _dt.datetime:
    n = _as_date_serial(v)
    if n < 0:
        raise ExcelError("#NUM!", "a date cannot be a negative number")     # Excel: =YEAR(-5) is #NUM!
    return from_serial(n)


def _add_months(d: _dt.datetime, months: int) -> tuple[int, int]:
    total = d.year * 12 + (d.month - 1) + months
    return total // 12, total % 12 + 1


def _month_end(year: int, month: int) -> int:
    nxt = _dt.date(year + (month == 12), month % 12 + 1, 1)
    return (nxt - _dt.timedelta(days=1)).day


def _irr(flows: list[float], guess: float) -> float:
    if not any(f > 0 for f in flows) or not any(f < 0 for f in flows):
        raise ExcelError("#NUM!", "IRR needs at least one payment and one receipt")

    def npv(rate: float) -> float:
        base = 1.0 + rate
        if base <= 0:
            raise OverflowError
        terms: list[float] = []
        for i, f in enumerate(flows):
            term = f / (base ** i)
            if not math.isfinite(term):
                raise OverflowError
            terms.append(term)
        total = math.fsum(terms)
        if not math.isfinite(total):
            raise OverflowError
        return total

    rate = guess
    for _ in range(60):  # Newton, as Excel does
        if rate <= -1:
            break
        try:
            value = npv(rate)
            base = 1.0 + rate
            slope_terms: list[float] = []
            for i, f in enumerate(flows):
                st = -i * f / (base ** (i + 1))
                if not math.isfinite(st):
                    raise OverflowError
                slope_terms.append(st)
            slope = math.fsum(slope_terms)
            if not math.isfinite(slope) or slope == 0:
                break
            nxt = rate - value / slope
            if not math.isfinite(nxt):
                break
        except (OverflowError, ZeroDivisionError):
            break
        if abs(nxt - rate) < 1e-12:
            return nxt
        rate = nxt
    lo, hi = -0.999999, 10.0  # then bisection
    flo: float | None = None
    for cand_lo in (lo, -0.999, -0.99, -0.9, -0.5, 0.0):
        try:
            flo = npv(cand_lo)
            lo = cand_lo
            break
        except (OverflowError, ZeroDivisionError):
            continue
    try:
        fhi = npv(hi)
    except (OverflowError, ZeroDivisionError):
        raise ExcelError("#NUM!", "IRR did not settle on an answer") from None
    if flo is None:
        raise ExcelError("#NUM!", "IRR did not settle on an answer")
    if flo == 0.0:
        return lo
    if fhi == 0.0:
        return hi
    if (flo < 0) == (fhi < 0):
        raise ExcelError("#NUM!", "IRR did not settle on an answer")
    for _ in range(300):
        mid = (lo + hi) / 2
        try:
            fm = npv(mid)
        except (OverflowError, ZeroDivisionError):
            raise ExcelError("#NUM!", "IRR did not settle on an answer") from None
        if fm == 0.0 or abs(fm) < 1e-12 or hi - lo < 1e-14:
            return mid
        if (flo < 0) != (fm < 0):
            hi, fhi = mid, fm
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2


def _text_format(value: Any, fmt: str) -> str:
    f = fmt.strip()
    low = f.lower()
    if any(k in low for k in ("yy", "dd", "mmm")) or low in ("m/d/yyyy", "mm/dd/yyyy"):
        d = _date_of(value)
        out = low
        for token, piece in (("yyyy", f"{d.year:04d}"), ("mmmm", d.strftime("%B")), ("mmm", d.strftime("%b")),
                             ("mm", f"{d.month:02d}"), ("dd", f"{d.day:02d}"), ("yy", f"{d.year % 100:02d}")):
            out = out.replace(token, piece)
        out = re.sub(r"(?<![0-9A-Za-z])m(?![0-9A-Za-z])", str(d.month), out)
        return re.sub(r"(?<![0-9A-Za-z])d(?![0-9A-Za-z])", str(d.day), out)
    m = re.fullmatch(r"(\$?)(#,##0|0)(?:\.(0+))?(%?)", f)
    if not m:
        raise FormulaError(f"TEXT with the format {fmt!r} is not supported here")
    num = _as_num(value) * (100 if m.group(4) else 1)
    digits = len(m.group(3) or "")
    rounded = excel_round(num, digits)
    body = f"{rounded:,.{digits}f}" if m.group(2).startswith("#") else f"{rounded:.{digits}f}"
    if body.startswith("-"):
        return "-" + m.group(1) + body[1:] + m.group(4)
    return m.group(1) + body + m.group(4)


#: Every function this engine works out.
SUPPORTED: tuple[str, ...] = (
    "ABS", "AND", "AVERAGE", "AVERAGEIF", "AVERAGEIFS", "CEILING", "CONCAT", "CONCATENATE",
    "COUNT", "COUNTA", "COUNTBLANK", "COUNTIF", "COUNTIFS", "DATE", "DAY", "DAYS", "DDB",
    "EDATE", "EOMONTH", "FALSE", "FLOOR", "FV", "HLOOKUP", "IF", "IFERROR", "IFNA", "INDEX",
    "INT", "IRR", "ISBLANK", "ISERROR", "ISNA", "ISNUMBER", "ISTEXT", "LARGE", "LEFT", "LEN",
    "LOWER", "MATCH", "MAX", "MAXIFS", "MEDIAN", "MID", "MIN", "MINIFS", "MOD", "MONTH", "NA",
    "NOT", "NPV", "OR", "PMT", "POWER", "PRODUCT", "PROPER", "PV", "RIGHT", "ROUND",
    "ROUNDDOWN", "ROUNDUP", "SIGN", "SLN", "SMALL", "SQRT", "SUBTOTAL", "SUM", "SUMIF",
    "SUMIFS", "SUMPRODUCT", "SYD", "TEXT", "TODAY", "TRIM", "TRUE", "TRUNC", "UPPER", "VALUE",
    "VLOOKUP", "XLOOKUP", "YEAR",
)

_LAZY = frozenset({"IF", "IFERROR", "IFNA", "AND", "OR", "ISERROR", "ISNA"})
_KNOWN = frozenset(SUPPORTED)


def _not_supported(name: str) -> FormulaError:
    return FormulaError(
        f"function {name} is not supported by the checker — it cannot be worked out here. "
        f"Supported: {', '.join(SUPPORTED)}"
    )


def _call(name: str, thunks: list[Thunk], grid: Grid) -> Any:
    if name in _LAZY:
        return _call_lazy(name, thunks)
    try:
        result = _call_inner(name, thunks, grid)
    except (OverflowError, ZeroDivisionError):
        raise ExcelError("#NUM!", "the number is out of range") from None
    if isinstance(result, complex) or (isinstance(result, float) and not math.isfinite(result)):
        raise ExcelError("#NUM!", "the number is out of range")
    return result


def _call_inner(name: str, thunks: list[Thunk], grid: Grid) -> Any:  # noqa: C901 - one flat table
    if name not in _KNOWN:
        # Refused BEFORE its arguments are worked out: a function this
        # engine does not know may never look at some of them (CHOOSE works
        # out only the one it picks), so an error in an argument is not the
        # formula's result. =CHOOSE(1,5,1/0) is 5 in Excel.
        raise _not_supported(name)
    args = [t() for t in thunks]
    n = len(args)

    def need(lo: int, hi: "int | None" = None) -> None:
        top = lo if hi is None else hi
        if not (lo <= n <= top):
            span = str(lo) if lo == top else f"{lo} to {top}"
            raise FormulaError(f"{name} takes {span} argument(s), not {n}")

    if name == "SUM":
        return _fsum(_numeric_items(args))
    if name == "PRODUCT":
        items = _numeric_items(args)
        if not items:
            return 0.0      # Excel: the product of no numbers at all is 0
        out = 1.0
        for v in items:
            out = _finite(out * v)
        return out
    if name == "AVERAGE":
        items = _numeric_items(args)
        if not items:
            raise ExcelError("#DIV/0!", "AVERAGE of no numeric values")
        return _finite(_fsum(items) / len(items))
    if name == "MEDIAN":
        items = sorted(_numeric_items(args))
        if not items:
            raise ExcelError("#NUM!", "MEDIAN of no numeric values")
        mid = len(items) // 2
        return items[mid] if len(items) % 2 else _finite((items[mid - 1] + items[mid]) / 2)
    if name == "MIN":
        items = _numeric_items(args)
        return min(items) if items else 0.0
    if name == "MAX":
        items = _numeric_items(args)
        return max(items) if items else 0.0
    if name in ("LARGE", "SMALL"):
        need(2)
        items = sorted(_numeric_items(args[:1]), reverse=name == "LARGE")
        k = int(_as_num(args[1]))
        if not 1 <= k <= len(items):
            raise ExcelError("#NUM!", f"{name} has no item number {k}")
        return items[k - 1]
    if name == "COUNT":
        return _count(args, numbers_only=True)
    if name == "COUNTA":
        return _count(args, numbers_only=False)
    if name == "COUNTBLANK":
        need(1)
        return float(sum(1 for v in _need_range(args[0], name).values() if v is None or v == ""))
    if name == "ABS":
        need(1)
        return abs(_as_num(args[0]))
    if name == "SIGN":
        need(1)
        x = _as_num(args[0])
        return float((x > 0) - (x < 0))
    if name == "SQRT":
        need(1)
        x = _as_num(args[0])
        if x < 0:
            raise ExcelError("#NUM!", "square root of a negative number")
        return math.sqrt(x)
    if name == "POWER":
        need(2)
        return _power(_as_num(args[0]), _as_num(args[1]))
    if name == "MOD":
        need(2)
        a, b = _as_num(args[0]), _as_num(args[1])
        if b == 0:
            raise ExcelError("#DIV/0!", "MOD by zero")
        q = _divide(a, b)
        return _finite(a - b * math.floor(q))
    if name == "INT":
        need(1)
        return float(math.floor(_as_num(args[0])))
    if name in ("ROUND", "ROUNDUP", "ROUNDDOWN", "TRUNC"):
        need(1, 2)
        digits = int(_as_num(args[1])) if n == 2 else 0
        mode = {"ROUND": ROUND_HALF_UP, "ROUNDUP": ROUND_UP}.get(name, ROUND_DOWN)
        return excel_round(_as_num(args[0]), digits, mode)
    if name in ("CEILING", "FLOOR"):
        need(1, 2)
        x = _as_num(args[0])
        step = _as_num(args[1]) if n == 2 else 1.0
        # Excel's own rules: a positive number with a negative step is #NUM!;
        # FLOOR by 0 is #DIV/0! (CEILING by 0 is 0).
        if x > 0 and step < 0:
            raise ExcelError("#NUM!", f"{name} of a positive number needs a positive step")
        if step == 0:
            if name == "FLOOR" and x != 0:
                raise ExcelError("#DIV/0!", "FLOOR by zero")
            return 0.0
        try:
            q = Decimal(repr(x)) / Decimal(repr(step))
            whole = q.to_integral_value(rounding="ROUND_CEILING" if name == "CEILING" else "ROUND_FLOOR")
            return _finite(float(whole * Decimal(repr(step))))
        except (InvalidOperation, ValueError, OverflowError, ZeroDivisionError):
            raise ExcelError("#NUM!", f"{name}: the number is out of range") from None
    if name == "NOT":
        need(1)
        return not _as_bool(_scalar(args[0]))
    if name == "TRUE":
        return True
    if name == "FALSE":
        return False
    if name == "NA":
        raise ExcelError("#N/A")
    if name == "SUBTOTAL":
        if n < 2:
            raise FormulaError("SUBTOTAL takes (function_num, range…)")
        fn = int(_as_num(args[0])) % 100
        table = {1: "AVERAGE", 2: "COUNT", 3: "COUNTA", 4: "MAX", 5: "MIN", 6: "PRODUCT", 9: "SUM"}
        if fn not in table:
            raise FormulaError(f"SUBTOTAL({fn}, …) is not supported (9 = sum, 1 = average)")
        rest = args[1:]
        return _call(table[fn], [(lambda v: lambda: v)(a) for a in rest], grid)
    if name == "SUMPRODUCT":
        if not args:
            raise FormulaError("SUMPRODUCT needs at least one range")
        cols = [_need_range(a, name).values() for a in args]
        if len({len(c) for c in cols}) != 1:
            raise ExcelError("#VALUE!", "the ranges are not the same size")
        total = []
        for row in zip(*cols):
            p = 1.0
            for v in row:
                p = _finite(p * (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0))
            total.append(p)
        return _fsum(total)
    if name in ("SUMIF", "AVERAGEIF"):
        need(2, 3)
        crit_range = _need_range(args[0], name)
        values = (_need_range(args[2], name) if n == 3 else crit_range).values()
        test = _criterion(args[1])
        picked = [float(v) for c, v in zip(crit_range.values(), values)
                  if test(c) and isinstance(v, (int, float)) and not isinstance(v, bool)]
        if name == "SUMIF":
            return _fsum(picked)
        if not picked:
            raise ExcelError("#DIV/0!", "no cells matched")
        return _finite(_fsum(picked) / len(picked))
    if name == "COUNTIF":
        need(2)
        test = _criterion(args[1])
        return float(sum(1 for v in _need_range(args[0], name).values() if test(v)))
    if name == "COUNTIFS":
        return float(sum(_ifs_mask(args)))
    if name in ("SUMIFS", "AVERAGEIFS", "MAXIFS", "MINIFS"):
        if n < 3:
            raise FormulaError(f"{name} takes a range, then pairs of range and criterion")
        values = _need_range(args[0], name).values()
        mask = _ifs_mask(args[1:])
        if len(mask) != len(values):
            raise ExcelError("#VALUE!", "the ranges are not the same size")
        picked = [float(v) for v, hit in zip(values, mask)
                  if hit and isinstance(v, (int, float)) and not isinstance(v, bool)]
        if name == "SUMIFS":
            return _fsum(picked)
        if name == "AVERAGEIFS":
            if not picked:
                raise ExcelError("#DIV/0!", "no cells matched")
            return _finite(_fsum(picked) / len(picked))
        return (max(picked) if name == "MAXIFS" else min(picked)) if picked else 0.0
    if name in ("VLOOKUP", "HLOOKUP"):
        need(3, 4)
        rng = _need_range(args[1], name)
        table = rng.rows()
        if name == "HLOOKUP":
            table = [list(col) for col in zip(*table)]
        index = int(_as_num(args[2]))
        if index < 1 or index > len(table[0]):
            raise ExcelError("#REF!", f"{name} asks for column {index} of a {len(table[0])}-wide table")
        approx = True if n < 4 or args[3] is None else _as_bool(_scalar(args[3]))
        pos = _match([row[0] for row in table], _scalar(args[0]), 1 if approx else 0)
        return table[pos][index - 1]
    if name == "MATCH":
        need(2, 3)
        kind = 1 if n < 3 or args[2] is None else int(_as_num(args[2]))
        rng = _need_range(args[1], name)
        if rng.width > 1 and rng.height > 1:
            raise ExcelError("#N/A", "MATCH looks along one row or one column")     # Excel: #N/A
        keys = rng.values()
        if kind < 0:
            # -1 needs a list sorted from large to small; over any other
            # order Excel's answer depends on how it searches. Not guessed.
            ranks = [_rank(k) for k in keys if k is not None]
            if any(a < b for a, b in zip(ranks, ranks[1:])):
                raise FormulaError("MATCH with -1 needs a list sorted from large to small")
        return float(_match(keys, _scalar(args[0]), kind) + 1)
    if name == "INDEX":
        need(2, 3)
        rng = _need_range(args[0], name)
        r = int(_as_num(args[1])) if args[1] is not None else 0
        c = int(_as_num(args[2])) if n == 3 and args[2] is not None else 0
        if r < 0 or c < 0:
            raise ExcelError("#VALUE!", "INDEX row and column must be 0 or more")
        if n == 2:
            if rng.height == 1:
                r, c = (0, 0) if r == 0 else (1, r)
            elif rng.width == 1:
                c = 0 if r == 0 else 1
        if r == 0 and c == 0:
            return rng
        if r == 0:
            if not (1 <= c <= rng.width):
                raise ExcelError("#REF!", "outside the range")
            col_abs = rng.c1 + c - 1
            return _Range(rng.grid, rng.sheet, col_abs, rng.r1, col_abs, rng.r2)
        if c == 0:
            if not (1 <= r <= rng.height):
                raise ExcelError("#REF!", "outside the range")
            row_abs = rng.r1 + r - 1
            return _Range(rng.grid, rng.sheet, rng.c1, row_abs, rng.c2, row_abs)
        return rng.cell(r, c)
    if name == "XLOOKUP":
        need(3, 6)
        lookup_rng = _need_range(args[1], name)
        return_rng = _need_range(args[2], name)
        if lookup_rng.width > 1 and lookup_rng.height > 1:
            raise ExcelError("#VALUE!", "XLOOKUP lookup_array must be one row or one column")
        keys = lookup_rng.values()
        has_not_found = n >= 4 and args[3] is not None
        match_mode = 0 if (n < 5 or args[4] is None) else int(_as_num(args[4]))
        search_mode = 1 if (n < 6 or args[5] is None) else int(_as_num(args[5]))
        if match_mode not in (0, -1, 1, 2):
            raise ExcelError("#VALUE!", f"XLOOKUP match_mode must be 0, -1, 1, or 2, not {match_mode}")
        if search_mode not in (1, -1, 2, -2):
            raise ExcelError("#VALUE!", f"XLOOKUP search_mode must be 1, -1, 2, or -2, not {search_mode}")
        if match_mode == 2 and search_mode in (2, -2):
            raise ExcelError("#VALUE!", "XLOOKUP wildcard match_mode=2 cannot be combined with binary search")
        is_2d_return = return_rng.width > 1 and return_rng.height > 1
        if is_2d_return:
            if lookup_rng.width == 1 and return_rng.height == len(keys):
                axis = "row"
            elif lookup_rng.height == 1 and return_rng.width == len(keys):
                axis = "col"
            else:
                raise ExcelError("#VALUE!", "the lookup and return ranges are not the same size")
            out_vals: list[Any] = []
        else:
            axis = "scalar"
            out_vals = return_rng.values()
            if len(keys) != len(out_vals):
                raise ExcelError("#VALUE!", "the lookup and return ranges are not the same size")
        try:
            idx = _xlookup_match(keys, _scalar(args[0]), match_mode, search_mode)
        except ExcelError:
            if has_not_found:
                return _scalar(args[3])
            raise
        if axis == "row":
            row_abs = return_rng.r1 + idx
            return _Range(return_rng.grid, return_rng.sheet, return_rng.c1, row_abs, return_rng.c2, row_abs)
        if axis == "col":
            col_abs = return_rng.c1 + idx
            return _Range(return_rng.grid, return_rng.sheet, col_abs, return_rng.r1, col_abs, return_rng.r2)
        return out_vals[idx]
    if name in ("CONCAT", "CONCATENATE"):
        return "".join(_as_text(v) for v in _flat(args))
    if name in ("LEFT", "RIGHT"):
        need(1, 2)
        text = _as_text(args[0])
        count = int(_as_num(args[1])) if n == 2 else 1
        if count < 0:
            raise ExcelError("#VALUE!", f"{name} cannot take a negative count")
        return text[:count] if name == "LEFT" else (text[-count:] if count else "")
    if name == "MID":
        need(3)
        start, count = int(_as_num(args[1])), int(_as_num(args[2]))
        if start < 1 or count < 0:
            raise ExcelError("#VALUE!", "MID starts at 1 and takes a count of 0 or more")
        return _as_text(args[0])[start - 1:start - 1 + count]
    if name == "LEN":
        need(1)
        return float(len(_as_text(args[0])))
    if name == "TRIM":
        need(1)
        return " ".join(_as_text(args[0]).split())
    if name in ("UPPER", "LOWER", "PROPER"):
        need(1)
        text = _as_text(args[0])
        return text.upper() if name == "UPPER" else text.lower() if name == "LOWER" else text.title()
    if name == "VALUE":
        need(1)
        return _as_num(_scalar(args[0]))
    if name == "TEXT":
        need(2)
        return _text_format(_scalar(args[0]), _as_text(args[1]))
    if name in ("ISBLANK", "ISNUMBER", "ISTEXT"):
        need(1)
        v = _scalar(args[0])
        if name == "ISBLANK":
            return v is None
        if name == "ISTEXT":
            return isinstance(v, str)
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "TODAY":
        need(0)
        return to_serial(_dt.date.today())
    if name == "DATE":
        need(3)
        y, m, d = int(_as_num(args[0])), int(_as_num(args[1])), int(_as_num(args[2]))
        if y < 0 or y > 9999:
            # Excel answers #NUM! here. Adding 1900 to a negative year gave a
            # date before the calendar starts, as a clean number (the checks
            # of a made file read that as "no error"). Said as "cannot be
            # worked out", never as a value.
            raise FormulaError("DATE: that year is outside the dates a spreadsheet holds")
        year, month = _add_months(_dt.datetime(y if y >= 1900 else y + 1900, 1, 1), m - 1)
        try:
            return to_serial(_dt.datetime(year, month, 1) + _dt.timedelta(days=d - 1))
        except (ValueError, OverflowError):
            raise ExcelError("#NUM!", "not a valid date") from None
    if name in ("YEAR", "MONTH", "DAY"):
        need(1)
        d = _date_of(_scalar(args[0]))
        return float({"YEAR": d.year, "MONTH": d.month, "DAY": d.day}[name])
    if name == "DAYS":
        need(2)
        return float(math.floor(_as_date_serial(args[0])) - math.floor(_as_date_serial(args[1])))
    if name in ("EDATE", "EOMONTH"):
        need(2)
        start = _date_of(_scalar(args[0]))
        year, month = _add_months(start, int(_as_num(args[1])))
        try:
            last = _month_end(year, month)
            day = last if name == "EOMONTH" else min(start.day, last)
            serial = to_serial(_dt.datetime(year, month, day))
        except (ValueError, OverflowError):
            serial = -1.0
        if serial < 0:
            # A month before the calendar starts (or past its end) came out
            # as a clean negative number. Excel documents #NUM! for EOMONTH;
            # for EDATE it documents nothing, so that one is "cannot be
            # worked out" (the same rule as DATE above).
            if name == "EOMONTH":
                raise ExcelError("#NUM!", "not a valid date")
            raise FormulaError("EDATE: that month is outside the dates a spreadsheet holds")
        return serial
    if name in ("PMT", "FV", "PV"):
        need(3, 5)
        rate, nper, third = _as_num(args[0]), _as_num(args[1]), _as_num(args[2])
        fourth = _as_num(args[3]) if n >= 4 and args[3] is not None else 0.0
        when = _as_num(args[4]) if n == 5 and args[4] is not None else 0.0
        if when not in (0.0, 1.0):
            # Payments are due at the end (0) or the start (1) of a period.
            # Excel documents no other value: "cannot be worked out", never
            # a clean number read as if 1 had been written.
            raise FormulaError(f"{name}: the last argument is 0 or 1")
        due = when
        if nper == 0 and name == "PMT":
            raise ExcelError("#NUM!", "PMT needs at least one period")
        if rate == 0:
            if name == "PMT":
                return _finite(-(third + fourth) / nper, "PMT: the result is out of range")
            return _finite(-(fourth + third * nper), f"{name}: the result is out of range")
        base = 1 + rate
        if base < 0 and nper != int(nper):
            raise ExcelError("#NUM!", f"{name}: invalid negative rate for non-integer periods")
        if base == 0 and nper <= 0:
            raise ExcelError("#NUM!", f"{name}: invalid rate and period")
        try:
            growth = base ** nper
        except (OverflowError, ZeroDivisionError):
            raise ExcelError("#NUM!", f"{name}: the result is out of range") from None
        growth = _finite(growth, f"{name}: the result is out of range")
        annuity = _finite((growth - 1) / rate * (1 + rate * due), f"{name}: the result is out of range")
        if name == "PMT":  # third = pv, fourth = fv
            if annuity == 0:
                raise ExcelError("#DIV/0!", "PMT annuity factor is zero")
            return _finite(-(third * growth + fourth) / annuity, "PMT: the result is out of range")
        if name == "FV":  # third = pmt, fourth = pv
            return _finite(-(fourth * growth + third * annuity), "FV: the result is out of range")
        if growth == 0:
            raise ExcelError("#DIV/0!", "PV growth factor is zero")
        return _finite(-(fourth + third * annuity) / growth, "PV: the result is out of range")  # PV: third = pmt, fourth = fv
    if name == "NPV":
        if n < 2:
            raise FormulaError("NPV takes a rate and at least one value")
        rate = _as_num(args[0])
        if rate == -1:
            raise ExcelError("#DIV/0!", "NPV rate cannot be -100%")
        flows = _numeric_items(args[1:])
        try:
            terms = [_finite(f / (1 + rate) ** (i + 1)) for i, f in enumerate(flows)]
        except (OverflowError, ZeroDivisionError):
            raise ExcelError("#NUM!", "NPV is out of range") from None
        return _fsum(terms)
    if name == "IRR":
        need(1, 2)
        return _irr(_numeric_items(args[:1]), _as_num(args[1]) if n == 2 else 0.1)
    if name == "SLN":
        need(3)
        return _divide(_as_num(args[0]) - _as_num(args[1]), _as_num(args[2]))
    if name == "SYD":
        need(4)
        cost, salvage, life, per = (_as_num(a) for a in args)
        if life <= 0 or per < 1 or per > life:
            # The same range DDB below checks. Excel documents no error for
            # SYD here: "cannot be worked out", never a clean number.
            raise FormulaError("SYD needs a period between 1 and the life")
        return _finite((cost - salvage) * (life - per + 1) * 2 / (life * (life + 1)))
    if name == "DDB":
        need(4, 5)
        cost, salvage, life, period = (_as_num(a) for a in args[:4])
        factor = _as_num(args[4]) if n == 5 else 2.0
        if (
            not all(math.isfinite(x) for x in (cost, salvage, life, period, factor))
            or life <= 0
            or period < 1
            or period > life
            or factor <= 0
        ):
            raise ExcelError("#NUM!", "DDB needs a finite positive factor and period between 1 and the life")
        steps = int(math.ceil(period))
        if steps <= 10_000:
            book, dep = cost, 0.0
            for _ in range(steps):
                dep = min(_finite(book * factor / life), max(0.0, _finite(book - salvage)))
                book = _finite(book - dep)
            return _finite(dep)
        # C14-B9: O(1) exact closed-form declining-balance depreciation for huge periods.
        rate = factor / life
        if cost <= salvage:
            return 0.0
        if rate >= 1.0:
            # Step 1 writes book down to salvage (or reduces by cost*rate if salvage < 0);
            # by step >= 3 (here steps > 10_000) remaining book is <= salvage so dep == 0.0.
            return 0.0
        prev_book = _finite(cost * math.exp((steps - 1) * math.log1p(-rate)))
        if prev_book <= salvage:
            return 0.0
        return _finite(min(_finite(prev_book * rate), max(0.0, _finite(prev_book - salvage))))
    raise _not_supported(name)


def _call_lazy(name: str, thunks: list[Thunk]) -> Any:
    n = len(thunks)
    if name == "IF":
        if n not in (2, 3):
            raise FormulaError("IF takes (condition, then, else)")
        if _as_bool(_scalar(thunks[0]())):
            return _scalar(thunks[1]())
        return _scalar(thunks[2]()) if n == 3 else False
    if name in ("IFERROR", "IFNA"):
        if n != 2:
            raise FormulaError(f"{name} takes (value, value if it fails)")
        try:
            val = _scalar(thunks[0]())
            if isinstance(val, complex) or (isinstance(val, float) and not math.isfinite(val)):
                raise ExcelError("#NUM!", "the number is out of range")
            return val
        except (OverflowError, ZeroDivisionError):
            if name == "IFNA":
                raise ExcelError("#NUM!", "the number is out of range") from None
            return _scalar(thunks[1]())
        except ExcelError as exc:
            if name == "IFNA" and exc.code != "#N/A":
                raise
            return _scalar(thunks[1]())
    if name in ("ISERROR", "ISNA"):
        if n != 1:
            raise FormulaError(f"{name} takes one value")
        try:
            val = _scalar(thunks[0]())
            if isinstance(val, complex) or (isinstance(val, float) and not math.isfinite(val)):
                raise ExcelError("#NUM!", "the number is out of range")
        except (OverflowError, ZeroDivisionError):
            return name == "ISERROR"
        except ExcelError as exc:
            return name == "ISERROR" or exc.code == "#N/A"
        return False
    if name in ("AND", "OR"):
        if not n:
            raise FormulaError(f"{name} needs at least one condition")
        seen: list[bool] = []
        for t in thunks:
            for v in _flat([t()]):
                if v is None or isinstance(v, str):
                    continue
                seen.append(_as_bool(v))
        if not seen:
            raise ExcelError("#VALUE!", f"{name} was given nothing to test")
        return all(seen) if name == "AND" else any(seen)
    raise FormulaError(f"function {name} is not supported by the checker")


def _match(keys: list[Any], want: Any, kind: int) -> int:
    """0-based position of ``want`` in ``keys`` (0 = exact, 1 = the largest not
    above it in an ascending list, -1 = the smallest not below it)."""
    if kind == 0:
        if isinstance(want, str) and ("*" in want or "?" in want):
            test = _criterion(want)
            for i, k in enumerate(keys):
                if isinstance(k, str) and test(k):
                    return i
        else:
            target = _rank(want)
            for i, k in enumerate(keys):
                if k is not None and _rank(k) == target:
                    return i
        raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")
    target = _rank(want)
    best = -1
    for i, k in enumerate(keys):
        if k is None:
            continue
        rk = _rank(k)
        if rk[0] != target[0]:
            continue
        if kind > 0 and rk <= target:
            best = i
        elif kind < 0 and rk >= target:
            best = i
    if best < 0:
        raise ExcelError("#N/A", f"nothing fits {_as_text(want)!r}")
    return best


def _xlookup_match(keys: list[Any], want: Any, match_mode: int, search_mode: int) -> int:
    """0-based index for XLOOKUP honoring Excel's exact ``match_mode``
    (0=literal exact with NO wildcards, -1=exact or next smaller, 1=exact or
    next larger, 2=wildcard) and ``search_mode`` (1=first-to-last,
    -1=last-to-first, 2=binary ascending, -2=binary descending)."""
    n = len(keys)
    if n == 0:
        raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")

    if match_mode == 2:
        order = range(n) if search_mode == 1 else range(n - 1, -1, -1)
        pattern = _as_text(want).lower()
        tokens = _compile_excel_wildcard(pattern)
        for i in order:
            k = keys[i]
            if isinstance(k, str) and _match_excel_wildcard(tokens, k.lower()):
                return i
            if not isinstance(want, str) and k is not None and _rank(k) == _rank(want):
                return i
        raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")

    target = _rank(want)

    if search_mode in (2, -2):
        # Binary search over non-blank entries in the ordered array (2=asc, -2=desc).
        ascending = search_mode == 2
        non_blank = [(i, _rank(k)) for i, k in enumerate(keys) if k is not None]
        if not non_blank:
            raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")
        lo, hi = 0, len(non_blank) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            orig_i, rk = non_blank[mid]
            if rk == target:
                return orig_i
            go_right = (rk < target) if ascending else (rk > target)
            if go_right:
                lo = mid + 1
            else:
                hi = mid - 1
        if match_mode == 0:
            raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")
        # Fall back to exact-or-neighbor scan respecting match_mode (-1 / 1).

    order = range(n) if search_mode >= 0 else range(n - 1, -1, -1)
    if match_mode == 0:
        for i in order:
            k = keys[i]
            if k is not None and _rank(k) == target:
                return i
        raise ExcelError("#N/A", f"{_as_text(want)!r} was not found")

    best_idx = -1
    best_rank: Any = None
    for i in order:
        k = keys[i]
        if k is None:
            continue
        rk = _rank(k)
        if rk == target:
            return i
        if rk[0] != target[0]:
            continue
        if match_mode == -1 and rk < target:
            if best_rank is None or rk > best_rank:
                best_rank = rk
                best_idx = i
        elif match_mode == 1 and rk > target:
            if best_rank is None or rk < best_rank:
                best_rank = rk
                best_idx = i
    if best_idx < 0:
        raise ExcelError("#N/A", f"nothing fits {_as_text(want)!r}")
    return best_idx


def _evaluate(formula: str, grid: Grid, sheet: str) -> Any:
    src = (formula or "").strip()
    if src.startswith("="):
        src = src[1:]
    if not src:
        raise FormulaError("empty formula")
    if len(src) > 8192:
        raise FormulaError("the formula is too long to work out here")
    try:
        out = _Parser(_tokenize(src), grid, sheet).parse()()
        if isinstance(out, complex) or (isinstance(out, float) and not math.isfinite(out)):
            raise OverflowError      # a result too large to hold: Excel's #NUM!
        return out
    except RecursionError:
        raise FormulaError("the formula is nested too deeply to work out here") from None
    except (OverflowError, ZeroDivisionError):
        raise ExcelError("#NUM!", "the number is out of range") from None


def evaluate_formula(formula: str, grid: Grid, sheet: str) -> Any:
    """Work out *formula* (with or without a leading '=') against *grid*,
    resolving bare cell references on *sheet*. Raises :class:`FormulaError`
    with an honest message for anything it cannot do."""
    result = _evaluate(formula, grid, sheet)
    if isinstance(result, _Range3D):
        raise FormulaError("a bare 3D range is not a value — wrap it in SUM(...)")
    if isinstance(result, _Range):
        if result.width == 1 and result.height == 1:
            return result.cell(1, 1)
        raise FormulaError("a bare range is not a value — wrap it in SUM(...)")
    return result


#: Functions newer than the file format's first version. Excel stores them
#: with a prefix; a formula written WITHOUT it opens as #NAME? (measured:
#: =XLOOKUP, =IFNA, =MAXIFS, =CONCAT and =DAYS written plainly all did).
_PREFIXED: dict[str, str] = {
    **{name: "_xlfn." for name in (
        "IFNA", "IFS", "SWITCH", "XOR", "MAXIFS", "MINIFS", "XLOOKUP", "XMATCH", "CONCAT",
        "TEXTJOIN", "DAYS", "ISOWEEKNUM", "NUMBERVALUE", "ISFORMULA", "FORMULATEXT",
        "SHEET", "SHEETS", "UNIQUE", "SEQUENCE", "RANDARRAY", "SORTBY", "LET", "LAMBDA",
        "TEXTBEFORE", "TEXTAFTER", "TEXTSPLIT", "VSTACK", "HSTACK", "TAKE", "DROP",
        "STDEV.S", "STDEV.P", "VAR.S", "VAR.P", "PERCENTILE.INC", "PERCENTILE.EXC",
        "QUARTILE.INC", "QUARTILE.EXC", "RANK.EQ", "RANK.AVG", "MODE.SNGL", "MODE.MULT",
        "COVARIANCE.P", "COVARIANCE.S", "CEILING.MATH", "FLOOR.MATH", "NORM.DIST",
        "NORM.INV", "NORM.S.DIST", "NORM.S.INV", "T.TEST", "F.TEST", "AGGREGATE",
        "NETWORKDAYS.INTL", "WORKDAY.INTL", "ARRAYTOTEXT", "VALUETOTEXT",
    )},
    "FILTER": "_xlfn._xlws.", "SORT": "_xlfn._xlws.",
}
_FOR_FILE_RX = re.compile(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'|(?<![A-Za-z0-9_.])([A-Za-z][A-Za-z0-9.]*)(?=\s*\()')
_PREFIX_RX = re.compile(r"_xlfn\.(?:_xlws\.)?", re.IGNORECASE)


class OutsideFormula(ValueError):
    """A formula that would make Excel reach OUTSIDE the workbook when the
    file is opened (v1.469.0): =WEBSERVICE(...&A1) sends a cell to a web
    address, a DDE link runs a program, a link to a network share reads it.
    A workbook's text is someone else's words and a model may follow them,
    so such a formula is never written from chat; the user types it in Excel
    themselves. The rule is the open workbook's own
    (``excel_worker.reaches_out``), so a saved file and an open one agree."""


def outside_reason(formula: Any) -> str:
    """Why *formula* would reach outside the workbook, or ""."""
    from ..excel_worker import reaches_out

    return reaches_out(formula) if isinstance(formula, str) else ""


#: A LINK TO ANOTHER WORKBOOK (v1.469.1, the owner's decision 2026-11-10).
#: Linking workbooks is everyday accounting, so a link is written like any
#: other formula, EXCEPT when the workbook it names is in a folder Jarvis may
#: not read: Excel would then read that file itself and put its figures in
#: this sheet, past "Folders Jarvis may read". A note in a client's workbook
#: must not be able to ask for that.
LINK_NETWORK = "it links to a workbook on a network share"
LINK_UNCHECKED = "it links to another workbook whose folder Jarvis cannot check against the folders it may read"
_ABSOLUTE_DIR = re.compile(r"[A-Za-z]:[\\/]")
#: Protected Iron Jarvis state folder names that a relative or cross-OS link
#: must never reach even when ``read_limits_set()`` is False (C13-B5).
_PROTECTED_LINK_SEGMENTS = frozenset({".ironjarvis", ".iron-proxy"})
_PROTECTED_LINK_FILES = (".secrets.key", ".vault.key")


def _link_unreadable(name: Any) -> str:
    shown = " ".join(str(name or "").split())[:80] or "another workbook"
    return f"it links to {shown}, a workbook in a folder Jarvis may not read"


def _link_hits_protected_text(folder: str, name: str, fs_policy: Any) -> bool:
    """Cross-platform textual check for links pointing into Iron Jarvis's own
    protected folders (e.g. ``/home/alice/.ironjarvis/`` or ``..\\..\\.ironjarvis\\``)
    or matching a registered protected root tail (C13-B5)."""
    combined = (folder.replace("\\", "/").rstrip("/") + "/" + name.replace("\\", "/").lstrip("/"))
    parts = [seg.casefold() for seg in combined.split("/") if seg and seg != "."]
    if not parts:
        return False
    leaf = parts[-1]
    if any(leaf.startswith(p) for p in _PROTECTED_LINK_FILES):
        return True
    if any(seg in _PROTECTED_LINK_SEGMENTS for seg in parts):
        return True
    try:
        roots = fs_policy.protected_roots()
    except Exception:  # noqa: BLE001
        roots = []
    for root in roots:
        rparts = [p.casefold() for p in root.parts if p and p not in ("/", "\\")]
        if len(rparts) >= 2:
            tail = rparts[-2:]
            if any(parts[i : i + 2] == tail for i in range(len(parts) - 1)):
                return True
    return False


LINK_CLIENT_WALL = (
    "it links to another client's workbook, which cannot be referenced in this turn"
)


def _link_slug_allowed(wall_mod: Any, turn: Any, cmap: Any, label: str) -> bool:
    spaced = " ".join(re.sub(r"[-_./\\]+", " ", str(label or "")).split())
    if not spaced:
        return True
    try:
        found = wall_mod.names_in(cmap, spaced)
    except Exception:  # noqa: BLE001 — fail closed
        return False
    if found is None:
        return False
    if not found:
        return True
    if getattr(turn, "outside", False):
        return False
    owner = getattr(turn, "owner", None)
    if owner is not None:
        return found <= {owner}
    confirmed = {
        o[len("client:") :]
        for o in found
        if str(o).startswith("client:")
    }
    if confirmed and not confirmed <= set(getattr(turn, "named", ()) or ()):
        return False
    return True


def _link_wall_context(engine: Any) -> tuple[bool, Any, Any, Any, bool]:
    """Return ``(active, wall_mod, turn, cmap, ok)`` for external-link Client
    Wall checks (C22-B7). Always loads via ``store.load_wall_map(engine)``."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, wall, None, None, True
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return True, wall, turn, client_store.EMPTY_MAP, False
    if engine is None and not strict:
        return False, wall, turn, None, True
    try:
        if getattr(turn, "outside", False):
            turn, cmap = wall.outside_and_map(engine)
        else:
            cmap = client_store.load_wall_map(engine)
        if not getattr(turn, "ok", True) or not isinstance(cmap, client_store.ClientMap):
            return True, wall, turn, None, False
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        return True, wall, turn, None, False
    non_empty = bool(
        getattr(cmap, "confirmed", None)
        or getattr(cmap, "waiting", None)
        or getattr(cmap, "names", None)
        or getattr(cmap, "waiting_names", None)
    )
    if not (strict or non_empty or bool(getattr(turn, "folder_key", ""))):
        return False, wall, turn, cmap, True
    return True, wall, turn, cmap, True


def _link_wall_allows_path(
    wall_mod: Any, turn: Any, cmap: Any, raw_target: str, folder_text: str, name_text: str
) -> bool:
    """True when an external workbook target is allowed by the active Client
    Wall (raw, resolved, folder, filename, and unslugified segments, C22-B7)."""
    if folder_text and not _link_slug_allowed(wall_mod, turn, cmap, folder_text):
        return False
    if name_text and not _link_slug_allowed(wall_mod, turn, cmap, name_text):
        return False
    if raw_target:
        if not _link_slug_allowed(wall_mod, turn, cmap, raw_target):
            return False
        candidates: list[Path] = []
        try:
            p = Path(raw_target)
            candidates.append(p)
            try:
                rp = p.resolve()
                if str(rp) != str(p):
                    candidates.append(rp)
            except OSError:
                pass
        except (OSError, ValueError):
            return False
        for cand in candidates:
            if not wall_mod.may_tell(
                turn, cmap, folder=str(cand.parent), title=cand.stem, files=[str(cand)]
            ):
                return False
            if any(part and not _link_slug_allowed(wall_mod, turn, cmap, part) for part in cand.parts):
                return False
    return True


def link_reason(
    formula: Any,
    *,
    open_books: "dict[str, str] | None" = None,
    workbook_path: "Path | str | None" = None,
    engine: Any = None,
) -> str:
    """Why a link to another workbook in *formula* may not be written, or "".

    - A link that names its folder in full (Windows drive ``C:\\...`` / ``C:/...``
      or POSIX absolute ``/...``) is judged by that folder
      (``fs_policy.fs_read_ok``: the folder limits and Iron Jarvis's own
      protected folders). A network spelling is refused by its text, before
      anything is looked up.
    - A file name alone ([book.xlsx]Sheet!A1) is the workbook of that name
      open in Excel, judged by where it is open from when *open_books*
      ({lower-cased name: full path}, the live tool's) knows it; in a saved
      file it is a workbook beside the file, which is ordinary.
    - A link whose folder cannot be worked out here (a relative folder, or a
      saved file's own link number, [1]Sheet!A1) is checked against protected
      folders (and against *workbook_path* when supplied), and otherwise
      refused while reading is limited to listed folders.
    - Under an active Client Wall turn (``not wall.on_owner_screen()``), every
      external workbook target is also gated against the Client Wall (C22-B7).

    With no folder limit set and no protected folder named (and on the owner's
    own screen), every link is ordinary, exactly as before. BLOCKING when a
    link names a folder (the folder check resolves the path); never raises."""
    if not isinstance(formula, str):
        return ""
    from ..excel_worker import workbook_links

    links = workbook_links(formula)
    if not links:
        return ""
    from ..core import fs_policy

    def readable(path: str) -> bool:
        try:
            return bool(fs_policy.fs_read_ok(path)[0])
        except Exception:  # noqa: BLE001 - a check that fails is a refusal
            return False

    wall_active, wall_mod, wall_turn, wall_cmap, wall_ok = _link_wall_context(engine)
    if wall_active and not wall_ok:
        return LINK_CLIENT_WALL

    limited: "bool | None" = None
    for link in links:
        folder, name = str(link.get("dir") or ""), str(link.get("file") or "")
        if folder.startswith(("\\\\", "//")) or name.startswith(("\\\\", "//")):
            return LINK_NETWORK
        if _ABSOLUTE_DIR.match(folder):
            sep = "" if folder.endswith(("\\", "/")) else "\\"
            target_str = folder + sep + name
            if _link_hits_protected_text(folder, name, fs_policy) or not readable(target_str):
                return _link_unreadable(name)
            if wall_active and not _link_wall_allows_path(
                wall_mod, wall_turn, wall_cmap, target_str, folder, name
            ):
                return LINK_CLIENT_WALL
            continue
        if folder.startswith(("/", "\\")):
            # C13-B5: POSIX absolute (/home/alice/.ironjarvis/[secret.xlsx]S!A1)
            # or drive-rooted Windows (\secret\[taxes.xlsx]S!A1) path.
            sep = "" if folder.endswith(("/", "\\")) else ("\\" if folder.startswith("\\") else "/")
            target_str = folder + sep + name
            if _link_hits_protected_text(folder, name, fs_policy) or not readable(target_str):
                return _link_unreadable(name)
            if wall_active and not _link_wall_allows_path(
                wall_mod, wall_turn, wall_cmap, target_str, folder, name
            ):
                return LINK_CLIENT_WALL
            continue
        if folder or link.get("index"):
            if wall_active and link.get("index") and not folder:
                return LINK_CLIENT_WALL
            if folder:
                if _link_hits_protected_text(folder, name, fs_policy):
                    return _link_unreadable(name)
                rel_target = ""
                if workbook_path is not None:
                    try:
                        base_dir = Path(workbook_path).parent
                        rel_target = str((base_dir / folder.replace("\\", "/") / name).resolve())
                    except Exception:  # noqa: BLE001
                        return _link_unreadable(name)
                    if not readable(rel_target):
                        return _link_unreadable(name)
                if wall_active:
                    if not rel_target and ".." in folder.replace("\\", "/").split("/"):
                        return LINK_CLIENT_WALL
                    if not _link_wall_allows_path(
                        wall_mod, wall_turn, wall_cmap, rel_target, folder, name
                    ):
                        return LINK_CLIENT_WALL
            if limited is None:
                try:
                    limited = fs_policy.read_limits_set()
                except Exception:  # noqa: BLE001
                    limited = True
            if limited:
                return LINK_UNCHECKED
            continue
        # Judged as the open workbook itself is judged (excel_live): a saved
        # file on this PC or a share Excel already has open; an unsaved Book1
        # or a OneDrive address has no folder to judge.
        where = str((open_books or {}).get(name.lower()) or "")
        if where and "://" not in where and (_ABSOLUTE_DIR.match(where) or where.startswith(("\\\\", "/"))) and not readable(where):
            return _link_unreadable(name)
        if wall_active:
            target_str = where
            if not target_str and workbook_path is not None and name:
                try:
                    target_str = str((Path(workbook_path).parent / name).resolve())
                except Exception:  # noqa: BLE001
                    target_str = ""
            if not _link_wall_allows_path(
                wall_mod, wall_turn, wall_cmap, target_str, "", name
            ):
                return LINK_CLIENT_WALL
    return ""


def for_file(
    formula: Any,
    *,
    workbook_path: "Path | str | None" = None,
    engine: Any = None,
) -> Any:
    """*formula* as Excel must find it in a file: newer functions carry their
    prefix. Text inside quotes is never touched; a formula already prefixed is
    left alone; anything that is not a formula is returned as it came.

    EVERY place that writes a formula into a file goes through here, so this
    is also where a formula that would reach outside the workbook is refused
    (:class:`OutsideFormula`), and a link to a workbook in a folder Jarvis may
    not read (:func:`link_reason`)."""
    if not isinstance(formula, str):
        return formula
    stripped = formula.lstrip()
    if stripped[:1] not in ("=", "+", "-", "@"):
        return formula
    why = outside_reason(formula) or link_reason(
        formula, workbook_path=workbook_path, engine=engine
    )
    if why:
        raise OutsideFormula(f"that formula is not written from chat: {why}. The user can type it in Excel themselves.")
    if not formula.startswith("="):
        return formula

    def put(m: "re.Match[str]") -> str:
        name = m.group(1)
        if name is None:
            return m.group(0)
        prefix = _PREFIXED.get(name.upper())
        return f"{prefix}{name}" if prefix else name

    return _FOR_FILE_RX.sub(put, formula)


def for_reading(formula: Any) -> Any:
    """*formula* as a person types it: the file's prefixes removed."""
    if not isinstance(formula, str) or not formula.startswith("="):
        return formula
    return _PREFIX_RX.sub("", formula)


def calculate(expression: str) -> Any:
    """Work out an expression that needs no workbook: ``=ROUND(612.40*2+431, 2)``."""
    return evaluate_formula(expression, Grid(None), "")
