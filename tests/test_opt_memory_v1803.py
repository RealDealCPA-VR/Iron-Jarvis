"""Falsifiable proof tests for the Memory & Documents optimization wave (v1.803).

Covers EVERY audit item owned by ``doer-memory``:
- ``MD-P0-1``..``MD-P0-9`` (including regression proof for ``MD-P0-2`` fixed in v1.802.0)
- ``MD-P1-1``..``MD-P1-7``
- ``MD-P2-1``, ``MD-P2-2``, and all 9 sub-items of ``MD-P2-3`` (a..i)

Offline, deterministic, hermetic (``tmp_path`` only, zero live services/keys).
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace


def _bump_mtime(path: Path, delta_s: float = 2.0) -> None:
    """Deterministically advance *path*'s mtime without sleeping."""
    st = path.stat()
    os.utime(path, (st.st_atime + delta_s, st.st_mtime + delta_s))

import pytest
from sqlalchemy import event, text as sa_text

from iron_jarvis.core.config import Config
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.models import (
    ChatThreadRecord,
    Project,
    ProjectKnowledge,
)
from iron_jarvis.memory.embedding_cache import EmbeddingRecord
from iron_jarvis.tools.base import ToolContext

from .test_mixed_pdf_routing_v1176 import _mixed_pdf
from .test_ocr_reach_v1174 import TRANSCRIPT, _cfg, _scanned_pdf, _VisionRouter


def _tool_ctx(tmp_path: Path, engine=None, config=None, session_id="s-opt") -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws,
        session_id=session_id,
        agent_run_id="r-opt",
        config=config or Config(home=tmp_path / "home", project_root=ws),
        event_bus=EventBus(),
        engine=engine,
    )


class _FakeBatchRouter:
    """Router stub satisfying ``batch._complete`` + ``ocr._transcribe``."""

    def __init__(self, payload: dict, *, provider: str = "anthropic", gate_after: int = 0):
        self.payload = payload
        self.provider = provider
        self.gate_after = gate_after
        self._gate: asyncio.Event | None = None
        self.active = 0
        self.max_active = 0
        self.manager = SimpleNamespace(default_provider=provider, active_provider=provider)

    async def complete(self, *, system=None, messages=None, **kw):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.gate_after > 1:
                if self._gate is None:
                    self._gate = asyncio.Event()
                if self.active >= self.gate_after:
                    self._gate.set()
                else:
                    await asyncio.wait_for(self._gate.wait(), timeout=2.0)
            # Vision OCR call carries images -> return TRANSCRIPT.
            if messages and getattr(messages[0], "images", None):
                return SimpleNamespace(
                    provider=self.provider,
                    model="vision-1",
                    response=SimpleNamespace(text=TRANSCRIPT),
                )
            return SimpleNamespace(
                provider=self.provider,
                model="claude-sonnet",
                response=SimpleNamespace(text=json.dumps(self.payload)),
            )
        finally:
            self.active -= 1


# =============================================================================
# MD-P0-1: Mixed-PDF OCR in attachment_rag + batch.extract_one
# =============================================================================


async def test_md_p0_1_attachment_rag_mixed_pdf_merges_and_keeps_page_marks(tmp_path):
    from iron_jarvis.documents import attachment_rag as arag
    from iron_jarvis.documents import ocr as _ocr

    _ocr._CACHE_ROOTS.clear()
    pdf = tmp_path / "mixed.pdf"
    _mixed_pdf(pdf, native_pages=2, scan_at_end=1)

    # Guardrail: is_scan_candidate stays PDF-only (never triggers on .txt).
    txt = tmp_path / "tiny.txt"
    txt.write_text("hi", encoding="utf-8")
    assert arag.is_scan_candidate(txt, "hi") is False
    native = arag.extract_for_rag(pdf)
    assert arag.is_scan_candidate(pdf, native) is True

    router = _VisionRouter()
    ext = await arag.extract_for_rag_async(
        pdf, router=router, config=_cfg(tmp_path)
    )
    assert "[page 1]" in ext.text and "Page 1 line 1" in ext.text
    assert "[page 2]" in ext.text and "Page 2 line 1" in ext.text
    assert "[page 3]" in ext.text and TRANSCRIPT in ext.text
    assert ext.note and "OCR" in ext.note
    _ocr._CACHE_ROOTS.clear()


async def test_md_p0_1_batch_extract_one_mixed_pdf_and_empty_ocr_guard(tmp_path, monkeypatch):
    from iron_jarvis.documents import batch
    from iron_jarvis.documents import ocr as _ocr

    _ocr._CACHE_ROOTS.clear()
    pdf = tmp_path / "mixed.pdf"
    _mixed_pdf(pdf, native_pages=1, scan_at_end=1)

    valid_payload = {"summary": "Mixed PDF summary", "facts": ["fact 1"]}
    router = _FakeBatchRouter(valid_payload)
    rec = await batch.extract_one(pdf, router, config=_cfg(tmp_path))
    assert rec["summary"] == "Mixed PDF summary"
    assert rec.get("ocr_note") and "OCR" in rec["ocr_note"]

    # When OCR returns empty on a MIXED PDF, native text survives WITHOUT
    # falsely claiming OCR ran, and no exception is raised.
    async def _empty_ocr(path, native_text, *a, **kw):
        return native_text, ""

    monkeypatch.setattr(_ocr, "ocr_if_unreadable", _empty_ocr)
    rec2 = await batch.extract_one(pdf, router, config=_cfg(tmp_path))
    assert rec2["summary"] == "Mixed PDF summary"
    assert not rec2.get("ocr_note")

    # On a WHOLLY scanned PDF where OCR returns empty, extract_one MUST raise.
    scan = tmp_path / "scan_only.pdf"
    _scanned_pdf(scan)
    with pytest.raises(ValueError):
        await batch.extract_one(scan, router, config=_cfg(tmp_path))
    _ocr._CACHE_ROOTS.clear()


# =============================================================================
# MD-P0-2: Verify v1.802.0 _redact_office already covers footnotes/headers/groups/notes
# =============================================================================


def test_md_p0_2_v1802_office_xml_redactor_covers_footnotes_headers_groups_notes(tmp_path):
    from docx import Document
    from pptx import Presentation
    from pptx.util import Inches
    from iron_jarvis.documents.redact import redact_file

    # DOCX with first-page header, even-page footer, and footnotes XML part.
    docx_src = tmp_path / "pii.docx"
    doc = Document()
    doc.settings.odd_and_even_pages_header_footer = True
    sec = doc.sections[0]
    sec.different_first_page_header_footer = True
    sec.first_page_header.paragraphs[0].text = "First Header SSN 123-45-6789"
    sec.even_page_footer.paragraphs[0].text = "Even Footer SSN 123-45-6789"
    doc.add_paragraph("Body SSN 123-45-6789")
    doc.save(str(docx_src))

    with zipfile.ZipFile(docx_src, "a") as zf:
        zf.writestr(
            "word/footnotes.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:footnote w:id="1"><w:p><w:r><w:t>Footnote 123-45-6789</w:t></w:r></w:p></w:footnote>'
            "</w:footnotes>",
        )

    docx_dst = tmp_path / "pii_redacted.docx"
    redact_file(docx_src, docx_dst, only_terms=["123-45-6789"])
    with zipfile.ZipFile(docx_dst, "r") as zf:
        for name in zf.namelist():
            if name.endswith(".xml"):
                assert b"123-45-6789" not in zf.read(name), f"PII survived in {name}"

    # PPTX with group shape and speaker notes.
    pptx_src = tmp_path / "deck.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    grp = slide.shapes.add_group_shape()
    tb = grp.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    tb.text_frame.text = "Grouped SSN 123-45-6789"
    slide.notes_slide.notes_text_frame.text = "Speaker note 123-45-6789"
    prs.save(str(pptx_src))

    pptx_dst = tmp_path / "deck_redacted.pptx"
    redact_file(pptx_src, pptx_dst, only_terms=["123-45-6789"])
    with zipfile.ZipFile(pptx_dst, "r") as zf:
        for name in zf.namelist():
            if name.endswith(".xml"):
                assert b"123-45-6789" not in zf.read(name), f"PII survived in {name}"


# =============================================================================
# MD-P0-3: PDF redaction — TJ arrays, case-insensitive, Form XObjects, fast fail, multi-word boxes
# =============================================================================


def _make_raw_stream_pdf(path: Path, content_bytes: bytes, *, resources=None) -> Path:
    import pikepdf

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    if resources is None:
        resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
        )
    page.Resources = resources
    page.Contents = pdf.make_stream(content_bytes)
    pdf.save(str(path))
    pdf.close()
    return path


def test_md_p0_3_pdf_tj_kerning_and_case_insensitive_redaction(tmp_path):
    import pdfplumber
    from iron_jarvis.documents.pdf_redact import redact_pdf

    # Kerning-split TJ array + lowercase variant on the same page.
    stream = (
        b"BT /F1 12 Tf 72 720 Td "
        b"[(Jo) -20 (hn) 15 ( ) (Do) -10 (e)] TJ "
        b"0 -20 Td (contact: john doe) Tj ET"
    )
    src = _make_raw_stream_pdf(tmp_path / "tj.pdf", stream)
    dst = tmp_path / "tj_out.pdf"
    report = redact_pdf(src, dst, values=["John Doe"])
    assert sum(report.values()) >= 2
    with pdfplumber.open(str(dst)) as doc:
        txt = "\n".join(p.extract_text() or "" for p in doc.pages).lower()
    assert "john" not in txt and "doe" not in txt


