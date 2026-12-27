from __future__ import annotations

import os
import sys
import tempfile

import pytest

from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.core import config as _ij_config
from iron_jarvis.platform import build_platform

# THE FEATURE LOOKUP SETTINGS ARE OFF FOR BARE TESTS (v1.490.0). In the app
# all three are on by default (`config.LOOKUP_ON_BY_DEFAULT`). With them on,
# every scripted chat turn in this suite would hold one more tool
# (`find_capability`), a longer system prompt, and up to two more model
# calls (the routing call and the look-first check) that its scripted model
# never planned for. Set here, at import, and not in a fixture: a Config a
# test module builds while it is being collected must read it too. The
# lookup's own tests turn the settings on themselves; the app's real
# defaults are pinned in tests/test_lookup_defaults_v1490.py.
_ij_config.LOOKUP_ON_BY_DEFAULT = False


def pytest_collection_modifyitems(config, items):
    """Off Windows, skip the tests ``tests/windows_only.py`` lists (each is
    about a Windows thing). On Windows nothing changes but 29-c's: off Linux
    (Windows included), skip the tests its ``LINUX_ONLY`` lists."""
    from tests.windows_only import is_linux_only

    if not sys.platform.startswith("linux"):
        not_linux = pytest.mark.skip(reason="about a Linux-only thing (tests/windows_only.py LINUX_ONLY)")
        for item in items:
            if is_linux_only(item.nodeid):
                item.add_marker(not_linux)
    if os.name == "nt":
        return
    from tests.windows_only import is_windows_only

    skip = pytest.mark.skip(reason="about a Windows-only thing (tests/windows_only.py)")
    from tests.windows_only import is_not_on_mac

    no_mac = pytest.mark.skip(reason="cannot run on macOS (tests/windows_only.py NOT_ON_MAC)")
    for item in items:
        if is_windows_only(item.nodeid):
            item.add_marker(skip)
        elif sys.platform == "darwin" and is_not_on_mac(item.nodeid):
            item.add_marker(no_mac)


@pytest.fixture(autouse=True, scope="session")
def _local_ocr_off_by_default():
    """Keep the offline suite on the VISION-path OCR it was written against (C-05).

    ``documents/local_ocr`` reads scans with Windows' built-in OCR BEFORE any
    vision model. On a dev box with an OCR language installed, every existing
    OCR test (fake vision routers, call counts, exact notes) would otherwise be
    answered by the real engine instead — and CI's Windows Server image may or
    may not have a language pack, so the same test would pass on one runner and
    fail on another. Tests for local OCR switch it back on explicitly
    (``monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)``).
    """
    from iron_jarvis.documents import local_ocr

    original = local_ocr._FORCED_OFF
    local_ocr._FORCED_OFF = True
    try:
        yield
    finally:
        local_ocr._FORCED_OFF = original


@pytest.fixture(autouse=True, scope="session")
def _no_idle_model_trials():
    """The intelligence plan, release 9: the lifespan's idle trial reads this
    PC's REAL keyboard/mouse idle time. A test that runs the app's lifespan
    must never try a model because the owner stepped away; the worker's own
    tests drive ``AutoTrials.step`` with injected readings."""
    from iron_jarvis.envelope import autotrial

    original = autotrial._FORCED_OFF
    autotrial._FORCED_OFF = True
    try:
        yield
    finally:
        autotrial._FORCED_OFF = original


