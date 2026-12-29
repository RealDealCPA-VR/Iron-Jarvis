"""Batch document pipeline (v1.133.0, Wave 3): folder → per-doc facts → synthesis.

"Process these 15 client documents" must NOT stuff raw documents into one
context window — the local models this app routes to routinely run 8k-context.
The pipeline keeps every LLM call bounded regardless of folder size:

1. :func:`sweep`       — list a folder's supported documents, each read gated by
   the shared fs policy; deterministic order; an over-``max_files`` folder is
   truncated with the remainder RECORDED (no silent caps).
2. :func:`extract_one` — ONE document alone: ``extract_text`` → OCR when the
   file has no text layer (v1.174.0: a folder of scanned tax documents reported
   every single file FAILED, because the pipeline held a vision-capable router
   and never asked it to look) → clipped input → one-shot strict-JSON fact
   extraction, with exactly one repair round that feeds the validation error
   back. An OCR'd document is DISCLOSED as such to the extraction model and in
   the synthesis digest — a transcription can misread a digit, and a model told
   it is reading ground truth will state a wrong EIN with full confidence.
3. Each extraction is persisted to ``<out_dir>/extractions/<slug>.json`` with
   the source path + mtime + size + content hash. Re-runs are RESUMABLE: an
   unchanged file (hash match) is loaded from disk and counted as "cached".
4. :func:`synthesize`  — deliverables are produced from the EXTRACTIONS ONLY
   (per-doc summaries + facts, total clipped) — never from raw document text —
   through the existing :func:`write_document` writers.
5. Self-review QA (v1.134.0): every written deliverable is linted by the
   deterministic checks in :mod:`.lint`; error findings get exactly ONE
   refinement round (:func:`refine_deliverable`) under the same synthesis
   contract, and whichever version lints BETTER is kept — refinement can never
   make a deliverable worse. The result's ``qa`` block reports
   findings/refined/refinement_error per deliverable, honestly.

:func:`run_batch` orchestrates. Per-document failures are collected and
reported, never fatal, and — CLAUDE.md hard rule — a real-provider failure
surfaces as that document's error entry (or the synthesis error), never as
fabricated content: there is no mock fallback anywhere in this module.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core.fs_policy import fs_read_ok
from .lint import lint_docx, lint_xlsx
from .readers import _IMAGE_SUFFIXES, SUPPORTED_READ, extract_text
from .writers import write_document

#: Per-document input clip for the extraction call. Local models routinely run
#: 8k-token contexts; ~12k chars ≈ 3-4k tokens leaves room for the JSON
#: contract, the batch instructions and the reply inside one small window.
MAX_DOC_CHARS = 12_000

#: Total clip across ALL per-document digests fed to synthesis — the point of
#: the pipeline is that this stays bounded no matter how many docs were swept.
MAX_SYNTHESIS_CHARS = 16_000

#: Suffixes the sweep picks up WITHOUT OCR: everything ``extract_text`` reads
#: EXCEPT raster images — an image extracts to a size note only ("[image PNG
#: 800x600 ...]"), which hands a fact-extraction model nothing but an invitation
#: to fabricate. (``_IMAGE_SUFFIXES`` is the reader's own definition of "image";
#: importing it keeps the two modules from drifting apart.)
#: ``.doc`` IS READABLE NOW (C-10) AND STILL STAYS OUT OF THE SWEEP. Every
#: unique .doc starts Microsoft Word over COM, so a folder holding fifty of them
#: would start Word fifty times — a per-file cost nothing else in this sweep
#: carries, paid on the machine the user is working on. Handing a .doc to the
#: pipeline directly still reads it; only the unattended folder sweep declines to
#: fan out that way. ``.xls`` is pure Python and sweeps like any workbook.
_SWEEP_EXCLUDED: frozenset[str] = frozenset({".doc"})

SWEEP_SUFFIXES: frozenset[str] = frozenset(
    SUPPORTED_READ - _IMAGE_SUFFIXES - _SWEEP_EXCLUDED
)

#: With OCR available an image IS a document — a photographed W-2 is exactly
#: the file this pipeline exists for. It joins the sweep only when OCR is on,
#: because without transcription it would go back to being that size note.
SWEEP_SUFFIXES_WITH_OCR: frozenset[str] = frozenset(SUPPORTED_READ - _SWEEP_EXCLUDED)

_EXTRACT_SYSTEM = (
    "You extract structured facts from ONE document for a batch pipeline. "
    "Reply with ONLY a JSON object — no prose, no markdown fences — shaped "
    "exactly:\n"
    '{"summary": "<3-6 sentence summary>", '
    '"facts": ["<one atomic fact per entry>"], '
    '"entities": {"people": [], "orgs": [], "dates": [], "amounts": []}, '
    '"figures": [{"label": "<what the number is>", "value": "<the number as written>"}]}\n'
    "Every fact must come from the document text. NEVER invent or guess names, "
    "identifiers, dates, or amounts — an identity fact that is not in the text "
    "is left out, not inferred. Empty lists are fine."
)

_SYNTH_DOCX_SYSTEM = (
    "You write ONE consolidated report from per-document EXTRACTIONS (summaries "
    "and facts) produced earlier — the raw documents are NOT available. Reply "
    "in GitHub-flavored markdown ('# ' headings, '-' bullets, | pipe | tables); "
    "it is rendered into a real Word document. Use ONLY the provided "
    "extractions; never invent facts, names or figures that are not in them."
)

_SYNTH_XLSX_SYSTEM = (
    "You build ONE consolidated workbook from per-document EXTRACTIONS "
    "(summaries and facts) produced earlier — the raw documents are NOT "
    "available. Reply with ONLY a JSON object — no prose, no fences — shaped "
    'exactly {"sheets": {"<sheet name>": [["<header>", ...], [<row cells>...]]}}. '
    "The first row of every sheet is its header row; cells are strings or "
    "numbers; a string starting with '=' becomes a real formula. Use ONLY the "
    "provided extractions; never invent facts or figures."
)


def slug_for(path: str | Path) -> str:
    """Filesystem-safe, COLLISION-PROOF name for *path*: the sanitized basename
    plus a short digest of the absolute path. The digest is stable across runs
    (resumability keys on it) and distinct for same-named sources elsewhere."""
    p = Path(path)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", p.name).strip("-.") or "doc"
    digest = hashlib.sha256(
        str(p.resolve()).encode("utf-8", "replace")
    ).hexdigest()[:8]
    return f"{base}-{digest}"


def _sha256_file(path: Path) -> str:
    """Chunked content hash — the resume key (mtime alone is unreliable)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# --- sweep --------------------------------------------------------------------