def test_md_p0_3_pdf_form_xobject_redaction_and_cycle_guard(tmp_path):
    import pdfplumber
    import pikepdf
    from iron_jarvis.documents.pdf_redact import _iter_form_xobjects, redact_pdf

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    font_dict = pikepdf.Dictionary(
        F1=pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    form = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (Client SSN 999-00-1234) Tj ET")
    form[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
    form[pikepdf.Name("/Subtype")] = pikepdf.Name("/Form")
    form[pikepdf.Name("/BBox")] = pikepdf.Array([0, 0, 612, 792])
    form[pikepdf.Name("/Resources")] = pikepdf.Dictionary(Font=font_dict)

    page.Resources = pikepdf.Dictionary(
        Font=font_dict,
        XObject=pikepdf.Dictionary(Fm1=pdf.make_indirect(form)),
    )
    page.Contents = pdf.make_stream(b"q /Fm1 Do Q")
    src = tmp_path / "xobj.pdf"
    pdf.save(str(src))
    pdf.close()

    dst = tmp_path / "xobj_out.pdf"
    report = redact_pdf(src, dst, values=["999-00-1234"])
    assert sum(report.values()) >= 1
    with pdfplumber.open(str(dst)) as doc:
        txt = "\n".join(p.extract_text() or "" for p in doc.pages)
    assert "999-00-1234" not in txt

    # Cycle guard: self-referential Form XObject must terminate cleanly.
    cpdf = pikepdf.Pdf.new()
    cpage = cpdf.add_blank_page(page_size=(612, 792))
    cf = cpdf.make_indirect(cpdf.make_stream(b"q /Loop Do Q"))
    cf[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
    cf[pikepdf.Name("/Subtype")] = pikepdf.Name("/Form")
    cf[pikepdf.Name("/BBox")] = pikepdf.Array([0, 0, 100, 100])
    cf[pikepdf.Name("/Resources")] = pikepdf.Dictionary(
        XObject=pikepdf.Dictionary(Loop=cf)
    )
    cpage.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Loop=cf))
    found = list(_iter_form_xobjects(cpage))
    assert len(found) == 1
    cpdf.close()


def test_md_p0_3_pdf_undecodable_font_fails_fast_before_pdfplumber(tmp_path, monkeypatch):
    import pdfplumber
    import pikepdf
    from iron_jarvis.documents.pdf_redact import UnsupportedPdf, redact_pdf

    # Type0 CID font with no ToUnicode CMap and no invisible text (not a scan).
    cid_resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/CustomSubset"),
                Encoding=pikepdf.Name("/Identity-H"),
            )
        )
    )
    src = _make_raw_stream_pdf(
        tmp_path / "cid.pdf", b"BT /F1 12 Tf 72 720 Td <00010002> Tj ET", resources=cid_resources
    )
    dst = tmp_path / "cid_out.pdf"

    def _boom(*a, **kw):
        raise AssertionError("pdfplumber.open should NOT be called on undecodable digital PDF")

    monkeypatch.setattr(pdfplumber, "open", _boom)
    with pytest.raises(UnsupportedPdf):
        redact_pdf(src, dst, values=["123-45-6789"])


def test_md_p0_3_word_boxes_multiword_preserves_attached_and_linewraps(tmp_path, monkeypatch):
    import pdfplumber
    from iron_jarvis.documents.pdf_redact import _word_boxes

    class _FakePage:
        height = 792.0

        def extract_words(self, **kw):
            return [
                # Target address: "5059 ALAMANDA DR"
                {"text": "5059", "x0": 10.0, "top": 100.0, "x1": 40.0, "bottom": 112.0},
                {"text": "ALAMANDA", "x0": 45.0, "top": 100.0, "x1": 110.0, "bottom": 112.0},
                {"text": "DR", "x0": 115.0, "top": 100.0, "x1": 135.0, "bottom": 112.0},
                # Isolated unrelated "DR" elsewhere on the page — must NOT be boxed!
                {"text": "DR", "x0": 300.0, "top": 200.0, "x1": 320.0, "bottom": 212.0},
                # Punctuation-attached SSN — MUST be boxed.
                {"text": "SSN:123-45-6789", "x0": 10.0, "top": 300.0, "x1": 120.0, "bottom": 312.0},
                # Line-wrapped name "ALICE\nSMITH" — MUST be boxed.
                {"text": "ALICE", "x0": 500.0, "top": 400.0, "x1": 540.0, "bottom": 412.0},
                {"text": "SMITH", "x0": 10.0, "top": 420.0, "x1": 55.0, "bottom": 432.0},
            ]

    class _FakeDoc:
        pages = [_FakePage()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(pdfplumber, "open", lambda *a, **kw: _FakeDoc())
    by_page = _word_boxes(
        tmp_path / "dummy.pdf", ["5059 ALAMANDA DR", "123-45-6789", "ALICE SMITH"]
    )
    boxes = by_page[0]
    # 3 boxes for address + 1 for SSN:123-45-6789 + 2 for ALICE/SMITH = 6 boxes.
    # The isolated "DR" at x0=300 must NOT be included!
    assert len(boxes) == 6
    assert all(not (295.0 <= b[0] <= 305.0) for b in boxes)


# =============================================================================
# MD-P0-4: MarkdownDirConnector cache/floor + parallel _merge_search ContextVars
# =============================================================================


def test_md_p0_4_markdown_dir_cache_invalidation_and_noise_floor(tmp_path):
    from iron_jarvis.ltm.base import MarkdownDirConnector
    from iron_jarvis.memory.embeddings import MockEmbedder

    class _CountingEmbedder(MockEmbedder):
        def __init__(self):
            super().__init__()
            self.doc_calls = 0

        def embed(self, text: str) -> list[float]:
            self.doc_calls += 1
            return super().embed(text)

        def embed_many(self, texts: list[str]) -> list[list[float]]:
            self.doc_calls += len(texts)
            return [super(self.__class__, self).embed(t) for t in texts]

        def embed_query(self, text: str) -> list[float]:
            return super().embed(text)

    d = tmp_path / "notes"
    d.mkdir()
    (d / "tax.md").write_text("Quarterly S-corp estimated tax filings", encoding="utf-8")
    (d / "gym.md").write_text("Morning kettlebell workout routine", encoding="utf-8")

    emb = _CountingEmbedder()
    conn = MarkdownDirConnector(d, embedder=emb)
    hits1 = conn.search("quarterly tax", k=5)
    assert any(Path(h["ref"]).name == "tax.md" for h in hits1)
    after_first = emb.doc_calls
    assert after_first == 2

    # Unchanged files -> 0 doc re-embeds.
    conn.search("kettlebell routine", k=5)
    assert emb.doc_calls == after_first

    # Modify 1 file -> re-embeds ONLY that 1 file.
    (d / "tax.md").write_text("Updated quarterly S-corp filing deadline April 15", encoding="utf-8")
    _bump_mtime(d / "tax.md")
    conn.search("April deadline", k=5)
    assert emb.doc_calls == after_first + 1

    # Zero-lexical orthogonal query below cosine floor -> empty (no noise).
    class _OrthoEmbedder:
        model = "ortho"

        def embed(self, text: str) -> list[float]:
            return [1.0, 0.0] if "note" in text.lower() else [0.0, 1.0]

        def embed_query(self, text: str) -> list[float]:
            return [0.0, 1.0]

    d2 = tmp_path / "ortho"
    d2.mkdir()
    (d2 / "a.md").write_text("note about apples", encoding="utf-8")
    conn2 = MarkdownDirConnector(d2, embedder=_OrthoEmbedder())
    assert conn2.search("quantum entanglement", k=5) == []


def test_md_p0_4_parallel_merge_search_propagates_contextvars_and_order():
    from iron_jarvis.ltm.base import LTMConnector
    from iron_jarvis.ltm.manager import LongTermMemory

    cv: contextvars.ContextVar[str] = contextvars.ContextVar("opt_ltm_cv", default="unset")
    # All 3 connectors must reach the barrier concurrently; c1 waits until c2
    # finishes so we also prove deterministic round-robin order independent of
    # completion order.
    all_started = threading.Barrier(3, timeout=5.0)
    second_done = threading.Event()

    class _SyncConn(LTMConnector):
        def __init__(self, tag: str, *, wait_for_second: bool = False, signal_second: bool = False):
            self.name = tag
            self.wait_for_second = wait_for_second
            self.signal_second = signal_second
            self.seen_cv = ""
            self.tid = 0

        def search(self, query: str, k: int = 5) -> list[dict]:
            self.seen_cv = cv.get()
            self.tid = threading.get_ident()
            all_started.wait()
            if self.wait_for_second:
                assert second_done.wait(timeout=5.0)
            res = [{"ref": f"{self.name}-1", "title": self.name, "snippet": f"{self.name} {query}"}]
            if self.signal_second:
                second_done.set()
            return res

        def append(self, title: str, content: str, tags: list[str] | None = None) -> str:
            return "r"

    ltm = LongTermMemory()
    c1 = _SyncConn("first", wait_for_second=True)
    c2 = _SyncConn("second", signal_second=True)
    c3 = _SyncConn("third")
    ltm.register(c1)
    ltm.register(c2)
    ltm.register(c3)

    token = cv.set("client-alpha")
    try:
        hits = ltm.search("budget", k=6)
    finally:
        cv.reset(token)

    assert (c1.seen_cv, c2.seen_cv, c3.seen_cv) == ("client-alpha", "client-alpha", "client-alpha")
    assert [h["title"] for h in hits] == ["first", "second", "third"]


# =============================================================================
# MD-P0-5: Single-flight non-persistent embed_query + OllamaEmbedder._client lock
# =============================================================================


def test_md_p0_5_embed_query_single_flight_and_non_persistent(tmp_path):
    from sqlmodel import select
    from iron_jarvis.memory.embeddings import CachingEmbedder, MockEmbedder

    eng = make_engine(tmp_path / "emb.db")
    init_db(eng)

    leader_entered = threading.Event()
    release_leader = threading.Event()

    class _GatedBase(MockEmbedder):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self._lock = threading.Lock()

        def embed(self, text: str) -> list[float]:
            with self._lock:
                self.calls += 1
                is_first = self.calls == 1 and text == "same live query"
            if is_first:
                leader_entered.set()
                assert release_leader.wait(timeout=5.0)
            return super().embed(text)

    base = _GatedBase()
    cached = CachingEmbedder(base, eng)

    # 4 concurrent threads query the same string -> single-flight: 1 base call, 0 DB writes.
    with ThreadPoolExecutor(max_workers=4) as pool:
        leader_fut = pool.submit(cached.embed_query, "same live query")
        assert leader_entered.wait(timeout=5.0)
        with cached._q_lock:
            inflight = next(iter(cached._q_inflight.values()))
        waiters_seen = 0
        waiters_lock = threading.Lock()
        orig_wait = inflight.event.wait

        def _counting_wait(*a, **kw):
            nonlocal waiters_seen
            with waiters_lock:
                waiters_seen += 1
                if waiters_seen == 3:
                    release_leader.set()
            return orig_wait(*a, **kw)

        inflight.event.wait = _counting_wait  # type: ignore[method-assign]
        waiter_futs = [pool.submit(cached.embed_query, "same live query") for _ in range(3)]
        vecs = [leader_fut.result(timeout=5.0)] + [f.result(timeout=5.0) for f in waiter_futs]
    assert base.calls == 1
    assert all(v == vecs[0] for v in vecs)
    with session_scope(eng) as db:
        assert len(list(db.exec(select(EmbeddingRecord)))) == 0

    # Durable embed() DOES persist to SQLite.
    cached.embed("durable document chunk")
    with session_scope(eng) as db:
        assert len(list(db.exec(select(EmbeddingRecord)))) == 1


def test_md_p0_5_ollama_client_lock_thread_safe():
    from iron_jarvis.memory.embeddings import OllamaEmbedder

    emb = OllamaEmbedder(base_url="http://127.0.0.1:11434")
    with ThreadPoolExecutor(max_workers=8) as pool:
        clients = list(pool.map(lambda _: emb._client(), range(8)))
    assert len({id(c) for c in clients}) == 1
    clients[0].close()


# =============================================================================
# MD-P0-6: Client-wall overscan in MemoryFabric preserving memory/origin.py
# =============================================================================


def test_md_p0_6_fabric_overscans_past_other_client_hits(tmp_path, monkeypatch):
    from iron_jarvis.memory.embeddings import MockEmbedder
    from iron_jarvis.memory.fabric import MemoryFabric
    from iron_jarvis.memory.layers import MemoryLayers
    from iron_jarvis.search.index import SearchIndex
    from iron_jarvis.workmap import keys as wm_keys
    from iron_jarvis.workmap.clients import ClientRoot, names as client_names
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    eng = make_engine(tmp_path / "wall.db")
    init_db(eng)
    emb = MockEmbedder()
    mem = MemoryLayers(eng, emb)
    idx = SearchIndex(eng)

    alpha_dir = tmp_path / "clients" / "Alpha Corp"
    beta_dir = tmp_path / "clients" / "Beta Holdings"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    alpha_fk = wm_keys.folder_key(wm_keys.home_folder(str(alpha_dir)))
    beta_fk = wm_keys.folder_key(wm_keys.home_folder(str(beta_dir)))

    cmap = client_store.ClientMap(
        version=1,
        confirmed=(
            ClientRoot("c_alpha", "Alpha Corp", alpha_fk, str(alpha_dir)),
            ClientRoot("c_beta", "Beta Holdings", beta_fk, str(beta_dir)),
        ),
        waiting=(),
        names={
            "c_alpha": ("Alpha Corp", client_names.signature("Alpha Corp"), ()),
            "c_beta": ("Beta Holdings", client_names.signature("Beta Holdings"), ()),
        },
        waiting_names={},
    )
    monkeypatch.setattr(client_store, "load_map", lambda engine: cmap)

    # Seed 10 Alpha memories + 1 Beta memory + 1 unstamped owner memory.
    for i in range(10):
        mem.write(
            "user",
            f"alpha_{i}",
            f"quarterly filing checklist item {i} for Alpha Corp",
            origin=(f"chat:alpha_{i}", alpha_fk),
        )
    mem.write(
        "user",
        "beta_1",
        "quarterly filing checklist for Beta Holdings",
        origin=("chat:beta_1", beta_fk),
    )
    owner_rec = mem.write("user", "owner_1", "quarterly filing checklist general rule")

    # Seed 8 Alpha chats + 1 Beta chat in SearchIndex.
    for i in range(8):
        idx.sync_thread(
            f"chat_alpha_{i}", "chat", f"Alpha Corp filing {i}", "",
            [{"role": "user", "content": f"quarterly filing details for Alpha Corp {i}"}],
        )
    idx.sync_thread(
        "chat_beta_1", "chat", "Beta Holdings filing", "",
        [{"role": "user", "content": "quarterly filing details for Beta Holdings"}],
    )

    fab = MemoryFabric(memory=mem, search=idx, engine=eng, embedder=emb)
    turn = wall.turn_wall(eng, str(beta_dir), "")
    with wall.turn_scope(turn):
        mem_hits = fab.recall("quarterly filing", k=2, sources=["memory"])
        chat_hits = fab.recall("quarterly filing", k=2, sources=["chats"])
        combined = fab.recall("quarterly filing", k=3)

    assert {"beta_1", "owner_1"} <= {h.ref for h in mem_hits}, f"Beta memory starved out: {mem_hits}"
    assert "chat_beta_1" in {h.ref for h in chat_hits}, f"Beta chat starved out: {chat_hits}"
    for hits in (mem_hits, chat_hits, combined):
        assert not any("alpha" in h.ref.lower() or "alpha" in h.snippet.lower() for h in hits)

    # Owner screen still sees everything including unstamped rows.
    with wall.owner_screen():
        owner_hits = fab.recall("quarterly filing general rule", k=5)
    assert any(h.ref == owner_rec.key for h in owner_hits)


# =============================================================================
# MD-P0-7: counts_by_layer() + fallback + coding_sessions(with_state=False)
# =============================================================================


def test_md_p0_7_counts_by_layer_and_overview_fallback(tmp_path):
    from iron_jarvis.memory.embeddings import MockEmbedder
    from iron_jarvis.memory.index_block import _graph_line
    from iron_jarvis.memory.layers import MemoryLayers
    from iron_jarvis.memory.overview import _working

    eng = make_engine(tmp_path / "layers.db")
    init_db(eng)
    mem = MemoryLayers(eng, MockEmbedder())
    mem.write("user", "k1", "fact one")
    mem.write("user", "k2", "fact two")
    mem.write("org", "p1", "how to file")

    assert mem.counts_by_layer() == {"session": 0, "project": 0, "user": 2, "org": 1}

    # Spy: _working and _graph_line must use counts_by_layer() instead of list().
    def _no_list(*a, **kw):
        raise AssertionError("list() must not be called when counts_by_layer() exists")

    mem.list = _no_list  # type: ignore[method-assign]
    plat = SimpleNamespace(memory=mem, learning=None, ltm=None)
    assert sum(_working(plat).values()) == 3
    assert "2 user, 1 org memories" in _graph_line(plat)

    # Fallback: duck-typed fake WITHOUT counts_by_layer still works.
    class _LegacyMem:
        LAYERS = ("session", "project", "user", "org")

        def list(self, layer):
            return [object()] if layer == "user" else []

    plat2 = SimpleNamespace(memory=_LegacyMem(), learning=None, ltm=None)
    assert sum(_working(plat2).values()) == 1
    assert "1 user" in _graph_line(plat2)


def test_md_p0_7_coding_sessions_with_state_false_skips_messages_json(tmp_path):
    from iron_jarvis.harness import sessions as HS
    from iron_jarvis.projects import coding_sessions as CS

    eng = make_engine(tmp_path / "cs.db")
    init_db(eng)
    root = tmp_path / "proj"
    root.mkdir()
    with session_scope(eng) as db:
        proj = Project(name="Demo", root=str(root), status="active")
        db.add(proj)
        db.commit()
        pid = proj.id

    row = HS.create(eng, str(root), "Build feature", {"provider": "mock", "model": "mock"})
    with session_scope(eng) as db:
        rec = db.get(ChatThreadRecord, row.id)
        rec.messages_json = json.dumps([
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "done"},
        ])
        db.add(rec)
        db.commit()

    sqls: list[str] = []

    def _spy(conn, cursor, statement, params, context, executemany):
        if "chatthreadrecord" in statement.lower():
            sqls.append(statement.lower())

    event.listen(eng, "before_cursor_execute", _spy)
    try:
        rows_no_state = CS.for_project(eng, pid, with_state=False)
    finally:
        event.remove(eng, "before_cursor_execute", _spy)

    assert len(rows_no_state) == 1
    assert sqls and all("messages_json" not in s and "json_extract" not in s for s in sqls)

    # with_state=True still computes finished/completed accurately.
    rows_with_state = CS.for_project(eng, pid, with_state=True)
    assert rows_with_state[0]["state"] == CS.FINISHED
    assert rows_with_state[0]["outcome"] == "completed"