@pytest.fixture(autouse=True, scope="session")
def _never_the_users_iron_proxy():
    """v1.367.0: the suite must NEVER find the Iron-Proxy on this machine.

    ``iron_proxy.service`` finds a running proxy through
    ``<IRON_PROXY_DATA_DIR or ~/.iron-proxy>/proxy.json``. On a dev box where
    the packaged app runs one, a test whose service was switched on leased
    REAL accounts: claude-native tests were answered "the Claude account
    'TSI' … needs to sign in again" by the user's own proxy, and a fake CLI's
    scripted 401 could be reported to it as that account's sign-in failure.
    Every worker gets a throwaway data dir; a test that needs its own sets
    the variable with monkeypatch on top of this one.
    """
    old = os.environ.get("IRON_PROXY_DATA_DIR")
    os.environ["IRON_PROXY_DATA_DIR"] = tempfile.mkdtemp(prefix="ij-test-iron-proxy-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("IRON_PROXY_DATA_DIR", None)
        else:
            os.environ["IRON_PROXY_DATA_DIR"] = old


@pytest.fixture(autouse=True)
def _fence_callers_per_test():
    """29-f: while a fenced program can exist (``procs.fence_active``: one
    running, or one ended less than ``FENCE_GRACE_S`` ago) the daemon asks
    Windows who holds each connection, and refuses one it cannot tell. The
    suite's in-process requests carry a made-up client port, so a fence
    trial in one test (the health check runs it) must not make the next
    test's requests look like a fenced program's. Each test starts with no
    fence Job remembered."""
    yield
    from iron_jarvis.core import procs as _procs

    _procs.reset_fence_for_tests()


@pytest.fixture(autouse=True)
def _protected_roots_per_test():
    """``fs_policy._PROTECTED_ROOTS`` is process-wide and every platform a test
    builds adds about nine folders to it. Over one worker's run the list grew
    without end, and the Python session child gets it as ONE environment
    variable: on Linux a single variable past 128 KB refuses the start
    ("Argument list too long"), which failed about 120 tests in the first
    Linux trial (2026-11-10). The app builds one platform, so only the suite
    met it. Each test leaves the list as it found it (folders registered by a
    wider-scoped fixture were there before the test and stay)."""
    from iron_jarvis.core import fs_policy as _fs

    before = set(_fs._PROTECTED_ROOTS)
    try:
        yield
    finally:
        _fs._PROTECTED_ROOTS.clear()
        _fs._PROTECTED_ROOTS.update(before)


@pytest.fixture(autouse=True)
def _no_app_tool_question_left_over():
    """An app tool's ``perm_key()`` notes "the coming question is about this
    tool" in a context variable (``mcp/tools._ASKING_ABOUT``); the gate
    clears it when it has asked. A test that reads a held-back tool's key
    directly (outside a task) leaves the note in the worker's own context,
    and the next test that asks the resolver a bare ``mcp_call`` question
    is answered as if it were about that tool. That failed
    ``test_wave6_ship_fixes_v13560`` on its first try in one shard
    (2026-11-16) and passed on the retry. Each test starts and ends with
    no note."""
    from iron_jarvis.mcp.tools import take_asking_about

    take_asking_about()
    try:
        yield
    finally:
        take_asking_about()


@pytest.fixture(autouse=True)
def _reply_marks_do_not_cross_tests():
    """v1.693.1: a test that opens a reply's facts directly
    (``eval.reply_facts.begin()``, outside a task) leaves them in the worker's
    own context, and since v1.693.0 an app tool's "may have happened without
    an answer" mark (``mcp/tools.UNCONFIRMED``) is keyed by that object when a
    call has no turn id. On the Linux release's shard 1 the ``test_intel_06_*``
    files ran before ``test_mcp_honest_test_v1342``, so its broken ``search``
    write was marked on a leftover reply and three later tests read "Not sent
    again" (run 47693665869). The app opens one reply per task, so only the
    suite met it. Each test starts and ends with no open reply and no marks."""
    from iron_jarvis.eval import reply_facts as _rf
    from iron_jarvis.mcp.tools import UNCONFIRMED

    token = _rf._FACTS.set(None)
    UNCONFIRMED.clear()
    try:
        yield
    finally:
        UNCONFIRMED.clear()
        _rf._FACTS.reset(token)


@pytest.fixture(autouse=True)
def _iron_proxy_service_per_test():
    """v1.367.0: ``iron_proxy.service._CURRENT`` is the process's live service
    (the last platform built registers itself). A test that switched it on
    used to leave it on for every LATER test on the same worker — the
    claude-native adapter tests then leased through a service they never
    built. Each test starts with the service it had before and leaves none
    behind."""
    from iron_jarvis.iron_proxy import service as _svc

    before = _svc.current()
    try:
        yield
    finally:
        _svc._set_current(before)


@pytest.fixture(autouse=True)
def _sign_in_answers_do_not_cross_tests():
    """v1.481.1: the CLIs' sign-in answers are PROCESS memory
    (``providers.cli_auth.DEFAULT_PROBE``: one object per worker). A test
    whose stand-in Claude Code refused a sign-in, or that marked one signed
    out, left that answer for every LATER test on the worker: GitHub's shard
    10 read "Claude Code is not signed in on this PC" in all eight Hand off
    tests (``test_code_handoff_v1474``) once a new test file moved which
    files shared the shard; alone they passed. v1.396.1 fixed one test this
    way; every test now starts from an empty probe, and the probe it had is
    put back after."""
    from iron_jarvis.providers import cli_auth as _cli_auth

    probe = _cli_auth.DEFAULT_PROBE
    with probe._lock:
        cache, inflight = probe._cache, probe._inflight
        probe._cache, probe._inflight = {}, set()
    try:
        yield
    finally:
        with probe._lock:
            probe._cache, probe._inflight = cache, inflight


@pytest.fixture(autouse=True)
def _turn_links_do_not_cross_tests():
    """v1.473.0: which saved chat a turn was linked to is PROCESS memory
    (``providers.egress._TURN_THREADS``). A new chat's first script is keyed
    by that link since v1.473.0, so a link one test left behind ("turn-new"
    in ``test_chat_lanes_v13510``) decided where a LATER test's script ran
    on the same worker: ``test_tool_script_hardening_v1471`` failed in a wide
    run and passed alone. Each test starts with the links it had before and
    leaves none behind (the v1.367.0 rule for a process-global)."""
    from iron_jarvis.providers import egress as _egress

    with _egress._HOLD_LOCK:
        before = dict(_egress._TURN_THREADS)
    try:
        yield
    finally:
        with _egress._HOLD_LOCK:
            _egress._TURN_THREADS.clear()
            _egress._TURN_THREADS.update(before)


@pytest.fixture(autouse=True, scope="session")
def _no_real_claude_model_discovery():
    """v1.300.0: never run the REAL ``claude`` picker handshake from the suite.

    ``GET /models`` (and anything else reading ``claude_models.catalog``) starts
    ONE background handshake when the catalog is stale. On a dev box with a
    signed-in ``claude`` on PATH that spawned the real CLI, and its answer (this
    machine's live default, ``claude-opus-5-5[1m]``) landed in the module's
    in-process cache whenever the thread finished — inside a LATER test on the
    same xdist worker, which then read a catalog it never set up (seen once at
    ``-n 8`` in ``test_claude_models_v1300``). With no CLI (CI) the same code
    answered the pinned table, so the suite was host-dependent. Tests that
    exercise discovery replace ``_run_handshake`` with their own fake via
    monkeypatch, which overrides this default for their duration.
    """
    from iron_jarvis.providers import claude_models

    def _disabled(timeout: float) -> str:
        raise FileNotFoundError("real claude model discovery is disabled in the test suite")

    original = claude_models._run_handshake
    claude_models._run_handshake = _disabled
    try:
        yield
    finally:
        claude_models._run_handshake = original


@pytest.fixture(autouse=True, scope="session")
def _no_real_coding_tool():
    """v1.507.0: never start a REAL coding tool (Claude Code, Codex, …) from
    the suite. ``hosted.service`` finds a tool's program through one name,
    ``service.binary_for``; for the whole session a program that is really
    installed on this PC reads as "not installed", as it does on GitHub. A
    test's stand-in (``use_fake``, by monkeypatch) replaces this for its
    duration and falls back to it, never to the real lookup, if the test
    undoes its patches early. See ``tests/_real_tool_guard.py``."""
    from iron_jarvis.hosted import service as hosted_service
    from tests._real_tool_guard import guard

    original = hosted_service.binary_for
    hosted_service.binary_for = guard(original)
    try:
        yield
    finally:
        hosted_service.binary_for = original


@pytest.fixture(autouse=True, scope="session")
def _no_real_usage_read():
    """H-38 review: a night start now READS an account with no usage figure
    (``usage_read.read_usage``, which starts the account's own Claude Code or
    Codex). For the whole session that CLI reads as "not installed", as on
    GitHub; a test's stand-in (monkeypatch of ``_cli_argv``) replaces this
    for its duration."""
    from iron_jarvis.iron_proxy import usage_read

    original = usage_read._cli_argv
    usage_read._cli_argv = lambda vendor: None
    try:
        yield
    finally:
        usage_read._cli_argv = original


@pytest.fixture(autouse=True, scope="session")
def _no_real_bubblewrap_room():
    """29-c: on Linux with no working Docker or Podman, the sealed room is
    made by bubblewrap (``sandbox/room_bwrap``). For the whole run it is NOT
    looked for (``NAMES`` empty: as the suite points Docker at a dead port),
    so a Linux runner that has bwrap judges every test as Windows does; the
    room's own tests turn it back on for themselves
    (``tests/test_sealed_room_bwrap.py``)."""
    from iron_jarvis.sandbox import room_bwrap

    prev = room_bwrap.NAMES
    room_bwrap.NAMES = ()
    # H-39: nor is the PC's resource-group program (systemd-run) ever tried;
    # a room's line starts with bubblewrap's own words in every test.
    prev_scope = room_bwrap.SCOPE_PROGRAMS
    room_bwrap.SCOPE_PROGRAMS = ()
    try:
        yield
    finally:
        room_bwrap.NAMES = prev
        room_bwrap.SCOPE_PROGRAMS = prev_scope


@pytest.fixture(autouse=True, scope="session")
def _no_real_small_linux_room():
    """29-d: on Windows with no working Docker or Podman, the sealed room is
    Iron Jarvis's own small Linux in Windows' Linux layer
    (``sandbox/room_wsl``). For the whole run ``wsl.exe`` is NOT looked for
    (``NAMES`` empty), so no test ever asks this PC's real Linux layer and a
    Windows runner judges every test as Linux does; the room's own tests put
    a fake in its place (``tests/test_sealed_room_wsl_plan.py``)."""
    from iron_jarvis.sandbox import room_wsl

    prev = room_wsl.NAMES
    room_wsl.NAMES = ()
    try:
        yield
    finally:
        room_wsl.NAMES = prev


@pytest.fixture(autouse=True, scope="session")
def _saved_conversations_written_before_the_test():
    """v1.530.0: Build › Code will not continue a tool's saved conversation
    written to in the last ten minutes (``hosted.service.LIVE_ELSEWHERE_S``:
    it may still be running in the tool's own app). A test writes its saved
    conversation a moment before it opens it, standing in for one saved long
    ago, so the session's wall clock for that rule runs an hour ahead. A test
    of the rule sets ``service.wall_clock`` back to the real time itself
    (``tests/test_running_elsewhere_v1530.py``)."""
    import time as _time

    from iron_jarvis.hosted import service

    prev = service.wall_clock
    service.wall_clock = lambda: _time.time() + 3600.0
    try:
        yield
    finally:
        service.wall_clock = prev


@pytest.fixture(autouse=True, scope="session")
def _other_tools_never_read_the_real_homes():
    """v1.518.0: the work record lists the owner's chats in Claude Code and
    Codex from those tools' own folders (``workmap/outside.py``). A bare test
    daemon would read the developer's real ``~/.claude`` into its work record
    and its prompts, so that source is off for the whole session; a test of
    it turns ``READS_DISK`` on and points both tools at its own folders."""
    from iron_jarvis.mcpserver import apps
    from iron_jarvis.workmap import outside

    prev = outside.READS_DISK
    outside.READS_DISK = False
    # v1.528.0: Claude desktop's settings and Cowork sessions, and Codex's
    # settings when CODEX_HOME is unset, are looked for under an empty folder,
    # so no test reads or CHANGES the developer's own apps (Connect writes
    # into those apps' settings files).
    prev_root = apps.TEST_ROOT
    apps.TEST_ROOT = tempfile.mkdtemp(prefix="ij-test-otherapps-")
    try:
        yield
    finally:
        outside.READS_DISK = prev
        apps.TEST_ROOT = prev_root


@pytest.fixture(autouse=True, scope="session")
def _isolate_codex_home():
    """v1.420.0: ``chat_turn.codex_context_window`` reads
    ``<CODEX_HOME>/models_cache.json`` on a background thread for any
    codex-cli turn, so a bare test would read the developer's real
    ``~/.codex``. Point it at an empty folder for the whole session; a test
    of the reader sets its own ``CODEX_HOME`` through monkeypatch."""
    prev = os.environ.get("CODEX_HOME")
    tmp = tempfile.mkdtemp(prefix="ij-test-codexhome-")
    os.environ["CODEX_HOME"] = tmp
    # v1.424.0 (D2): Codex's model list is read on every GET /models now, and
    # several suites DELETE CODEX_HOME (to isolate Iron-Proxy leases) — so
    # with it unset the reader falls back to this empty folder too, never the
    # developer's real ~/.codex.
    from iron_jarvis.providers import codex_models

    prev_fallback = codex_models.TEST_HOME_FALLBACK
    codex_models.TEST_HOME_FALLBACK = tmp
    try:
        yield
    finally:
        codex_models.TEST_HOME_FALLBACK = prev_fallback
        if prev is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = prev


@pytest.fixture(autouse=True, scope="session")
def _isolate_cli_provider_home():
    """Point locally-installed-CLI-provider detection at an empty home for the
    whole test session.

    CLI-provider detection (``providers/cli_detect``) reads ``GROK_HOME`` /
    ``~/.grok`` off the real disk, so on a dev box where the ``grok`` CLI is
    installed and logged in, a *bare* test would otherwise see a live provider —
    making availability, onboarding, and first-run assertions depend on host
    state. Overriding ``GROK_HOME`` to an empty temp dir keeps every test
    hermetic; the real app still uses the user's real ``GROK_HOME``. Tests that
    exercise detection itself set their own ``GROK_HOME`` via monkeypatch, which
    transparently overrides this default for their duration.
    """
    prev = os.environ.get("GROK_HOME")
    tmp = tempfile.mkdtemp(prefix="ij-test-grokhome-")
    os.environ["GROK_HOME"] = tmp
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("GROK_HOME", None)
        else:
            os.environ["GROK_HOME"] = prev


@pytest.fixture(autouse=True, scope="session")
def _never_run_the_real_grok_program():
    """No test starts the REAL Grok program or reaches xAI (v1.703.0).

    A Grok key that expired is renewed by one run of the Grok program in the
    account's home (``providers/grok_renew``). On a dev box with Grok
    installed, a test whose scratch home holds an expired key would start it
    (and it would call xAI with the scratch renewal token). The runner is
    taken away for the whole session, which is what CI sees (no Grok there);
    a test of the renewal puts its own stand-in in ``grok_renew._RUNNER``."""
    from iron_jarvis.providers import grok_renew

    original = grok_renew._RUNNER
    grok_renew._RUNNER = None
    try:
        yield
    finally:
        grok_renew._RUNNER = original


@pytest.fixture(autouse=True, scope="session")
def _isolate_local_ollama_probe():
    """No test asks the REAL Ollama on this machine's 127.0.0.1:11434 (v1.332.0).

    ``cli_detect.detect_ollama`` runs on every catalog build (``GET /models``,
    the templates list, the browser sidebar) and probes ``/api/tags`` whenever
    an ``ollama`` binary is found. On a dev box with Ollama installed and
    running, a bare test would list that machine's models (and wait on its
    answer); with Ollama installed and stopped, every build waited out the
    probe. The probe now reads "not answering" for the whole session, which is
    exactly what CI sees. Tests that exercise the probe itself set
    ``cli_detect._OLLAMA_PROBE_FORCED_OFF`` back to False via monkeypatch."""
    from iron_jarvis.providers import cli_detect

    original = cli_detect._OLLAMA_PROBE_FORCED_OFF
    cli_detect._OLLAMA_PROBE_FORCED_OFF = True
    try:
        yield
    finally:
        cli_detect._OLLAMA_PROBE_FORCED_OFF = original


@pytest.fixture(autouse=True, scope="session")
def _isolate_model_library_outside():
    """No test reads this PC's graphics card or reaches Ollama's registry or
    Hugging Face (next leaps 43-a, the model library). ``nvidia-smi`` reads
    "not known" (what CI sees) and the registry and the search point at a
    closed port, so a test that forgot its stand-in fails at once instead of
    going to the internet. A test of the library points them at its own
    stand-in server with monkeypatch."""
    from iron_jarvis.fleet import hardware, library

    saved = (hardware.GPU_READ_FORCED_OFF, dict(library.REGISTRY_BASES), library.HF_API)
    hardware.GPU_READ_FORCED_OFF = True
    for host in list(library.REGISTRY_BASES):
        library.REGISTRY_BASES[host] = "http://127.0.0.1:9"
    library.HF_API = "http://127.0.0.1:9"
    try:
        yield
    finally:
        hardware.GPU_READ_FORCED_OFF = saved[0]
        library.REGISTRY_BASES.clear()
        library.REGISTRY_BASES.update(saved[1])
        library.HF_API = saved[2]


@pytest.fixture(autouse=True, scope="session")
def _isolate_local_model_servers_probe():
    """No test asks a REAL LM Studio (localhost:1234) or llama.cpp
    (localhost:8080) on this machine (v1.358.0, lane 8D).

    ``providers/local_servers_seen`` is read by ``GET /health``, ``GET
    /onboarding``, ``/connections/local-servers`` and the use-model door; its
    answer is process-wide. On a dev box with LM Studio running, a bare test
    would see that machine's models and exact ``usable == []`` pins would go
    red by test order. The probe now reads "not answering" for the whole
    session, which is exactly what CI sees. Tests that exercise the probe set
    ``local_servers_seen.PROBE_FORCED_OFF`` back to False via monkeypatch."""
    from iron_jarvis.providers import local_servers_seen

    original = local_servers_seen.PROBE_FORCED_OFF
    local_servers_seen.PROBE_FORCED_OFF = True
    try:
        yield
    finally:
        local_servers_seen.PROBE_FORCED_OFF = original


@pytest.fixture(autouse=True, scope="session")
def _round_patience_off_for_bare_tests():
    """No bare test waits out a passing provider failure (v1.422.0, Wave 2
    "Never lose work", B1: ``harness/patience``).

    In production a coding session's round that fails with a transient error
    (overloaded, busy, a 5xx, a timeout) is asked again after 5, 15, 30 and
    60 REAL seconds. Many older pins make a harness turn fail on purpose with
    exactly such an error and read the failure at once (the hold, the
    account pin, the failure line); with the patience on they would sleep
    out those seconds and time out. ``harness.patience.WAITS_S`` is ``()``
    (no more tries) for the whole session; the patience's own pins
    (``tests/test_build_patience_v14220.py``,
    ``tests/test_build_continue_failed_v14220.py``) set it back to
    ``DEFAULT_WAITS_S`` and make the waits instant."""
    from iron_jarvis.harness import patience

    original = patience.WAITS_S
    patience.WAITS_S = ()
    try:
        yield
    finally:
        patience.WAITS_S = original


@pytest.fixture(autouse=True, scope="session")
def _isolate_build_library_reflection():
    """No bare test starts the Build EXPERIENCE LIBRARY's background
    reflection (v1.370.0, IJ harness Phase 7).

    In production, every Build turn that did real work schedules ONE extra
    model call after its reply is written. In a test that is a background
    call on the scripted model that lands at an arbitrary moment — one more
    ``script.calls`` entry, one more usage row on the thread — so exact
    counts in older build-turn pins would go red by timing. The automatic
    scheduling is off for the whole session; the library's own pins
    (``tests/test_harness_library_v1370.py``) set
    ``library.AUTO_REFLECT`` back to True via monkeypatch."""
    from iron_jarvis.harness import library

    original = library.AUTO_REFLECT
    library.AUTO_REFLECT = False
    try:
        yield
    finally:
        library.AUTO_REFLECT = original


@pytest.fixture(autouse=True, scope="session")
def _isolate_subscription_cli_detection():
    """Keep Claude/OpenAI subscription INHERITANCE out of bare tests.

    A logged-in ``claude``/``codex`` CLI now makes ``anthropic``/``openai``
    "available" without an API key (the sanctioned inherited-login path,
    ``ProviderManager._INHERIT_ALIAS``). On a dev box where those CLIs are
    installed, a bare test would otherwise see a live provider — flipping
    availability, onboarding, first-run, and simulated-mode assertions that
    assume nothing is connected (CI has no CLI, so it would pass there and fail
    locally). Force binary detection off for the session so every test is
    hermetic; the real app keeps real detection, and the inheritance behavior is
    covered explicitly in ``test_inherit_cli_compliance.py`` (which overrides the
    check on its own manager instance, so this default doesn't interfere)."""
    from iron_jarvis.providers.manager import ProviderManager

    original = ProviderManager._cli_binary_present
    original_signed = ProviderManager._cli_signed_in
    ProviderManager._cli_binary_present = staticmethod(lambda binary: False)
    # v1.234.0: the sign-in probe shells out to the real `claude`/`codex` on
    # a dev box — stub it to "unknown" so no test ever runs the user's CLI.
    ProviderManager._cli_signed_in = staticmethod(lambda binary: None)
    try:
        yield
    finally:
        ProviderManager._cli_binary_present = original
        ProviderManager._cli_signed_in = original_signed


@pytest.fixture(autouse=True)
def _forget_learned_windows():
    """v1.498.0: a window a server named in a "prompt is too long" refusal is
    remembered for the PROCESS (``chat_turn._LEARNED_WINDOWS``,
    ``providers/reply_budget``), keyed by provider and model — and the shared
    scripted lanes all answer as one model (``tests/_fakes/harness_lane.WHO``).
    ``test_build_patience_v14220`` teaches it 200,000 tokens, so a later test
    on the same worker planned against that window
    (``test_harness_project_map_v1387`` read map limit 8000, not 2560: red on
    CI once new files moved the two into one shard). Every test starts with
    nothing learned. Only modules a test already imported are touched, so no
    test pays for importing them."""
    yield
    ct = sys.modules.get("iron_jarvis.daemon.chat_turn")
    if ct is not None:
        getattr(ct, "_LEARNED_WINDOWS", {}).clear()
    rb = sys.modules.get("iron_jarvis.providers.reply_budget")
    if rb is not None and hasattr(rb, "forget_learned"):
        rb.forget_learned()


@pytest.fixture(autouse=True, scope="session")
def _isolate_launch_recipe_probes():
    """No test ever runs the developer's real ``claude``/``codex``/``pi`` (v1.238.0).

    Launch recipes (``terminals/recipes.py``) detect a CLI's version and
    feature-detect its options by running that CLI's own ``--version`` and
    ``--help``. ``detect_ai_clis()`` calls into them, and several existing tests
    call ``detect_ai_clis()`` — so without this a run on THIS machine would spawn
    three real binaries and read a real help text, while CI (which has none of
    them) would read nothing, and the two would disagree about every recipe
    assertion. The same trap ``GROK_HOME``, subscription-CLI detection and the
    OpenCode store are already isolated for above.

    THREE things leak the host, not one, and stubbing only the first left this
    machine behaving differently from a CI runner (found in the v1.238.0 review):

    * ``recipes._run_probe`` is the module's subprocess chokepoint. It answers
      ``""`` — the "unknown" state every recipe is written to degrade into — and
      the probe cache is cleared on the way in so a real answer from an earlier
      import can never be reused.
    * ``recipes._find`` decides whether a CLI is probed AT ALL. Left real, a box
      with ``claude`` installed resolves a path, runs the (stubbed) probe and
      lands on a different recipe row than a runner where nothing resolves.
    * ``pi_adapter._find`` resolves Pi's bundled Node, and ``PiRecipe`` puts that
      path into its ``detail`` — so the developer's own filesystem path was being
      read into an assertion's reach, and Pi answered ``ok=True`` here and
      ``ok=False`` on CI.

    All three are stubbed to the CI-shaped answer. Tests that exercise detection
    set their own via monkeypatch, which transparently overrides these for their
    duration. ``ai_clis._find`` is deliberately NOT stubbed: it decides the
    ``installed`` column for the whole catalog, which many older tests read, and
    it is not part of the recipe machinery this ship added.
    """
    from iron_jarvis.terminals import pi_adapter as _pi_adapter
    from iron_jarvis.terminals import recipes as _recipes

    original = _recipes._run_probe
    original_find = _recipes._find
    original_pi_find = _pi_adapter._find
    _recipes._run_probe = lambda argv, **kw: ""
    _recipes._find = lambda command: None
    _pi_adapter._find = lambda command: None
    _recipes.clear_probe_cache()
    try:
        yield
    finally:
        _recipes._run_probe = original
        _recipes._find = original_find
        _pi_adapter._find = original_pi_find
        _recipes.clear_probe_cache()


@pytest.fixture(autouse=True)
def _documents_folder_is_the_tests_own(tmp_path_factory, monkeypatch):
    """10-a: a test never writes into the owner's REAL Documents folder.

    A file from the phone is kept in ``chat_files_dir``, which defaults to
    ``<Documents>\\Iron Jarvis``; on Windows ``userdirs.documents_dir`` asks the
    shell for the real one. A test that drove the phone poller with a file and
    no ``chat_files_root`` left folders in the owner's Documents (seen on
    2026-11-20). Here Windows' answer is this run's own folder; a test that
    patches ``documents_dir`` itself, or the off-Windows fallback, is
    unaffected."""
    from iron_jarvis.core import userdirs

    docs = tmp_path_factory.getbasetemp() / "Documents"
    docs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(userdirs, "_known_documents_windows", lambda: docs)


@pytest.fixture
def project_root(tmp_path):
    return str(tmp_path)


@pytest.fixture
def platform(project_root):
    return build_platform(project_root)


@pytest.fixture
def orchestrator(platform):
    return Orchestrator(platform)


@pytest.fixture(autouse=True, scope="session")
def _isolate_opencode_store():
    """Keep the developer's REAL OpenCode store out of every test (v1.102.0).

    ``/usage`` and ``/fleet/usage`` both merge OpenCode's own SQLite store, which
    ``opencode_db_path`` resolves from the real ``Path.home()``. On this machine
    that store holds ~54M tokens, so a bare test asserting "no runs yet" saw a
    fleet full of OpenCode work — while CI, which has no store, saw none. Local
    and CI would diverge silently, the same trap ``GROK_HOME`` and CLI detection
    are isolated for above.

    Points the resolver at a path that does not exist, so the merge degrades to
    ``available: False`` exactly as it does on a machine without OpenCode. Tests
    that WANT the merge monkeypatch ``opencode_usage`` directly and are
    unaffected.
    """
    import tempfile
    from pathlib import Path

    from iron_jarvis.eval import opencode_usage as _mod

    original = _mod.opencode_db_path
    nowhere = Path(tempfile.mkdtemp(prefix="ij-test-no-opencode-")) / "opencode.db"

    def _isolated(config=None):
        # Honour an EXPLICIT opencode_data_dir — a test that builds its own store
        # and points config at it is being deliberate, and must still work. Only
        # the implicit fall-through to the real Path.home() is redirected.
        if str(getattr(config, "opencode_data_dir", "") or "").strip():
            return original(config)
        return nowhere

    _mod.opencode_db_path = _isolated
    try:
        yield
    finally:
        _mod.opencode_db_path = original


@pytest.fixture(autouse=True, scope="session")
def _isolate_opencode_config():
    """No test reads the developer's REAL OpenCode config (the gateway-key fix).

    Every app a test starts runs ``warm_opencode`` in its lifespan, which
    resolves OpenCode's local models from ``~/.config/opencode/opencode.json(c)``.
    On the user's PC that config points at their LiteLLM gateway, so EVERY
    ``with TestClient(create_app(...))`` sent ``GET <gateway>/model/info`` with
    no key (a fresh test home knows none) and ran the real ``opencode`` binary
    — measured: one bare lifespan, one unkeyed request to the gateway. CI has
    no such config, so it never saw this. The config path list is empty for
    the session; tests that exercise the parser pass explicit paths.

    A daemon started in ANOTHER process (the update rehearsal's ``serve``,
    every test that spawns one) does not see this patch: it gets
    ``IRONJARVIS_OPENCODE_CONFIG_DIR`` instead — an empty scratch folder,
    inherited through ``os.environ`` — so it reads no OpenCode config either
    (the gateway-key review: such a boot asked the gateway ``/model/info``)."""
    import tempfile

    from iron_jarvis.providers import opencode as _oc

    original = _oc._config_paths
    _oc._config_paths = lambda: []
    old_env = os.environ.get(_oc.CONFIG_DIR_ENV)
    os.environ[_oc.CONFIG_DIR_ENV] = tempfile.mkdtemp(prefix="ij-test-no-opencode-config-")
    try:
        yield
    finally:
        _oc._config_paths = original
        if old_env is None:
            os.environ.pop(_oc.CONFIG_DIR_ENV, None)
        else:
            os.environ[_oc.CONFIG_DIR_ENV] = old_env


@pytest.fixture(autouse=True, scope="session")
def _isolate_opencode_sessions():
    """v1.413.0: the Code view lists OpenCode's own saved sessions from its
    database (``hosted.opencode.data_dir``) — every listing of a folder's saved
    sessions reads it. A test must never read the developer's real OpenCode
    database: the folder is an empty scratch one for the session (inherited by
    a daemon a test starts in another process)."""
    import tempfile

    from iron_jarvis.hosted import opencode as _hoc

    old = os.environ.get(_hoc.DATA_DIR_ENV)
    os.environ[_hoc.DATA_DIR_ENV] = tempfile.mkdtemp(prefix="ij-test-no-opencode-data-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_hoc.DATA_DIR_ENV, None)
        else:
            os.environ[_hoc.DATA_DIR_ENV] = old


@pytest.fixture(autouse=True, scope="session")
def _no_real_web_service_check():
    """Readiness 0j.5 item 18: saving a web service from chat runs its own
    Test (one real HTTP GET of the address the test names — usually a
    made-up ``api.example.com``). Off for the whole suite; the pins
    (``tests/test_web_service_check_wavef.py``) turn it on with a stand-in
    for the GET."""
    from iron_jarvis.settings import records_tools as _rt

    old = _rt.AUTO_CHECK
    _rt.AUTO_CHECK = False
    try:
        yield
    finally:
        _rt.AUTO_CHECK = old


@pytest.fixture(autouse=True, scope="session")
def _no_real_pi_catalog_read():
    """v1.429.0: listing the coding tools starts ONE background read of Pi's
    model list (``hosted.pi_catalog``: a short ``pi --mode rpc`` run) when
    Pi is installed and nothing was read yet. On a dev box with Pi on PATH
    that would start the developer's REAL Pi (their extensions, their
    ``~/.pi``) from any test that lists the tools. Off for the whole suite;
    a test of the reader turns it on with a fake Pi."""
    from iron_jarvis.hosted import pi_catalog as _pc

    old = _pc.AUTO_PROBE
    _pc.AUTO_PROBE = False
    try:
        yield
    finally:
        _pc.AUTO_PROBE = old


@pytest.fixture(autouse=True, scope="session")
def _no_real_opencode_catalog_read():
    """v1.441.0: listing the coding tools starts ONE background read of
    OpenCode's model list (``hosted.opencode_catalog``: ``opencode models
    --verbose``) when OpenCode is installed and nothing was read yet. On a
    dev box with OpenCode on PATH that would start the developer's REAL
    OpenCode (their config, their sign-ins). Off for the whole suite; a test
    of the reader turns it on with a fake OpenCode."""
    from iron_jarvis.hosted import opencode_catalog as _occ

    old = _occ.AUTO_PROBE
    _occ.AUTO_PROBE = False
    try:
        yield
    finally:
        _occ.AUTO_PROBE = old


@pytest.fixture(autouse=True, scope="session")
def _no_real_antigravity_catalog_read():
    """v1.443.0: listing the coding tools starts ONE background read of
    Antigravity's model list (``hosted.antigravity_catalog``: ``agy models``)
    once Antigravity's own sign-in finished. On a dev box with agy installed
    and signed in that would start the developer's REAL agy (its sign-in lives
    in Windows' credential store, so even a scratch home reads the real
    account). Off for the whole suite; a test of the reader turns it on with a
    fake agy."""
    from iron_jarvis.hosted import antigravity_catalog as _acc

    old = _acc.AUTO_PROBE
    _acc.AUTO_PROBE = False
    try:
        yield
    finally:
        _acc.AUTO_PROBE = old


@pytest.fixture(autouse=True, scope="session")
def _no_real_claude_catalog_read():
    """v1.447.0: a Claude Code session's ``/`` list read for its folder
    starts ONE background read (``hosted.claude_catalog``: a short ``claude
    -p`` that answers ``initialize``) when nothing is known for the folder.
    On a dev box that would start the developer's REAL Claude Code (their
    plugins, their login). Off for the whole suite; a test of the reader
    turns it on with a fake Claude Code."""
    from iron_jarvis.hosted import claude_catalog as _ccc

    old = _ccc.AUTO_PROBE
    _ccc.AUTO_PROBE = False
    try:
        yield
    finally:
        _ccc.AUTO_PROBE = old


@pytest.fixture(autouse=True)
def _fresh_pi_default():
    """v1.429.0: Pi's own default model is kept in process memory
    (``hosted.pi.LAST_DEFAULT``) by any Pi session a test replays; a later
    test on the same worker would read that recording's default. Each test
    starts with none."""
    from iron_jarvis.hosted import pi as _hp

    saved = dict(_hp.LAST_DEFAULT)
    _hp.LAST_DEFAULT.clear()
    try:
        yield
    finally:
        _hp.LAST_DEFAULT.clear()
        _hp.LAST_DEFAULT.update(saved)


@pytest.fixture(autouse=True, scope="session")
def _isolate_antigravity_home():
    """v1.439.0: the Code view reads Antigravity's own saved conversations from
    its folder (``hosted.antigravity.default_home``). A test must never read the
    developer's real ``~/.gemini``: the folder is an empty scratch one for the
    session. Only Iron Jarvis's READS follow it; an Antigravity process is never
    told."""
    import tempfile

    from iron_jarvis.hosted import antigravity as _ha

    old = os.environ.get(_ha.HOME_ENV)
    os.environ[_ha.HOME_ENV] = tempfile.mkdtemp(prefix="ij-test-no-antigravity-home-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_ha.HOME_ENV, None)
        else:
            os.environ[_ha.HOME_ENV] = old


@pytest.fixture(scope="session", autouse=True)
def _isolate_pi_mcp_import():
    """Wave C (item 30): the Tools page's import door reads Pi's own
    ``<agent dir>/mcp.json`` (``mcp.import_sources.pi_agent_dir``). Pi's
    variable (``PI_CODING_AGENT_DIR``) is one many Pi tests set themselves,
    so the import's own fallback is pointed at an empty scratch folder for
    the session: no test reads the developer's real ``~/.pi``."""
    import tempfile

    from iron_jarvis.mcp import import_sources as _imp

    old = os.environ.get(_imp.PI_IMPORT_DIR_ENV)
    os.environ[_imp.PI_IMPORT_DIR_ENV] = tempfile.mkdtemp(prefix="ij-test-no-pi-mcp-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_imp.PI_IMPORT_DIR_ENV, None)
        else:
            os.environ[_imp.PI_IMPORT_DIR_ENV] = old


@pytest.fixture(autouse=True)
def _fresh_antigravity_models():
    """v1.439.0: the model list an Antigravity session last said is kept in
    process memory (``hosted.antigravity.LAST_MODELS``); each test starts with
    none."""
    from iron_jarvis.hosted import antigravity as _ha

    saved, default = list(_ha.LAST_MODELS), list(_ha.LAST_DEFAULT)
    _ha.LAST_MODELS.clear()
    _ha.LAST_DEFAULT.clear()
    try:
        yield
    finally:
        _ha.LAST_MODELS[:] = saved
        _ha.LAST_DEFAULT[:] = default


@pytest.fixture(autouse=True)
def _fresh_dynamic_tool_modes():
    """v1.802.0: dynamic mode capability flags detected at runtime
    (``antigravity.AUTO_AVAILABLE``, ``grok.EXTENDED_MODES_AVAILABLE``) must
    never leak across tests in the same xdist worker."""
    from iron_jarvis.hosted import antigravity as _ha
    from iron_jarvis.hosted import grok as _hg

    saved_agy = _ha.AUTO_AVAILABLE
    saved_grok = _hg.EXTENDED_MODES_AVAILABLE
    _ha.AUTO_AVAILABLE = False
    _hg.EXTENDED_MODES_AVAILABLE = False
    try:
        yield
    finally:
        _ha.AUTO_AVAILABLE = saved_agy
        _hg.EXTENDED_MODES_AVAILABLE = saved_grok


@pytest.fixture(autouse=True)
def _fresh_antigravity_agents():
    """v1.447.0: the user's own Antigravity agents ``agy agents`` listed are
    kept in process memory (``hosted.antigravity_agents.LAST_AGENTS``); each
    test starts with none — and its background reads (``agy agents``, ``agy
    mcp list``) are off: a test that drives them turns them on."""
    from iron_jarvis.hosted import antigravity_agents as _aga

    saved, probe = list(_aga.LAST_AGENTS), _aga.AUTO_PROBE
    _aga.LAST_AGENTS.clear()
    _aga.AUTO_PROBE = False
    try:
        yield
    finally:
        _aga.LAST_AGENTS[:] = saved
        _aga.AUTO_PROBE = probe


@pytest.fixture(autouse=True, scope="session")
def _excel_never_seen_running():
    """v1.466.0: a chat arms the live-Excel tools when Excel is running on the
    PC. What a test arms must not depend on whether the developer has Excel
    open, so the answer is forced to "not running" for the session (and for a
    daemon a test starts in another process). A test of that rule sets the
    variable itself."""
    from iron_jarvis.desktop import client as _dk
    from iron_jarvis.documents import excel_live as _xl
    from iron_jarvis.documents import office_live as _ol

    old = {k: os.environ.get(k) for k in (_xl.SEEN_ENV, _xl.OFF_ENV, _ol.SEEN_ENV, _ol.OFF_ENV, _dk.OFF_ENV)}
    os.environ[_xl.SEEN_ENV] = "0"
    # Idea 32-a: the same for Word and PowerPoint (the Office child).
    os.environ[_ol.SEEN_ENV] = "0"
    os.environ[_ol.OFF_ENV] = "off"
    # Next leaps 35-a: nothing in the suite may read the developer's own
    # program windows: the desktop child is never started (the real-window
    # test, tests/test_leap35a_desktop_real.py, takes this away for the
    # window it starts itself).
    os.environ[_dk.OFF_ENV] = "off"
    # ...and nothing in the suite may look into the developer's own Excel: the
    # child that talks to Excel is never started (the tests of the real Excel,
    # tests/test_excel_live_real_v1466.py, take this away for themselves).
    os.environ[_xl.OFF_ENV] = "off"
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture(autouse=True, scope="session")
def _isolate_grok_home():
    """v1.416.0: the Code view reads Grok's own saved sessions, model list and
    sign-in file from its home (``hosted.grok.default_home``). A test must
    never read the developer's real ``~/.grok``: the folder is an empty
    scratch one for the session. Only Iron Jarvis's READS follow it; a Grok
    process is never told."""
    import tempfile

    from iron_jarvis.hosted import grok as _hg

    old = os.environ.get(_hg.HOME_ENV)
    os.environ[_hg.HOME_ENV] = tempfile.mkdtemp(prefix="ij-test-no-grok-home-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_hg.HOME_ENV, None)
        else:
            os.environ[_hg.HOME_ENV] = old


@pytest.fixture(autouse=True, scope="session")
def _isolate_claude_owner_setup():
    """v1.424.0 (D4): a Build terminal or Build › Code process on a Claude
    account other than this PC's own login gets the OWNER's Claude Code setup
    (``iron_proxy.claude_setup``) — read from ``~/.claude.json`` and
    ``~/.claude``, MCP server keys included. A test must never read the
    developer's real Claude Code setup (nor put its keys into a test child's
    environment, nor link to its folders): the owner folder is an empty
    scratch one for the session, so the owner setup is EMPTY and nothing is
    added — every existing pin stays byte-identical. A test that drives the
    feature points it at its own scratch owner."""
    import tempfile

    from iron_jarvis.iron_proxy import claude_setup as _cs

    old = os.environ.get(_cs.OWNER_DIR_ENV)
    os.environ[_cs.OWNER_DIR_ENV] = tempfile.mkdtemp(prefix="ij-test-no-claude-owner-")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_cs.OWNER_DIR_ENV, None)
        else:
            os.environ[_cs.OWNER_DIR_ENV] = old


@pytest.fixture(autouse=True, scope="session")
def _code_host_off_by_default():
    """v1.422.0: Build › Code's tools run in the CODE HOST, a process that
    outlives the daemon ON PURPOSE — a host started by an ordinary test would
    outlive the test too (up to its orphan bounds). The suite therefore runs
    the Code view the pre-v1.422.0 way (each tool a child of the daemon); the
    code host's own tests turn it on (``monkeypatch.setenv``) and stop every
    host they start (``tests/_code_host_helpers_v14220.py``). A subprocess
    daemon inherits the switch through ``os.environ``. ``IJ_TEST_CODE_HOST=on``
    runs every Code-view test THROUGH the host instead (a parity check)."""
    from iron_jarvis.hosted import hostlink as _hl

    if os.environ.get("IJ_TEST_CODE_HOST") == "on":
        os.environ[_hl.ENV_SWITCH] = "on"
        try:
            yield
        finally:
            # v1.422.0 review: a parity run leaves nothing running either. An
            # ordinary test never quits the host its app reached (its link
            # stays open for the worker's life, so the host's orphan rules
            # never start): every host this worker reached is told to quit
            # here, its tools stopped with it.
            for key in list(_hl._LINKS):
                try:
                    _hl.quit_host(key, 30)
                except Exception:  # noqa: BLE001 — the host's own bounds remain
                    pass
        return
    old = os.environ.get(_hl.ENV_SWITCH)
    os.environ[_hl.ENV_SWITCH] = "off"
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_hl.ENV_SWITCH, None)
        else:
            os.environ[_hl.ENV_SWITCH] = old


@pytest.fixture(autouse=True, scope="session")
def _claude_live_off_by_default():
    """v1.427.0 (D4): inside an open turn scope a claude-cli call keeps ONE
    ``claude`` process across a coding reply's steps
    (``providers/adapters/claude_native/live.py``). The older fake CLIs
    (``fake_claude_v1300`` / ``_rounds_v1384`` / ``_reads_v1400`` ...) answer
    without the relay and only after stdin closes, so a lane test that opens a
    scope would wait out the idle timeout. The suite therefore runs claude-cli
    the one-process-per-call way; the live session's own pins
    (``tests/test_claude_live_*_v1427.py``, ``fixtures/fake_claude_live_v1427.py``)
    turn it on (``monkeypatch.setenv``). ``IJ_TEST_CLAUDE_LIVE=on`` leaves it on
    for every test (a parity run; the older fakes will not answer)."""
    from iron_jarvis.providers.adapters.claude_native import live as _live

    if os.environ.get("IJ_TEST_CLAUDE_LIVE") == "on":
        yield
        return
    old = os.environ.get(_live.ENV_SWITCH)
    os.environ[_live.ENV_SWITCH] = "off"
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(_live.ENV_SWITCH, None)
        else:
            os.environ[_live.ENV_SWITCH] = old


@pytest.fixture(autouse=True, scope="session")
def _isolate_pi_store():
    """Keep the developer's REAL Pi session store out of every test (v1.213.0).

    Same trap as ``_isolate_opencode_store`` above: ``pi_sessions_root``
    resolves from the real ``Path.home()``, so on a machine where the Pi CLI
    has run, every usage assertion would see real tokens while CI sees none.
    Tests that WANT the merge set ``config.pi_sessions_dir`` (honoured) or
    monkeypatch ``pi_usage`` directly.
    """
    import tempfile
    from pathlib import Path

    from iron_jarvis.eval import pi_usage as _mod

    original = _mod.pi_sessions_root
    nowhere = Path(tempfile.mkdtemp(prefix="ij-test-no-pi-")) / "sessions"

    def _isolated(config=None):
        if str(getattr(config, "pi_sessions_dir", "") or "").strip():
            return original(config)
        return nowhere

    _mod.pi_sessions_root = _isolated
    try:
        yield
    finally:
        _mod.pi_sessions_root = original


@pytest.fixture(autouse=True)
def _join_detection_scans():
    """v1.290.0: a finished session or chat turn starts a detection scan in a
    daemon thread that reads THAT test's temporary database. Join it before the
    test's tmp dir and engine are torn down, so no scan thread outlives the
    database it is reading (a Windows xdist worker crashed mid-suite with
    several such threads alive). Cheap when nothing was scheduled."""
    yield
    try:
        from iron_jarvis.detections.bell import wait_for_scans

        wait_for_scans(timeout=15.0)
    except Exception:  # noqa: BLE001 — cleanup must never fail a test
        pass


@pytest.fixture
def normal_priority():
    """Run the test from a Normal-priority process (v1.333.1).

    A child inherits a below-normal parent's class, and the CI runner starts
    pytest below normal, so "a foreground child stays Normal" cannot be read
    off a child of the worker as it was started. The worker raises ITSELF to
    Normal for the test and goes back after. A worker trapped in a
    below-normal Job (the bug those tests guard) cannot raise itself, so the
    assertion still fails there."""
    if os.name != "nt":
        yield
        return
    import psutil

    me = psutil.Process()
    was = me.nice()
    try:
        me.nice(psutil.NORMAL_PRIORITY_CLASS)
    except Exception:  # noqa: BLE001 — the test's own assertion reports it
        pass
    try:
        yield
    finally:
        try:
            me.nice(was)
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Readiness 12B review: a test never leaves this machine.
# --------------------------------------------------------------------------- #
_ACTIVE_NETWORK_GUARD: list = []


@pytest.fixture
def no_network(monkeypatch):
    """Refuse every connection that is not to this machine, and every DNS
    lookup of a name that is not local, for the test — and FAIL it at
    teardown naming each host it tried to reach, even when the code under
    test swallowed the refusal (``tests/_fakes/no_network.py``).

    Opt-in per module (``pytestmark = pytest.mark.usefixtures("no_network")``)
    because a session-wide default could only be proven safe by a full-suite
    run; set ``IJ_TEST_NO_NETWORK=1`` to put it on EVERY test of a run (that
    run is the proof the default can flip).

    Shares pytest's ``monkeypatch`` fixture so a test that also calls
    ``monkeypatch.setattr(socket, ...)`` unwinds in strict LIFO order and never
    leaves a dead guard wrapper behind."""
    from tests._fakes.no_network import NetworkGuard

    if _ACTIVE_NETWORK_GUARD:  # already on (the session switch): one guard
        yield _ACTIVE_NETWORK_GUARD[-1]
        return
    guard = NetworkGuard().install(monkeypatch)
    _ACTIVE_NETWORK_GUARD.append(guard)
    try:
        yield guard
    finally:
        guard.disarm()
        _ACTIVE_NETWORK_GUARD.remove(guard)
    if guard.attempts:
        pytest.fail(guard.report(), pytrace=False)


@pytest.fixture
def no_server(monkeypatch):
    """H-8: ``no_network`` and MORE: a connection to THIS machine is refused
    too (``NetworkGuard(loopback=False)``; only an event loop's own socket
    pair still connects), so a test whose stand-ins are all in process proves
    it reaches no server at all. Fails the test at teardown naming each
    address it tried, even when the code under test swallowed the refusal.
    Opt-in per module (``pytestmark = pytest.mark.usefixtures("no_server")``)."""
    from tests._fakes.no_network import NetworkGuard

    guard = NetworkGuard(loopback=False).install(monkeypatch)
    try:
        yield guard
    finally:
        guard.disarm()
    if guard.attempts:
        pytest.fail(guard.report(), pytrace=False)


@pytest.fixture(autouse=True)
def _network_guard_when_asked(request):
    """``IJ_TEST_NO_NETWORK=1``: the ``no_network`` guard on every test."""
    if os.environ.get("IJ_TEST_NO_NETWORK") != "1" or "no_network" in request.fixturenames:
        yield
        return
    request.getfixturevalue("no_network")
    yield


@pytest.fixture(autouse=True)
def _grounding_deadline_is_not_a_bar_here(request, monkeypatch):
    """v1.418.0: the chat lanes wait at most ``chat_turn.GROUNDING_SOFT_S``
    (2.5 s) for the optional grounding hops and leave a late one OUT of the
    turn. That is a wall-clock bar (the v1.286.0 rule): on a loaded runner a
    correct lessons or roster hop could miss it and a prompt pin would then
    read a prompt with a section missing. Every test therefore runs with the
    deadline widened — except the file that tests the deadline itself, whose
    tests set their own value."""
    if "grounding_deadline" in request.node.nodeid:
        yield
        return
    mod = sys.modules.get("iron_jarvis.daemon.chat_turn")
    if mod is not None and hasattr(mod, "GROUNDING_SOFT_S"):
        monkeypatch.setattr(mod, "GROUNDING_SOFT_S", 60.0)
    yield


# Build › Code follow-up, item 1: a real-Edge test (``test_real_edge*``) that
# fails says what the machine was doing, and one that passes only when run
# again prints what its failed attempt saw at the end of the run. The hooks
# live in tests/_real_edge_report.py (a run of the real plugins pins them);
# importing them here registers them.
from tests._real_edge_report import pytest_runtest_makereport, pytest_terminal_summary  # noqa: E402, F401

# Build-out X-3: EVERY test that fails an attempt and is run again prints
# that attempt's words (bounded, masked) at the end of the run, and the run
# lists the tests that passed only on a retry (tests/_retry_report.py; its
# hook is a second pytest_terminal_summary, so it carries its own name).
from tests._retry_report import pytest_terminal_summary_retries  # noqa: E402, F401
