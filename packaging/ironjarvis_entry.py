"""Frozen entry point for the Iron Jarvis daemon.

PyInstaller targets THIS file. A frozen app has no console-script shim, so we
import the Typer ``app`` and invoke it directly. Every CLI subcommand
(``serve``, ``status``, ``demo``, ...) is therefore available from the exe, e.g.

    ironjarvis.exe serve --port 8799 --root C:\\path\\to\\state

``serve`` is the long-running daemon (FastAPI + uvicorn) the dashboard/Electron
shell spawns.
"""

from __future__ import annotations

import sys


#: v1.300.0: the Claude CLI spawns ``ironjarvis.exe claude-inert-mcp <manifest>``
#: as its tool-inventory server on EVERY model call, and waits for it before
#: it sends the request. Routing that through the Typer app imports
#: ``iron_jarvis.daemon.cli`` (FastAPI, SQLAlchemy, the platform — ~0.9 s warm
#: from source, more frozen) for a stdlib-only module that loads in ~15 ms.
#: The fast path below must stay behaviour-identical to the hidden subcommand
#: in ``daemon/cli.py`` (same module, same ``main([manifest])``).
INERT_MCP_SUBCOMMAND = "claude-inert-mcp"
#: v1.410.2: the Windows OCR child (iron_jarvis/ocr_worker.py).
OCR_WORKER_SUBCOMMAND = "ocr-worker"
#: v1.466.0: the live-Excel child (iron_jarvis/excel_worker.py).
EXCEL_WORKER_SUBCOMMAND = "excel-worker"
#: Idea 32-a: the live-Office child (iron_jarvis/office_worker.py): Word, and
#: the "In front" names of Excel, Word and PowerPoint.
OFFICE_WORKER_SUBCOMMAND = "office-worker"
#: Next leaps 35-a: the desktop child (iron_jarvis/desktop_worker.py): reads
#: other programs' windows through Windows UI Automation.
DESKTOP_WORKER_SUBCOMMAND = "desktop-worker"
#: Next leaps 35-b: the desktop ACTING child (iron_jarvis/desktop_act_worker.py):
#: presses, types and chooses in one control of another program's window.
DESKTOP_ACT_WORKER_SUBCOMMAND = "desktop-act-worker"
#: v1.516.0: the search child (iron_jarvis/harness/search.py): a pattern that
#: can backtrack is matched there and killed at the time limit.
SEARCH_WORKER_SUBCOMMAND = "search-worker"
#: 10-a: the phone voice-note child (iron_jarvis/audio_worker.py): PyAV and
#: Vosk are native code, and a malformed file from a phone can only crash it.
AUDIO_WORKER_SUBCOMMAND = "audio-worker"
#: Next leaps 16-b: the probe of the search model that comes with Iron Jarvis
#: (iron_jarvis/meaning_model.py): it loads the model, reads 16 fixed
#: passages and says what memory that took, in its own short-lived process.
MEANING_PROBE_SUBCOMMAND = "meaning-probe"
#: Next leaps 37-a: the natural voice (iron_jarvis/tts_worker.py): it loads
#: the voice once and reads sentences until five idle minutes pass.
TTS_WORKER_SUBCOMMAND = "tts-worker"

#: v1.333.0: the two other self-re-exec children take the same door. Through
#: the Typer app each one imported the whole daemon (platform, orchestrator,
#: SQLAlchemy, FastAPI, numpy: ~820 MB committed, ~100 MB working set and
#: ~1.5 s per child) to run a module that needs ~10-20 MB on its own. A REPL
#: namespace is a child per agent session; a Codex Build pane starts one
#: ``mcp-stdio`` bridge. Each fast path below is behaviour-identical to its
#: hidden subcommand in ``daemon/cli.py``: same module, same arguments, same
#: exit code, and nothing printed on stdout (it carries the wire).
REPL_WORKER_SUBCOMMAND = "repl-worker"
#: Confined zero-network data/Office Python script child (documents/data_sandbox.py).
DATA_SANDBOX_WORKER_SUBCOMMAND = "data-sandbox-worker"
MCP_STDIO_SUBCOMMAND = "mcp-stdio"
#: v1.422.0: Build › Code's CODE HOST (iron_jarvis/codehost.py) and its
#: launcher — a long-lived relay that needs ``core.procs`` and nothing of the
#: daemon (~20 MB instead of the whole app). Same arguments as the hidden
#: ``codehost`` subcommand: ``codehost [--launch] <home>``.
CODEHOST_SUBCOMMAND = "codehost"
#: Fast path for the packaged desktop app's exact daemon launch shape:
#: ``serve --host <host> --port <port> --root <root>``. Skips Typer, Rich
#: (~230 ms), and ``harness_bench``. Bare ``["serve"]`` or any other option
#: still falls through to Typer (pinned by ``test_entry_fast_paths_v1333``).
SERVE_SUBCOMMAND = "serve"