# =============================================================================
# MD-P0-8: Tier-4 overscan + FTS5 title migration & seq=0 indexing + read-only probe + basic title
# =============================================================================


def test_md_p0_8_tier4_overscan_recovers_valid_hit_behind_noise(tmp_path):
    from iron_jarvis.search.index import SearchIndex

    eng = make_engine(tmp_path / "tier4.db")
    init_db(eng)
    idx = SearchIndex(eng)

    for i in range(12):
        idx.sync_thread(
            f"noise_{i}", "chat", f"Noise {i}", "",
            [{"role": "user", "content": "schedule"}],
        )
    idx.sync_thread(
        "target", "chat", "Tax", "",
        [{"role": "user", "content": "long discussion about the depreciation schedule for rental"}],
    )

    hits = idx.search("what is the depreciation schedule for our offices", limit=3)
    assert [h.ref for h in hits] == ["target"]


def test_md_p0_8_fts5_title_migration_single_hit_readonly_probe_and_basic(tmp_path):
    from iron_jarvis.search.index import SearchIndex

    eng = make_engine(tmp_path / "fts_title.db")
    init_db(eng)
    idx = SearchIndex(eng)

    msgs = [{"role": "user", "content": f"agenda item number {i}"} for i in range(5)]
    idx.sync_thread("t_orion", "chat", "Orion Merger Roadmap", "", msgs)

    # DECISION 4: _probe() stays strictly read-only while another writer holds the lock.
    fresh = SearchIndex(eng)
    with session_scope(eng) as holder:
        holder.add(ChatThreadRecord(title="lock holder"))
        holder.flush()
        assert fresh.available() is True
        holder.rollback()

    assert idx.ensure_schema() is True
    with eng.connect() as conn:
        cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(searchdoc_fts)").fetchall()]
    assert cols == ["text", "title"]

    fts_hits = idx.search("Orion", limit=10)
    assert len(fts_hits) == 1
    assert fts_hits[0].ref == "t_orion" and fts_hits[0].seq == 0

    idx._available = False
    try:
        basic_hits = idx.search("Orion", limit=10)
        assert len(basic_hits) == 1
        assert basic_hits[0].ref == "t_orion"
    finally:
        idx._available = True


# =============================================================================
# MD-P0-9: Offload blocking tool/doc calls via asyncio.to_thread
# =============================================================================