def sweep(
    folder: str | Path, max_files: int, *, include_images: bool = False
) -> tuple[list[Path], list[dict[str, str]]]:
    """List the supported documents directly in *folder* (top level only — a
    subfolder is a separate batch), each read gated by the SHARED fs policy
    (:func:`fs_read_ok` = allowlist + protected roots), in deterministic
    name order. Returns ``(files, skipped)`` where every excluded entry —
    unsupported type, policy denial, over the ``max_files`` limit — is RECORDED
    with its reason so nothing is ever silently dropped.

    ``include_images`` (v1.174.0) admits ``.png``/``.jpg``… — correct only when
    OCR can transcribe them, so :func:`run_batch` derives it from
    ``config.ocr_enabled``. The default keeps the pre-OCR sweep exactly."""
    folder = Path(folder)
    max_files = max(1, int(max_files))
    wanted = SWEEP_SUFFIXES_WITH_OCR if include_images else SWEEP_SUFFIXES
    files: list[Path] = []
    skipped: list[dict[str, str]] = []
    # casefold-then-exact key: stable, deterministic order on every platform.
    for p in sorted(folder.iterdir(), key=lambda e: (e.name.casefold(), e.name)):
        if p.is_dir():
            # A subfolder full of documents must not vanish silently — record
            # it like every other exclusion so the deliverable names it too.
            skipped.append(
                {
                    "file": str(p),
                    "reason": (
                        "subfolder — not descended (top level only); run it "
                        "as its own batch"
                    ),
                }
            )
            continue
        if p.suffix.lower() not in wanted:
            skipped.append(
                {
                    "file": str(p),
                    "reason": f"unsupported type {p.suffix or p.name!r}",
                }
            )
            continue
        ok, reason = fs_read_ok(str(p))
        if not ok:
            skipped.append({"file": str(p), "reason": f"read denied: {reason}"})
            continue
        files.append(p)
    if len(files) > max_files:
        for p in files[max_files:]:  # truncation is recorded, never silent
            skipped.append(
                {
                    "file": str(p),
                    "reason": (
                        f"over the max_files limit ({max_files}) — run the "
                        "batch again with a higher max_files or on the remainder"
                    ),
                }
            )
        files = files[:max_files]
    return files, skipped


# --- one-shot completion ------------------------------------------------------


async def _one_shot(
    router: Any, system: str, user: str, task_class: str, *, llm: Any = None
) -> str:
    """One completion through the router — the same resolver-provided router the
    other document tools use. A provider failure RAISES to the caller (per-doc
    error entry / synthesis error); and the offline mock must never 'extract' a
    real document's facts — fabricated extraction is worse than none.

    ``llm`` (v1.135.0 step-aware routing) is a :class:`RoleResolution` from
    ``run_batch``: when its mapping APPLIED, the resolved provider/model are
    passed to ``router.complete`` — still THROUGH the router, so failover and
    the mock-refusal below are unchanged. Otherwise the call is byte-for-byte
    the pre-v1.135.0 one (no extra kwargs, so narrow fake routers keep working)."""
    from ..providers.adapters.base import LLMMessage  # lazy: no import cycle

    route_kwargs: dict[str, Any] = {}
    if llm is not None and getattr(llm, "applied", False):
        route_kwargs = {"provider": llm.provider, "model": llm.model}
    route = await router.complete(
        system=system,
        messages=[LLMMessage(role="user", content=user)],
        tools=[],
        task_class=task_class,
        **route_kwargs,
    )
    if getattr(route, "provider", "") == "mock":
        raise RuntimeError(
            "only the demo model is connected — a fabricated "
            "extraction is worse than none; connect a real model and retry"
        )
    return (route.response.text or "").strip()