def _fast_path(argv: list[str]) -> int | None:
    """Exit code for a subcommand served WITHOUT the CLI import, else None.

    Anything the Typer subcommand would treat differently (an option such as
    ``--help``, an extra argument) is left to the Typer app, so its own
    message and exit code still apply."""
    if len(argv) == 2 and argv[0] == INERT_MCP_SUBCOMMAND:
        from iron_jarvis.providers.adapters.claude_native.inert_mcp import main as inert_main

        return inert_main([argv[1]])
    if argv == [OCR_WORKER_SUBCOMMAND]:
        # v1.410.2: Windows OCR runs in its own short-lived process (a WinRT
        # call holds the GIL; a stalled one froze the whole daemon).
        from iron_jarvis.ocr_worker import main as ocr_main

        return ocr_main()
    if argv == [EXCEL_WORKER_SUBCOMMAND]:
        # v1.466.0: every question to an open Excel is one short-lived child
        # (a call into another program can wait forever).
        from iron_jarvis.excel_worker import main as excel_main

        return excel_main()
    if argv == [OFFICE_WORKER_SUBCOMMAND]:
        # Idea 32-a: every question to an open Word is one short-lived child,
        # like Excel's (a call into another program can wait forever).
        from iron_jarvis.office_worker import main as office_main

        return office_main()
    if argv == [DESKTOP_WORKER_SUBCOMMAND]:
        # Next leaps 35-a: every read of another program's window is one
        # short-lived child (UI Automation is COM and can wait inside Windows).
        from iron_jarvis.desktop_worker import main as desktop_main

        return desktop_main()
    if argv == [DESKTOP_ACT_WORKER_SUBCOMMAND]:
        # Next leaps 35-b: every action in another program's window is one
        # short-lived child too, killed at once by Stop.
        from iron_jarvis.desktop_act_worker import main as desktop_act_main

        return desktop_act_main()
    if argv == [AUDIO_WORKER_SUBCOMMAND]:
        # 10-a: one phone voice note, decoded and heard in its own process.
        from iron_jarvis.audio_worker import main as audio_main

        return audio_main()
    if argv == [TTS_WORKER_SUBCOMMAND]:
        # Next leaps 37-a: the natural voice reads replies in its own process.
        from iron_jarvis.tts_worker import main as tts_main

        return tts_main()
    if argv == [SEARCH_WORKER_SUBCOMMAND]:
        # v1.516.0: one search with a pattern that can backtrack, killed at
        # its limit (`re` holds the interpreter lock while it matches).
        from iron_jarvis.harness.search import main as search_main

        return search_main()
    if len(argv) == 2 and argv[0] == MEANING_PROBE_SUBCOMMAND and not argv[1].startswith("-"):
        # 16-b: the search model's cost, measured in a child the daemon
        # bounds (memory/builtin_embedder.run_probe).
        from iron_jarvis.meaning_model import probe_main

        return probe_main(argv)
    if argv == [REPL_WORKER_SUBCOMMAND]:
        from iron_jarvis.repl.worker import main as worker_main

        # The subcommand discards the worker's return value, so Typer exits 0.
        worker_main()
        return 0
    if argv == [DATA_SANDBOX_WORKER_SUBCOMMAND]:
        from iron_jarvis.documents.data_sandbox import worker_main as data_sandbox_main

        return data_sandbox_main()
    if argv and argv[0] == CODEHOST_SUBCOMMAND and (
        (len(argv) == 2 and not argv[1].startswith("-"))
        or (len(argv) == 3 and argv[1] == "--launch" and not argv[2].startswith("-"))
    ):
        from iron_jarvis.codehost import main as codehost_main

        return codehost_main(argv[1:])
    if argv and argv[0] == MCP_STDIO_SUBCOMMAND and len(argv) <= 2:
        url = argv[1] if len(argv) == 2 else ""
        if url.startswith("-"):
            return None  # an option, not the URL argument: Typer's to answer
        from iron_jarvis.mcpserver.stdio_shim import main as shim_main

        return shim_main([MCP_STDIO_SUBCOMMAND, url] if url else [MCP_STDIO_SUBCOMMAND])
    if (
        len(argv) == 7
        and argv[0] == SERVE_SUBCOMMAND
        and argv[1] == "--host"
        and argv[3] == "--port"
        and argv[5] == "--root"
        and not argv[2].startswith("-")
        and not argv[4].startswith("-")
        and not argv[6].startswith("-")
    ):
        try:
            port = int(argv[4])
        except ValueError:
            return None
        if not (1 <= port <= 65535):
            return None
        from iron_jarvis.daemon.serve_fast import run_serve

        return run_serve(host=argv[2], port=port, root=argv[6])
    return None


def main() -> None:
    code = _fast_path(sys.argv[1:])
    if code is not None:
        raise SystemExit(code)
    # Defer the (heavy) package import until after freeze_support so the
    # multiprocessing bootstrap path stays cheap if it is ever taken.
    from iron_jarvis.daemon.cli import app

    app()


if __name__ == "__main__":
    # Harmless on a single-process daemon, but mandatory if any dependency ever
    # spawns a child process under a frozen Windows build. Skip for the
    # confined data-sandbox-worker so multiprocessing is never preloaded or
    # exposed in its entry frame globals.
    if sys.argv[1:] != [DATA_SANDBOX_WORKER_SUBCOMMAND]:
        import multiprocessing

        multiprocessing.freeze_support()
    main()