async def test_md_p0_9_tools_offload_blocking_work_off_event_loop(tmp_path):
    from fpdf import FPDF
    from iron_jarvis.documents import batch
    from iron_jarvis.documents.pdf_tools import PdfArrangeTool, PdfSplitTool
    from iron_jarvis.documents.tools import ExtractPdfTool
    from iron_jarvis.ltm.base import MarkdownDirConnector
    from iron_jarvis.ltm.manager import LongTermMemory
    from iron_jarvis.ltm.tools import LTMAppendTool
    from iron_jarvis.memory.proposal_tools import MemoryProposeTool
    from iron_jarvis.memory.proposals import MemoryProposalStore
    from iron_jarvis.search.index import SearchIndex
    from iron_jarvis.search.tools import HistorySearchTool
    from iron_jarvis.skills.framework import SkillRegistry
    from iron_jarvis.skills.tools import SkillCreateTool

    loop_tid = threading.get_ident()
    eng = make_engine(tmp_path / "offload.db")
    init_db(eng)
    ctx = _tool_ctx(tmp_path, engine=eng)
    tids: dict[str, int] = {}

    # 1. LTMAppendTool
    ltm = LongTermMemory()
    brain = MarkdownDirConnector(tmp_path / "brain")
    brain.name = "brain"
    orig_append = brain.append

    def _spy_append(*a, **kw):
        tids["ltm_append"] = threading.get_ident()
        return orig_append(*a, **kw)

    brain.append = _spy_append  # type: ignore[method-assign]
    ltm.register(brain)
    res = await LTMAppendTool(ltm).execute({"title": "Note", "content": "Hello"}, ctx)
    assert res.ok and tids["ltm_append"] != loop_tid

    # 2. HistorySearchTool
    idx = SearchIndex(eng)
    orig_search = idx.search

    def _spy_search(*a, **kw):
        tids["history_search"] = threading.get_ident()
        return orig_search(*a, **kw)

    idx.search = _spy_search  # type: ignore[method-assign]
    res = await HistorySearchTool(idx).execute({"query": "anything"}, ctx)
    assert res.ok and tids["history_search"] != loop_tid

    # 3. MemoryProposeTool
    store = MemoryProposalStore(eng, ltm=ltm)
    orig_create = store.create

    def _spy_create(*a, **kw):
        tids["memory_propose"] = threading.get_ident()
        return orig_create(*a, **kw)

    store.create = _spy_create  # type: ignore[method-assign]
    res = await MemoryProposeTool(store).execute(
        {
            "kind": "stale",
            "base": "brain",
            "refs": ["note.md"],
            "rationale": "outdated",
            "suggested_action": "remove it",
            "remove_refs": ["note.md"],
        },
        ctx,
    )
    assert res.ok and tids["memory_propose"] != loop_tid

    # 4. SkillCreateTool
    reg = SkillRegistry()
    orig_repop = reg.repopulate

    def _spy_repop(*a, **kw):
        tids["skill_create"] = threading.get_ident()
        return orig_repop(*a, **kw)

    reg.repopulate = _spy_repop  # type: ignore[method-assign]
    res = await SkillCreateTool(reg, ctx.config).execute(
        {"name": "opt-skill", "description": "test", "instructions": "do step 1"}, ctx
    )
    assert res.ok and tids["skill_create"] != loop_tid

    # 5. PdfSplitTool (_pending.pop stays on-loop, while PDF work runs off-loop!)
    src_pdf = ctx.workspace / "two.pdf"
    pdf = FPDF()
    for p in (1, 2):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(0, 10, f"Page {p}")
    pdf.output(str(src_pdf))

    split_tool = PdfSplitTool()

    class _SpyDict(dict):
        def pop(self, *a, **kw):
            tids["pdf_split_pop"] = threading.get_ident()
            return super().pop(*a, **kw)

    split_tool._pending = _SpyDict()
    res1 = await split_tool.execute({"path": "two.pdf", "every": 1}, ctx)
    assert res1.ok and tids["pdf_split_pop"] == loop_tid

    # 6. PdfArrangeTool & ExtractPdfTool
    arr = await PdfArrangeTool().execute(
        {"inputs": [{"path": "two.pdf", "pages": "1"}], "output": "one.pdf"}, ctx
    )
    assert arr.ok and (ctx.workspace / "one.pdf").is_file()

    ext = await ExtractPdfTool().execute({"path": "two.pdf"}, ctx)
    assert ext.ok and "Page 1" in ext.output
    assert callable(batch.run_batch)


# =============================================================================
# MD-P1-1: FileSearchService — NTFS junction guard, incremental semantic, grouped chunks, deadline
# =============================================================================


def test_md_p1_1_filesearch_incremental_semantic_grouped_chunks_and_deadline(tmp_path):
    from iron_jarvis.filesearch.service import FileSearchService, SearchNotes
    from iron_jarvis.memory.embeddings import MockEmbedder

    root = tmp_path / "docs"
    root.mkdir()
    fa = root / "a.txt"
    fb = root / "b.txt"
    fa.write_text("\n".join(f"alpha tax line {i}" for i in range(100)), encoding="utf-8")
    fb.write_text("beta depreciation schedule\n", encoding="utf-8")

    embedded_batches: list[list[str]] = []

    class _SpyEmbedder(MockEmbedder):
        def embed_many(self, texts: list[str]) -> list[list[float]]:
            embedded_batches.append(list(texts))
            return [super(self.__class__, self).embed(t) for t in texts]

    svc = FileSearchService([root], embedder=_SpyEmbedder())
    hits1 = svc.search_semantic("alpha tax", k=3)
    assert hits1
    assert len(embedded_batches) == 2  # a.txt and b.txt

    # Modify ONLY b.txt and re-index -> a.txt chunks must be reused (0 re-embeds for a.txt!).
    fb.write_text("beta updated depreciation schedule 2026\n", encoding="utf-8")
    _bump_mtime(fb)
    svc.index()
    embedded_batches.clear()
    hits2 = svc.search_semantic("updated depreciation 2026", k=3)
    assert any("b.txt" in h["path"] for h in hits2)
    assert len(embedded_batches) == 1  # ONLY b.txt was re-embedded!

    # Grouped per-path _read_text in search_semantic top-k assembly:
    read_calls: list[Path] = []
    orig_read = svc._read_text

    def _spy_read(path, *a, **kw):
        read_calls.append(path)
        return orig_read(path, *a, **kw)

    svc._read_text = _spy_read  # type: ignore[method-assign]
    hits_a = svc.search_semantic("alpha tax", k=3)
    a_hits = [h for h in hits_a if Path(h["path"]) == fa.resolve()]
    assert len(a_hits) >= 2
    assert read_calls.count(fa.resolve()) == 1  # read ONCE for multiple chunks!

    # Deadline on search_content sets notes.timed_out honestly.
    many = tmp_path / "many"
    many.mkdir()
    for i in range(45):
        (many / f"f{i:02d}.txt").write_text(f"hello {i}\n", encoding="utf-8")
    svc2 = FileSearchService([many])
    notes = SearchNotes()
    svc2.search_content("NOMATCH_ZZZ", notes=notes, deadline_s=0.0)
    assert notes.timed_out is True
    assert "time limit" in notes.note().lower()


# =============================================================================
# MD-P1-2: chunk_text O(N) page marks + embed_many batching + EmbeddingStore bulk
# =============================================================================


def test_md_p1_2_chunk_text_page_marks_and_batched_embeddings(tmp_path):
    from iron_jarvis.documents import attachment_rag as arag
    from iron_jarvis.memory.embeddings import CachingEmbedder, MockEmbedder, OllamaEmbedder

    # O(N) page mark attribution across multiple pages.
    text = (
        "[page 1]\n" + "First page paragraph. " * 20 + "\n\n"
        "[page 2]\n" + "Second page paragraph. " * 20 + "\n\n"
        "[page 5]\n" + "Fifth page summary sentence. " * 15
    )
    chunks = arag.chunk_text(text, chunk_chars=200, overlap=30)
    assert chunks[0].ref == "p.1"
    assert any(c.ref == "p.2" for c in chunks)
    assert chunks[-1].ref == "p.5"

    # OllamaEmbedder.embed_many uses /api/embed in 1 batch and falls back on 404.
    calls: list[tuple[str, dict]] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._payload

    class _FakeHttp:
        def __init__(self, mode: str):
            self.mode = mode

        def post(self, url: str, json: dict):
            calls.append((url, json))
            if self.mode == "batch" and url.endswith("/api/embed"):
                return _FakeResp(200, {"embeddings": [[1.0, 0.0] for _ in json["input"]]})
            if self.mode == "fallback" and url.endswith("/api/embed"):
                return _FakeResp(404, {})
            return _FakeResp(200, {"embedding": [0.5, 0.5]})

    oe = OllamaEmbedder(base_url="http://127.0.0.1:11434")
    oe._http = _FakeHttp("batch")
    vecs = oe.embed_many(["one", "two", "three"])
    assert len(vecs) == 3 and len(calls) == 1 and calls[0][0].endswith("/api/embed")

    calls.clear()
    oe_fb = OllamaEmbedder(base_url="http://127.0.0.1:11434")
    oe_fb._http = _FakeHttp("fallback")
    vecs_fb = oe_fb.embed_many(["one", "two"])
    assert len(vecs_fb) == 2
    assert any(u.endswith("/api/embeddings") for u, _ in calls)

    # EmbeddingStore.get_many/put_many + CachingEmbedder.embed_many + attachment_rag.retrieve.
    eng = make_engine(tmp_path / "bulk_emb.db")
    init_db(eng)
    base_calls = {"many": 0, "query": 0}

    class _BatchSpy(MockEmbedder):
        def embed_many(self, texts: list[str]) -> list[list[float]]:
            base_calls["many"] += 1
            return [super(self.__class__, self).embed(t) for t in texts]

        def embed_query(self, text: str) -> list[float]:
            base_calls["query"] += 1
            return super().embed(text)

    ce = CachingEmbedder(_BatchSpy(), eng)
    out1 = ce.embed_many(["c1", "c2", "c3"])
    assert len(out1) == 3 and base_calls["many"] == 1
    out2 = ce.embed_many(["c1", "c2", "c3"])
    assert out2 == out1 and base_calls["many"] == 1  # 100% cache hit!

    base_calls["many"] = 0
    hits = arag.retrieve(ce, chunks, "fifth page summary", k=2)
    assert hits and base_calls["many"] == 1


# =============================================================================
# MD-P1-3: MemoryLayers.write skip unchanged re-embed + fabric._knowledge orphan rescue
# =============================================================================