# --- extraction ---------------------------------------------------------------


def _parse_json_object(raw: str) -> dict[str, Any]:
    """The model's reply as a dict via the shared ``core.jsonish.loads_object``
    parser (CLAUDE.md single-parser rule). Raises :class:`ValueError` with a
    message specific enough to power the one repair round."""
    from ..core.jsonish import loads_object

    s = (raw or "").strip()
    if not s or "{" not in s:
        raise ValueError("reply contains no JSON object")
    obj = loads_object(s)
    if not isinstance(obj, dict):
        raise ValueError("reply is not valid JSON object")
    return obj


def _parse_extraction(raw: str) -> dict[str, Any]:
    """Validate + normalize the extraction contract. ``summary``/``facts`` are
    required; ``entities``/``figures`` are normalized when absent (a local model
    omitting an empty section shouldn't burn the repair round), but any PRESENT
    field of the wrong shape is an error — never silently coerced."""
    obj = _parse_json_object(raw)
    summary = obj.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError('"summary" must be a non-empty string')
    facts = obj.get("facts")
    if not isinstance(facts, list) or any(not isinstance(f, str) for f in facts):
        raise ValueError('"facts" must be a list of strings')
    entities_in = obj.get("entities") if obj.get("entities") is not None else {}
    if not isinstance(entities_in, dict):
        raise ValueError('"entities" must be an object')
    entities: dict[str, list[str]] = {}
    for key in ("people", "orgs", "dates", "amounts"):
        vals = entities_in.get(key) if entities_in.get(key) is not None else []
        if not isinstance(vals, list) or any(
            not isinstance(v, (str, int, float)) or isinstance(v, bool)
            for v in vals
        ):
            raise ValueError(f'"entities.{key}" must be a list of strings')
        entities[key] = [str(v) for v in vals]
    figures_in = obj.get("figures") if obj.get("figures") is not None else []
    if not isinstance(figures_in, list):
        raise ValueError('"figures" must be a list')
    figures: list[dict[str, str]] = []
    for i, fig in enumerate(figures_in):
        if not isinstance(fig, dict) or not isinstance(fig.get("label"), str):
            raise ValueError(
                f'"figures[{i}]" must be {{"label": str, "value": str}}'
            )
        figures.append(
            {"label": fig["label"], "value": str(fig.get("value", ""))}
        )
    return {
        "summary": summary.strip(),
        "facts": facts,
        "entities": entities,
        "figures": figures,
    }


def _repair_prompt(error: Exception, raw: str) -> str:
    return (
        f"Your previous reply was rejected: {error}\n\n"
        f"Previous reply:\n{raw[:2_000]}\n\n"
        "Reply again with ONLY the corrected JSON object in the exact contract "
        "— no prose, no fences."
    )


class BatchWallBlocked(Exception):
    """Raised when post-OCR document text fails the active Client Wall gate (C11-B3)."""