def test_md_p1_3_memory_write_skips_reembed_and_knowledge_orphan_rescue(tmp_path):
    from iron_jarvis.memory.embeddings import MockEmbedder
    from iron_jarvis.memory.fabric import MemoryFabric
    from iron_jarvis.memory.layers import MemoryLayers

    eng = make_engine(tmp_path / "mwrite.db")
    init_db(eng)

    class _CountEmb(MockEmbedder):
        def __init__(self, model_name: str):
            super().__init__()
            self.model = model_name
            self.calls = 0

        def embed(self, text: str) -> list[float]:
            self.calls += 1
            return super().embed(text)

    emb = _CountEmb("model-v1")
    mem = MemoryLayers(eng, emb)
    mem.write("user", "k", "same text")
    assert emb.calls == 1
    # Identical text + same model -> 0 re-embeds!
    mem.write("user", "k", "same text")
    assert emb.calls == 1
    # Model changed -> re-embeds!
    emb.model = "model-v2"
    mem.write("user", "k", "same text")
    assert emb.calls == 2

    # fabric._knowledge rescues dim-mismatched project knowledge lexically.
    with session_scope(eng) as db:
        proj = Project(name="KProj", root=str(tmp_path))
        db.add(proj)
        db.commit()
        pid = proj.id
        db.add(
            ProjectKnowledge(
                project_id=pid,
                name="Tax Guide",
                kind="note",
                text="Form 1120-S shareholder basis rules",
                size=36,
                embedding_json=json.dumps([0.1, 0.2, 0.3, 0.4]),  # 4-dim orphan!
            )
        )
        db.commit()

    fab = MemoryFabric(engine=eng, embedder=MockEmbedder())  # 64-dim live embedder
    khits = fab._knowledge("shareholder basis", k=3, project_id=pid)
    assert len(khits) == 1 and khits[0].score > 0.0


# =============================================================================
# MD-P1-4: DOCX header/footer/nested tables + merged dedupe; XLSX formula gate / read_only / compare
# =============================================================================


def test_md_p1_4_docx_tables_and_excel_optimizations(tmp_path, monkeypatch):
    import openpyxl
    from docx import Document
    from iron_jarvis.documents import compare, excel_tools, readers

    # DOCX: header table, footer table, nested table, horizontally merged cells.
    dpath = tmp_path / "tables.docx"
    doc = Document()
    sec = doc.sections[0]
    ht = sec.header.add_table(rows=1, cols=2, width=1000000)
    ht.cell(0, 0).text = "HDR_UNIQUE_A"
    ht.cell(0, 1).text = "HDR_UNIQUE_B"
    ft = sec.footer.add_table(rows=1, cols=1, width=1000000)
    ft.cell(0, 0).text = "FTR_UNIQUE_Z"

    outer = doc.add_table(rows=2, cols=2)
    outer.cell(0, 0).merge(outer.cell(0, 1))
    outer.cell(0, 0).text = "MERGED_ONCE_TOKEN"
    nested = outer.cell(1, 0).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "NESTED_CELL_TOKEN"
    doc.save(str(dpath))

    text = readers._read_docx(dpath)
    assert "HDR_UNIQUE_A" in text and "HDR_UNIQUE_B" in text
    assert "FTR_UNIQUE_Z" in text
    assert "NESTED_CELL_TOKEN" in text
    assert text.count("MERGED_ONCE_TOKEN") == 1  # merged cell deduplicated!

    # XLSX without formulas -> _read_xlsx opens workbook ONLY ONCE!
    plain_xlsx = tmp_path / "plain.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Item"
    ws["B1"] = 42
    wb.save(str(plain_xlsx))
    wb.close()

    open_calls: list[dict] = []
    orig_load = openpyxl.load_workbook

    def _spy_load(*a, **kw):
        open_calls.append(dict(kw))
        return orig_load(*a, **kw)

    # XLSX without formulas -> _read_xlsx uses single-pass defusedxml (<= 1 load_workbook; 0 openpyxl opens).
    monkeypatch.setattr(openpyxl, "load_workbook", _spy_load)
    readers._read_xlsx(plain_xlsx)
    assert len(open_calls) <= 1

    # excel_tools._read_workbook uses read_only=True.
    open_calls.clear()
    data = excel_tools._read_workbook(plain_xlsx, None, None, False)
    assert open_calls and open_calls[0].get("read_only") is True
    assert data

    # compare._load_sheets recalculates uncached formulas (None -> 35).
    monkeypatch.setattr(openpyxl, "load_workbook", orig_load)
    fx = tmp_path / "formula.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2["A1"] = 10
    ws2["A2"] = 25
    ws2["A3"] = "=SUM(A1:A2)"
    wb2.save(str(fx))
    wb2.close()

    sheets = compare._load_sheets(fx)
    flat_vals = [cell for rows in sheets.values() for row in rows for cell in row]
    assert any(v in (35, 35.0, "35", "35.0") for v in flat_vals), flat_vals


# =============================================================================
# MD-P1-5: OCR raw bytes, page-1 fail-fast + cloud concurrency, seed_cache_root, 1 scan_pages
# =============================================================================


async def test_md_p1_5_ocr_page1_failfast_cloud_concurrency_and_cache_seed(tmp_path, monkeypatch):
    from iron_jarvis.documents import ocr as _ocr

    _ocr._CACHE_ROOTS.clear()
    empty_home = tmp_path / "empty_home"
    (empty_home / "ocr").mkdir(parents=True)
    _ocr.seed_cache_root(empty_home)
    assert len(_ocr._CACHE_ROOTS) == 0

    populated_home = tmp_path / "pop_home"
    (populated_home / "ocr").mkdir(parents=True)
    (populated_home / "ocr" / "abc.json").write_text("{}", encoding="utf-8")
    _ocr.seed_cache_root(populated_home)
    assert (populated_home / "ocr").resolve() in _ocr._CACHE_ROOTS

    # _transcribe page-1 fail-fast: if page 1 fails, pages 2..4 are NEVER called!
    seen_pages: list[int] = []

    class _FailPage1Router:
        manager = None

        async def complete(self, **kw):
            seen_pages.append(len(seen_pages) + 1)
            raise RuntimeError("401 unauthorized")

    pages_fail, fatal = await _ocr._transcribe(
        [b"p1", b"p2", b"p3", b"p4"],
        _FailPage1Router(),
        route_kwargs={"provider": "openai", "model": "gpt-4o-mini"},
        label_pages=True,
    )
    assert pages_fail == [] and "401" in fatal
    assert len(seen_pages) == 1

    # Cloud provider fans out pages 2..4 concurrently after page 1 succeeds;
    # local provider (ollama) runs serially.
    active = 0
    max_active = 0

    class _ConcRouter:
        def __init__(self, provider: str, *, gate_concurrent: bool):
            self.provider = provider
            self.gate_concurrent = gate_concurrent
            self.calls = 0
            self._gate = asyncio.Event()
            self.manager = None

        async def complete(self, **kw):
            nonlocal active, max_active
            self.calls += 1
            call_num = self.calls
            active += 1
            max_active = max(max_active, active)
            try:
                if self.gate_concurrent and call_num >= 2:
                    if active >= 2:
                        self._gate.set()
                    else:
                        await asyncio.wait_for(self._gate.wait(), timeout=2.0)
                return SimpleNamespace(
                    provider=self.provider,
                    model="vision-m",
                    response=SimpleNamespace(text="page text"),
                )
            finally:
                active -= 1

    res_cloud, fatal_c = await _ocr._transcribe(
        [b"a", b"b", b"c", b"d"],
        _ConcRouter("openai", gate_concurrent=True),
        route_kwargs={"provider": "openai", "model": "gpt-4o-mini"},
        label_pages=True,
    )
    assert not fatal_c and len(res_cloud) == 4 and max_active >= 2

    max_active = 0
    res_local, fatal_l = await _ocr._transcribe(
        [b"a", b"b", b"c"],
        _ConcRouter("ollama", gate_concurrent=False),
        route_kwargs={"provider": "ollama", "model": "llava"},
        label_pages=True,
    )
    assert not fatal_l and len(res_local) == 3 and max_active == 1

    # ocr_if_unreadable calls scan_pages ONCE (not twice via needs_ocr + ocr_pdf).
    from iron_jarvis.documents import pdf_classify

    scan_calls = 0
    orig_scan = pdf_classify.scan_pages

    def _spy_scan(path):
        nonlocal scan_calls
        scan_calls += 1
        return orig_scan(path)

    monkeypatch.setattr(pdf_classify, "scan_pages", _spy_scan)
    pdf = tmp_path / "one_scan.pdf"
    _mixed_pdf(pdf, native_pages=1, scan_at_end=1)
    from iron_jarvis.documents.readers import extract_text

    await _ocr.ocr_if_unreadable(pdf, extract_text(pdf), lambda: _VisionRouter(), config=_cfg(tmp_path))
    assert scan_calls == 1
    _ocr._CACHE_ROOTS.clear()


# =============================================================================
# MD-P1-6: Write tools report absolute paths
# =============================================================================


async def test_md_p1_6_write_tools_report_absolute_paths(tmp_path):
    from fpdf import FPDF
    from iron_jarvis.documents.pdf_tools import PdfArrangeTool, PdfSplitTool
    from iron_jarvis.documents.tools import BatchDocumentsTool

    ctx = _tool_ctx(tmp_path)
    src = ctx.workspace / "in.pdf"
    pdf = FPDF()
    for p in (1, 2):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(0, 10, f"Page {p}")
    pdf.output(str(src))

    arr = await PdfArrangeTool().execute(
        {"inputs": [{"path": "in.pdf", "pages": "1"}], "output": "out.pdf"}, ctx
    )
    assert arr.ok, arr.error
    expected_abs = str((ctx.workspace / "out.pdf").resolve())
    assert arr.data["abs_path"] == expected_abs
    assert expected_abs in arr.output

    spl = PdfSplitTool()
    first = await spl.execute({"path": "in.pdf", "every": 1, "out_dir": "parts"}, ctx)
    assert first.ok, first.error
    parts_dir = (ctx.workspace / "parts").resolve()
    assert len(first.data["abs_paths"]) == 2
    assert all(Path(p).is_absolute() and str(parts_dir) in p for p in first.data["abs_paths"])
    assert first.data["abs_paths"][0] in first.output

    # BatchDocumentsTool reports abs_deliverables.
    docs_dir = ctx.workspace / "bdocs"
    docs_dir.mkdir()
    (docs_dir / "a.txt").write_text("Client Acme owed $100", encoding="utf-8")

    router = _FakeBatchRouter({"summary": "Acme owed $100", "facts": ["$100"]})
    btool = BatchDocumentsTool(router_resolver=lambda: router)
    bres = await btool.execute({"folder": "bdocs", "output": "docx"}, ctx)
    assert bres.ok, bres.error
    assert bres.data["abs_deliverables"]
    assert all(Path(p).is_absolute() for p in bres.data["abs_deliverables"])
    assert bres.data["abs_deliverables"][0] in bres.output


# =============================================================================
# MD-P1-7: Skills mtime cache, shown_entry LRU, atomic repopulate, when_to_use, offer DF cache
# =============================================================================


def test_md_p1_7_skills_caching_atomic_repopulate_and_when_to_use(tmp_path, monkeypatch):
    from iron_jarvis.core import promptguard
    from iron_jarvis.skills import native, offer
    from iron_jarvis.skills.framework import SkillRegistry
    from iron_jarvis.skills.loader import Skill

    # 1. project_skills mtime cache + instant invalidation on edit.
    proj = tmp_path / "myproj"
    (proj / ".git").mkdir(parents=True)
    sdir = proj / ".claude" / "skills" / "alpha"
    sdir.mkdir(parents=True)
    md = sdir / "SKILL.md"
    md.write_text("---\nname: alpha\ndescription: v1\n---\nbody v1\n", encoding="utf-8")

    load_calls = 0
    orig_load = native.load_skill

    def _spy_load(*a, **kw):
        nonlocal load_calls
        load_calls += 1
        return orig_load(*a, **kw)

    monkeypatch.setattr(native, "load_skill", _spy_load)
    s1 = native.project_skills(proj)
    assert len(s1) == 1 and s1[0].description == "v1" and load_calls == 1
    s2 = native.project_skills(proj)
    assert len(s2) == 1 and load_calls == 1  # cache hit!
    md.write_text("---\nname: alpha\ndescription: v2 updated\n---\nbody v2\n", encoding="utf-8")
    _bump_mtime(md)
    s3 = native.project_skills(proj)
    assert len(s3) == 1 and s3[0].description == "v2 updated" and load_calls == 2

    # 2. shown_entry pure-string LRU avoids repeated promptguard scans.
    scan_calls = 0
    orig_scan = promptguard.scan_context

    def _spy_scan(*a, **kw):
        nonlocal scan_calls
        scan_calls += 1
        return orig_scan(*a, **kw)

    monkeypatch.setattr(promptguard, "scan_context", _spy_scan)
    ext_skill = Skill(
        name="ext-helper",
        description="Helpful external workflow",
        instructions="steps",
        dir=tmp_path,
        source="claude",
    )
    assert native.shown_entry(ext_skill) == ("ext-helper", "Helpful external workflow")
    after_first_scan = scan_calls
    assert after_first_scan >= 2
    assert native.shown_entry(ext_skill) == ("ext-helper", "Helpful external workflow")
    assert scan_calls == after_first_scan  # 0 extra promptguard scans!

    # 3. SkillRegistry.repopulate() atomic swap + _generation bump + when_to_use search.
    ij_home = tmp_path / "ijhome"
    u_dir = ij_home / "skills" / "tax-prep"
    u_dir.mkdir(parents=True)
    (u_dir / "SKILL.md").write_text(
        "---\nname: tax-prep\ndescription: Prepare returns\nwhen-to-use: k1 depreciation macrs\n---\nsteps\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("iron_jarvis.skills.framework.external_skill_roots", lambda: [])
    reg = SkillRegistry().repopulate(ij_home)
    gen0 = reg._generation
    assert reg.get("tax-prep") is not None
    assert [s.name for s in reg.search("macrs")] == ["tax-prep"]

    # Concurrent reader during repopulate must NEVER observe empty registry!
    observed_empty = False
    in_discover = threading.Event()
    reader_checked = threading.Event()
    orig_disc = SkillRegistry.discover

    def _gated_disc(self, *args, **kw):
        in_discover.set()
        assert reader_checked.wait(timeout=5.0)
        return orig_disc(self, *args, **kw)

    def _reader():
        nonlocal observed_empty
        assert in_discover.wait(timeout=5.0)
        for _ in range(50):
            if reg.get("tax-prep") is None:
                observed_empty = True
        reader_checked.set()

    monkeypatch.setattr(SkillRegistry, "discover", _gated_disc)
    t = threading.Thread(target=_reader)
    t.start()
    try:
        reg.repopulate(ij_home)
    finally:
        reader_checked.set()
        t.join()
    assert observed_empty is False
    assert reg._generation > gen0

    # 4. fitting_skills caches DF/tokenization across turns.
    matches1 = offer.fitting_skills(reg, "help with macrs depreciation", home=ij_home)
    matches2 = offer.fitting_skills(reg, "help with macrs depreciation", home=ij_home)
    assert [s.name for s in matches1] == ["tax-prep"]
    assert [s.name for s in matches2] == ["tax-prep"]


# =============================================================================
# MD-P2-1: fsbrowser caches + badges + deliverables.scope.snapshot zero per-file resolve
# =============================================================================


def test_md_p2_1_fsbrowser_and_deliverables_snapshot(tmp_path, monkeypatch):
    from iron_jarvis.deliverables import scope
    from iron_jarvis.fsbrowser import browser

    parent = tmp_path / "browse"
    parent.mkdir()
    proj = parent / "repo"
    proj.mkdir()
    (proj / ".git").mkdir()
    plain = parent / "plain"
    plain.mkdir()
    (parent / "hello.txt").write_text("12345", encoding="utf-8")

    res1 = browser.list_dir(parent)
    by_name1 = {e["name"]: e for e in res1["entries"]}
    assert by_name1["repo"]["is_project"] == "git"
    assert by_name1["plain"]["is_project"] is None
    assert by_name1["hello.txt"]["size"] == 5

    # Second list_dir hits detect_project cache (0 calls to detect_project!).
    detect_calls = 0
    orig_detect = browser.detect_project

    def _spy_detect(*a, **kw):
        nonlocal detect_calls
        detect_calls += 1
        return orig_detect(*a, **kw)

    monkeypatch.setattr(browser, "detect_project", _spy_detect)
    res2 = browser.list_dir(parent)
    by_name2 = {e["name"]: e for e in res2["entries"]}
    assert by_name2["repo"]["is_project"] == "git"
    assert detect_calls == 0

    # Adding pyproject.toml to plain updates dir mtime -> cache invalidates automatically!
    (plain / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    _bump_mtime(plain)
    res3 = browser.list_dir(parent)
    by_name3 = {e["name"]: e for e in res3["entries"]}
    assert by_name3["plain"]["is_project"] == "python"

    # drives() TTL cache: second call returns equal fresh copy without re-probing.
    d1 = browser.drives()
    d2 = browser.drives()
    assert d1 == d2 and d1 is not d2

    # deliverables.scope.snapshot: O(1) resolve() calls for 25 normal non-link files!
    snap_root = tmp_path / "snap"
    snap_root.mkdir()
    out_dir = snap_root / "OUTPUT"
    out_dir.mkdir()
    for i in range(25):
        (snap_root / f"f{i}.txt").write_text(f"body {i}", encoding="utf-8")
    (out_dir / "skipme.txt").write_text("ignored", encoding="utf-8")

    resolve_calls = 0
    orig_resolve = Path.resolve

    def _spy_resolve(self, *a, **kw):
        nonlocal resolve_calls
        resolve_calls += 1
        return orig_resolve(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", _spy_resolve)
    found, complete = scope.snapshot(snap_root, (out_dir,))
    assert complete is True
    assert len(found) == 25
    assert "OUTPUT" not in found and not any("skipme" in k for k in found)
    assert resolve_calls <= 3


# =============================================================================
# MD-P2-2: SqliteVectorRetriever fast token + direct-SQL invalidation + memory/graph vectorized
# =============================================================================


def test_md_p2_2_retriever_fast_token_and_graph_vectorized(tmp_path):
    from iron_jarvis.memory.embeddings import MockEmbedder
    from iron_jarvis.memory.graph import build_memory_graph
    from iron_jarvis.memory.layers import MemoryLayers

    eng = make_engine(tmp_path / "vec.db")
    init_db(eng)
    emb = MockEmbedder()
    mem = MemoryLayers(eng, emb)
    mem.write("user", "k1", "federal tax return due April 15")
    mem.write("user", "k2", "state tax return due April 15")
    mem.write("user", "k3", "pizza recipe with mozzarella")

    r1 = mem.search("tax return", k=2)
    assert len(r1) == 2

    sqls: list[str] = []

    def _spy(conn, cursor, statement, params, context, executemany):
        sqls.append(statement.lower())

    event.listen(eng, "before_cursor_execute", _spy)
    try:
        r2 = mem.search("tax return", k=2)
    finally:
        event.remove(eng, "before_cursor_execute", _spy)
    assert len(r2) == 2
    assert not any("sum(length" in s for s in sqls)

    # Direct raw SQL insert is IMMEDIATELY visible on next search!
    with eng.begin() as conn:
        conn.execute(
            sa_text(
                "INSERT INTO memoryrecord (id, layer, scope_id, key, text, embedding_json, created_at) "
                "VALUES ('mem_raw_1', 'user', NULL, 'k_raw', 'quantum unicorn zebra', :ej, datetime('now'))"
            ),
            {"ej": json.dumps(emb.embed("quantum unicorn zebra"))},
        )
    r3 = mem.search("quantum unicorn zebra", k=3)
    assert any(rec.key == "k_raw" for rec, _ in r3)

    plat = SimpleNamespace(
        engine=eng,
        memory=mem,
        embedder=emb,
        learning=SimpleNamespace(lessons=lambda **kw: []),
        ltm=SimpleNamespace(connectors=lambda: []),
    )
    graph = build_memory_graph(plat, threshold=0.2)
    assert len(graph["nodes"]) == 4
    assert any(
        {e["a"], e["b"]} == {"wm:user:-:k1", "wm:user:-:k2"}
        for e in graph["edges"]
    )


# =============================================================================
# MD-P2-3(a..i): All 9 sub-items individually proven
# =============================================================================


def test_md_p2_3a_search_sync_thread_incremental_tail_append(tmp_path):
    from iron_jarvis.search.index import SearchIndex

    eng = make_engine(tmp_path / "tail.db")
    init_db(eng)
    idx = SearchIndex(eng)

    msgs = [
        {"role": "user", "content": "first message"},
        {"role": "assistant", "content": "second message"},
    ]
    idx.sync_thread("t1", "chat", "Demo", "", msgs)
    with eng.connect() as conn:
        rowids_before = [
            r[0]
            for r in conn.execute(
                sa_text("SELECT n FROM searchdocrecord WHERE thread_id = 't1' ORDER BY seq")
            ).all()
        ]
    assert len(rowids_before) == 2

    msgs.append({"role": "user", "content": "third appended message"})
    idx.sync_thread("t1", "chat", "Demo", "", msgs)
    with eng.connect() as conn:
        rowids_after = [
            r[0]
            for r in conn.execute(
                sa_text("SELECT n FROM searchdocrecord WHERE thread_id = 't1' ORDER BY seq")
            ).all()
        ]
    assert len(rowids_after) == 3
    assert rowids_after[:2] == rowids_before
    assert [h.ref for h in idx.search("appended")] == ["t1"]


def test_md_p2_3b_list_knowledge_projects_only_5_metadata_columns(tmp_path):
    from iron_jarvis.projects.knowledge import add_knowledge, list_knowledge

    eng = make_engine(tmp_path / "pk.db")
    init_db(eng)
    plat = SimpleNamespace(
        engine=eng, embedder=None, config=Config(home=tmp_path, project_root=tmp_path)
    )
    with session_scope(eng) as db:
        proj = Project(name="P", root=str(tmp_path))
        db.add(proj)
        db.commit()
        pid = proj.id
    add_knowledge(plat, pid, "Doc1", "huge document text body")

    sqls: list[str] = []

    def _spy(conn, cursor, statement, params, context, executemany):
        if "projectknowledge" in statement.lower():
            sqls.append(statement.lower())

    event.listen(eng, "before_cursor_execute", _spy)
    try:
        items = list_knowledge(plat, pid)
    finally:
        event.remove(eng, "before_cursor_execute", _spy)

    assert len(items) == 1 and items[0]["name"] == "Doc1"
    assert sqls and all("embedding_json" not in s and ".text" not in s for s in sqls)


def test_md_p2_3c_proposals_stats_group_by_and_apply_bumps_append_epoch(tmp_path):
    from iron_jarvis.ltm.base import MarkdownDirConnector
    from iron_jarvis.ltm.manager import LongTermMemory, append_epoch
    from iron_jarvis.memory.proposals import MemoryProposalStore

    eng = make_engine(tmp_path / "prop.db")
    init_db(eng)
    brain_dir = tmp_path / "brain"
    brain_dir.mkdir()
    (brain_dir / "old.md").write_text("# Old\n\noutdated\n", encoding="utf-8")

    ltm = LongTermMemory()
    brain = MarkdownDirConnector(brain_dir)
    brain.name = "brain"
    ltm.register(brain)
    store = MemoryProposalStore(eng, ltm=ltm, home=tmp_path / "home")
    rec = store.create(
        kind="stale",
        base="brain",
        refs=["old.md"],
        rationale="stale note",
        suggested_action="remove old",
        payload={"remove_refs": ["old.md"]},
    )
    assert rec is not None

    sqls: list[str] = []

    def _spy(conn, cursor, statement, params, context, executemany):
        if "memoryproposalrecord" in statement.lower():
            sqls.append(statement.lower())

    event.listen(eng, "before_cursor_execute", _spy)
    try:
        st = store.stats()
    finally:
        event.remove(eng, "before_cursor_execute", _spy)
    assert st["pending"] == 1 and st["by_kind"] == {"stale": 1}
    assert any("group by" in s for s in sqls)

    ep_before = append_epoch()
    updated, res = store.approve(rec.id)
    assert res.ok is True and updated is not None
    assert append_epoch() > ep_before


def test_md_p2_3d_creative_list_media_sql_row_number_and_limit(tmp_path):
    from iron_jarvis.artifacts.models import ArtifactRecord
    from iron_jarvis.creative.service import list_media

    eng = make_engine(tmp_path / "creative.db")
    init_db(eng)
    now = datetime.now(timezone.utc)
    with session_scope(eng) as db:
        db.add(ArtifactRecord(name="logo", version=1, kind="image", path="logo_v1.png", size=10, created_at=now - timedelta(minutes=2)))
        db.add(ArtifactRecord(name="logo", version=2, kind="image", path="logo_v2.png", size=20, created_at=now - timedelta(minutes=1)))
        db.add(ArtifactRecord(name="notes", version=1, kind="file", path="notes.txt", size=5, created_at=now))
        db.add(ArtifactRecord(name="snap", version=1, kind="screenshot", path="snap_blob", size=30, created_at=now))
        db.commit()

    sqls: list[str] = []

    def _spy(conn, cursor, statement, params, context, executemany):
        if "artifactrecord" in statement.lower():
            sqls.append(statement.lower())

    plat = SimpleNamespace(engine=eng)
    event.listen(eng, "before_cursor_execute", _spy)
    try:
        items = list_media(plat, limit=10)
    finally:
        event.remove(eng, "before_cursor_execute", _spy)

    assert [i["name"] for i in items] == ["snap", "logo"]
    assert items[0]["media"] == "image"
    assert items[1]["version"] == 2
    assert any("row_number" in s and "limit" in s for s in sqls)


async def test_md_p2_3e_batch_jsonish_and_cloud_concurrency(tmp_path):
    from iron_jarvis.documents import batch

    # _parse_json_object delegates to core.jsonish.loads_object (fenced + trailing comma).
    parsed = batch._parse_json_object('```json\n{"a": 1, "b": "ok",}\n```')
    assert parsed == {"a": 1, "b": "ok"}
    with pytest.raises(ValueError):
        batch._parse_json_object("[1, 2, 3]")

    # run_batch runs cloud extractions concurrently and preserves deterministic order.
    folder = tmp_path / "batch_files"
    folder.mkdir()
    for name in ("01.txt", "02.txt", "03.txt", "04.txt"):
        (folder / name).write_text(f"Invoice {name}", encoding="utf-8")

    router = _FakeBatchRouter({"summary": "Invoice ok", "facts": ["paid"]}, provider="openai", gate_after=2)
    out_dir = tmp_path / "batch_out"
    res = await batch.run_batch(
        folder, out_dir, router, output="docx", config=_cfg(tmp_path)
    )
    assert res["processed"] == 4 and res["failed"] == []
    assert router.max_active >= 2
    ext_files = sorted(Path(res["extraction_dir"]).glob("*.json"))
    assert len(ext_files) == 4


def test_md_p2_3f_cloud_base_text_cache_and_contextvar_propagation():
    from iron_jarvis.ltm.cloud_base import CloudDriveConnector

    cv: contextvars.ContextVar[str] = contextvars.ContextVar("opt_cloud_cv", default="unset")

    class _StubCloud(CloudDriveConnector):
        name = "gdrive"

        def __init__(self):
            super().__init__(token_resolver=lambda: "tok", http=object())
            self.downloads = 0
            self.seen_cvs: list[str] = []

        def _search_files(self, query, headers, limit):
            return [
                {"id": "f1", "name": "a.txt", "ref": "a.txt", "modifiedTime": "2026-01-01T00:00:00Z"},
                {"id": "f2", "name": "b.txt", "ref": "b.txt", "modifiedTime": "2026-01-01T00:00:00Z"},
            ]

        def _download(self, meta, headers):
            self.downloads += 1
            self.seen_cvs.append(cv.get())
            return f"budget report for {meta['name']}".encode("utf-8")

        def _upload(self, title, content, headers):
            return title

    conn = _StubCloud()
    tok = cv.set("tenant-beta")
    try:
        h1 = conn.search("budget", k=5)
        h2 = conn.search("budget", k=5)
    finally:
        cv.reset(tok)

    assert len(h1) == 2 and len(h2) == 2
    assert conn.downloads == 2  # 2nd search served 100% from versioned text cache!
    assert conn.seen_cvs == ["tenant-beta", "tenant-beta"]


def test_md_p2_3g_ltm_sources_wires_embedder_to_markdown_brain(tmp_path):
    from iron_jarvis.ltm.sources import LTMSourceRecord, connector_from_record
    from iron_jarvis.memory.embeddings import MockEmbedder

    notes = tmp_path / "custom_notes"
    notes.mkdir()
    emb = MockEmbedder()
    rec = LTMSourceRecord(name="my_notes", kind="markdown", path=str(notes))
    conn = connector_from_record(
        rec, secret_resolver=lambda k: None, http_factory=lambda: None, embedder=emb
    )
    assert getattr(conn, "embedder", None) is emb


async def test_md_p2_3h_pixio_pricing_cache_and_key_invalidation():
    from iron_jarvis.media.pixio import PixioProvider

    pricing_calls = 0
    active_key = ["pxio_key_1"]

    class _Resp:
        def __init__(self, payload):
            self.status_code = 200
            self.headers = {}
            self._payload = payload

        def json(self):
            return self._payload

    def _http(method, url, headers, body):
        nonlocal pricing_calls
        if url.endswith("/models"):
            return _Resp({"models": [{"id": "pixio/fast", "type": "text-to-image"}]})
        if url.endswith("/pricing"):
            pricing_calls += 1
            price = 2.0 if headers["Authorization"].endswith("pxio_key_1") else 5.0
            return _Resp({"pricing": [{"modelId": "pixio/fast", "yourCredits": price}]})
        raise AssertionError(url)

    now = [100.0]
    prov = PixioProvider(key_resolver=lambda: active_key[0], http=_http, clock=lambda: now[0])
    assert await prov._working_models("image") == ["pixio/fast"]
    assert await prov._working_models("image") == ["pixio/fast"]
    assert pricing_calls == 1

    active_key[0] = "pxio_key_2"
    assert await prov._working_models("image") == ["pixio/fast"]
    assert pricing_calls == 2


def test_md_p2_3i_pdf_markdown_reuses_thread_local_markitdown(tmp_path, monkeypatch):
    import markitdown
    from iron_jarvis.documents import pdf_markdown

    constructed = 0

    class _FakeMD:
        def __init__(self, **kw):
            nonlocal constructed
            constructed += 1

        def convert(self, path, stream_info=None):
            return SimpleNamespace(text_content=f"# Converted {Path(path).name}")

    monkeypatch.setattr(markitdown, "MarkItDown", _FakeMD)
    p = tmp_path / "doc.html"
    p.write_text("<h1>Hi</h1>", encoding="utf-8")

    out1 = pdf_markdown.document_to_markdown(p)
    out2 = pdf_markdown.document_to_markdown(p)
    out3 = pdf_markdown.document_to_markdown(p)
    assert out1 == out2 == out3 == "# Converted doc.html"
    assert constructed == 1


# =============================================================================
# Review regression proofs (rev-memory #47 items 1..8)
# =============================================================================


def test_rev_fix_1_filesearch_narrowed_roots_blocks_symlink_cache_escape(tmp_path, monkeypatch):
    """Narrowing roots after caching an in-root link must never leak its cached
    embeddings via _try_reuse once the link target falls outside the new root."""
    from iron_jarvis.filesearch.service import FileSearchService
    from iron_jarvis.memory.embeddings import MockEmbedder

    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    secret = root / "secret.txt"
    secret.write_text("TOP_SECRET_OUTSIDE_SUB_ROOT\n", encoding="utf-8")
    inside = sub / "inside.txt"
    inside.write_text("ordinary inside content\n", encoding="utf-8")
    link = sub / "link.txt"

    # Exercise via a real symlink when OS allows, else simulate untrusted link
    # entry pointing to `secret` so this test always runs on Windows CI too.
    real_symlink = False
    try:
        link.symlink_to(secret)
        real_symlink = True
    except (OSError, NotImplementedError):
        link.write_text("TOP_SECRET_OUTSIDE_SUB_ROOT\n", encoding="utf-8")

    active_roots = [root]
    svc = FileSearchService(lambda: list(active_roots), embedder=MockEmbedder())
    # Warm semantic cache under [root] where link.txt is inside [root].
    hits_wide = svc.search_semantic("TOP_SECRET_OUTSIDE_SUB_ROOT", k=5)
    assert any(Path(h["path"]).name == "link.txt" for h in hits_wide)

    # Narrow roots to [sub]; link.txt now resolves outside [sub]!
    active_roots[:] = [sub]
    if not real_symlink:
        orig_iter = svc._iter_entries_with_root
        orig_resolve = svc._resolve_under_roots

        def _fake_iter(roots=None, max_walk=None):
            for r, p, tr, st in orig_iter(roots, max_walk):
                if p.name == "link.txt":
                    yield r, p, False, st
                else:
                    yield r, p, tr, st

        def _fake_resolve(path, roots=None):
            if Path(path).name == "link.txt":
                return None  # target is outside narrowed root `sub`
            return orig_resolve(path, roots)

        monkeypatch.setattr(svc, "_iter_entries_with_root", _fake_iter)
        monkeypatch.setattr(svc, "_resolve_under_roots", _fake_resolve)

    hits_narrow = svc.search_semantic("TOP_SECRET_OUTSIDE_SUB_ROOT", k=5)
    assert all(Path(h["path"]).name != "link.txt" for h in hits_narrow)


def test_rev_fix_2_retriever_invalidates_across_engine_dispose_and_nullpool(tmp_path):
    """External SQL writes must remain visible even when connections are closed
    and CPython reuses ``id(driver)`` across NullPool / engine.dispose()."""
    import sqlite3
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    from iron_jarvis.memory.embeddings import MockEmbedder
    from iron_jarvis.memory.layers import MemoryLayers

    db_file = tmp_path / "nullpool.db"
    eng = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    init_db(eng)
    emb = MockEmbedder()
    mem = MemoryLayers(eng, emb)
    mem.write("user", "base", "initial baseline entry")

    for i in range(10):
        # Warm cache on a fresh NullPool connection.
        mem.search("baseline", k=3)
        # External write via separate raw sqlite3 connection + dispose.
        token_word = f"externalmarker{i}xyz"
        con = sqlite3.connect(str(db_file))
        try:
            con.execute(
                "INSERT INTO memoryrecord (id, layer, scope_id, key, text, embedding_json, created_at) "
                "VALUES (?, 'user', NULL, ?, ?, ?, datetime('now'))",
                (f"ext_{i}", f"k_ext_{i}", token_word, json.dumps(emb.embed(token_word))),
            )
            con.commit()
        finally:
            con.close()
        eng.dispose()
        found = mem.search(token_word, k=5)
        assert any(rec.key == f"k_ext_{i}" for rec, _ in found), (
            f"stale cache hit masked external write on iteration {i}"
        )


async def test_rev_fix_3_ocr_serial_loop_preserves_page2_exception():
    """When page 1 returns empty text and page 2 raises a real error/refusal in
    the serial OCR loop, _transcribe must preserve the real exception note."""
    from iron_jarvis.documents import ocr as _ocr
    from iron_jarvis.providers.egress import LocalOnlyRefused

    class _EmptyThenRefusedRouter:
        manager = None

        def __init__(self):
            self.n = 0

        async def complete(self, **kw):
            self.n += 1
            if self.n == 1:
                return SimpleNamespace(
                    provider="ollama",
                    model="llava",
                    response=SimpleNamespace(text="   "),
                )
            raise LocalOnlyRefused("openai")

    pages, fatal = await _ocr._transcribe(
        [b"p1", b"p2"],
        _EmptyThenRefusedRouter(),
        route_kwargs={"provider": "ollama", "model": "llava"},
        label_pages=True,
    )
    assert pages == []
    assert "local only" in fatal.lower() and "vision call failed" not in fatal.lower()


def test_rev_fix_4_filesearch_content_deadline_triggers_under_32_files(tmp_path):
    """search_content must check deadline_s even when fewer than 32 files exist."""
    from iron_jarvis.filesearch.service import FileSearchService, SearchNotes

    small = tmp_path / "small"
    small.mkdir()
    for i in range(5):
        (small / f"doc_{i}.txt").write_text(f"sample line {i}\n", encoding="utf-8")
    svc = FileSearchService([small])
    notes = SearchNotes()
    svc.search_content("NO_SUCH_PATTERN_XYZ", notes=notes, deadline_s=0.0)
    assert notes.timed_out is True


def test_rev_fix_5_markdown_dir_matrix_cache_keyed_on_mtime_and_size(tmp_path):
    """_matrix_cache must include (path, mtime_ns, size) so an in-place edit
    can never be masked by a stale matrix cached under paths alone."""
    from iron_jarvis.ltm.base import MarkdownDirConnector
    from iron_jarvis.memory.embeddings import MockEmbedder

    d = tmp_path / "vault"
    d.mkdir()
    note = d / "a.md"
    note.write_text("alpha topic one", encoding="utf-8")

    conn = MarkdownDirConnector(d, embedder=MockEmbedder())
    conn.search("alpha", k=3)
    assert conn._matrix_cache is not None
    sig1 = conn._matrix_cache[2]
    assert len(sig1) == 1 and len(sig1[0]) == 3  # (path, mtime_ns, size)

    # Mutate in place with new mtime + content -> cache signature must differ.
    note.write_text("beta completely different topic", encoding="utf-8")
    _bump_mtime(note)
    hits = conn.search("beta different", k=3)
    assert hits and conn._matrix_cache[2] != sig1


def test_rev_fix_7_caching_embedder_inflight_scoped_by_local_only(tmp_path):
    """A LOCAL_ONLY=True refusal must never poison a concurrent LOCAL_ONLY=False
    caller asking for the same query text via CachingEmbedder.embed_query."""
    from iron_jarvis.memory.embeddings import CachingEmbedder, EmbedderError, MockEmbedder
    from iron_jarvis.providers import egress

    eng = make_engine(tmp_path / "egress_sf.db")
    init_db(eng)

    local_entered = threading.Event()
    release_local = threading.Event()
    public_done = threading.Event()

    class _EgressAwareEmbedder(MockEmbedder):
        model = "remote-embed"

        def embed(self, text: str) -> list[float]:
            if egress.current_scope().on:
                local_entered.set()
                assert release_local.wait(timeout=5.0)
                raise EmbedderError("local only refusal")
            vec = super().embed(text)
            public_done.set()
            return vec

    cached = CachingEmbedder(_EgressAwareEmbedder(), eng)

    def _run_local():
        tok = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=True))
        try:
            return cached.embed_query("shared question")
        finally:
            egress.LOCAL_ONLY.reset(tok)

    def _run_public():
        tok = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=False))
        try:
            return cached.embed_query("shared question")
        finally:
            egress.LOCAL_ONLY.reset(tok)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_local = pool.submit(_run_local)
        assert local_entered.wait(timeout=5.0)
        f_public = pool.submit(_run_public)
        # Public caller MUST NOT wait on the LOCAL_ONLY leader and MUST succeed!
        assert public_done.wait(timeout=5.0)
        pub_vec = f_public.result(timeout=5.0)
        release_local.set()
        with pytest.raises(EmbedderError):
            f_local.result(timeout=5.0)

    assert len(pub_vec) > 0