async def extract_one(
    path: str | Path,
    router: Any,
    instructions: str = "",
    *,
    llm: Any = None,
    config: Any = None,
    text_gate: Callable[[Path, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Extract ONE document into the structured-facts contract.

    ``extract_text`` → OCR when there is no text layer → clip to
    :data:`MAX_DOC_CHARS` (disclosed in the prompt) → one-shot strict-JSON
    completion, with exactly ONE repair round feeding the validation error
    back. A second contract violation, or any provider failure, raises — the
    caller records it as this document's error.

    The OCR step (v1.174.0) is why a folder of scans no longer reports every
    file FAILED. It uses the SAME router this pipeline already holds, through
    the content-hash cache, so re-running the folder never re-transcribes. When
    a scan cannot be transcribed the document still fails — but with the reason
    ("no vision model connected"), not with "extracted to no text", which named
    the symptom and hid the cause."""
    path = Path(path)
    text = await asyncio.to_thread(extract_text, path)
    ocr_note = ""
    from .ocr import OCR_MARK, _text_body, ocr_if_unreadable  # lazy: keeps the import graph flat

    merged_text, raw_note = await ocr_if_unreadable(
        path, text, router, config=config
    )
    if raw_note:
        if OCR_MARK in raw_note:
            # OCR actually recovered text (wholly scanned or merged into native
            # pages) — disclose OCR provenance to the extracting model.
            text = merged_text
            ocr_note = raw_note
        elif not _text_body(merged_text):
            # Wholly unreadable scan/image and OCR failed/unavailable: raise
            # honestly with the specific reason from OCR.
            raise ValueError(
                f"{path.name} has no text layer and could not be transcribed — "
                f"{raw_note or 'OCR is unavailable'}"
            )
        else:
            # Mixed PDF where OCR failed/was off: preserve native pages without
            # mislabeling native text as OCR.
            text = merged_text
    if text_gate is not None:
        # C11-B3: re-verify the post-OCR text against the active Client Wall
        # BEFORE any extraction LLM call or cache persistence.
        gate_ok, gate_err = await asyncio.to_thread(text_gate, path, text)
        if not gate_ok:
            raise BatchWallBlocked(gate_err or "blocked by Client Wall")
    if not _text_body(text):
        # An empty prompt is a fabrication invitation — fail this doc honestly.
        raise ValueError("document extracted to no text — nothing to base facts on")
    clipped = text[:MAX_DOC_CHARS]
    trunc_note = (
        ""
        if len(text) <= MAX_DOC_CHARS
        else (
            f"\n[document truncated to the first {MAX_DOC_CHARS:,} of "
            f"{len(text):,} characters]"
        )
    )
    # An OCR transcription is disclosed to the extracting model: a scan can
    # misread a digit, and a model told the text is verbatim ground truth will
    # state a wrong EIN with full confidence.
    ocr_line = (
        f"\n[This text is an OCR transcription of a scanned document ({ocr_note}) "
        "— it may contain recognition errors; do not invent anything to fix "
        "them.]"
        if ocr_note
        else ""
    )
    user = (
        (f"Batch instructions: {instructions.strip()}\n\n" if instructions.strip() else "")
        + f"Document: {path.name}{ocr_line}\n---\n{clipped}{trunc_note}"
    )
    raw = await _one_shot(router, _EXTRACT_SYSTEM, user, "extract", llm=llm)
    try:
        extraction = _parse_extraction(raw)
    except ValueError as exc:
        # ONE repair round: the specific validation error goes back to the
        # model; a second violation propagates as this document's failure.
        raw2 = await _one_shot(
            router, _EXTRACT_SYSTEM, _repair_prompt(exc, raw), "extract", llm=llm
        )
        extraction = _parse_extraction(raw2)
    if ocr_note:  # travels into the persisted record and the deliverable
        extraction["ocr_note"] = ocr_note
    return extraction


def _load_cached(record_path: Path, sha256: str) -> "dict[str, Any] | None":
    """A prior run's record whose content hash matches — resume with no LLM
    call. A missing/corrupt/hash-mismatched record simply re-extracts."""
    if not record_path.is_file():
        return None
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(record, dict)
        or record.get("sha256") != sha256
        or not isinstance(record.get("extraction"), dict)
    ):
        return None
    return record


def _persist_record(record_path: Path, record: dict[str, Any]) -> None:
    """Sibling-temp + ``os.replace`` (the writers' atomic convention) so a
    mid-write crash never leaves a corrupt cache record behind."""
    tmp = record_path.with_name(f".{record_path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        tmp.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, record_path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# --- synthesis ----------------------------------------------------------------


def _digest(records: list[dict[str, Any]]) -> str:
    """The bounded synthesis input: per-doc summary + facts (+ figures) — NEVER
    raw document text. Over :data:`MAX_SYNTHESIS_CHARS` total, each doc gets a
    fair per-doc budget so one enormous extraction can't starve the rest."""
    blocks: list[str] = []
    for rec in records:
        ex = rec["extraction"]
        name = rec.get("name") or Path(str(rec.get("source", "document"))).name
        lines = [f"## {name}", f"Summary: {ex.get('summary', '')}"]
        lines += [f"- {fact}" for fact in ex.get("facts") or []]
        lines += [
            f"- {fig.get('label')}: {fig.get('value')}"
            for fig in ex.get("figures") or []
        ]
        if ex.get("ocr_note"):
            # Provenance the synthesis model must see: facts from a scan were
            # read by a vision model, not lifted from a text layer.
            lines.append("- [source: OCR transcription of a scanned document]")
        blocks.append("\n".join(lines))
    if sum(len(b) for b in blocks) > MAX_SYNTHESIS_CHARS:
        per = max(200, MAX_SYNTHESIS_CHARS // max(1, len(blocks)))
        blocks = [
            b if len(b) <= per else b[:per] + "\n[digest clipped]"
            for b in blocks
        ]
    return "\n\n".join(blocks)


def _excluded_lines(
    failed: list[dict[str, str]], skipped: list[dict[str, str]]
) -> list[tuple[str, str]]:
    """(file name, reason) for every document the deliverable does NOT cover."""
    out = [
        (Path(f["file"]).name, f"extraction failed: {f['error']}") for f in failed
    ]
    out += [(Path(s["file"]).name, s["reason"]) for s in skipped]
    return out


#: openpyxl's ILLEGAL_CHARACTERS_RE: control chars xlsx cannot store. Caught at
#: validation time so the repair round fires instead of a writer crash.
_XLSX_ILLEGAL_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

#: Excel's hard per-cell character limit — openpyxl silently TRUNCATES beyond
#: it, which would be silent data loss; reject at validation so repair fires.
_XLSX_CELL_MAX = 32_767


def _validate_sheets(obj: dict[str, Any]) -> dict[str, Any]:
    """Validate the synthesis workbook against ``write_document``'s EXISTING
    multi-sheet xlsx shape — ``{"sheets": {name: rows}}``, "=" strings stay
    formulas — which the writer already renders with typed coercion, headers
    and column sizing. (``excel_apply_spec``'s cell spec exists to REPRODUCE an
    existing sheet's formulas/formats and is the wrong contract for de-novo
    synthesis, so the writer shape is the schema reused here — not a new one.)"""
    sheets_in = obj.get("sheets")
    if not isinstance(sheets_in, dict) or not sheets_in:
        raise ValueError(
            'reply must be {"sheets": {"<name>": [[...rows...]]}} with at '
            "least one sheet"
        )
    sheets: dict[str, list[list[Any]]] = {}
    for name, rows in sheets_in.items():
        if not isinstance(rows, list) or any(
            not isinstance(r, list) for r in rows
        ):
            raise ValueError(f"sheet {name!r} must be a list of row lists")
        for r in rows:
            for c in r:
                if c is not None and not isinstance(c, (str, int, float, bool)):
                    raise ValueError(
                        f"sheet {name!r} has a non-scalar cell "
                        f"({type(c).__name__}) — cells are strings or numbers"
                    )
                # json.loads accepts the NaN/Infinity extension and openpyxl
                # writes non-finite floats as EMPTY cells — silent data loss.
                if isinstance(c, float) and not math.isfinite(c):
                    raise ValueError(
                        f"sheet {name!r} has a non-finite number "
                        "(NaN/Infinity) — write the value as a string instead"
                    )
                if isinstance(c, str):
                    if len(c) > _XLSX_CELL_MAX:
                        raise ValueError(
                            f"sheet {name!r} has a cell over Excel's "
                            f"{_XLSX_CELL_MAX:,}-character limit — shorten it"
                        )
                    if _XLSX_ILLEGAL_RX.search(c):
                        raise ValueError(
                            f"sheet {name!r} has a cell with control "
                            "characters xlsx cannot store — remove them"
                        )
        sheets[str(name)] = [list(r) for r in rows]
    return {"sheets": sheets}


def _md_with_excluded(md: str, excluded: list[tuple[str, str]]) -> str:
    """The docx honesty section, appended BY CODE (never by model compliance).
    THE single append path — first-pass synthesis and QA refinement both render
    through it, so a refined rewrite can never drop the failure section."""
    if not excluded:
        return md
    return md + "\n\n## Documents not included\n\n" + "\n".join(
        f"- {name} — {reason}" for name, reason in excluded
    )


def _spec_with_excluded(
    spec: dict[str, Any], excluded: list[tuple[str, str]]
) -> dict[str, Any]:
    """The xlsx honesty sheet, added BY CODE on a COPY (the model's own spec
    stays pristine for the refinement prompt). Same single-path rule as
    :func:`_md_with_excluded`."""
    out = {"sheets": dict(spec["sheets"])}
    if not excluded:
        return out
    name, i = "Not included", 2
    while name in out["sheets"]:  # never clobber a model sheet
        name = f"Not included ({i})"
        i += 1
    out["sheets"][name] = [["File", "Reason"]] + [[n, r] for n, r in excluded]
    return out


# --- self-review QA (v1.134.0) --------------------------------------------------

#: deliverable format → its deterministic linter.
_LINT_FOR_FMT = {"docx": lint_docx, "xlsx": lint_xlsx}


def _lint_rank(findings: list[dict[str, str]]) -> tuple[int, int]:
    """(errors, warnings) — the KEEP-BETTER comparison key: fewer errors wins,
    warnings break ties. Plain tuple ordering, nothing cleverer."""
    sev = [f.get("severity") for f in findings]
    return sev.count("error"), sev.count("warn")


async def refine_deliverable(
    target: Path,
    fmt: str,
    model_content: Any,
    findings: list[dict[str, str]],
    *,
    router: Any,
    user: str,
    excluded: list[tuple[str, str]],
    llm: Any = None,
) -> "tuple[bool, str | None, list[dict[str, str]]]":
    """ONE bounded refinement round for a deliverable that linted with errors.

    Lives here (not in :mod:`.lint`) deliberately: refinement must reuse THIS
    module's synthesis contract end-to-end — the same system prompts, the same
    ``_validate_sheets`` shape validation, the same ``_one_shot`` (mock
    refused, provider failure raises) and the same code-appended excluded
    sections — so the rewrite goes through the identical path as first-pass
    synthesis, never around it.

    Returns ``(refined, refinement_error, kept_findings)``. KEEP-BETTER rule:
    the candidate is written to a sibling temp file, re-linted, and replaces
    the original ONLY when it lints strictly better (fewer errors, then fewer
    warnings) — a tie keeps the original (no churn without improvement), so
    refinement can never make a deliverable worse. A failed LLM call, invalid
    output, or a no-better candidate keeps the original with the reason
    RECORDED, never raised — the deliverable already on disk stays shipped."""
    problem_lines = "\n".join(
        f"- [{f['severity']}] {f['code']} at {f['where']}: {f['detail']}"
        for f in findings
    )
    prev = (
        model_content
        if isinstance(model_content, str)
        else json.dumps(model_content, ensure_ascii=False)
    )
    if len(prev) > MAX_SYNTHESIS_CHARS:  # refinement prompts stay bounded too
        prev = prev[:MAX_SYNTHESIS_CHARS] + "\n[previous reply clipped]"
    refine_user = (
        user
        + "\n\nYour previous reply (below) was rendered into the document and "
        "a deterministic QA check found these problems:\n"
        + problem_lines
        + "\n\nPrevious reply:\n"
        + prev
        + "\n\nReply with the corrected COMPLETE version in the exact same "
        "contract, fixing every problem. Use ONLY the provided extractions."
    )
    system = _SYNTH_DOCX_SYSTEM if fmt == "docx" else _SYNTH_XLSX_SYSTEM
    try:
        raw = await _one_shot(router, system, refine_user, "synthesize", llm=llm)
        if fmt == "docx":
            if not raw.strip():
                raise ValueError("model returned an empty refinement")
            content: Any = _md_with_excluded(raw, excluded)
        else:
            content = _spec_with_excluded(
                _validate_sheets(_parse_json_object(raw)), excluded
            )
    except Exception as exc:  # noqa: BLE001 — a failed refinement keeps the original
        return False, f"{type(exc).__name__}: {exc}", findings
    cand = target.with_name(
        f".{target.stem}.refine-{os.getpid()}-{secrets.token_hex(4)}{target.suffix}"
    )
    try:
        await asyncio.to_thread(write_document, cand, content)
        new_lint = await asyncio.to_thread(_LINT_FOR_FMT[fmt], cand)
        if _lint_rank(new_lint["findings"]) < _lint_rank(findings):
            os.replace(cand, target)
            return True, None, new_lint["findings"]
        old_e, _old_w = _lint_rank(findings)
        new_e, _new_w = _lint_rank(new_lint["findings"])
        return (
            False,
            f"refined version did not lint better ({new_e} error(s) vs "
            f"{old_e}) — original kept",
            findings,
        )
    except Exception as exc:  # noqa: BLE001 — candidate trouble keeps the original
        return False, f"{type(exc).__name__}: {exc}", findings
    finally:
        cand.unlink(missing_ok=True)


async def _qa_deliverable(
    target: Path,
    fmt: str,
    model_content: Any,
    *,
    router: Any,
    user: str,
    excluded: list[tuple[str, str]],
    llm: Any = None,
) -> dict[str, Any]:
    """Lint one written deliverable; ERROR findings trigger the single
    refinement round (warnings alone never spend an LLM call). Returns the qa
    entry ``{"findings", "refined", "refinement_error"}`` where ``findings``
    always describes the file actually on disk."""
    lint = await asyncio.to_thread(_LINT_FOR_FMT[fmt], target)
    if lint["ok"]:
        return {
            "findings": lint["findings"],
            "refined": False,
            "refinement_error": None,
        }
    refined, error, kept = await refine_deliverable(
        target,
        fmt,
        model_content,
        lint["findings"],
        router=router,
        user=user,
        excluded=excluded,
        llm=llm,
    )
    return {"findings": kept, "refined": refined, "refinement_error": error}


async def synthesize(
    extractions: list[dict[str, Any]],
    *,
    router: Any,
    instructions: str,
    out_dir: str | Path,
    formats: tuple[str, ...],
    failed: "list[dict[str, str]] | None" = None,
    skipped: "list[dict[str, str]] | None" = None,
    llm: Any = None,
) -> tuple[list[Path], list[dict[str, str]], dict[str, Any]]:
    """Produce the deliverables from the EXTRACTIONS. docx: one-shot markdown →
    the existing markdown-aware writer. xlsx: one-shot sheets-JSON (validated
    against the writer's existing shape, one repair round) → the existing xlsx
    writer. Failed/skipped documents are appended to every deliverable BY CODE
    — honesty by construction, not by model compliance. Each written
    deliverable is then QA-linted, with one refinement round on error findings
    (:func:`_qa_deliverable`). Returns ``(deliverable_paths, errors, qa)``
    where ``qa`` is keyed by deliverable file name; a failed format is an
    error entry, never a fabricated file."""
    out_dir = Path(out_dir)
    failed = failed or []
    skipped = skipped or []
    digest = _digest(extractions)
    user = (
        (f"Batch instructions: {instructions.strip()}\n\n" if instructions.strip() else "")
        + f"Per-document extractions ({len(extractions)} document(s)):\n\n{digest}"
    )
    excluded = _excluded_lines(failed, skipped)
    deliverables: list[Path] = []
    errors: list[dict[str, str]] = []
    qa: dict[str, Any] = {}
    for fmt in formats:
        target = out_dir / f"synthesis.{fmt}"
        try:
            if fmt == "docx":
                md = await _one_shot(
                    router, _SYNTH_DOCX_SYSTEM, user, "synthesize", llm=llm
                )
                if not md.strip():
                    raise ValueError("model returned an empty synthesis")
                await asyncio.to_thread(
                    write_document, target, _md_with_excluded(md, excluded)
                )
                model_content: Any = md
            elif fmt == "xlsx":
                raw = await _one_shot(
                    router, _SYNTH_XLSX_SYSTEM, user, "synthesize", llm=llm
                )
                try:
                    spec = _validate_sheets(_parse_json_object(raw))
                except ValueError as exc:
                    # Same single-repair convention as extraction: the shape
                    # error goes back once; a second violation is this
                    # format's honest failure.
                    raw2 = await _one_shot(
                        router,
                        _SYNTH_XLSX_SYSTEM,
                        _repair_prompt(exc, raw),
                        "synthesize",
                        llm=llm,
                    )
                    spec = _validate_sheets(_parse_json_object(raw2))
                await asyncio.to_thread(
                    write_document, target, _spec_with_excluded(spec, excluded)
                )
                model_content = spec
            else:  # defensive — run_batch validates the format list
                raise ValueError(f"unknown synthesis format {fmt!r}")
            deliverables.append(target)
        except Exception as exc:  # noqa: BLE001 — one format failing ≠ batch dead
            errors.append(
                {"output": fmt, "error": f"{type(exc).__name__}: {exc}"}
            )
            continue
        # Self-review: the deliverable is already shipped (in `deliverables`)
        # — QA can only improve or annotate it, never un-ship it.
        qa[target.name] = await _qa_deliverable(
            target,
            fmt,
            model_content,
            router=router,
            user=user,
            excluded=excluded,
            llm=llm,
        )
    return deliverables, errors, qa


# --- orchestration ------------------------------------------------------------

#: output param → the deliverable formats it means.
_OUTPUT_FORMATS: dict[str, tuple[str, ...]] = {
    "docx": ("docx",),
    "xlsx": ("xlsx",),
    "both": ("docx", "xlsx"),
}


def _batch_concurrency(router: Any, llm: Any) -> int:
    """Bounded extraction concurrency: up to 3 for cloud providers, 1 for
    local/unknown providers so a local model server isn't overloaded."""
    prov = str(getattr(llm, "provider", "") or "").strip().lower()
    if not prov:
        mgr = getattr(router, "manager", None)
        if mgr is not None:
            for attr in ("default_provider", "active_provider"):
                v = getattr(mgr, attr, None)
                if isinstance(v, str) and v.strip():
                    prov = v.strip().lower()
                    break
    if prov in ("anthropic", "openai", "google", "gemini", "xai", "grok", "openrouter"):
        return 3
    return 1


async def run_batch(
    folder: str | Path,
    out_dir: str | Path,
    router: Any,
    *,
    instructions: str = "",
    output: str = "both",
    max_files: int = 25,
    config: Any = None,
    on_file: Any = None,
) -> dict[str, Any]:
    """The whole pipeline: sweep → per-doc extract (resumable, persisted) →
    synthesize from the extractions. Per-document failures are COLLECTED —
    one bad file, one provider hiccup, never aborts the rest.

    ``config`` (v1.135.0 step-aware routing) enables ``config.model_roles``:
    the "extract"/"synthesize" roles are resolved ONCE per batch — so a
    mapped-but-unavailable provider logs one fallback, not one per document —
    against the router's own manager, and the resolved pairs ride every
    one-shot. ``None`` (or an empty mapping) keeps the pipeline byte-for-byte
    unchanged: the fallbacks are (None, None), the router's default route,
    which is exactly the call this module always made.

    ``on_file`` (v1.251.0, C-04) is called as each document SETTLES —
    ``on_file(index, total, name, status)``, 1-based index, status
    ``extracted`` | ``cached`` | ``failed`` — and may be sync or async. This
    pipeline is ONE tool call that runs for minutes and spends about one model
    call per document, so without it the only thing anyone can see is the final
    report, which is indistinguishable from a hang.

    THE CALLBACK CANNOT BREAK THE BATCH. Every invocation is wrapped (see
    ``_report``): a reporting failure must never cost extractions that have
    already been paid for — the ``RecentErrorsHandler`` lesson, where the call
    meant to record a failure became the failure. ``None`` (the default) keeps
    the loop exactly as it was, which is what every existing caller relies
    on."""
    folder = Path(folder)
    out_dir = Path(out_dir)
    extract_llm = synth_llm = None
    if config is not None:
        from ..providers.roles import resolve_role  # lazy: no import cycle

        manager = getattr(router, "manager", None)
        extract_llm = resolve_role(
            config, manager, "extract", fallback_provider=None, fallback_model=None
        )
        synth_llm = resolve_role(
            config, manager, "synthesize", fallback_provider=None, fallback_model=None
        )
    formats = _OUTPUT_FORMATS.get(str(output).strip().lower())
    if formats is None:
        raise ValueError(f"unknown output {output!r} — use xlsx, docx, or both")
    # Images join the sweep only when OCR can actually read them (v1.174.0).
    from .ocr import ocr_settings

    ocr_on, _ocr_pages = ocr_settings(config)
    files, skipped = await asyncio.to_thread(
        sweep, folder, max_files, include_images=ocr_on
    )
    ext_dir = out_dir / "extractions"
    await asyncio.to_thread(ext_dir.mkdir, parents=True, exist_ok=True)
    processed = 0
    cached = 0
    failed: list[dict[str, str]] = []
    extractions: list[dict[str, Any]] = []
    total = len(files)

    async def _report(index: int, name: str, status: str) -> None:
        """Announce one settled document. NEVER RAISES — see the docstring."""
        if on_file is None:
            return
        try:
            outcome = on_file(index, total, name, status)
            if inspect.isawaitable(outcome):
                await outcome
        except Exception:  # noqa: BLE001 — progress must not cost paid work
            pass

    def _hash_and_cache(p: Path) -> "tuple[str, Path, dict[str, Any] | None]":
        sha = _sha256_file(p)
        rp = ext_dir / f"{slug_for(p)}.json"
        return sha, rp, _load_cached(rp, sha)

    def _stat_and_persist(
        p: Path, rp: Path, sha: str, extraction: dict[str, Any]
    ) -> dict[str, Any]:
        st = p.stat()
        rec = {
            "source": str(p),
            "name": p.name,
            "mtime": st.st_mtime,
            "size": st.st_size,
            "sha256": sha,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
            "extraction": extraction,
        }
        _persist_record(rp, rec)
        return rec

    concurrency = _batch_concurrency(router, extract_llm)
    if concurrency <= 1 or len(files) <= 1:
        for i, path in enumerate(files, start=1):
            try:
                sha, record_path, record = await asyncio.to_thread(_hash_and_cache, path)
                if record is not None:
                    cached += 1
                    extractions.append(record)
                    await _report(i, path.name, "cached")
                    continue
                extraction = await extract_one(
                    path, router, instructions, llm=extract_llm, config=config
                )
                record = await asyncio.to_thread(
                    _stat_and_persist, path, record_path, sha, extraction
                )
                processed += 1
                extractions.append(record)
                await _report(i, path.name, "extracted")
            except Exception as exc:  # noqa: BLE001 — per-doc failures never abort the batch
                failed.append(
                    {"file": str(path), "error": f"{type(exc).__name__}: {exc}"}
                )
                await _report(i, path.name, "failed")
    else:
        sem = asyncio.Semaphore(concurrency)

        async def _process_one(i: int, path: Path) -> "tuple[str, dict[str, Any]]":
            async with sem:
                try:
                    sha, record_path, record = await asyncio.to_thread(_hash_and_cache, path)
                    if record is not None:
                        await _report(i, path.name, "cached")
                        return "cached", record
                    extraction = await extract_one(
                        path, router, instructions, llm=extract_llm, config=config
                    )
                    record = await asyncio.to_thread(
                        _stat_and_persist, path, record_path, sha, extraction
                    )
                    await _report(i, path.name, "extracted")
                    return "extracted", record
                except Exception as exc:  # noqa: BLE001
                    await _report(i, path.name, "failed")
                    return "failed", {"file": str(path), "error": f"{type(exc).__name__}: {exc}"}

        outcomes = await asyncio.gather(
            *(_process_one(i, path) for i, path in enumerate(files, start=1))
        )
        for status, payload in outcomes:
            if status == "cached":
                cached += 1
                extractions.append(payload)
            elif status == "extracted":
                processed += 1
                extractions.append(payload)
            else:
                failed.append(payload)
    deliverable_paths: list[Path] = []
    synthesis_errors: list[dict[str, str]] = []
    qa: dict[str, Any] = {}
    if extractions:
        deliverable_paths, synthesis_errors, qa = await synthesize(
            extractions,
            router=router,
            instructions=instructions,
            out_dir=out_dir,
            formats=formats,
            failed=failed,
            skipped=skipped,
            llm=synth_llm,
        )
    elif files:  # every doc failed — say so, don't synthesize from nothing
        synthesis_errors.append(
            {
                "output": ",".join(formats),
                "error": "no successful extractions — nothing to synthesize",
            }
        )
    return {
        "processed": processed,
        "cached": cached,
        "failed": failed,
        "skipped": skipped,
        "deliverables": [str(p) for p in deliverable_paths],
        "synthesis_errors": synthesis_errors,
        # Self-review QA per deliverable file name: {"findings", "refined",
        # "refinement_error"} — findings always describe the file ON DISK.
        "qa": qa,
        "extraction_dir": str(ext_dir),
    }