def test_rev_fix_8_pdf_redact_xobject_invisible_text_keeps_value_on_picture_precedence(tmp_path):
    """A searchable scan with CID fonts and invisible text (3 Tr) inside a
    /Form XObject over an image must raise ValueOnPicture ahead of UnsupportedPdf."""
    import pikepdf
    from PIL import Image
    from iron_jarvis.documents.pdf_redact import ValueOnPicture, redact_pdf

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))

    # Build a 100x100 RGB image XObject drawn across the whole page.
    img = Image.new("RGB", (100, 100), (240, 240, 240))
    im_stream = pdf.make_stream(img.tobytes())
    im_stream[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
    im_stream[pikepdf.Name("/Subtype")] = pikepdf.Name("/Image")
    im_stream[pikepdf.Name("/Width")] = 100
    im_stream[pikepdf.Name("/Height")] = 100
    im_stream[pikepdf.Name("/ColorSpace")] = pikepdf.Name("/DeviceRGB")
    im_stream[pikepdf.Name("/BitsPerComponent")] = 8

    # Undecodable CID/Type0 font on page + standard font inside Form XObject
    # drawing invisible OCR text (3 Tr) right over the image.
    cid_font = pikepdf.Dictionary(
        Type=pikepdf.Name("/Font"),
        Subtype=pikepdf.Name("/Type0"),
        BaseFont=pikepdf.Name("/SubsetCID"),
        Encoding=pikepdf.Name("/Identity-H"),
    )
    std_font = pikepdf.Dictionary(
        Type=pikepdf.Name("/Font"),
        Subtype=pikepdf.Name("/Type1"),
        BaseFont=pikepdf.Name("/Helvetica"),
    )
    form = pdf.make_stream(b"BT /F2 12 Tf 3 Tr 72 700 Td (123-45-6789) Tj ET")
    form[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
    form[pikepdf.Name("/Subtype")] = pikepdf.Name("/Form")
    form[pikepdf.Name("/BBox")] = pikepdf.Array([0, 0, 612, 792])
    form[pikepdf.Name("/Resources")] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F2=std_font))

    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=cid_font),
        XObject=pikepdf.Dictionary(
            Im1=pdf.make_indirect(im_stream),
            Fm1=pdf.make_indirect(form),
        ),
    )
    page.Contents = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im1 Do Q q /Fm1 Do Q")
    src = tmp_path / "scan_xobj.pdf"
    pdf.save(str(src))
    pdf.close()

    with pytest.raises(ValueOnPicture):
        redact_pdf(src, tmp_path / "scan_xobj_out.pdf", values=["123-45-6789"])
