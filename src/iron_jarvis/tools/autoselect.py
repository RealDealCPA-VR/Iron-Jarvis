"""Auto tool selection for chat turns: read the request, arm what it needs.

The chat's "+" menu stays the explicit path; this module makes the DEFAULT
path seamless — when the dashboard sends ``auto_tools`` the daemon scores the
last user message (plus attachment names) against a small set of signal rules
and arms the matching tools for the turn, filling whatever slots the user's
own picks left free under the 6-tool cap.

Deliberately deterministic (regex scoring, no LLM call): zero added latency
before the first streamed token, works offline, and never hallucinates. The
failure mode is benign — an armed-but-unneeded tool is simply ignored by the
model, while the honest ``tools_used`` footer only ever reports what RAN.

Safety: candidates come exclusively from :data:`AUTO_SAFE_TOOLS` — read/write
file + document tools, read-only
web retrieval, local image tools, memory recall/notes, and past-conversation
search (read-only searches plus append-only note writes). The FILE + DOCUMENT
tools' WRITES are fs-policy-confined to the chat workspace; their READS are
deliberately not (`read_document` "may target ANY local path" and `list_folder`
lists any real folder — both go through `core/fs_policy.fs_read_ok`, which is
the gate that matters, and the user's tax documents live all over the disk).
This module used to say "fs-policy-confined to the chat workspace" flatly, which
was never true of the READERS and would have argued `list_folder` out of the set
for the wrong reason. Do NOT fix that by widening the confinement claim to the
WHOLE set instead: `ltm_append` (`ltm/tools.py`) appends to an Obsidian vault or
to Notion — outside any workspace, deliberately, and its own note in the set
below says exactly that. It is admissible here because it is APPEND-ONLY, never
because it is confined. Scope the sentence to the tools it is true of. NEVER
shell, edit_file, computeruse, MCP
(``mcp__*``), or paid generative media (``pixio_*``): those stay behind the
explicit "+" arming, which is the interactive consent the permission engine's
session grant is built on.
"""

from __future__ import annotations

import itertools
import re

#: Every tool this module may ever arm. Curated — see the module docstring.
#: v1.444.0: a file the user downloaded, or their Downloads folder - never the
#: software sense ("download Python", "a download link", "the download page").
#: Every branch is bounded (no nested unbounded repeats): it runs on the loop.
_DOWNLOADED_THING = (
    r"(?:\b(?:i|we)\s+(?:just\s+|recently\s+)?downloaded\b"
    r"|\b(?:my|the|those|these)\s+(?:\w+\s+){0,2}downloads\b"
    r"(?!\s+(?:link|button|page|speed|manager|limit)s?\b)"
    r"|\bdownloads?\s+folder\b"
    r"|\bwhat\s+(?:did|have)\s+(?:i|we)\s+download(?:ed)?\b"
    r"|\b(?:file|pdf|document|spreadsheet|statement|invoice|form|report|image|"
    r"photo|zip)s?\s+(?:that\s+|which\s+)?(?:i|we|you)\s+(?:just\s+)?downloaded\b)"
)
_DOWNLOAD_TALK_RX = re.compile(_DOWNLOADED_THING, re.IGNORECASE)
#: ...and an acting verb within the same sentence, in either order.
_DOWNLOAD_VERBS = (
    r"\b(?:rename|move|copy|put|organi[sz]e|sort|tidy|relocate|file\s+(?:it|them|away))\b"
)
_DOWNLOAD_ACT_RX = re.compile(
    _DOWNLOAD_VERBS + r"[^.?!\n]{0,80}?" + _DOWNLOADED_THING
    + r"|" + _DOWNLOADED_THING + r"[^.?!\n]{0,80}?" + _DOWNLOAD_VERBS,
    re.IGNORECASE,
)

AUTO_SAFE_TOOLS: frozenset[str] = frozenset(
    {
        # YOUR BROWSER, read tier (v1.235.0). Auto-armable because each is
        # READONLY, refuses unless the user set `browser_access`, and refuses
        # again unless a browser is actually paired and connected — three gates
        # ahead of any disclosure, none of which this selector can open.
        #
        # They land in Ship 1 rather than Ship 2 (where the plan put them) for
        # a reason the roster-coverage test made concrete: a tool registered in
        # one ship and armable only in the next is DEAD in between, and
        # "registered, permissioned, and named by nobody" is precisely the
        # shape that shipped history_search, view_image and rename_file dead.
        # `browser_read_page` and the acting tools stay out until their own
        # ships: reading a whole page is a disclosure decision, and the four
        # PAGE_ACTION tools ride the ask tier by design.
        "browser_get_status",
        "browser_list_tabs",
        "browser_get_active_tab",
        # v1.444.0: what the browser downloaded (the kept list; READONLY).
        "downloads_list",
        # YOUR BROWSER, page-reading tier (v1.236.0). The disclosure decision
        # Ship 1's note above deferred, taken: these three read the CONTENT of a
        # tab, not just its title, and they are admissible on the same three
        # facts the tier above rides on — `Reversibility.READONLY`,
        # `RiskClass.READ`, and three gates ahead of any disclosure that this
        # selector cannot open (`browser_access`, which ships `off`; a paired
        # and connected browser; and Chrome's own site grant, which the user
        # grants per install with a button).
        #
        # WHY AUTO-ARMING AND NOT EXPLICIT-ONLY. The feature IS the seamless
        # path: D16 is "the user asks the Build chat what page they have open and
        # gets a correct answer", and a tool the user must find in the "+" menu
        # first is a tool that has already lost that interaction. Reading a page
        # the user is looking at is strictly less disclosure than `read_file`
        # (already here) opening a document they are not.
        #
        # WHAT THEY ARE STILL NOT. None of them can CHANGE a page: clicking and
        # typing are `browser_click`/`browser_type`/`browser_press_key`/
        # `browser_navigate`, they land in Ship 3, they sit on the deny floor,
        # and they must never appear in this set — arming here is granting
        # (session_allow), and the whole point of the deny floor is that a page
        # action asks a human first.
        #
        # `browser_screenshot` is the one with a COST: it may make a nested
        # vision call. It is in because the alternative is worse — a model that
        # cannot see a chart the user is pointing at describes the page text and
        # calls it an answer — and because the cost is only paid when the model
        # passes a `question`. `view_image`, two tiers down in this same set, has
        # had exactly that property since v1.196.0.
        "browser_read_page",
        "browser_get_elements",
        "browser_screenshot",
        "file_search",
        "read_file",
        "list_files",
        # v1.196.0: `list_folder` is the ONLY listing tool that can see the
        # user's REAL disk, and it was unreachable by automatic arming in BOTH
        # lanes (chat's Auto toggle and `agents/runtime.arm_for_task`, which
        # calls this same selector). `list_files` above resolves through
        # `safe_path(ctx.workspace, ...)` and chat's tool workspace is
        # `home/uploads` — a scratch area — so "what's in my Downloads folder"
        # armed a tool that STRUCTURALLY cannot answer it and the model then
        # reported an empty or irrelevant listing. That is the silent-wrong-
        # answer shape the whole module exists to avoid.
        #
        # It adds no tier: `ListFolderTool` is `Reversibility.READONLY`, one
        # level deep (subfolders are named, not descended), bounded by a 20k
        # entry cap + 10s deadline that it REPORTS when it bites, and gated by
        # the same `fs_read_ok` policy `read_document` uses — the app's second
        # most-used tool. A listing is strictly less disclosure than the file
        # read that is already auto-armable.
        "list_folder",
        "read_document",
        "write_document",
        "write_file",
        "extract_pdf",
        "convert_document",
        "web_search",
        "web_fetch",
        "view_image",
        "image_info",
        "image_convert",
        "image_resize",
        # Writes only a NEW .redacted copy (never modifies the source);
        # redact_scan is the read-only confirm-first step.
        "redact_pii",
        "redact_scan",
        # Page-level PDF work (merge/split/rotate/reorder/crop): writes only
        # NEW workspace files, never touches the source PDFs (inputs are
        # read-gated; outputs undoable).
        "pdf_arrange",
        "pdf_split",
        # Structured spreadsheet work (read anywhere; edits workspace-confined
        # + undoable). profile/query are engine-computed reads — exact figures
        # instead of model arithmetic (the local-model failure mode);
        # formula_check/sheet_spec/accounts_diff are read-only analysis.
        "excel_read",
        "excel_edit",
        "excel_profile",
        "excel_query",
        "excel_formula_check",
        "excel_sheet_spec",
        # v1.196.0: `excel_apply_spec` is the OTHER half of `excel_sheet_spec`
        # — capture a sheet's structure, then reproduce it — and it was the
        # inconsistency this set's own omissions note called out. It is the
        # SAME TIER as `excel_edit` two lines up, on all three facts that put
        # `excel_edit` here: it resolves its target through
        # `safe_path(ctx.workspace, ...)` (workspace-confined),
        # `Reversibility.REVERSIBLE` with a real pre-image (`capture_undo`
        # spills the prior bytes + sha256, `revert` restores them), and
        # `core/config` defaults it to "allow". "It writes" was therefore never
        # the exclusion rule in force here — `excel_edit` writes — and the
        # argument that DOES keep `batch_documents` out below (no honest undo)
        # does not touch this tool.
        #
        # LANDED AS A PAIR with `agents/runtime._WRITE_TIER` (see the note
        # there). Adding it here ALONE would hand a read-only REVIEWER/SUPERVISOR
        # definition a workbook writer off its task text, because that gate is
        # maintained by hand in another module and every assertion in
        # `tests/test_agent_auto_arm_v1178.py` is phrased as "no member of
        # `_WRITE_TIER`". `tests/test_autoselect_gaps_v1196.py` holds the guard
        # that goes red if the two ever drift apart again.
        "excel_apply_spec",
        "excel_accounts_diff",
        # Office capability tools (C-03/C-07/C-09). `compare_documents` and
        # `pdf_form_fields` only READ (fs-policy confined), the same tier as
        # `excel_read`. `docx_edit` and `pdf_form_fill` write a workspace-
        # confined, TX-01 undoable COPY by default — the three facts that put
        # `excel_edit` and `excel_apply_spec` here — and both LAND AS A PAIR
        # with `agents/runtime._WRITE_TIER`, so a read-only REVIEWER/SUPERVISOR
        # definition cannot gain a writer off its task text.
        "docx_edit",
        "compare_documents",
        "pdf_form_fields",
        "pdf_form_fill",
        # Idea 32-c: a saved deck's words, on docx_edit's three facts; a pair
        # with `agents/runtime._WRITE_TIER` and `_CHANGE_TOOLS` below.
        "pptx_edit",
        # Idea 34-a: the versions the canvas keeps, from chat. `document_versions`
        # only READS (Iron Jarvis's own record), the tier of `compare_documents`.
        # `restore_document_version` writes a workspace-confined, REVERSIBLE file
        # (TX-01 prior bytes), the facts that put `docx_edit` here, and LANDS AS
        # A PAIR with `agents/runtime._WRITE_TIER` and `_CHANGE_TOOLS` below.
        # Without them the lookup found both and the join skipped both
        # (`tests/test_capability_join_reader_v1487.py`).
        "document_versions",
        "restore_document_version",
        # v1.807.0 (P0-2): confined zero-network Python data & office script
        # sandbox (`INPUT_DIR` read-only, `OUTPUT_DIR` workspace-confined, no
        # network/subprocess/C-extensions, auto-recalculates generated `.xlsx`).
        # LANDS AS A PAIR with `agents/runtime._WRITE_TIER` and `_CHANGE_TOOLS`
        # below so read-only agents never gain it and read-only chat turns never
        # arm it.
        "run_data_script",
        # Code Lab reuse (v1.97.0): READ-ONLY prior-art lookup — find a script
        # already written for this problem and read its source. Deliberately
        # NOT code_run, which executes saved code and belongs with shell behind
        # explicit "+" arming (see the module docstring's safety rule).
        "code_search",
        "code_load",
        # Memory (v1.141.0): read-only recall + append-only note writes. Chat
        # was push-only (grounding decided what the model saw); these give it
        # PULL: search every store on demand, save a note, record a
        # preference. Nothing here deletes or edits existing memory — appends
        # are strictly additive. Undo: markdown-dir stores (brain/Obsidian)
        # revert cleanly; an append to an external store (Notion/cloud) is
        # journaled reversible=False — an honest cannot-undo, still additive
        # (see ltm/tools.py LTMAppendTool.capture_undo).
        "recall",
        "ltm_search",
        "ltm_append",
        "remember_preference",
        # History search (v1.142.0): READ-ONLY ranked search over the user's own
        # past conversations. Same tier as recall — it only reads what was
        # already said in this app, writes nothing, and leaves the machine never.
        "history_search",
        # The work record (v1.547.0, next leaps 13-a): READ-ONLY, Iron
        # Jarvis's own record of which work was done in which folder, behind
        # the turn's client wall. Same tier as history_search.
        "work_history",
        # What is filling this chat (the intelligence plan, release 6):
        # READ-ONLY, the calling chat's own record of sizes, no argument.
        "chat_fullness",
        # What Iron Jarvis checked (the intelligence plan, release 5):
        # READ-ONLY, its own record of checks, for the calling chat only.
        "checks_list",
        # Saved workflows (v1.170.0): READ-ONLY discovery — name/description/
        # step count/project pin of what the user already saved. Deliberately
        # NOT workflow_run: starting a run spawns multi-minute agent work with
        # real side effects, so it stays behind explicit arming + its "ask"
        # gate (the same tier split as code_search vs code_run).
        "workflow_list",
        # The Guide's lookups (v1.224.0): READ-ONLY searches over the app's
        # own docs/catalogs and the user's things in this install. Chat can
        # answer "where is my…" / "how does this page work" from the stores
        # instead of from memory of the conversation.
        "guide_search",
        "app_search",
        "app_status",
        # SELF-CARE READERS (v1.344.0, "Jarvis looks after itself"). Each one
        # qualifies on the module docstring's three facts, stated per name:
        #  * `app_health` — `Reversibility.READONLY`, replay-safe; reads the
        #    same cached snapshots the routes read (`/diagnostics`, the doctor's
        #    runtime rows, the recent-errors ring, loop_health, the pack load
        #    records) off the loop; never probes, never spawns, never carries a
        #    secret VALUE or a path outside the app's own folders. Cheap, and
        #    arming it on a sentence that was not about the app costs a schema
        #    and nothing else — the benign extra arming the docstring licenses.
        #  * `pack_status` — READONLY over `mcp.tools.load_status()`: state,
        #    reason, fix, a MASKED stderr tail, env KEY NAMES. A read of a
        #    record that already exists; it starts nothing.
        #  * `run_doctor` — READONLY; the onboarding doctor's runtime check rows
        #    (name, ok, detail, fix, level), off the loop. The same rows
        #    `GET /doctor` answers; no integrity scan, no probe.
        # The two REPAIR tools (`pack_restart`, `provider_rescan`) are NOT here:
        # they restart a child process / re-detect providers, so they ride
        # `ASK_TIER_TOOLS` below — visible, carded, never granted by a sentence.
        "app_health",
        "pack_status",
        "run_doctor",
    }
)

#: DELIBERATE OMISSIONS (v1.196.0). Three document tools were audited against
#: this set; ONE was left out on its merits and is recorded here by name, so the
#: next reader files it as a decision and not as the oversight `list_folder`
#: above was. (The audit's other two both landed: `list_folder` above, and
#: `excel_apply_spec` — which this note used to argue was "the inconsistency it
#: looks like" and to leave for a paired change. That pairing landed; the
#: reasoning now sits next to the name in the set above and in
#: `agents/runtime._WRITE_TIER`, which is where each half is maintained.)
#:
#: * ``batch_documents`` — the tool built for "process these 15 client
#:   documents", and the most tempting addition in the module. It stays out on
#:   TWO independent grounds, either of which is sufficient:
#:     (a) COST. It fans out ONE model call per document (default 25, cap 100)
#:         plus a synthesis pass. The module docstring's "the failure mode is
#:         benign — an armed-but-unneeded tool is simply ignored" is the whole
#:         licence for auto-arming, and it is FALSE here: if the model bites,
#:         an unattended sentence becomes dozens of provider round-trips. That
#:         is the same argument that keeps `pixio_*` out.
#:     (b) IRREVERSIBILITY. Every writer in the set above is either reversible
#:         (`excel_edit`, `write_document`) or additive-only (`redact_pii` and
#:         `convert_document` write a NEW file; `ltm_append` appends).
#:         `BatchDocumentsTool` deliberately keeps the IRREVERSIBLE default and
#:         says why in its own class comment ("there is no single pre-image an
#:         undo could honestly restore"). It would be the first member of this
#:         set with no honest undo, so "it writes" is not the exclusion rule in
#:         force here — "it cannot be taken back" is.
#:   Both of the user's sentences are still served, by DIFFERENT rules — worth
#:   separating, because they are not the same ask: "go through everything in
#:   that folder" names a directory and arms `list_folder` + `file_search` +
#:   `read_document` + `list_files`, while "process these 15 client documents"
#:   names none and arms `file_search` + `read_document` off the anaphor rule
#:   below. Either way the model can find and read the documents one at a time.
#:   `batch_documents` remains one click away in the "+" menu, which is the
#:   interactive consent its cost profile deserves.

_DOC_EXT_RX = re.compile(
    r"\.(pdf|docx?|xlsx?|pptx?|csv|tsv|txt|md|rtf|json|log)$", re.IGNORECASE
)
_IMG_EXT_RX = re.compile(r"\.(png|jpe?g|gif|webp|bmp|tiff?)$", re.IGNORECASE)

#: THE ATTACHMENT SIDE of the three office intents (C-03/C-07/C-09). The
#: sentence often names no file type at all — "replace Smith with Jones",
#: "fill this in", "what changed?" — and the ATTACHMENT is what says which tool
#: can do it. Each keeps its own gate below: the two writers need an
#: imperative-position verb (the `_CHANGE_TOOLS` contract), the readers do not.
#: NO "correct" HERE, and the omission is load-bearing: it is an ADJECTIVE at
#: least as often as a verb, and `_ENQUIRY`'s `is/are/was` branch only covers
#: PRONOUN subjects ("is it"), not "is THE fee" — so "is the fee in this letter
#: correct?" had no marker in front of the match, passed the position gate, and
#: armed a file writer off a plain question (measured). The sentence rule below
#: keeps the verb, where a document noun and the imperative gate both apply, so
#: "correct the fee in this letter" still arms; only the type-free attachment
#: path gives it up. This path names no file type, so it can afford to be the
#: conservative one.
_EDIT_VERB_RX = re.compile(
    r"\b(?:change|replace|update|edit|amend|revise|fix|swap|"
    r"substitute|reword|retitle|insert)\b",
    re.IGNORECASE,
)
_FILL_VERB_RX = re.compile(r"\b(?:fill|complete|populate)\b", re.IGNORECASE)
#: THE ADJECTIVE FORMS ARE THE NATURAL ONES and the first cut of this pattern
#: missed them: "what's DIFFERENT between last year's and this year's?" scored
#: nothing at all, which is the most ordinary way this request arrives.
#: `differ\w*` (not `diff\w*`) because `diff\w*` also matches "difficult".
_COMPARE_RX = re.compile(
    r"\b(?:compar\w*|differ\w*|diffs?|"
    r"what(?:'s|\s+has|\s+have)?\s+changed)\b",
    re.IGNORECASE,
)
_WORD_EXT_RX = re.compile(r"\.docx?$", re.IGNORECASE)
#: Idea 32-c: a saved deck the user handed over (`pptx_edit` changes only .pptx).
_DECK_EXT_RX = re.compile(r"\.pptx$", re.IGNORECASE)
_PDF_EXT_RX = re.compile(r"\.pdf$", re.IGNORECASE)

_URL_RX = re.compile(r"https?://\S+", re.IGNORECASE)
# Windows (C:\...) or POSIX-looking absolute paths typed into the message.
_PATH_RX = re.compile(r"(?:[A-Za-z]:\\[^\s\"']+|(?<!\S)/(?:[\w.-]+/)+[\w.-]+)")

#: A bare SOURCE/CONFIG FILENAME typed into the message (v1.210.0): "fix the
#: bug in main.py", "open Cargo.toml". `_PATH_RX` needs a separator, so a lone
#: filename — the way people actually name a file when they are standing in
#: its folder — scored NOTHING and a coding request armed no reader at all
#: (measured: "fix the bug in main.py" -> []).
#:
#: CONSERVATIVE ON PURPOSE, two ways:
#:  * The extension comes from an EXPLICIT allowlist of code/config suffixes —
#:    never a generic `\.\w{1,4}` — because a dotted token is just as often a
#:    DOMAIN, and `com`/`net`/`org`/`co`/`io`/`ai` are deliberately not in the
#:    list: "check anthropic.com for the docs" must not read as a filename.
#:    (`sh`/`md`/`rs` are ccTLDs too, but "script.sh"/"NOTES.md"/"main.rs"
#:    are overwhelmingly files in a message typed at a local assistant, while
#:    a bare two-letter-ccTLD domain with no scheme is a rarity worth losing.)
#:  * The stem must start with a letter or underscore, the token must stand
#:    alone (no preceding `/`, `\\`, `.` or word char — so URL path segments
#:    and e-mail hosts stay out), and nothing dotted may FOLLOW the suffix
#:    ("main.py.bak" is not a .py file; "main.py." at sentence end still is).
_CODE_FILE_RX = re.compile(
    r"(?<![\w.\-/\\])[A-Za-z_][\w.\-]*"
    r"\.(?:py|tsx|ts|jsx|js|json|toml|yaml|yml|rs|go|java|cs|cpp|c|h|rb|php|"
    r"sh|ps1|md|txt|cfg|ini)"
    r"(?!\w)(?!\.\w)",
    re.IGNORECASE,
)

#: The spreadsheet NOUNS, extracted in v1.196.0 so the two rules that need them
#: cannot drift. ONE definition is what makes the apply-spec rule's safety claim
#: STRUCTURAL instead of coincidental: because that rule requires a noun from
#: THIS list, every sentence that arms the mutating ``excel_apply_spec`` is by
#: construction a sentence the spreadsheet rule below also fires on — so it can
#: never reach a message where the rest of the excel family (``excel_query``,
#: ``excel_profile``, ``excel_read``, and the equally-mutating ``excel_edit``)
#: scores nothing. Written out separately, the two lists drifted on the first
#: draft (``xlsm`` and a plural ``sheets`` were in one and not the other), and
#: that difference alone was enough to break the invariant.
_XL_NOUNS = r"excel|xlsx|spreadsheet|workbook|worksheet|\bsheet\b|\bcells?\b|formulas?|pivot"

#: A short bridge from a VERB to its OBJECT that a preposition may not cross
#: (v1.196.0 round 4). Used by the page rules below, where the difference
#: between the two readings is the whole precision of the rule: "extract the
#: first two pages" acts ON the pages, while "extract the text FROM page 3" acts
#: on something the pages merely CONTAIN — the first wants a new PDF, the second
#: wants a reader, and only the preposition tells them apart. Written as a
#: tempered span rather than a word count because the modifiers vary in length
#: ("delete the last two pages") while the preposition is a single reliable
#: marker. Kept as ONE constant so both page rules ask the same question.
_NO_PREP = r"(?:(?!\b(?:from|of|in|on|about|for|within|inside)\b)[^.!?]){0,20}?"

#: The members of :data:`AUTO_SAFE_TOOLS` that CHANGE A FILE — write one, edit
#: one in place, rearrange its pages, or emit a redacted copy. Kept here rather
#: than imported from ``agents/runtime._WRITE_TIER`` because ``tools/`` must not
#: depend on ``agents/``; ``tests/test_change_intent_guard_v1196.py::
#: test_the_change_tool_set_and_the_write_tier_differ_ONLY_where_intended`` pins
#: the two in step and states every difference by name.
#:
#: NOT "every writer in the set". ``ltm_append`` and ``remember_preference``
#: write too, and are deliberately absent: they append to the long-term stores,
#: not to the user's files, and nothing about the shape of a request should stop
#: the assistant taking a note. The docstring here used to claim this set WAS
#: "the MUTATING members of AUTO_SAFE_TOOLS", which was false of those two and
#: of ``redact_pii`` (which is now IN — see :func:`_imperative`).
_CHANGE_TOOLS: frozenset[str] = frozenset({
    "write_document", "write_file", "convert_document", "excel_edit",
    "excel_apply_spec", "pdf_arrange", "pdf_split", "image_convert",
    "image_resize",
    # C-03/C-09: both write a file for the user (a copy by default), so both
    # need the same imperative-position gate every other mutator here has —
    # "why did you change the fee in the letter?" must arm nothing.
    "docx_edit", "pdf_form_fill",
    # Idea 32-c: writes a deck for the user (a copy by default).
    "pptx_edit",
    # Idea 34-a: puts an earlier version back over the file itself.
    "restore_document_version",
    # v1.807.0 (P0-2): writes workspace-confined data/office outputs in
    # OUTPUT_DIR; imperative-gated in lock-step with `agents/runtime._WRITE_TIER`.
    "run_data_script",
    # v1.196.0 round 5. `redact_pii` writes a NEW `.redacted` file and is a
    # `_WRITE_TIER` member on the agent side, but until this round NOTHING in
    # this module gated it: the redaction rule fires on the bare NOUN "pii", so
    # "please do not redact the pii in this return", "why did you redact the
    # ssn?" and "don't redact anything" all armed it (measured). Its read-only
    # partner `redact_scan` is what a question deserves, and it still arms.
    "redact_pii",
})

#: IMPERATIVE POSITION IS WHAT AWARDS A MUTATOR (v1.196.0 round 5).
#:
#: THE PROBLEM. An armed name enters ``session_allow`` and runs with NO approval
#: card — in chat's sentence pass and again in the attachment consent gate
#: (``attachment_rag.change_verbs_wanted``, which asks THIS function). So every
#: false positive in change-intent scoring is a silent grant of a mutator, and
#: every false negative is a feature that does not work.
#:
#: THAT IS NOT NEW IN v1.196.0 AND THIS BLOCK USED TO SAY IT WAS ("Since
#: v1.196.0 an armed name enters ``session_allow``..."). It is not: at v1.195.0
#: ``daemon/chat_turn`` already reads ``armed_grant = set(overrides.keys())`` and
#: passes ``session_allow=armed_grant``, and both lines are BYTE-IDENTICAL today
#: (``git show HEAD:...`` — checked, not remembered). Auto-armed mutators have
#: been running without an approval card for as long as auto-arming has existed.
#: What v1.196.0 changed is REACH, not consent plumbing: the wave admitted
#: ``excel_apply_spec`` to the safe set and added rules that award ``excel_edit``,
#: ``pdf_arrange``, ``convert_document`` and ``redact_pii`` off phrasings that
#: previously scored nothing. The urgency of this gate is real; its stated cause
#: was wrong, and a false "this is new" makes the pre-existing exposure invisible.
#:
#: WHAT THIS REPLACES, AND WHY IT HAD TO GO. Round 4 shipped ``_NOT_A_REQUEST``:
#: scan the message for enquiry markers (interrogative auxiliaries, negation
#: ANYWHERE, "explain how...") and REVOKE the mutators. Measured over a
#: 43-sentence read-only corpus and a 39-sentence request corpus, it suppressed
#: the WRONG turns and missed the RIGHT ones — the two failure modes are
#: ORTHOGONAL, and negation-anywhere is not a proxy for "not a request":
#:
#:   STILL LEAKING (the interrogative branch was ``\A``-anchored, so only a
#:   SENTENCE-INITIAL question suppressed, and ``what``/``how`` were absent):
#:     "should I add a column for the tax rate?"             -> excel_edit
#:     "the client asked whether we should delete page 2"    -> pdf_arrange
#:     "I wonder if you could add a column"                  -> excel_edit
#:     "if you delete page 2, what happens to the numbering?" -> pdf_arrange
#:     "what happens when you extract pages 3-5 into a new pdf?"
#:                                                  -> pdf_arrange, pdf_split
#:     "remind me how to update cell B2 to 500"              -> excel_edit
#:     "the memo says to change the fee for Belmont to 3000" -> excel_edit
#:     "apparently they want to turn this into a pdf"        -> convert_document
#:     "what does it mean to apply a layout to a workbook?"  -> excel_apply_spec
#:     "can excel add a column automatically?"               -> excel_edit
#:     "she wants to know if you can convert this to a pdf"  -> convert_document
#:
#:   OVER-SUPPRESSING (negation in ANY clause killed an imperative in ANOTHER —
#:   and a self-explaining request is the DOMINANT shape of this user's asks):
#:     "delete page 2, it's not needed"                      -> SUPPRESSED
#:     "convert this to a pdf, not a docx"                   -> SUPPRESSED
#:     "Client can't open docx. Convert this to a pdf."      -> SUPPRESSED
#:     "update cell B2 to 500, the old value isn't right"    -> SUPPRESSED
#:
#: THE INVERSION. Do not scan for enquiry to REVOKE; require IMPERATIVE POSITION
#: to AWARD. A change verb earns its tool only when it opens a clause with no
#: subject of its own — which is what an INSTRUCTION is, in this language. That
#: single discriminator is clean in BOTH directions where negation-anywhere is
#: wrong in both, because it reads the ONE word before the verb instead of the
#: whole message: "don't DELETE page 2" and "we should never CHANGE the fee" are
#: refused by the same test that admits "delete page 2, it's NOT needed".
#:
#: APPLIED INSIDE EACH MUTATOR-AWARDING RULE, not as a post-pass over the score
#: table. A post-pass ("some change verb is imperative somewhere ⇒ keep every
#: mutator") lets one family's imperative unlock another family's non-imperative
#: score, which is exactly the bulk-gate shape round 3 removed from
#: ``change_verbs_wanted``. Per-rule costs a constant at the front of nine
#: patterns and gives a per-verb answer.
#:
#: THE ALTERNATIVES SPLIT IN TWO (v1.196.0 round 6), and the split is the point.
#: Some alternatives are CONTEXT-FREE: the words themselves cannot occur in an
#: enquiry, so matching one IS the evidence. Three are merely POSITIONAL — they
#: match a PLACE in the string and infer imperative mood from it — and a place is
#: exactly what a quotation reproduces. Those three are wrapped in a capturing
#: group (see :func:`_imperative`) and awarded only when :func:`_position_allows`
#: says the surrounding text is not an enquiry or a report of someone else's
#: words. The context-free ones award unconditionally, as before.
#:
#: THE CONTEXT-FREE ALTERNATIVES:
#:  * ``\A`` — the message opens with the instruction. Optional discourse
#:    openers ("ok, ", "so ") are consumed so a real request is not lost to a
#:    filler word. Nothing precedes it, so there is no context to consult.
#:  * ``can/could/would/will YOU`` and ``please``/``kindly`` — THE POLITE
#:    REQUEST, and the guard's biggest risk if omitted. "can you turn this into
#:    a pdf?" is an instruction. Note ``you`` is REQUIRED: "can excel add a
#:    column automatically?" and "if you could add a column" are enquiries, and
#:    both were live leaks of the round-4 guard.
#:  * ``I need/want/would like you to`` — the explicit delegation form.
#:  * ``let's`` — the inclusive imperative.
#:  * THE DEONTIC FORMS — ``needs splitting``, ``needs to be split``,
#:    ``should be converted``. A request phrased about the FILE rather than to
#:    the assistant, and common in agent TASK TEXT, which is the same selector's
#:    other caller (``agents/runtime.arm_for_task``). ``be`` is required for the
#:    modal branch precisely so "we should never change the fee" and "should I
#:    add a column?" stay out; the bare ``needs`` branch is safe because the verb
#:    must follow IMMEDIATELY ("who needs to delete page 2?" has "to" in the way).
#:
#: THE THREE POSITIONAL ALTERNATIVES, and the defect that made round 6 necessary.
#: Each of these matches a POSITION and reads imperative mood off it. A position
#: is the one thing a quotation reproduces exactly, so all three fire inside an
#: enquiry or a report of someone else's words. Measured on the round-5 code:
#:  * ``\b(and|then|also|plus|next|first|finally|...)`` — the COORDINATED
#:    imperative ("delete page 2 and rotate the rest"), and the shape a two-step
#:    request is actually written in, so it cannot simply be dropped. It leaked
#:    80/80 over a 10-enquiry-frame x 8-coordinated-clause cross product ("the
#:    client asked whether we should delete page 2 and add a column" ->
#:    ``excel_edit``); the SAME eight clauses without the coordinator leaked
#:    0/80. Round 5's comment here called this "the one alternative with a known
#:    false-arm shape" and said "the leading clause is the rarer construction".
#:    BOTH HALVES WERE WRONG — it is one of three, and a coordinated pair is the
#:    ordinary way an instruction is reported.
#:  * ``[.;:!?]`` — a NEW SENTENCE. This is what makes "Client can't open docx.
#:    Convert this to a pdf." work while "does it convert this...?" does not.
#:    The semicolon is in the set for the live-ledger phrasing "our records show
#:    a $500 payment; add it to the spreadsheet". Leaked 8/8 on colon-introduced
#:    quotation ("the note ended with: redact the pii in this return" ->
#:    ``redact_pii``) and 4/4 on a reporting clause closed by a full stop.
#:  * a newline / bullet / numbered step — multi-instruction messages, AND THE
#:    WORST OF THE THREE, because it cannot tell the user's own instruction list
#:    from PASTED TEXT CONTAINING ONE. A forwarded client email plus "what do
#:    they want?" armed ``convert_document`` + ``pdf_arrange`` into
#:    ``session_allow`` with no approval card; forwarding a client email and
#:    asking what it says is a routine turn for the accountant who runs this app
#:    daily. 8/8, and the reason the release was held.
#:
#: THE GATE IS PER BRANCH AND SCOPED, NOT A MESSAGE-WIDE SCAN. Round 4 already
#: proved a message-wide scan wrong (it killed 17 of 18 real requests because a
#: justification clause carries negation), and the fix must be strictly smaller
#: than the thing that was rejected. So: the CONTEXT-FREE branches above are
#: untouched, and only these three consult :func:`_position_allows`, which asks
#: two questions of the text BEFORE the branch — never of the whole message:
#:   (1) does an enquiry/reporting marker (:data:`_ENQUIRY`) appear EARLIER? A
#:       question word, an inverted auxiliary, a verb of saying, a quoting noun
#:       WITH A REPORTING CUE BESIDE IT (round 7 — the bare noun was an
#:       over-suppressor, see :data:`_ENQUIRY` (d)), or the furniture of a
#:       forwarded email. If so the position is inside quoted or questioned
#:       material and awards nothing.
#:   (2) for the branches that CONTINUE a clause (``;``/``:`` and the
#:       coordinators), does a NEGATION appear earlier IN THAT SAME CLAUSE? "do
#:       not delete page 2 and add a column" is one instruction not to act, and
#:       the ``and`` inherits its scope. A clause ends at ``.``/``!``/``?`` or a
#:       newline, so a negation in the PREVIOUS sentence does not reach forward.
#:
#:       THIS BLOCK USED TO CLAIM THE BOUNDARY WAS "pinned by that exact
#:       sentence", naming "Client can't open docx. Convert this to a pdf." IT IS
#:       NOT, and the claim was checkable: that row arrives on the ``.`` branch,
#:       which :func:`_position_allows` answers with an EARLY RETURN (``if
#:       branch[:1] in ".!?\n": return True``) before the clause offset is ever
#:       computed. Setting ``clause = 0`` — i.e. reverting to round 4's
#:       message-wide negation scan — left all 196 tests green while really
#:       breaking "It isn't right. Fix it and clear the sheet", "The old file is
#:       not usable. Open it and delete page 2" and "Not a problem. Read the file
#:       and clear the sheet", each of which goes from armed to EMPTY. Those are
#:       COORDINATOR rows: only a branch that CONTINUES a clause reaches the
#:       computation, so only a coordinator (or ``;``/``:``) after a negated
#:       sentence can pin it. They are §2c of
#:       tests/test_change_intent_guard_v1196.py now, and the mutation goes red.
#:
#: THE MARKER WINDOW IS THE WHOLE PREFIX AND THAT COSTS SOMETHING. An instruction
#: that FOLLOWS a question OR A REPORT in the same turn reaches its verb only
#: positionally, so it is refused: "what do they want? also, delete page 2" and
#: "their email is confusing. just delete page 2" both arm nothing. Measured over
#: eight question-shaped turns, five lose their verb and the three that survive
#: do so through a context-free branch ("...? PLEASE delete page 2", "...? CAN
#: YOU delete page 2"). SCOPING THE MARKER TEST TO THE CURRENT CLAUSE — which
#: recovers that whole class — WAS MEASURED AND REJECTED: a single full stop
#: inside a pasted email ("Thanks for the draft.") resets the window, the paste's
#: own lead-in stops being visible, and family 3 re-opens. The refused phrasings
#: are rows in ``tests/test_autoselect_gaps_v1196._STILL_OPEN``.
#:
#: ROUND 6 UNDERSTATED THAT COST BY A LOT, and round 7 measured it: the trigger
#: was not "a question" but ANY quoting noun anywhere earlier plus the plain
#: imperative "do this", and on a 25-row corpus of this practitioner's own
#: requests SIXTEEN lost their verb — the entire capability gain of rounds 4-5
#: given back. Both mechanisms are fixed in :data:`_ENQUIRY`; the corpus is
#: ``tests/test_change_intent_guard_v1196.PRACTITIONER`` and ALL 25 now reach
#: their verb (re-measured in the closing review; an earlier draft of this
#: comment said 23 of 25 and pointed at two failing rows that do not exist in
#: that corpus). The phrasings still unreached live in
#: ``tests/test_autoselect_gaps_v1196._STILL_OPEN``.
#:
#: WHAT IS DELIBERATELY *NOT* HERE: ``to <verb>`` (the infinitive — "explain how
#: to delete page 2", "the memo says to change the fee", "they want to turn this
#: into a pdf" are all reports ABOUT a change), any form with an overt subject
#: (``I``/``you``/``we``/``they``/``it`` + verb), and ``don't``/``do not``/
#: ``never`` (a NEGATIVE imperative is an instruction NOT to act, and it is
#: refused simply by not being listed — which is the whole point of reading the
#: word immediately before the verb instead of scanning the message for "not").
#: THE WORD-INITIAL ALTERNATIVES SHARE ``\b`` AND ``\s+`` on purpose. Written out
#: as ten separate ``\b(?:...)\s+`` branches (the first draft) this constant
#: fronts ten rules, and ``re.search`` retries the whole alternation at EVERY
#: offset of the message — measured at 11.0 ms on a 4,000-character paste against
#: v1.195.0's 1.8 ms. That cost RAN on the daemon's single event loop (the
#: v1.153.1 rule) two to three times per turn until v1.196.0 hopped every
#: caller — both chat lanes, the attachment consent gate and
#: ``agents/runtime.arm_for_task`` — to a worker thread
#: (``tests/test_arming_offload_v1196.py``). It is no longer paid on the loop. ROUND 6 KEEPS THAT ONE GROUP even
#: though it now has to treat the coordinators differently from the rest of it:
#: the coordinators are a CAPTURED SUB-ALTERNATION inside the shared group, not a
#: second group beside it. Written the obvious way — two top-level word branches
#: — the same paste measured 1.36x round 5; folded back it is 1.21x.
#:
#: IT IS A FUNCTION, NOT A CONSTANT, for one mechanical reason: the positional
#: group has to be findable in the compiled pattern so the selector can ask where
#: it matched, a rule may front more than one verb with it (the convert rule
#: fronts three), and a named group may appear only ONCE per pattern. Each call
#: mints a fresh ``ijpos<n>`` name; :data:`_RULE_POS_GROUPS` collects them off
#: ``rx.groupindex`` after compilation, so nothing has to be listed by hand.
_POS_PREFIX = "ijpos"
_pos_seq = itertools.count()


def _imperative() -> str:
    """One IMPERATIVE-POSITION test, with its POSITIONAL branches captured.

    TWO groups, not one, and the reason is COST rather than taxonomy. The
    coordinators have to stay inside the SHARED ``\\b(?:...)\\s+`` alternation
    they lived in at round 5 — pulling them out into a second word group of
    their own measured 1.36x on a coordinator-dense 4,000-character paste,
    because ``re.search`` then retries two word-boundary alternations at every
    offset instead of one. Capturing a sub-alternation costs nothing; adding a
    branch to the top level costs a scan. So the punctuation/newline positions
    get one group and the coordinator words get another, INSIDE the group they
    already shared. :data:`_RULE_POS_GROUPS` collects both by prefix and
    :func:`select_auto_tools` asks whichever one participated.

    EVERY ``\\s*`` HERE IS POSSESSIVE (``\\s*+``) AND THAT IS THE ONLY THING
    STANDING BETWEEN THIS MODULE AND A SEVENTEEN-SECOND FREEZE OF THE WHOLE
    DAEMON. Round 6 shipped ``\\n\\s*(?:[-*•]\\s*|\\d+[.)]\\s*)?`` and put it in
    front of FOURTEEN rules (the convert rule fronts it three times). Over a run
    of blank lines the greedy ``\\s*`` swallows the whole run, fails to find a
    verb, and then gives back ONE WHITESPACE CHARACTER AT A TIME — and no rule
    verb can ever start with whitespace, so every one of those retries is
    provably useless. That is quadratic, and it was measured on this machine
    through the real ``select_auto_tools``:

        4,000-char prose            7.4 ms
        1,000 blank lines + text  906 ms
        2,000 blank lines        4,080 ms
        4,000 blank lines       17,127 ms

    ``_resolve_armed_tools`` USED TO BE a plain ``def`` called with no
    ``asyncio.to_thread`` from both chat lanes, and ``change_verbs_wanted``
    asks this scorer again — two to three passes per turn. So pasting a
    document with blank lines parked the single event loop for seventeen seconds
    and the dashboard reports "Daemon offline" (``lib/api.ts`` maps a dead fetch
    to status 0). That is the v1.153.1 four-hour outage's exact signature,
    reached from a regex instead of from ``pathlib.is_file``. HONEST SCOPE: this
    stall never shipped — the machinery that caused it was authored in this same
    unreleased wave, so it was a self-inflicted regression caught before release,
    not a defect users ever ran.

    BOTH HALVES WERE FIXED, and neither alone was enough. The quantifier below
    removes the quadratic; and every caller now hops the scorer to a worker
    thread — both chat lanes (``chat_turn.run_chat_turn``, the ``/chat/stream``
    mirror), the attachment consent gate (``_prepare_attachments`` resolves all
    suffixes in ONE hop before its loop), and the agent lane
    (``agents/runtime.arm_for_task``). Pinned by
    ``tests/test_arming_offload_v1196.py``, because the residual ~200 ms is
    still ~200 ms of every request in the app if it is paid on the loop.

    A possessive quantifier refuses to give back, so the useless retries never
    happen: 17,127 ms -> 191 ms on the same input, with ZERO behavioural change
    — checked rather than assumed, by running both spellings over all 1,299
    distinct string literals in the six test files that exercise this scorer,
    plus generated whitespace shapes (0/1/2/3/5/12/40 newlines, indented and
    tabbed, before a bullet / a numbered step / a bare verb), at cap 6 and cap
    99: 0 differences. It is safe here for a
    STRUCTURAL reason, not an empirical one — what follows every one of these
    ``\\s*``es is a bullet character, a digit, ``please``/``kindly``/``just``/
    ``also``/``then``, or one of the rule verbs, and not one of those can match
    a whitespace character. Backtracking into the run therefore cannot rescue a
    failed match; it can only re-fail it. If you ever put a branch here that
    CAN begin with whitespace, the possessive markers have to come off with it.
    Python has supported ``*+`` since 3.11 and ``pyproject.toml`` pins
    ``requires-python = ">=3.12"``.

    ``tests/test_change_intent_guard_v1196.py::test_a_whitespace_run_does_not
    _park_the_event_loop`` guards it as a RATIO against prose on the same
    machine in the same run — never a wall-clock threshold, which measures the
    hardware and goes red on a contended CI runner.
    """
    n = next(_pos_seq)
    brk, word = f"{_POS_PREFIX}{n}b", f"{_POS_PREFIX}{n}w"
    return (
        r"(?:"
        r"\A\s*+(?:(?:ok(?:ay)?|so|but|hey|hi|hello|alright|right|now|actually|just)"
        r"\b[,\s]++){0,2}"
        r"|(?P<" + brk + r">[.;:!?]\s*+"
        r"|\n\s*+(?:[-*•]\s*+|\d+[.)]\s*+)?)"
        r"|\b(?:(?P<" + word + r">and|then|also|plus|next|first|finally"
        r"|afterwards|after\s+that)"
        r"|(?:can|could|would|will)\s+you"
        r"|please|kindly"
        r"|i(?:'d|’d)?\s+(?:need|want|would\s+like)\s+you\s+to"
        r"|go\s+ahead\s+and"
        r"|let['’]?s"
        r"|(?:should|must|ought\s+to|needs?\s+to|has\s+to|have\s+to)\s+be"
        r"|needs?"
        r")\s+"
        r")(?:(?:please|kindly|just|also|then)\s+){0,2}"
    )


#: THE MARKERS THAT DISQUALIFY A POSITION (v1.196.0 round 6). Deliberately NOT
#: "anything that smells like a question": every entry here was chosen against
#: the sentences that must SURVIVE, and the ones that were tried and rejected are
#: named so the next reader does not re-add them.
#:
#: (a) WH-WORDS. The plainest evidence that a clause is asking rather than
#:     telling. ``whether`` is here for the reported question ("asked whether we
#:     should delete page 2 and add a column").
#: (b) AN AUXILIARY INVERTED OVER ITS SUBJECT — "should I", "did they", "does
#:     it", "can excel". The subject list is PRONOUNS (plus ``there`` and
#:     ``excel``, which was a measured leak of round 4) and NOT determiners:
#:     ``is the`` / ``was a`` are the shape of an ordinary declarative ("the
#:     total is the same; add it to the workbook"), and including them cost real
#:     requests.
#:
#:     ``do``/``does``/``did`` DO NOT TAKE ``this``/``that`` (v1.196.0 round 7),
#:     and that pair was a measured over-suppressor rather than a leak-catcher.
#:     "DO THIS next: convert this to a pdf" and "DO THIS: add a column for the
#:     tax rate" are the plainest IMPERATIVES in the language, and both armed
#:     nothing at all because "do this" set the cut at offset 0 and every
#:     positional branch after it was refused. The other auxiliaries keep the
#:     full subject list — "IS THIS the right layout?" is a question, "do this"
#:     is an order — so the exclusion is exactly two words wide. What it costs is
#:     "does this convert to a pdf?"-shaped questions reaching a POSITIONAL
#:     branch; measured over §1 of the guard test, none of them do (the
#:     infinitive is not an imperative alternative, so those sentences never
#:     match a gated rule in the first place).
#:
#:     ``can|could|would|will`` USED TO CARRY A ``(?!you\b)`` AND IT WAS DEAD
#:     CODE. A paragraph here argued its precision — "a gate that treated 'could
#:     you clear the sheet?' as an enquiry would break the ordinary way people
#:     ask for work" — but the subject list it guarded is ``i|we|they|he|she|it|
#:     this|that|these|those|there|anyone|someone|excel`` and has NEVER contained
#:     ``you``. Removing the lookahead changed nothing on any probe and left the
#:     whole suite green (mutation-checked). The protection is real and it comes
#:     from the SUBJECT LIST, not from a lookahead; the lookahead is gone and this
#:     note replaces the claim it was making.
#: (c) VERBS OF SAYING, in their reported forms only. ``said``/``says`` yes;
#:     ``say`` no, because a bare base form is as likely to be the user's own
#:     ("say hello to the client and add a row"). ``write`` is deliberately
#:     ABSENT for the same reason — it is a change verb this module awards on —
#:     while ``wrote``/``writes``/``written`` are reports.
#:
#:     WIDENED IN ROUND 7, because the round-6 file read as though quoted
#:     material could no longer arm a mutator and that was not true: the gate
#:     only ever held for the ENUMERATED vocabulary, and a reviewer's frames
#:     walked straight through it. Measured leaks, each arming a mutator into
#:     ``session_allow`` with no approval card: "the client REQUESTED we delete
#:     page 2 and add a column" (``excel_edit``), and the same frame with
#:     INSISTED, ADVISED, CONFIRMED, FLAGGED, and "the client WANTS us to open it
#:     and delete page 2" (``pdf_arrange``). All are now here. Only the REPORTED
#:     third-person forms are added — ``wants``/``wanted`` but never ``want``,
#:     because "we want to delete page 2 and add a column" is the user's own
#:     sentence. ``per the <document>`` joins them as its own alternative for
#:     "PER THE ENGAGEMENT LETTER: delete page 2", which named no verb at all.
#:     THIS LIST IS STILL A VOCABULARY AND NOT A MECHANISM — see
#:     ``tests/test_change_intent_guard_v1196.RESIDUAL_LEAKS``, which now says so
#:     in words and keeps a leaking frame as data.
#:
#:     ``forwarded`` MOVED OUT of this list in round 7 and into the attribution
#:     cue in (d), where it must sit BEFORE the noun. "she FORWARDED the email"
#:     is a report; "look at the email I FORWARDED and convert it to a pdf" is
#:     the user pointing at an attachment, and it was armed nothing.
#: (d) THE NOUNS THAT INTRODUCE SOMEONE ELSE'S WORDS — email, memo, note,
#:     comment, ticket, checklist, instructions, transcript — WHICH NO LONGER SET
#:     THE CUT ON THEIR OWN (v1.196.0 round 7). Round 6's disclosure said the
#:     gate cost "an instruction that follows a question" and listed three rows.
#:     The real trigger was any of these nouns ANYWHERE earlier, and a bare noun
#:     is not evidence of anything: measured on a 25-row corpus of this
#:     practitioner's OWN requests, SIXTEEN lost their verb —
#:
#:       "read the memo and then delete page 2"        marker 'memo'    -> []
#:       "check my notes and then clear the sheet"     marker 'notes'   -> []
#:       "quick note: clear the sheet"                 marker 'note'    -> []
#:       "skim the memo and add a column for the tax rate"              -> []
#:       "first read the instructions, then delete page 2"              -> []
#:       "open the email attachment and delete page 2"                  -> []
#:
#:     — while "read the FILE and then delete page 2" was pinned GREEN. The
#:     corpus had been written one word narrower than the mechanism, again.
#:
#:     SO A NOUN NOW NEEDS A REPORTING CUE, and the cue is POSITIONAL because
#:     that is what actually separates the two readings. An ATTRIBUTION may sit
#:     before it — a third-person possessive or genitive ("their email", "the
#:     reviewer's comment"), or a verb of sending/saying/leaving ("she forwarded
#:     the email", "the prior accountant left this checklist"), or
#:     ``from``/``per``/``according``. A REPORTING PREDICATE may sit after it
#:     within one clause ("the memo LISTS:", "the note ENDED with:", "the
#:     checklist ITEM is:", "notes FROM the call:"). First-person possessives are
#:     deliberately NOT attribution — "check MY notes" is the user's own.
#:
#:     WHAT THIS DOES NOT RECOVER, stated because NEVER SILENTLY DEGRADE applies
#:     to a gate's own reach: an instruction that follows a genuine report still
#:     loses its verb, because the marker window is the whole prefix. "their
#:     email is confusing. just delete page 2" still arms nothing and is in
#:     ``_STILL_OPEN``. (An earlier draft of this comment also claimed "my note
#:     on this file is out of date. clear the sheet" arms nothing — measured, it
#:     ARMS ``excel_edit``, and it is a green ``PRACTITIONER`` row. The claim was
#:     wrong, not the code.) That is the same
#:     disclosed cost as before, now correctly scoped to reports instead of to
#:     nouns; the rows are in ``tests/test_autoselect_gaps_v1196._STILL_OPEN``.
#:
#:     ``records`` and ``report`` are NOT nouns here and that is a measured
#:     decision, not an omission: "our records show a $500 payment; add it to the
#:     spreadsheet and total by client" is the live-ledger phrasing the semicolon
#:     branch exists for, and "review the draft report and save a corrected
#:     version as a docx" is pinned as a writing task in
#:     tests/test_agent_auto_arm_v1178.py. ``letter`` was tried and dropped for
#:     "rewrite this as a formal letter and save it".
#: (e) THE FURNITURE OF A FORWARDED EMAIL — the ``From:``/``Subject:`` header
#:     block, ``-----Original Message-----``, ``Fwd:``/``Re:``, and the
#:     salutation. This is what catches the paste that announces itself with
#:     headers rather than with a lead-in sentence, and it is the single
#:     highest-value entry in the set: a raw forward is the exact turn that held
#:     the release. It had NO TEST until round 7 — deleting all four markers left
#:     the whole 196-test suite green, while a "From:/Subject:" paste armed
#:     ``pdf_arrange``, "Fwd: …" armed ``pdf_arrange`` and "Re: draft\n\nclear
#:     the sheet" armed ``excel_edit``. The one forwarded row in the corpus
#:     carried a salutation AND a ``Subject:`` AND a "what", so nothing noticed.
#:     ``test_a_header_only_paste_is_recognised_as_correspondence`` drives each
#:     marker alone.
#:
#: (a) and (c) SHARE ONE ``\b(?:...)\b`` for the same reason the imperative
#: constant folds its own word list: separate word alternations make the engine
#: check the boundary once more at every offset of the message, and this scan
#: runs on a paste that contains no marker at all — the case that costs the most
#: and returns nothing. The (d) alternatives are bounded, lazy, and start at a
#: literal word, so they cost a bridge scan only where a cue or a noun actually
#: appears.

#: The nouns of (d). One definition, used by both cue alternatives.
_QUOTING_NOUN = (
    r"(?:e-?mails?|memos?|notes?|messages?|comments?|tickets?|checklists?"
    r"|instructions?|voicemails?|transcripts?)"
)
#: An attribution that may stand BEFORE a quoting noun. Third person only.
#: THE GENITIVE BRANCH EXCLUDES CONTRACTIONS, and that exclusion is the whole
#: precision of it (v1.196.0, found in final review). ``\w+['’]s`` was written to
#: mean "a third-person possessive" — "the reviewer's comment", "john's email" —
#: but the mechanism is ANY word ending in 's, and English contracts exactly
#: that way: ``here's``, ``there's``, ``that's``, ``it's``, ``let's``. So
#: "here's the email. convert this to a pdf" read as ATTRIBUTED SPEECH and armed
#: nothing, when v1.195.0 armed ``convert_document`` for it.
#:
#: THE COMMA FORM OF THAT SENTENCE IS A DIFFERENT, STILL-OPEN PROBLEM, and an
#: earlier draft of this comment cited it here as though this fix repaired it.
#: It does not: a comma or a dash is not an imperative position, so "here's the
#: email, convert this to a pdf" arms nothing — and neither does "the file,
#: convert this to a pdf", which has no opener and no quoting noun at all. It is
#: POSITIONAL, applies to every change verb, and IS A REGRESSION AGAINST
#: v1.195.0. Pinned by ``test_the_comma_is_not_an_imperative_position``. Measured over 3,024
#: <opener> <quoting noun> <change verb> frames: 2,016 regressed against the
#: shipped build, on the exact turn shape this wave exists to serve, and the
#: comment here described a mechanism the regex did not implement.
#:
#: HONEST LIMIT: this is a fixed list of contraction openers, not a rule that
#: knows a possessive from a contraction — "the boss's memo" and "the bosses'
#: memo" are both attribution, "somebody's got the file, delete page 2" is not,
#: and nothing here can tell the last one apart. It recovers 1,512 of the 2,016
#: (measured); the rest are pinned in ``test_change_intent_guard_v1196``
#: (``test_the_contraction_list_is_a_LIST_not_a_rule``).
_ATTRIBUTION = (
    r"(?:his|her|their|its"
    # THE INDEFINITE PRONOUNS ARE DELIBERATELY *NOT* HERE (v1.196.0, closing
    # review). The first cut of this list also excluded `one|nobody|somebody|
    # someone|anybody|anyone|everybody|everyone`, on the theory that they open
    # the user's own sentence the way `here's` does. Measured, they do the
    # opposite: "anyone's comment was: delete page 2" and "everyone's email.
    # convert this to a pdf" ARMED a mutator, while the byte-identical
    # "the reviewer's comment was: …" and "john's email. …" stayed suppressed —
    # they are quotations of someone else's instruction, which is exactly what
    # the gate exists to refuse. They accounted for 2,000 of 3,250 recovered
    # frames and every one of those was a false arm. The sentence they were
    # added for ("somebody's got the file, delete page 2") arms nothing either
    # way, because a COMMA is not an imperative position.
    r"|(?!(?:here|there|that|it|let)['’]s)\w+['’]s"
    r"|according|per|from"
    r"|said|says|sent|sends|forwarded|forwards|left|wrote|writes|quoted|quotes"
    r"|attached|attaches|received|receives)"
)
#: A reporting predicate that may stand AFTER a quoting noun, same clause.
_REPORTING = (
    r"(?:says?|said|reads?|read|states?|stated|lists?|listed|mentions?|mentioned"
    r"|ends?|ended|contains?|contained|includes?|included|items?|instructs?"
    r"|attached|arrived|came|from|by)"
)

_ENQUIRY = re.compile(
    r"\b(?:what|why|whether|how|when|where|which|who|whom|whose"
    r"|said|says|wrote|writes|written|asked|asks|told|tells|reads"
    r"|quoted|quotes?|mentioned|mentions|stated|states|explained|explains"
    r"|wonder(?:s|ed|ing)?|suggested|suggests|replied|responded"
    r"|requested|requests|insisted|insists|advised|advises|confirmed|confirms"
    r"|flagged|flags|wants|wanted"
    r"|according)\b"
    # (d) A QUOTING NOUN, but only with a reporting cue beside it.
    r"|\b" + _ATTRIBUTION + r"\b[^.!?\n]{0,30}?\b" + _QUOTING_NOUN + r"\b"
    r"|\b" + _QUOTING_NOUN + r"\b[^.!?\n]{0,25}?\b" + _REPORTING + r"\b"
    # "per the engagement letter: delete page 2" — an authority cited by name.
    r"|\bper\s+(?:the|their|his|her|our|your|my)\b"
    r"|\b(?:(?:do|does|did)\s+(?:i|we|you|they|he|she|it|these|those|there"
    r"|anyone|someone|excel)"
    r"|(?:is|are|was|were|has|have|had|may|might|must|should|shall)\s+"
    r"(?:i|we|you|they|he|she|it|this|that|these|those|there"
    r"|anyone|someone|excel))\b"
    r"|\b(?:can|could|would|will)\s+"
    r"(?:i|we|they|he|she|it|this|that|these|those|there|anyone|someone"
    r"|excel)\b"
    # (b2) THE HYPOTHETICAL POLITE FORM, which is not polite and not a request:
    # "I wonder IF YOU COULD add a column", "she wants to know IF YOU CAN convert
    # this to a pdf". Both are named as live round-4 leaks in the block above,
    # and both survived the first cut of this gate — measured, 16 of the 80
    # coordinator false arms were these two frames and nothing else. ``you`` is
    # REQUIRED here, which is the mirror image of the rule two lines up: after
    # ``if`` the second person makes the clause hypothetical, without it ("can
    # you add a column") it makes it an instruction.
    r"|\bif\s+you\s+(?:can|could|would|will)\b"
    r"|^[ \t]*(?:from|to|cc|bcc|sent|subject|date|reply-to)[ \t]*:"
    r"|-{3,}\s*original\s+message|\bfwd?\s*:|\bre\s*:"
    # ...and the SALUTATION, which is the only marker a pasted email BODY
    # carries once the headers have been stripped off it. A capital letter is
    # required after the greeting, at the start of a line: "Hi Valentino," is
    # correspondence, "hey, delete page 2 and add a column" is the user talking
    # to this app, and the difference is the name. (`hi`/`hey`/`hello` are
    # discourse openers in the \A branch above — that branch is CONTEXT-FREE, so
    # nothing here can take a message-initial instruction away.)
    r"|^[ \t]*(?:hi|hello|hey|dear|good\s+(?:morning|afternoon|evening))"
    r"\b[ \t]+(?-i:[A-Z])",
    re.IGNORECASE | re.MULTILINE,
)

#: CLAUSE-SCOPED negation. NOT the round-4 message-wide scan: this is only ever
#: applied between the start of the current clause and the branch position, and
#: only for the branches that CONTINUE a clause. See :func:`_position_allows`.
_NEGATION = re.compile(r"\b(?:not|never|cannot|neither|nor)\b|n['’]t\b", re.IGNORECASE)

#: A clause ends here. A negation does not reach past one.
_CLAUSE_END = (".", "!", "?", "\n")


def _position_allows(msg: str, start: int, branch: str, cut: int) -> bool:
    """May a POSITIONAL imperative branch matching *branch* at *start* award?

    *cut* is the offset of the first :data:`_ENQUIRY` marker in *msg* (or past
    its end when there is none) — computed once per call by the selector, since
    the same answer serves every rule.

    THREE ANSWERS, AND THE ORDER OF THE TESTS IS THE CONTRACT
    (``tests/test_change_intent_guard_v1196.py::test_position_allows_has_the
    _shape_the_module_describes`` drives this function directly, because every
    other test here reaches it through a sentence and a sentence can pass for
    the wrong reason):

    1. A marker at or before *start* refuses, whatever the branch. The window is
       the whole prefix — see the block above :func:`_imperative` for what that
       costs.
    2. A branch that OPENS a clause (``.``/``!``/``?``/newline) is then allowed
       unconditionally. Nothing before it is in scope, which is what admits
       "Client can't open docx. Convert this to a pdf." — and it means this
       branch NEVER reaches the negation test below, so no sentence of that
       shape can pin the clause boundary. Round 6's module comment claimed it
       did; §2c of the guard test now holds rows that really do.
    3. A branch that CONTINUES a clause (``;``, ``:``, a coordinator) is refused
       when a negation stands earlier IN THAT CLAUSE ONLY.
    """
    if start >= cut:
        return False
    if branch[:1] in ".!?\n":
        return True
    # ';' ':' and the coordinators CONTINUE the clause they sit in, so a
    # negation earlier in that clause scopes over what follows.
    clause = max(msg.rfind(end, 0, start) for end in _CLAUSE_END) + 1
    return _NEGATION.search(msg, clause, start) is None

#: THE FAILURE / HEALTH VOCABULARY (v1.344.0). ONE string, used by the health
#: rule (readers: app_health / run_doctor / pack_status) and by the record
#: question rule (app_search / app_status) so the two cannot drift — the
#: `_XL_NOUNS` lesson. Every alternative is word-bounded and PREDICATIVE on
#: purpose:
#:  * "fail"/"broken" count only when they are said OF something — "why did
#:    that fail", "the pack keeps failing", "something is broken" — and NOT
#:    when they are an ADJECTIVE in front of a record noun ("delete the FAILED
#:    schedule", "retry the failed run"). That sentence is an imperative aimed
#:    at a writer, and arming a health reader beside it would spend a slot and
#:    say the sentence was about the app's health when it was about one row.
#:    The lookahead lists the nouns a failure adjective is attached to in this
#:    app; a noun outside the list ("my schedule failed last night" — "last"
#:    follows) still counts, which is the right reading of that sentence.
#:  * "errors" and "slow" are everyday words in a tax practice ("errors in
#:    column B", "the client is slow to pay"), so each needs an APP-SHAPED
#:    neighbour within the clause: app/daemon/jarvis/tool/pack/provider/model/
#:    loop/chat/reply/log. "what errors has the daemon logged" and "why is the
#:    app slow" fire; "fix the errors in this spreadsheet" does not.
#:  * The connectivity words (unreachable, offline, timed out, not responding,
#:    can't connect, "<provider> is down") are specific enough to stand alone.
#: FALSE ARMS, honestly stated: "what's wrong with this formula" and "healthy"
#: in a sentence about a client's finances arm `app_health`. It is READONLY and
#: cheap; the excel/document rules outscore it where they apply; a reader that
#: answers "everything is fine" is the module's standing cheap over-name.
_APP_NOUN = (
    r"(?:app|daemon|jarvis|tools?|packs?|providers?|models?|loops?|chat|"
    r"replies|reply|responses?|server|endpoint|fleet|ollama|claude|codex|"
    r"background|mcp|startup|boot|system)"
)
#: The slow/hung branch may also take a PRONOUN subject ("why is it so slow",
#: "everything is frozen"); the errors branch may not — "the errors in THIS
#: spreadsheet" is a workbook sentence, and with `this` in the list it armed
#: `app_health` (measured on the first cut).
_SLOW_SUBJECT = r"(?:" + _APP_NOUN + r"|it|this|everything)"
_ATTRIBUTIVE_TARGET = (
    r"(?!\s+(?:[a-z]+\s+)?(?:schedules?|workflows?|runs?|jobs?|tasks?|packs?|"
    r"tools?|sessions?|steps?|attempts?|calls?|turns?|items?|agents?|missions?|"
    r"assignments?|logins?|builds?|tests?|deploys?|rows?|entries|entry)\b)"
)
_FAILURE_WORDS = (
    r"(?:\bfail(?:s|ed|ing|ures?)?\b" + _ATTRIBUTIVE_TARGET
    # "broken" is PREDICATIVE only: after a copula ("something is broken",
    # "the pack's broken") or closing a clause ("is my workflow broken?",
    # "it's all broken again"). "fix the BROKEN link in this doc" is an
    # adjective on a document word, and the noun list above cannot enumerate
    # every noun a broken thing can be — so the shape, not a list, decides.
    + r"|\b(?:is|are|was|were|'s|seems?|looks?|got|gets|appears?|all|still|"
    r"totally|completely)\s+broken\b"
    + r"|\bbroken\b(?=\s*(?:[.!?,;:]|$|again\b|now\b|since\b|after\b|too\b))"
    # v1.463.0, found by asking the running app "Is anything broken in Jarvis
    # right now?": it armed nothing, and the model answered from memory. An
    # indefinite subject ("anything", "something") asks about the state of
    # things whatever words follow, and "problems with the app" names the app.
    + r"|\b(?:anything|something|nothing|everything)\s+(?:else\s+)?broken\b"
    + r"|\b(?:problems?|issues?|trouble)\s+with\s+(?:the\s+|my\s+|this\s+)?"
    + _APP_NOUN + r"\b"
    + r"|\bcrash(?:ed|es|ing)?\b"
    + r"|\b" + _APP_NOUN + r"\b[^.!?]{0,20}\b(?:died|dies|is\s+dead|has\s+died)\b"
    + r"|\b(?:not|isn'?t|aren'?t|wasn'?t|stopped|quit|won'?t|doesn'?t|didn'?t|"
    r"can'?t|cannot|never)\s+(?:even\s+)?(?:work(?:ing|s)?|load(?:ing|s)?|"
    r"run(?:ning|s)?|start(?:ing|s)?|respond(?:ing|s)?|connect(?:ing|s)?|"
    r"answer(?:ing|s)?|open(?:ing|s)?|reply(?:ing)?|replies)\b"
    + r"|\bwent\s+wrong\b|\bwhat(?:'s|\s+is|s)\s+wrong\b|\bwrong\s+with\b"
    + r"|\b(?:unreachable|offline|timed?\s*out|not\s+responding|unresponsive|"
    r"disconnected)\b|\bcan(?:no|')t\s+(?:connect|reach)\b"
    + r"|\b" + _APP_NOUN + r"\b[^.!?]{0,20}\b(?:is|went|seems|looks|are)\s+"
    r"(?:all\s+|still\s+)?down\b"
    + r"|\bhealthy\b|\bhealth\s+(?:check|status)\b|\b(?:app|system)\s+health\b"
    + r"|\b(?:is|are)\s+everything\s+(?:ok|okay|fine|alright|working|running)\b"
    + r"|\b" + _SLOW_SUBJECT + r"\b[^.!?]{0,20}\b(?:so\s+|very\s+|really\s+)?"
    r"(?:slow|sluggish|laggy|lagging|hanging|hangs|hung|stuck|frozen|"
    r"freezing|freezes)\b"
    + r"|\berrors?\b[^.!?]{0,40}\b" + _APP_NOUN + r"\b"
    + r"|\b" + _APP_NOUN + r"\b[^.!?]{0,40}\berrors?\b"
    + r"|\b(?:error|failure|crash)\s+logs?\b|\blogged\b[^.!?]{0,20}"
    r"\b(?:errors?|failures?|warnings?)\b"
    + r"|\b(?:errors?|failures?|warnings?)\b[^.!?]{0,30}\blogged\b"
    + r")"
)
_FAILURE_RX = re.compile(_FAILURE_WORDS, re.IGNORECASE)

#: A TOOL PACK, named. "pack" alone is "pack up my things", so the word needs
#: a pack-shaped neighbour: "mcp", "tool pack", "the github pack", "the pack
#: keeps failing", "which packs are loaded".
_PACK_RX = re.compile(
    r"\bmcp\b|\b(?:tool|mcp|server)\s+packs?\b"
    r"|\b(?:the|my|this|that|our|which|every|each)\s+[\w.-]+\s+packs?\b"
    r"|\bpacks?\s+(?:is|isn'?t|was|are|were|keeps?|kept|won'?t|does|doesn'?t|"
    r"didn'?t|not|failed|failing|crashed|died|broke|stopped|named|called|that|"
    r"which|status)\b",
    re.IGNORECASE,
)

#: The user's own records, for the question "what went wrong with my <record>"
#: — answered by the READERS over those rows (`app_search` / `app_status`),
#: never by the record writers (`settings.records.record_tools_for` holds the
#: matching guard on its side: a question is not consent to a writer).
_RECORD_NOUN = (
    r"\b(?:schedules?|scheduled|workflows?|goals?|reflex(?:es)?|rules?|"
    r"webhooks?|sentinels?|watchers?|agents?|missions?|assignments?|runs?|"
    r"jobs?|sessions?|nightly|weekly|daily|cron)\b"
)

#: The web-research rule's weights — one object, so the rule loop can tell
#: the web rule by IDENTITY (v1.354.0, G39: :func:`_web_signal_is_an_app`).
_WEB_WEIGHTS: dict[str, int] = {"web_search": 8, "web_fetch": 3}

#: v1.420.0 (C6.1, the re-audit's "what apps can you work with?", "what are
#: missions", "what is build for" → nothing armed): a question ABOUT one of
#: Iron Jarvis's own features, answered by the Guide. Every alternative is
#: either about "you" (the one asked) or a feature word only this app has,
#: and the everyday senses are kept out by where the sentence ENDS: the
#: words may be followed only by the end of the sentence, "here", "for" or
#: "in Jarvis" / "in this app" ("what are missions in the Bible", "what is
#: the build for the release", "what does the code view do in Dreamweaver",
#: "what apps can you use to edit photos" are not these).
_FEATURE_END = r"(?=\s*(?:[?!]|\.(?!\w)|\Z))"  # never "build.gradle" (v1.420.0 review)
_FEATURE_HERE = r"(?:\s+(?:here|in\s+(?:iron\s*)?jarvis|in\s+this\s+app))?"
#: v1.455.0 (readiness Wave G, item 23): "How do I make a rule?", "how can I
#: add a watcher?", "how do I set up a model server?" — one of Iron Jarvis's
#: own things, the question ending right there (or "here"). Its own string so
#: :func:`_guide_fires` can read it inside a how-do-I sentence too.
_FEATURE_HOWTO = (
    r"how\s+(?:do|can|could|should)\s+i\s+(?:make|create|add|set\s+up|start|use|turn\s+on|find|open)\s+"
    r"(?:a|an|the|my)\s+(?:new\s+)?(?:rule|watcher|folder\s+watcher|model\s+server|night\s+task|objective"
    r"|local[\s-]+only\s+chat)s?" + _FEATURE_HERE + _FEATURE_END
)
_FEATURE_HOWTO_RX = re.compile(_FEATURE_HOWTO, re.IGNORECASE)
_FEATURE_QUESTION = (
    # "what apps can you work with?", "which services do you connect to?",
    # "what can you connect to?", "what apps do you support?"
    r"(?:what|which)\s+(?:other\s+|kinds?\s+of\s+|sorts?\s+of\s+)?"
    r"(?:apps?|applications?|services?|integrations?|programs?|accounts?|tools?|software)\s+"
    r"(?:can|could|do|does|will)\s+(?:you|(?:iron\s*)?jarvis)\s+(?:(?:work|connect|integrate|talk|link|sync|hook\s+up)"
    r"\s+(?:with|to|into)|support|access|reach|use)" + _FEATURE_HERE + _FEATURE_END
    + r"|what\s+(?:else\s+)?(?:can|could)\s+(?:you|(?:iron\s*)?jarvis)\s+(?:connect|integrate|link|sync|hook\s+up)"
    r"\s+(?:to|with|into)" + _FEATURE_HERE + _FEATURE_END
    # "what are missions", "what are missions for", "what's a mission here"
    + r"|what(?:\s+(?:are|is)|['’](?:s|re))\s+(?:the\s+)?missions(?:\s+for)?" + _FEATURE_HERE
    + _FEATURE_END
    + r"|what(?:\s+is|['’]s)\s+an?\s+mission\s+(?:here|in\s+(?:iron\s*)?jarvis|in\s+this\s+app)"
    + _FEATURE_END
    # "what is build for", "what does Build do", "what is the Build page",
    # "what is Build?" — "Build" capitalised, or bare with no article, or
    # with its page word; never "what is the build for the release".
    + r"|what(?:\s+(?:is|does)|['’]s)\s+(?:(?:the\s+)?build\s+(?:module|page|view|tab|section)"
    r"|(?:the\s+)?(?-i:Build)|build)(?:\s+(?:for|do|used\s+for))?" + _FEATURE_HERE
    + _FEATURE_END
    # "what does the Code view do", "what is Chat › Code", "what is Build › Code for"
    + r"|what(?:\s+(?:is|does|are)|['’]s)\s+(?:the\s+)?(?:code\s+view|(?:chat|build)\s*›\s*code)"
    r"(?:\s+(?:for|do|used\s+for))?" + _FEATURE_HERE + _FEATURE_END
    # v1.455.0 (readiness Wave G, item 23): the pages renamed in v1.452.0 —
    # "What are Watchers for?", "What is the Rules page?", "What does Model
    # servers do?", "What is What agents made?" — by their capitalised page
    # name, or with a page word ("the rules page"); never "what are the rules?"
    # nor "what are the rules of the game?".
    + r"|what(?:\s+(?:is|are|does|do)|['’](?:s|re))\s+(?:the\s+)?"
    r"(?:(?:rules|watchers|model\s+servers|what\s+agents\s+made|night\s+shift|try\s+on|local\s+only)"
    r"\s+(?:page|module|view|tab|section|list|switch|chip)"
    r"|(?-i:Rules|Watchers|Model\s+servers|Model\s+Servers|What\s+agents\s+made|Night\s+shift|Night\s+Shift"
    r"|Try\s+on|Try\s+On|Local\s+only|Local\s+Only))"
    r"(?:\s+(?:for|do|used\s+for|about))?" + _FEATURE_HERE + _FEATURE_END
    + r"|" + _FEATURE_HOWTO
    # v1.448.0 (Wave A "chat configures everything", A1): "Can you work with
    # QuickBooks Online?", "do you connect to Xero?", "could you use Excel?"
    # — a capability asked about a NAMED product (capitalised, up to four
    # words), the sentence ending there. Never "can you work with me on
    # this" (no product name) nor "can you use the QuickBooks data in this
    # sheet" (a task, the sentence goes on).
    + r"|(?:can|could|do|does|will|would)\s+(?:you|(?:iron\s*)?jarvis)\s+(?:(?:work|integrate|sync)\s+with"
    r"|connect\s+(?:to|with)|talk\s+to|hook\s+(?:up\s+)?(?:to|with)|read\s+from|pull\s+from|post\s+to|support"
    r"|use|access|read|handle|open)\s+(?:(?:my|our|the)\s+)?(?-i:[A-Z][\w.&'’-]*(?:\s+[A-Z0-9][\w.&'’-]*){0,3})"
    r"(?:\s+(?:files?|data|accounts?|workspaces?|too|as\s+well|directly))?" + _FEATURE_HERE + _FEATURE_END
)

#: THE GUIDE RULE (v1.224.0; v1.353.0 G38; v1.360.0 lane 10B) — its pattern
#: and its weights, one object each so the rule loop can tell the rule by
#: IDENTITY (:func:`_guide_fires`). See the rule's note in ``_RULES``.
_GUIDE_RX = re.compile(
    r"\b(?:iron\s*jarvis|this\s+app|the\s+app|the\s+dashboard|"
    r"which\s+page|what\s+page|where\s+in\s+the\s+app|"
    r"what\s+(?:else\s+)?(?:can|could)\s+you\s+(?:do(?!\s+(?:about|to)\b)|help(?:\s+me)?\s+with)|"
    r"what\s+are\s+you\s+able\s+to\s+do|"
    r"what\s+are\s+your\s+(?:capabilities|abilities|features)|"
    r"(?P<guide_howdo>how\s+do\s+i\s+(?:use|set|find|open|turn|enable|disable|change|configure|"
    r"connect|schedule|chat|text|add|install|pair|send|automate))|"
    r"can\s+(?:i|you)\b[^.!?\n]{0,60}?\b(?:(?:from|on)\s+my\s+(?:phone|browser)|on\s+a\s+schedule)|"
    r"do\s+i\s+have\s+(?:a|an|any)\s+(?:project|workflow|schedule|reflex|goal|skill|agent)|"
    r"where\s+(?:is|are)\s+my\s+(?:project|workflow|schedule|reflex|goal|skill|agent)s?|"
    # v1.420.0 (C6.1): a FEATURE QUESTION about Iron Jarvis — see
    # :data:`_FEATURE_QUESTION`. Each alternative ends the sentence (or says
    # "here" / "in Jarvis"), so "what are missions in the Bible" stays out.
    r"(?P<guide_feature>" + _FEATURE_QUESTION + r"))\b",
    re.IGNORECASE,
)
_GUIDE_WEIGHTS: dict[str, int] = {"guide_search": 6, "app_search": 5, "app_status": 3}

#: v1.360.0 (lane 10B, G38): a how-do-I question is about IRON JARVIS when it
#: names the app or asks the app itself — "Jarvis", "here", "this app", "the
#: dashboard", or "you" as the one being asked ("chat with you", "text you",
#: "send you a file", "your settings")...
_ABOUT_JARVIS_STRONG_RX = re.compile(
    r"\b(?:iron\s*)?jarvis\b|\bhere\b|\bthis\s+(?:app|chat)\b|\bthe\s+(?:app|dashboard)\b"
    r"|\b(?:with|to|for|from)\s+you\b"
    r"|\b(?:text|send|ask|teach|give|show|tell|let|get|make|use|connect|call|message|email"
    r"|remind|train|pair|link|talk\s+to|reach)\s+you\b"
    r"|\byour\s+(?:own\s+)?(?:settings|memory|tools|skills|features|handbook|help|abilities"
    r"|capabilities|voice|name|models?|agents?)\b"
    # ...or a feature only Iron Jarvis has (the Handbook / Everything words
    # nothing else uses).
    r"|\bcomputer\s+use\b|\bbuild\s+panes?\b|\btool\s+packs?\b|\breflex(?:es)?\b|\bsentinels?\b"
    r"|\bautonomy\b|\blocal[\s-]+only\b|\bphone\s+chat\b|\bread[\s-]+aloud\b|\bthe\s+directory\b"
    r"|\bthe\s+handbook\b|\beverything\s+page\b|\bmodel\s+server\b|\bdefault\s+model\b"
    r"|\bknowledge\s+graph\b|\btime\s+travel\b|\bmissions?\b|\bemergency\s+stop\b"
    # v1.361.0 (lane 11B, the final hunt's regression 5): Handbook features
    # the first cut left out — each armed the Guide up to v1.359.0 ("how do
    # I add a rest hookup", "how do I open the status page", "how do I
    # connect my dgx spark", "how do I use the bell", "how do I connect my
    # claude subscription"). "a status page for my website", "the spark
    # plug" and "the bell on my bike" are not these.
    r"|\brest\s+hookups?\b|\bthe\s+status\s+page\b|\bdgx\s+sparks?\b"
    r"|\b(?:my|the|our)\s+sparks?\b(?!\s+(?:plugs?|clusters?|jobs?|sessions?|shell|sql|streaming"
    r"|dataframes?|context|of|in|on|between)\b)"
    r"|\breadable\s+folders?\b|\bcreative\s+gallery\b"
    r"|\bthe\s+(?:notification\s+)?bell\b(?!\s+(?:on|of|in|at|for|to|tower|pepper|curve|jar)\b)"
    r"|\b(?:connect|use|link|add|set\s*up|setup|sign\s+in\s+(?:to|with)|log\s+in\s+(?:to|with))\s+"
    r"(?:my\s+|a\s+|the\s+)?(?:claude|chatgpt|codex|openai)\s+(?:subscriptions?|plans?|accounts?)\b"
    # ...and "you" / "your" as the one asked, in words the first cut missed
    # ("how do I change your personality", "a folder you can read").
    r"|\byour\s+(?:personality|persona|instructions|behaviou?r)\b"
    # v1.420.0 (C6.1): "how do I use Build", "how do I open the Code view",
    # "how do I start a session in Chat › Code" — Build capitalised as the
    # thing used or opened (never "Build a …" or "build tools"), a bare
    # lower-case "use build" ending the sentence, the Code view, the "›"
    # places.
    r"|\b(?:use|open|find|get\s+to|start|try)\s+(?:the\s+)?(?-i:Build)\b"
    r"(?!\s+(?:a|an|the|my|our|tools?|systems?|scripts?|files?|steps?|process|servers?)\b)"
    r"|\buse\s+build(?=\s*(?:[?.!]|\Z))|\bcode\s+view\b|\b(?:chat|build)\s*›\s*code\b"
    r"|\byou\s+(?:can|could|will)\s+(?:read|see|reach|use|access|open)\b",
    re.IGNORECASE,
)
#: ...or a feature word of the Handbook / Everything list that other
#: programs also use ("a workflow", "a schedule", "the add-on", "a tool") —
#: counted only when the sentence does not put it inside another product
#: ("schedule a task in Windows", "automate Excel with Python").
_ABOUT_JARVIS_FEATURE_RX = re.compile(
    r"\bworkflows?\b|\bwebhooks?\b|\bagents?\b|\bskills?\b|\btools?\b|\badd-?ons?\b"
    r"|\bextensions?\b|\bautomat(?:e|es|ed|ing|ion|ions)\b|\bschedules\b"
    r"|\b(?:a|the|my|this|that|its|new)\s+schedule\b"
    # v1.360.0 fix round (lane 10B): a word or two may sit between the
    # article and the appointment ("schedule a dentist appointment").
    r"|\bschedul(?:e|ing)\b(?!\s+(?:a|an|the|my|our)\s+(?:[a-z'-]+\s+){0,2}(?:meeting|call"
    r"|appointment|interview|zoom|teams|doctor|visit|tweet|post|email|e-mail|message|text"
    r"|haircut|consultation|lesson|class|exam|massage|delivery|pickup|inspection))"
    r"|\bpair(?:ing)?\s+(?:my\s+|the\s+|a\s+)?browser\b|\btelegram\b|\bdictation\b"
    r"|\bapprovals?\b|\bundo\b|\bmemory\s+bases?\b|\bpersonas?\b|\bartifacts?\b"
    # v1.360.0 review (lane 10B): the Everything list's PAGES and the
    # settings a first week asks about armed the Guide from v1.224.0 to
    # v1.359.0 and must keep doing so. The words here have no everyday sense
    # ("how do I add an api key", "how do I add an MCP server", "how do I
    # install ollama"); the page words that DO ("settings", "a project", "the
    # model", "a template") are read by _PAGE_OBJECT_RX below.
    r"|\bapi[\s-]*keys?\b|\b(?:openai|anthropic|gemini|grok|xai|deepseek|groq|openrouter"
    r"|mistral|pixio|elevenlabs)\s+(?:api\s+)?keys?\b|\bmcp\b|\b(?:tool|mcp)\s+packs?\b"
    r"|\b(?:ai|model|default|cloud|local)\s+providers?\b"
    r"|\b(?:dark|light)\s+mode\b|\bbuild\s+(?:mode|page|tab)\b|\bollama\b|\blm\s*studio\b"
    r"|\bllama\.?cpp\b"
    r"|\b(?:use|enable|disable|turn\s+(?:on|off))\s+(?:the\s+)?voice\b|\bvoice\s+(?:mode"
    r"|input|chat|replies|commands?)\b|\bknowledge\s+base\b"
    r"|\busage\s+page\b|\bfile\s+search\b|\bself[\s-]development\b"
    r"|\bsession\s+board\b|\bconnections\s+page\b"
    # v1.361.0 (lane 11B, the final hunt's regression 5): phone chat, another
    # computer running Jarvis, the model providers and the Browser page —
    # "how do I connect my phone", "how do I chat from my phone", "how do I
    # add another computer", "how do I add a provider", "how do I connect
    # openai", "how do I use the browser". Not "connect my phone to my car",
    # "connect another computer to my wifi" or "change my internet
    # provider".
    r"|\b(?:connect|pair|link|add|set\s*up|setup|hook\s+up)\s+(?:my|a|the)\s+phone\b"
    r"(?!\s+(?:to|with|and)\b)"
    r"|\b(?:chat|talk)\s+(?:from|on|with|using)\s+my\s+phone\b"
    r"|\b(?:another|a\s+second|my\s+other|my\s+second)\s+(?:computer|pc|machine|laptop)\b"
    r"(?!\s+(?:to|with|on)\s+(?:my|the|a|our)\s+"
    r"(?:wi-?fi|network|router|printer|monitors?|tv|internet|hotspot|domain)\b)"
    r"|\b(?:add|change|switch|set\s*up|setup|connect|configure|remove|pick|choose)\s+"
    r"(?:(?:a|an|the|my|another|new|default|different)\s+){0,2}(?:(?:model|ai|llm)\s+)?providers?\b"
    r"(?!\s+(?:to|for|in|on)\s+(?:my|our|the)\s+(?:insurance|health|network|plan|policy)\b)"
    r"|\b(?:connect|add|link|set\s*up|setup|sign\s+in\s+(?:to|with)|log\s+in\s+(?:to|with))\s+"
    r"(?:my\s+)?(?:openai|anthropic|claude|chatgpt|gemini|grok|deepseek|groq|openrouter|mistral)\b"
    r"|\buse\s+the\s+browser\s*(?:\Z|[?.!])"
    r"|\b(?:files?|documents?|docs|pdfs?|images?|photos?|pictures?)\s+(?:to|into)\s+"
    r"(?:a|the|this|my)\s+chat\b",
    re.IGNORECASE,
)
#: v1.360.0 fix round (lane 10B, G38): a page or setting word that ALSO has
#: an everyday sense counts only as the thing the how-do-I verb acts on —
#: nothing but an article or a plain adjective between them ("how do I
#: change the default model", "how do I find my old sessions") — and with
#: nothing after it but the end, a page word ("the settings page"), a short
#: relative clause ("the model you use") or a phrase about another page or a
#: model ("change the model to claude", "add a memory to a project"). The
#: review's first cut matched these words anywhere, so "how do I find a
#: project manager", "use a resume template", "change the settings on my
#: tv", "send updates to my clients" and "find the theme of a poem" asked
#: the Guide.
_PAGE_WORDS = (
    r"(?:settings|setting|projects?|goal|sessions?|templates?|secrets?|packs?|chats?|models?"
    r"|themes?|palettes?|terminals?|panes?|fleet|memory|memories|notifications?|updates?"
    r"|usage"
    # v1.361.0 (lane 11B, the final hunt's regression 5): backups and past
    # conversations ("how do I set up a backup", "how do I find a past
    # conversation") — as the verb's own object only, like the rest.
    r"|backups?|conversations?)"
)
#: The singular words whose bare form is mostly the everyday thing ("add
#: memory" to a laptop, "set a goal", "a setting" on a camera) — an article
#: is required before them.
_PAGE_NEEDS_ARTICLE = frozenset({"memory", "goal", "setting"})
_PAGE_ARTICLE = (
    r"(?:a|an|the|my|our|your|this|that|these|those|its|new|old|another|all|other|every|some"
    r"|any|default|local|ai|cloud|current|different|dark|light|chat|saved|past|open"
    r"|which|where|what)"
)
_PAGE_OBJECT_RX = re.compile(
    r"\bhow\s+do\s+i\s+(?:use|set\s*up|setup|set|find|open|turn|enable|disable|change"
    r"|configure|connect|schedule|chat|text|add|install|pair|send|automate)"
    r"(?:\s+(?:on|off|up|out))?"
    r"(?P<dets>(?:\s+" + _PAGE_ARTICLE + r"){0,3})"
    r"\s+(?P<word>" + _PAGE_WORDS + r")\b(?P<tail>[^.!?\n]{0,120})",
    re.IGNORECASE,
)
#: Another page, a model or a place in this app — what may follow the page
#: word in a phrase ("to claude", "to a project", "to dark").
_PAGE_THING = (
    r"(?:" + _PAGE_WORDS + r"|claude|gpt[\w.-]*|openai|anthropic|gemini|grok|xai|deepseek"
    r"|llama|qwen|mistral|ollama|openrouter|groq|sonnet|opus|haiku|codex|local|cloud|dark"
    r"|light|default|jarvis|agents?|workflows?|skills?|tools?)\b"
)
_PAGE_TAIL_OK_RX = re.compile(
    r"\A(?:\s*(?:\Z|[?,;:])"
    r"|\s+(?:page|tab|screen|menu|panel|button|list|history|folder|view|options?|settings?"
    r"|answers|replies|runs|i|you|it|jarvis)\b"
    r"|\s+(?:off|on|up|back|again|please|now|here|is|are)\s*(?:\Z|[?,;:])"
    # "... and change the theme": a second step in the app.
    r"|\s+(?:and|or|then)\s+(?:use|set|find|open|turn|enable|disable|change|configure"
    r"|connect|add|install|pair|switch|pick|choose)\b"
    r"|\s+(?:to|for|in|on|into|from|with|of|and|or|then|between)\s+"
    r"(?:(?:" + _PAGE_ARTICLE + r"|each)\s+){0,2}" + _PAGE_THING + r")",
    re.IGNORECASE,
)


def _page_word_is_the_object(sentence: str) -> bool:
    """Does a how-do-I verb act on a page / setting word of Iron Jarvis
    (:data:`_PAGE_OBJECT_RX`, :data:`_PAGE_TAIL_OK_RX`)? Pure."""
    for m in _PAGE_OBJECT_RX.finditer(sentence):
        word = m.group("word").lower()
        if word in _PAGE_NEEDS_ARTICLE and not m.group("dets").strip():
            continue
        if _PAGE_TAIL_OK_RX.match(m.group("tail")):
            return True
    return False
#: The sentence puts the feature word inside another product.
_ELSEWHERE_RX = re.compile(
    r"\b(?:in|on|with|using|into|for)\s+(?:the\s+|my\s+)?(?:windows|mac(?:os)?|linux|ubuntu"
    r"|iphone|ipad|ios|android|chrome|edge|firefox|safari|excel|word|outlook|teams|zoom|python"
    r"|vba|javascript|node(?:\.?js)?|npm|git|docker|vs\s*code|visual\s+studio|wordpress"
    r"|shopify|quickbooks|zapier|ifttt|power\s+automate|selenium|jira|trello|asana|salesforce"
    r"|hubspot|discord|minecraft|photoshop|premiere|blender|unity|unreal"
    # v1.360.0 review: machine-learning libraries ("train a model in pytorch").
    r"|pytorch|tensorflow|keras|sklearn|scikit-learn|hugging\s*face)\b",
    re.IGNORECASE,
)
#: A catalog app beside a connect verb ("how do I connect gmail") — setting
#: an app up is done in Iron Jarvis.
_HOWDO_CONNECT_RX = re.compile(
    r"\bhow\s+do\s+i\s+(?:connect|add|install|set\s*up|setup|link|pair|enable|turn\s+on"
    r"|hook\s+up|sign\s+in\s+to|log\s+in\s+to)\b",
    re.IGNORECASE,
)


def _sentence_around(msg: str, start: int, end: int) -> str:
    """The sentence ``msg[start:end]`` sits in (bounded to 240 characters
    each way). Pure."""
    head = msg[max(0, start - 240):start]
    cut = max((head.rfind(c) for c in ".!?\n"), default=-1)
    tail = msg[end:end + 240]
    stops = [i for i in (tail.find(c) for c in ".!?\n") if i >= 0]
    return head[cut + 1:] + msg[start:end] + (tail[: min(stops)] if stops else tail)


def _how_to_is_about_jarvis(sentence: str) -> bool:
    """Is this how-do-I sentence about IRON JARVIS (v1.360.0, lane 10B,
    G38)? Its name, "here", "this app", "you" as the one asked, a feature
    only it has — or a shared feature word not put inside another product,
    or a catalog app beside a connect verb. "how do I connect my printer to
    wifi", "how do I send a wire transfer", "how do I install node" are
    none of these. Never raises (a fault reads as not about the app: the
    lookups are a nicety, never the answer)."""
    try:
        if _ABOUT_JARVIS_STRONG_RX.search(sentence):
            return True
        if (
            _ABOUT_JARVIS_FEATURE_RX.search(sentence) or _page_word_is_the_object(sentence)
        ) and not _ELSEWHERE_RX.search(sentence):
            return True
        if _HOWDO_CONNECT_RX.search(sentence):
            from ..connectors.app_names import apps_named, clis_named

            # v1.360.0 review: Claude Code / Codex are connected here too
            # ("how do I connect claude code").
            return bool(apps_named(sentence) or clis_named(sentence))
        return False
    except Exception:  # noqa: BLE001
        return False


#: v1.361.0 (lane 11B, the final hunt's regression 5): the app named
#: ANYWHERE in the message — "Hi Jarvis! How do I connect my phone?", "I'm
#: new to Jarvis. How do I set it up?" put the name in another sentence.
_NAMES_JARVIS_RX = re.compile(r"\b(?:iron\s*)?jarvis\b|\bthis\s+app\b", re.IGNORECASE)


def _guide_fires(msg: str) -> bool:
    """Does the Guide rule award on *msg* (v1.360.0, lane 10B)? Every branch
    as before, except the how-do-I one, which counts only in a sentence about
    Iron Jarvis (:func:`_how_to_is_about_jarvis`) — or (v1.361.0, lane 11B)
    in a message that names the app in another sentence ("I'm new to
    Jarvis. How do I set it up?"), unless the how-to puts its thing inside
    another product ("Hey Jarvis. How do I turn off autocorrect on my
    iPhone?"). Bounded: at most twelve matches are read.
    Never raises (a fault awards, the older reading)."""
    try:
        named = None
        for i, m in enumerate(_GUIDE_RX.finditer(msg)):
            if i >= 12:
                return False
            if m.group("guide_howdo") is None:
                return True
            sentence = _sentence_around(msg, m.start(), m.end())
            if _how_to_is_about_jarvis(sentence) or _FEATURE_HOWTO_RX.search(sentence):
                return True
            if named is None:
                named = _NAMES_JARVIS_RX.search(msg[:4000]) is not None
            if named and not _ELSEWHERE_RX.search(sentence):
                return True
        return False
    except Exception:  # noqa: BLE001
        return True

#: v1.420.0 review: "latest" right before a MAIL word ("reply to the latest
#: email", "proofread my latest email below", "the latest email about the
#: invoice said ...") names a message, never a web search; "search the web for
#: the latest emails from Apple" keeps its "search" and its "web".
_LATEST_WEB = r"latest(?!\s+(?:e-?mails?|mail|inbox|messages?)\b)"

#: The web rule's words minus the bare search verbs ("search", "look up",
#: "browse") and with "google" only as itself (never "Google Drive"/"Google
#: Maps", which are apps). When a message names a catalog app, only one of
#: these still makes it a web search (v1.354.0, G39).
_STRONG_WEB_RX = re.compile(
    r"\b(?:google|research|online|internet|web(?:sites?)?|" + _LATEST_WEB + r"|news|headlines?|"
    r"up.to.date|weather|price of|stock|release date|who won|trending)\b",
    re.IGNORECASE,
)

#: The bare search verbs the web rule counts. One is set aside only when it
#: is AIMED at a named app (v1.354.0 review): the app's words follow it in
#: the same clause, within :data:`_VERB_REACH` characters.
_BARE_WEB_VERB_RX = re.compile(r"\b(?:search|look\s?up|browse)\b", re.IGNORECASE)
#: What ends a search verb's reach toward an app: a clause break.
_CLAUSE_BREAK_RX = re.compile(r"[.;:!?,\n]|\b(?:and|then|but|also)\b", re.IGNORECASE)
_VERB_REACH = 40

#: v1.358.0 (the re-audit's confirmed regression): v1.354.0 set the web
#: aside for ANY search verb aimed at an app's name, so "look up the Stripe
#: API docs for refunds", "search for Notion templates for a CRM" and "look
#: up Google Maps API pricing" armed nothing — research ABOUT an app, which
#: only the web can answer. A search verb now hands the search to the app
#: only when the request is about the user's OWN data in it:
#:
#: * a possessive right before the app ("search MY Google Drive", "in OUR
#:   Slack") or an app word that is itself the user's ("my inbox", "my
#:   calendar") — whether or not the app is connected: the web cannot reach
#:   what is inside the user's own app, and a not-connected one is offered
#:   to connect instead (G39's Drive acceptance, kept);
#: * the app as the verb's own object or place ("search GitHub for …",
#:   "look up the invoice IN Stripe") — ONLY when the app is CONNECTED
#:   (*apps_on*) and the app's own public things do not follow its name
#:   ("the Stripe API docs", "Notion templates", "the Dropbox desktop app",
#:   "Google Maps API pricing"): with it not connected that sentence may well
#:   be a question about the app's public side, so the web stays and the app
#:   is offered too.
#:
#: And never after "how to …" / "what is …" (a question about the app).
_ABOUT_THE_APP_RX = re.compile(
    r"\b(?:how\s+(?:to|do|does|can|should)|what\s+(?:is|are|does))\b", re.IGNORECASE
)
#: The app's public things, right after its name (at most two words between,
#: never a connector word — "my Drive FOR the API notes" is not research).
_RESEARCH_AFTER_APP_RX = re.compile(
    r"\A(?:['’]s)?\s+"
    r"(?:(?!(?:for|in|to|from|about|with|on|of|that|which|and|or|by|at|my|our|the)\b)"
    r"[\w.-]+\s+){0,2}?"
    r"(?:apis?|docs?|documentation|pricing|prices?|plans?|tiers?|templates?|"
    r"tutorials?|guides?|courses?|downloads?|desktop|mobile|app|apps|alternatives?|"
    r"competitors?|reviews?|features?|changelog|release\s+notes|status\s+page|sdks?|"
    r"integrations?|support|help\s+center|blog|careers|stock|vs\.?|versus)\b",
    re.IGNORECASE,
)
#: The user's own: a possessive right before the app's words.
_OWN_BEFORE_APP_RX = re.compile(r"\b(?:my|our)\s+\Z", re.IGNORECASE)
#: An app word that IS the user's own ("my inbox", "the mailbox", "my calendar").
_OWN_APP_WORDS_RX = re.compile(r"\A(?:my|our|the)\b", re.IGNORECASE)
#: The app as the verb's own object or place: nothing but "the"/"in the"
#: between the verb and the app, or "… in|from|on <app>" closing the gap.
_INTO_THE_APP_RX = re.compile(
    r"(?:\A\s*(?:(?:through|in|inside|within)\s+)?(?:the\s+)?"
    r"|\b(?:in|inside|within|from|on|through|across)\s+(?:the\s+)?)\Z",
    re.IGNORECASE,
)


def _searches_in_the_app(
    msg: str, verb_end: int, cid: str, start: int, end: int, apps_on: "frozenset[str]"
) -> bool:
    """Is the search verb ending at *verb_end* aimed INTO the app named at
    ``msg[start:end]`` (the user's own data in it), rather than ABOUT it?
    See the note above :data:`_ABOUT_THE_APP_RX`. Pure."""
    if start < verb_end or start - verb_end > _VERB_REACH:
        return False
    between = msg[verb_end:start]
    if _CLAUSE_BREAK_RX.search(between) is not None:
        return False
    if _ABOUT_THE_APP_RX.search(between) is not None:
        return False
    # The user's own ("my Notion templates" are theirs, not Notion's).
    if _OWN_APP_WORDS_RX.match(msg[start:end]) or _OWN_BEFORE_APP_RX.search(between):
        return True
    if cid not in apps_on:
        return False
    if _RESEARCH_AFTER_APP_RX.match(msg[end:end + 120]) is not None:
        return False
    return _INTO_THE_APP_RX.search(between) is not None


def _web_signal_is_an_app(msg: str, apps_on: "frozenset[str] | set[str] | tuple[str, ...]" = ()) -> bool:
    """True when the web rule fired ONLY because of a catalog app's name
    (v1.354.0, G39): "search my Google Drive for the lease" is a search IN
    Drive, not a web search — its "search" is aimed at the app and its
    "Google" is part of the app's name. With the app's words blanked out, no
    strong web word is left, and every bare search verb is aimed INTO a
    named app in its own clause (:func:`_searches_in_the_app` — v1.358.0:
    the user's own data in it, never research about it; *apps_on* are the
    named apps that are connected). "search the web and my Notion" keeps
    "web"; "the latest news on GitHub" keeps "latest"; "search for flights
    to Paris and save them to my Notion" keeps its search (the verb's clause
    names no app — the v1.354.0 review's regression case); "look up the
    Stripe API docs" keeps its search (research about Stripe).
    Never raises (a fault keeps today's behaviour: the rule fires)."""
    try:
        from ..connectors.app_names import app_name_hits

        hits = app_name_hits(msg)
        if not hits:
            return False
        on = frozenset(apps_on or ())
        chars = list(msg)
        for _cid, start, end in hits:
            for i in range(start, min(end, len(chars))):
                chars[i] = " "
        blanked = "".join(chars)
        if _STRONG_WEB_RX.search(blanked) is not None:
            return False
        # A verb inside an app's own name ("Brave Search") was blanked above.
        for verb in _BARE_WEB_VERB_RX.finditer(blanked):
            if not any(
                _searches_in_the_app(msg, verb.end(), cid, start, end, on)
                for cid, start, end in hits
            ):
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


# Signal rules: (regex, {tool: weight}). Scores accumulate across rules; the
#: v1.463.0: a QUESTION about a published figure for a named year or for "now".
#: Three conditions, each read once from the start of the message (so the
#: whole pattern is linear, and only the first 4,000 characters are read):
#:  1. nothing says the figure is the user's OWN (my/our/we, a client, an
#:     invoice, an attached or open file): that is their data, not the web's;
#:  2. it is a question (a question word first, or a "?" anywhere), or it
#:     opens by asking for it ("find me", "tell me", "look up": v1.490.3);
#:  3. a figure noun sits in one clause with a year, or right after a word
#:     for "now".
_PF_FIGURE = (
    r"(?:rates?|limits?|thresholds?|deadlines?|due\s+dates?|brackets?|"
    r"deductions?|exemptions?|caps?|wage\s+base|minimum\s+wage|phase.?outs?|"
    r"per\s+diem|allowances?|penalt(?:y|ies))"
)
_PF_YEAR = r"(?:20[2-4]\d|this\s+year(?:'s)?|next\s+year(?:'s)?)"
_PF_NOW = r"(?:current(?:ly)?|today'?s|right\s+now|as\s+of\s+today|at\s+the\s+moment)"
_PF_OWN = (
    r"(?:my|our|we|us|clients?(?:'s)?|invoices?|engagements?|projects?|"
    r"attached|attachment|spreadsheet|workbook|worksheet|"
    r"(?:this|the)\s+(?:file|document|doc|sheet|pdf|report|contract|lease|chat))"
)
_PUBLISHED_FIGURE_RX = re.compile(
    r"\A(?![\s\S]{0,4000}?\b" + _PF_OWN + r"\b)"
    r"(?=\s*(?:what|when|how\s+much|how\s+many|which|who|is|are|does|did|has|will)\b"
    # v1.490.3: or it is ASKED FOR ("Find me the current rate of Gift Aid, I
    # can never remember what it is this year" armed the memory tools and
    # nothing that could look it up).
    r"|\s*(?:please\s+)?(?:find|get|give|tell|show|check|look\s+up)\b"
    r"|[\s\S]{0,4000}?\?)"
    r"(?=[\s\S]{0,4000}?(?:"
    r"\b" + _PF_YEAR + r"\b[^.!?\n]{0,80}?\b" + _PF_FIGURE + r"\b"
    r"|\b" + _PF_FIGURE + r"\b[^.!?\n]{0,80}?\b" + _PF_YEAR + r"\b"
    r"|\b" + _PF_NOW + r"\b[^.!?\n]{0,40}?\b" + _PF_FIGURE + r"\b"
    r"|\b" + _PF_FIGURE + r"\b[^.!?\n]{0,40}?\b" + _PF_NOW + r"(?!\w)"
    r"))",
    re.IGNORECASE,
)

# highest-scoring tools fill the free slots. Weights are relative only.
#: The subject of a question about a chat's ROOM (the `chat_fullness` rule
#: below): this / the / my / our chat, conversation or thread, and NOT another
#: thing with one of those words in its name ("the chat room at the venue",
#: "the chat server", "the thread pool").
_CHAT_FULL_SUBJECT = (
    r"(?:this|the|my|our)\s+(?:chat|conversation|thread)\b"
    r"(?!\s+(?:rooms?|servers?|apps?|queues?|windows?|lists?|logs?|history|groups?|channels?|bots?|box(?:es)?|"
    r"widgets?|services?|platforms?|programs?|software|tools?|features?|pages?|tabs?|sidebars?|panels?|"
    r"pits?|pools?|spools?|counts?)\b)"
)

#: What Iron Jarvis checks on its WORK (the intelligence plan, release 5): the
#: only things a "did you check ...?" may name for `checks_list` to arm.
_CHECKED_WORK = (
    r"(?:totals?|subtotals?|numbers?|figures?|sums?|maths?|arithmetic|formulas?|calculations?|files?"
    r"|spreadsheets?|workbooks?|sheets?|documents?|docs?|reports?|pdfs?|tables?|outputs?|results?|work"
    r"|answers?|cells?|columns?|rows?)"
)

_RULES: list[tuple[re.Pattern[str], dict[str, int]]] = [
    # --- what the browser downloaded (v1.444.0) -----------------------------
    # "the file I just downloaded", "my downloads", "the PDF I downloaded from
    # the IRS site", "what did I download". The software sense ("download
    # Python", "a download link") does not count: the rule wants a file the
    # USER got, or the Downloads folder by name.
    (_DOWNLOAD_TALK_RX, {"downloads_list": 8}),
    # --- web research -----------------------------------------------------
    # Strong intent words only — bare "today"/"currently" fire on small talk
    # ("how are you today"), so they deliberately do NOT count as web signal.
    (
        re.compile(
            r"\b(search|look\s?up|google|research|browse|online|internet|"
            # v1.173.0: `web` alone never matched "the IRS WEBSITE" — the word
            # boundary sits after "web" — so "look that up on the IRS website"
            # armed the brain and NOTHING that can reach the internet. A named
            # site is the least ambiguous web signal there is.
            r"web(?:sites?)?|" + _LATEST_WEB + r"|news|headline|up.to.date|weather|price of|stock|"
            r"release date|who won|trending)\b",
            re.IGNORECASE,
        ),
        _WEB_WEIGHTS,
    ),
    # --- a published figure for a named year, or "current" (v1.463.0) -------
    # Found by asking the running app "What is the IRS standard mileage rate
    # for business use in 2026?": no web tool was armed, so the model said it
    # could not look it up. The same for "what's the current federal funds
    # rate" and "what is the 2026 401k contribution limit". A question about a
    # published figure (rate, limit, deadline...) for a named year or for "now"
    # can only be answered from the web.
    (_PUBLISHED_FIGURE_RX, _WEB_WEIGHTS),
    # --- working with existing files / folders ---------------------------
    (
        # A SECOND ALTERNATIVE USED TO LIVE HERE — `|\bin\s+(?:the|my|this)\s+
        # folder\b` — and v1.196.0's first cut "fixed" it by adding `that`,
        # explaining that "'that folder' was missing from the preposition branch,
        # so 'go through everything in THAT folder' matched nothing here". THAT
        # EXPLANATION WAS FALSE and the edit was a NO-OP, which is why it is
        # written down instead of quietly reverted: the branch's own note named
        # the alternative above as the one "that files" already reached, and
        # `that` is IN that alternative's determiner list. Every string the
        # preposition branch could match (`in <det> folder`) contains
        # `<det> folder`, which the alternative below matches on all four
        # determiners — so it could never add a single sentence. Measured both
        # ways over the folder corpus: identical selections, and a mutation
        # reverting the added word left every behavioural test in
        # `tests/test_autoselect_gaps_v1196.py` green (only a test asserting on
        # the PATTERN STRING moved, which is how the no-op was found).
        # The dead alternative is gone; the determiner list below is the rule.
        re.compile(
            r"\b(?:my|the|this|that|our)\s+(?:files?|folders?|directory|"
            r"documents?|downloads|desktop)\b",
            re.IGNORECASE,
        ),
        # `list_folder` rides at `list_files`' old weight and `list_files` drops
        # one below it: when the sentence says "folder", the tool that can open
        # the user's ACTUAL folder should outrank the one confined to the chat
        # scratch workspace. Both still arm — an agent run's workspace is a real
        # working directory, so `list_files` is the right answer there.
        {"file_search": 8, "read_document": 5, "list_folder": 5, "list_files": 4},
    ),
    # --- "these/those <documents>": the ANAPHOR rule (v1.196.0) -----------
    # MEASURED: "process these 15 client documents and give me a summary" — the
    # user's own bulk-document sentence — armed NOTHING AT ALL. Two causes, both
    # in the determiner: the folder rule above holds no `these`/`those`, and its
    # noun has to sit DIRECTLY against the determiner, so a count or an adjective
    # ("15 client") broke the match on its own.
    #
    # THIS IS ITS OWN RULE, NOT A BRANCH OF THE FOLDER RULE ABOVE, and that is
    # the entire point of the entry. It was first written as a third alternative
    # inside that regex, which made it inherit `{file_search: 8, ...}` — and a
    # `file_search: 8` awarded for the word "these" is a claim about SEARCH that
    # the sentence never made. Measured on the real selector, that inheritance
    # took the #1 slot away from the intent tool across a whole class of
    # requests: "merge these pdfs into one file" led with `file_search` instead
    # of `pdf_arrange`, "redact the pii in these returns" with `file_search`
    # instead of `redact_scan` (12 vs 10 — the app's highest-consequence path
    # offering a file search first), and the same for `write_document`,
    # `convert_document`, `write_file`, `code_search` and
    # `excel_formula_check`. "these documents" is an ANAPHOR: it points at what
    # is ALREADY IN PLAY (the attachments, the grounded project). It says
    # documents exist; it does not say what to do with them. The verb the user
    # actually typed says that, and this rule must never outrank it.
    #
    # THE WEIGHTS ARE 1 AND 1 — DELIBERATE, AND CALIBRATED BY MEASUREMENT, not
    # chosen. Same reasoning as the v1.173.0 possessive-store rule below
    # ("THE WEIGHTS ARE SMALL ON PURPOSE ... to nudge, not to outrank the verb
    # the user actually wrote"), and here the arithmetic is forced rather than
    # merely tasteful. `read_document` already scores 6 from the doc-noun rule
    # on "convert these documents to pdf", where `convert_document` scores 7; it
    # already scores 8 on "create a summary memo of these documents", where
    # `write_document` scores 10 (the creator-outranks-analyzers calibration
    # annotated below as a real shipped failure). A bump of 2 flips BOTH of
    # those leads to `read_document`; a bump of 4 also flips "make a spreadsheet
    # from these invoices"; the 7/3 pair this rule was first re-drafted with
    # flips SEVEN leads including `redact_scan`. Swept over 31 sentences: 1/1 is
    # the largest pair that flips NOTHING. Do not raise them without re-running
    # that sweep — the module's ties break ALPHABETICALLY, so a bump that merely
    # TIES an intent tool still steals its slot whenever this rule's tool sorts
    # earlier (`read_document` < `redact_scan`, `read_document` < `write_document`).
    #
    # `file_search` rides at the same 1 rather than being dropped: the anaphor is
    # the one case where the model may have to LOCATE the files before it can
    # open them. At equal weight the tiebreak puts `file_search` first on a bare
    # anaphor sentence, which is the right order of operations there (find, then
    # read) and is overridden the moment a document is actually attached — the
    # attachment lane bumps `read_document` by 9. Deliberately NOT `list_folder`
    # or `list_files`: an anaphor names no directory, so a listing tool armed
    # here has no path it could resolve.
    #
    # FALSE ARMS — the honest statement of the class. The two-word filler bound
    # keeps out long drifting sentences ("those files you asked me to ignore are
    # documents"), but the ZERO-filler base case still over-matches: "email these
    # forms to the client", "those statements are wrong" and "these forms of
    # energy are interesting" each go from `[]` to `[file_search,
    # read_document]` — two read-only tools on a sentence with no file in it.
    # That is the accepted cost, and it is the reason the weights are 1: at this
    # size the rule cannot take the LEAD from any tool on any sentence, and it
    # costs a slot on exactly ONE measured sentence out of 31 — see below. A
    # `(?!\s+of\b)` lookahead was tried against the drift (the same device the
    # history rule uses below) and REJECTED on measurement: it kills "reconcile
    # these statements of account", an everyday phrasing in this firm's work.
    #
    # THE ONE MEASURED SLOT COST, stated rather than glossed: on "make a
    # spreadsheet from these invoices" the cap was ALREADY full at 6 before this
    # rule existed, and `read_document` (6 from the doc-noun rule, +1 here) now
    # displaces `excel_edit` (6) as the marginal entry. That is a trade WORTH
    # MAKING and not a regression: the sentence says "make", so there is no
    # existing workbook, and the creation rule below already records that
    # `excel_edit` "refuses without an existing workbook" — while the invoices
    # genuinely have to be READ to build the sheet. `write_document`,
    # `excel_query`, `excel_profile` and `excel_read` all keep their slots.
    (
        re.compile(
            r"\b(?:these|those)\s+(?:\d+\s+)?(?:[a-z][\w'-]*\s+){0,2}"
            r"(?:files?|folders?|documents?|pdfs?|invoices?|receipts?|"
            r"statements?|returns?|forms?)\b",
            re.IGNORECASE,
        ),
        {"file_search": 1, "read_document": 1},
    ),
    # --- what is actually IN a folder (v1.196.0) --------------------------
    # The plain "show me the folder" ask, which is not a SEARCH ("find the
    # invoice") and not a READ ("summarize the pdf") — it is a listing, and
    # until now the only listing tool it could reach was workspace-confined.
    # Every alternative needs a folder-shaped noun within 40 chars, so "list
    # the top five risks" and "what's in the report" do not fire.
    (
        re.compile(
            r"\b(?:what(?:'s|s| is| are)?\s+(?:in|inside|under)|"
            r"(?:go|look|read|walk|comb|sift)\s+through\s+"
            r"(?:everything|all|each|every)|"
            r"(?:everything|every file|all the files?|each file)\s+"
            r"(?:in|inside|under)|"
            r"list|contents of|show me)\b.{0,40}"
            r"\b(?:folders?|directory|directories|downloads|desktop)\b|"
            # The named user folders, which are folder-shaped without the word:
            # "check my Downloads for the K-1".
            r"\b(?:my|the)\s+(?:downloads|desktop|documents)\s+"
            r"(?:folder|directory)\b",
            re.IGNORECASE,
        ),
        {"list_folder": 9, "file_search": 4, "read_document": 3},
    ),
    # --- the CODEBASE vocabulary (v1.210.0) -------------------------------
    # This module's nouns were office-document-shaped and coding requests
    # scored NOTHING at all — measured on the real selector:
    #   "tell me about this code base"  -> []
    #   "what does this project do"     -> []
    #   "fix the bug in main.py"        -> []   (closed by _CODE_FILE_RX below)
    # while "list the files here" armed four tools. The daily-driver thesis is
    # creative + CODING + office, and the one deterministic sentence→tools
    # scorer (both chat lanes AND `agents/runtime.arm_for_task`) could not hear
    # the coding half.
    #
    # READ-ONLY BY CONSTRUCTION, so the rule stays UNGATED (no `_imperative()`):
    # every tool it awards is a reader/lister already in `AUTO_SAFE_TOOLS`, and
    # the module's licence — "an armed-but-unneeded tool is simply ignored" —
    # holds. Asking ABOUT code is consent to READ it, never to change it: no
    # `_CHANGE_TOOLS` member is awarded here, and "fix the bug in main.py"
    # arming `read_file`/`file_search` is correct — the change-verb machinery
    # elsewhere owns mutations, and `edit_file`/`shell` stay behind explicit
    # "+" arming per the module docstring.
    #
    # THE NOUNS ARE THE UNAMBIGUOUS ONES: codebase/repo/repository/source code/
    # readme/"this project"/"architecture of". "the code" ALONE is deliberately
    # NOT a noun here — this practitioner's domain says "the Code" for the IRC,
    # and "edit the code" is pinned in tests/test_agent_auto_arm_v1178.py — so
    # the bare noun needs a READ-shaped verb in front of it ("explain this
    # code", "walk me through the code"). `repos?\b` needs its own \b because
    # the alternation continues; "report" cannot match it (the boundary fails).
    #
    # WEIGHTS mirror the folder rule above (`file_search` leads at 8): a
    # codebase question is answered by finding + reading files. `read_file`
    # rides at the `_PATH_RX` reader's 6 — source files are exactly what it
    # reads — with the listers below it and `read_document` (README/docs prose)
    # at the nudge level.
    (
        re.compile(
            r"\b(?:code\s?bases?|repositor(?:y|ies)|repos?\b|source\s+code|"
            r"source\s+tree|readme\b|this\s+project\b|architecture\s+of\b|"
            r"(?:explain|understand|describe|summari[sz]e|review|analy[sz]e|"
            r"read|walk\s+(?:me\s+)?through|tell\s+me\s+about|look\s+at)\b"
            r"[^.!?]{0,30}?\b(?:this|the|our|your|my)\s+code\b)",
            re.IGNORECASE,
        ),
        {"file_search": 8, "read_file": 6, "list_files": 5, "list_folder": 4,
         "read_document": 3},
    ),
    (
        re.compile(
            r"\b(pdf|docx?|excel|xlsx|spreadsheet|csv|pptx?|presentation|"
            r"slide deck|word doc)\b",
            re.IGNORECASE,
        ),
        {"read_document": 6, "file_search": 4},
    ),
    (
        re.compile(
            r"\b(find|locate|search for|look for|where is)\b.{0,40}"
            r"\b(file|document|folder|report|invoice|receipt|contract|note)s?\b",
            re.IGNORECASE,
        ),
        {"file_search": 8, "list_files": 4},
    ),
    (
        re.compile(
            r"\b(read|open|summar(?:ize|ise|y)|review|analy[sz]e|extract|"
            r"compare|check)\b.{0,50}\b(file|document|pdf|docx?|spreadsheet|"
            r"xlsx|csv|report|contract|invoice|notes?)s?\b",
            re.IGNORECASE,
        ),
        {"read_document": 8, "file_search": 5},
    ),
    # --- reuse a script we already wrote ---------------------------------
    # Fires on scripting/automation intent AND on "again"-shaped asks ("like
    # last time", "the usual"), which is exactly when prior art exists. Only
    # the read-only pair is armed: worst case the model ignores them.
    # v1.434.0 (chat-first plan, Wave 2 group E, B1.4): "rename" counts only
    # beside the things a script renames (files, photos, columns…) —
    # "rename the Intercom project" and "rename this chat to Smith 2025"
    # armed the Code Lab readers off the verb alone.
    (
        re.compile(
            r"\b(script|automate|automation|bulk|batch|convert all|"
            r"every file|python|powershell|macro)\b|"
            r"\brename\b(?=[^.!?\n]{0,60}?\b(?:files?|folders?|photos?|pictures?|images?|"
            r"pdfs?|documents?|scans?|columns?|sheets?|tabs?|variables?|functions?|"
            r"classes?|methods?|modules?|all|every|them|in\s+bulk)\b)|"
            r"\b(again|like last time|same as before|the usual|as usual)\b",
            re.IGNORECASE,
        ),
        {"code_search": 6, "code_load": 3},
    ),
    # --- creating deliverables -------------------------------------------
    # "excel/workbook/worksheet/table/word doc" belong in the noun group:
    # "create an excel" once armed only the ANALYZERS (excel_edit refuses
    # without an existing workbook) and never the one tool that creates
    # files — a real shipped failure. The creator also OUTRANKS the
    # spreadsheet analyzers (10 > 9) when creation intent is present.
    #
    # v1.196.0 round 4 adds the RE-authoring verbs. Measured with `draft.docx`
    # attached, "rewrite this as a formal letter and save it" armed
    # ['read_document'] and nothing that can write one — `\bwrite\b` cannot match
    # "rewrite" (the word boundary fails), and the trailing "save it" names no
    # noun, so the sentence's only document noun ("letter") sat BEFORE its only
    # matching verb. Re-authoring an attachment into a new file is exactly
    # `write_document`'s job, and it is one of the commonest things this user
    # asks for. `review` is deliberately NOT added: it reads.
    #
    # v1.196.0 round 5 puts `_imperative()` in front of the verb. The creation
    # verbs are ordinary English words, and without a position test the rule
    # reads a REPORT of a change as a request for one — "the memo says to write
    # a summary", "they want to save this as a pdf". `write_document` and
    # `write_file` are both `_CHANGE_TOOLS`, so that is a silent grant.
    (
        re.compile(
            _imperative()
            + r"(?:write|create|draft|make|generate|prepare|produce|save|"
            r"export|put together|re-?write|redraft|reword|rephrase|revise|"
            r"rework)\b.{0,60}\b(file|document|report|memo|"
            r"letter|docx|pdf|spreadsheet|xlsx|csv|deck|presentation|pptx|"
            r"proposal|invoice|one.pager|summary doc|excel|workbook|"
            r"worksheet|sheet|table|word doc)\b",
            re.IGNORECASE,
        ),
        {"write_document": 10, "write_file": 3},
    ),
    (
        re.compile(
            _imperative()
            + r"(?:write|create|make|generate|save)\b.{0,40}"
            r"\b(script|code file|\.py|\.js|\.ts|\.html|\.css|\.json|\.md)\b",
            re.IGNORECASE,
        ),
        {"write_file": 7},
    ),
    # --- PDFs specifically ------------------------------------------------
    (
        re.compile(
            r"\b(extract|pull|tables?|pages?)\b.{0,40}\bpdf\b", re.IGNORECASE
        ),
        {"extract_pdf": 7, "read_document": 3},
    ),
    # THE VERB IS NOT ALWAYS "CONVERT" (v1.196.0 round 4). Measured through
    # `chat_turn._resolve_armed_tools` with a real attachment, both of these
    # scored NO change verb at all and therefore armed none once the round-3
    # consent gate (`attachment_rag.change_verbs_wanted`) started asking this
    # function whether the request wanted one:
    #   "turn this into a pdf"            + report.docx -> ['read_document', 'file_search']
    #   "convert this to a word document" + notes.txt   -> ['read_document']
    # TWO INDEPENDENT CAUSES, and only fixing both closes the pair:
    #   (a) the VERB list was one word long. "turn X into a pdf", "export it to
    #       excel" and "make this a pdf" are the same request. ("save this AS a
    #       pdf" is NOT closed — see the `as` note below; it is a decision, and
    #       it is on the KNOWN-GAP list rather than glossed here.)
    #   (b) the FORMAT list did not contain the words people use for the
    #       formats. `docx?` is `\b`-anchored, so it matches "doc" and "docx" and
    #       CANNOT match "document" — "convert this to a WORD DOCUMENT", the
    #       second sentence above, therefore failed on the noun even though its
    #       verb was literally `convert`.
    # ONE RULE, THREE ALTERNATIVES, ON PURPOSE: scores accumulate per RULE, so
    # folding the new phrasings in here cannot double-score a sentence that
    # already matched (the v1.173.0 possessive-store lesson). Measured: the
    # `_INTENT_LEADS` sentence "convert these documents to pdf" is byte-identical
    # before and after.
    #
    # PRECISION — the format must sit DIRECTLY against `to`, with at most an
    # article. "save it to the pdf folder" names a DESTINATION, not a format, and
    # does not fire (`to the pdf` — `the` is not `an?`); "turn this into a
    # summary" does not fire either. Both measured.
    #
    # `as` IS DELIBERATELY NOT A THIRD PREPOSITION HERE, and the reason is not
    # linguistic. Adding it closes "save this as a pdf" — a common phrasing — but
    # measured over the corpus it also fires on "review the draft report and save
    # a corrected version as a docx", which `tests/test_agent_auto_arm_v1178.py`
    # pins as a WRITEY TASK that a read-only REVIEWER agent must not gain a
    # writer from. `convert_document` writes a NEW file and is
    # `Reversibility.IRREVERSIBLE`, so it is absent from
    # `agents/runtime._WRITE_TIER` (that set's forward guard only catches
    # REVERSIBLE tools) and the agent-lane tier gate would NOT have stopped it —
    # the test stays green while a read-only definition gains a file writer.
    # That is a real hole and it is PRE-EXISTING (`convert the report to pdf`
    # already reaches it today), but widening its reach is not this unit's to do
    # unilaterally: closing it means editing `_WRITE_TIER`, which is another
    # module and a paired change. "save this as a pdf" therefore stays on the
    # KNOWN-GAP list in `tests/test_autoselect_gaps_v1196.py` §9 rather than
    # being closed here quietly.
    #
    # v1.196.0 round 5 puts `_imperative()` in front of EVERY branch's verb. The
    # round-4 guard let these through, measured: "does it convert this to a word
    # document automatically?", "apparently they want to turn this into a pdf",
    # "she wants to know if you can convert this to a pdf". Each armed
    # `convert_document`, which writes a file and — being IRREVERSIBLE — is not
    # even caught by `agents/runtime._WRITE_TIER` on the other lane.
    (
        re.compile(
            _imperative()
            + r"convert\b.{0,40}\b(pdf|docx?|xlsx|pptx|csv|markdown|html)\b|"
            + _imperative()
            + r"(?:convert|turn|change|export|render|output|save)\b"
            r"[^.!?]{0,40}?\b(?:in)?to\s+(?:an?\s+)?(?:new\s+)?"
            r"(?:pdfs?|docx|word\s+doc(?:ument)?s?|excel(?:\s+(?:file|workbook))?|"
            r"xlsx|spreadsheets?|csv|pptx|powerpoints?|slide\s?decks?|"
            r"markdown|html|text\s+files?|plain\s+text)\b|"
            # The ditransitive form: "make this a pdf" — no preposition, the
            # format noun arrives as a second object.
            #
            # A CONNECTIVE IS REQUIRED (v1.196.0 round 4). Every connective used
            # to be optional, so verb + pronoun + bare format noun matched and
            # "save these spreadsheets" armed `convert_document` — on the agent
            # lane that handed a read-only REVIEWER a file writer. The pronoun
            # restriction was NOT the safeguard the old comment here claimed it
            # was: "make these pdfs the priority" matched it too. Requiring
            # either "(in)to" or an article is what actually separates the
            # conversion ("make this A pdf", "turn it INTO a pdf") from a plain
            # noun phrase that merely names a format.
            + _imperative()
            + r"(?:make|turn|save)\s+(?:it|this|that|them|these|those)\s+"
            r"(?:(?:in)?to\s+(?:an?\s+)?|an?\s+)"
            r"(?:pdfs?|docx|word\s+doc(?:ument)?s?|excel(?:\s+(?:file|workbook))?|"
            r"xlsx|spreadsheets?|csv|pptx|powerpoints?|slide\s?decks?|"
            r"markdown|html|text\s+files?|plain\s+text)\b",
            re.IGNORECASE,
        ),
        {"convert_document": 7},
    ),
    # Page-level PDF work — a page verb and a page-y noun (pdf/page/scan) in
    # either order: "merge these pdfs", "the pdf needs splitting", "split the
    # scan into separate pages", "rotate the last page". Verb-only sentences
    # ("merge these cells", "split the string") deliberately do NOT fire: one
    # of the nouns must appear.
    #
    # v1.196.0 round 5: `_imperative()` in front of BOTH branches' verbs. The
    # noun-first branch keeps its reach through the DEONTIC alternatives ("the
    # pdf needs splitting", "the scan should be rotated"), which is the form that
    # branch exists for; what it loses is the interrogative reading of the same
    # words ("why was the pdf split?").
    (
        re.compile(
            _imperative()
            + r"(?:merge|split|rotate|reorder|rearrange|combine|reverse)\b"
            r".{0,40}\b(?:pdfs?|pages?|scans?)\b|"
            r"\b(?:pdfs?|pages?|scans?)\b.{0,40}?" + _imperative()
            + r"(?:merge|split|rotate|reorder|"
            r"rearrange|combine|reverse)\w*\b",
            re.IGNORECASE,
        ),
        {"pdf_arrange": 8, "pdf_split": 6},
    ),
    # --- several documents INTO ONE PDF (v1.656.0) ------------------------
    # The rule above measures a DISTANCE (its verb within 40 characters of
    # "pdf"), and the everyday merge request puts its whole object in that
    # gap. The owner's own sentence, to a local model in a chat with a folder:
    #   "combine all the documents in this folder into one PDF that reads
    #    October Management Report"
    # has 43 characters between "combine" and "PDF". Measured on v1.655.0 it
    # gave ['file_search', 'read_document', 'list_folder', 'list_files'] at
    # every width, and the model answered, truthfully, that it had no tool to
    # merge with. "put all the documents in this folder into one PDF" missed
    # the same way and has no verb of the rule above at all.
    #
    # THIS RULE READS THE DESTINATION, NOT A DISTANCE: a gathering verb in
    # imperative position, then "(in)to | in | as" + "one | a single" + "pdf"
    # before the sentence ends; or "make one PDF from / out of ...". "One PDF"
    # after a gathering verb is the whole request, so the gap between them can
    # be as long as a sentence. `[^.!?\n]` keeps it inside ONE sentence: a
    # verb in an earlier sentence never reaches a "one PDF" in a later one.
    #
    # `pdf_arrange` ONLY. No `pdf_split` (it cuts one PDF into several: the
    # opposite job, and a place it takes is a place a reader loses when a
    # measured local model is given three tools).
    #
    # THE WEIGHT IS 17, AND IT WAS MEASURED, NOT CHOSEN. These sentences
    # nearly always name a folder, and a named folder stacks several rules on
    # the tools that find and read: over the eleven sentences in the test,
    # `file_search` reaches 16 and `list_folder` / `read_document` 14 ("merge
    # everything in the Downloads folder into a single PDF", "make one PDF out
    # of all the files in this folder"), with `write_document` at 10 behind
    # "make" / "create" / "save". At 9, the first weight tried, the merge tool
    # was FOURTH or FIFTH on three of them: outside the three tools the
    # narrowest measured model is given, which is the very miss being fixed.
    # 17 is one above the highest score seen, so the tool the verb names
    # leads (the anaphor rule's note above: the verb must not be outranked;
    # ties break alphabetically and `file_search` sorts first, so 16 is not
    # enough). The finders and the reader keep the places after it.
    #
    # NOT HERE: "into one file" / "one document" with no "pdf" (the format is
    # not said: a Word file is as likely), and a name with a full stop between
    # the verb and the destination ("combine a.pdf and b.pdf into one PDF":
    # the rule above reaches that one by its distance).
    # Pins: tests/test_merge_into_one_pdf_v1656.py.
    (
        re.compile(
            _imperative()
            + r"(?:merge|combine|join|put|bundle|stitch|consolidate|collate|"
            r"compile|assemble|gather|save)\b[^.!?\n]{0,160}?"
            r"\b(?:(?:in)?to|in|as)\s+(?:one|a\s+single)\s+"
            r"(?:(?:combined|merged|single)\s+)?pdf\b"
            r"|" + _imperative()
            + r"(?:make|create|build|produce|generate)\s+(?:me\s+)?"
            r"(?:one|a\s+single)\s+(?:(?:combined|merged|single)\s+)?pdf\s+"
            r"(?:out\s+of|from|of|with)\b",
            re.IGNORECASE,
        ),
        {"pdf_arrange": 17},
    ),
    # --- pages OUT / pages GONE (v1.196.0 round 4) ------------------------
    # The verb list above is about ARRANGEMENT (merge/split/rotate/reorder), and
    # the two commonest page requests in this firm's work are neither. Measured
    # through `chat_turn._resolve_armed_tools` with `return.pdf` attached:
    #   "extract pages 3-5 into a new pdf" -> ['read_document', 'file_search', 'extract_pdf']
    #   "delete page 2 from this pdf"      -> ['read_document', 'extract_pdf', 'file_search']
    # `extract_pdf` READS TEXT OUT of a PDF ("This tool never extracts text —
    # use read_document/extract_pdf for that", says `pdf_arrange`'s own
    # description, from the other side). Neither turn armed anything that can
    # produce a new PDF, so the honest answer available to the model was "I
    # can't", and the user had to rephrase.
    #
    # TWO RULES, NOT ONE ALTERNATION, because they want DIFFERENT TOOLS and this
    # module's gate is per-verb: deleting a page is `pdf_arrange` (it drops
    # unselected pages into a new file) and `pdf_split` — which cuts a PDF into
    # SEVERAL files — is not what was asked, so it is not armed. Selecting a
    # range genuinely reads either way (`pdf_arrange` with `pages: "3-5"`, or
    # `pdf_split` with `ranges: ["3-5"]`), so that rule arms both.
    #
    # WHY THE SELECT BRANCH NEEDS A TARGET AND THE DELETE BRANCH DOES NOT.
    # "extract" is the one verb this module already spends on READING (the
    # `extract_pdf` rule above), and `_INTENT_LEADS` pins "extract the pages from
    # these scanned pdfs" as a `read_document` sentence. So the select branch
    # additionally requires evidence of a DESTINATION or a page NUMBER
    # (`3-5` / "into" / "separate" / "new" / "own") — measured, that keeps it off
    # the pinned sentence, which has neither. Deleting is unambiguous: nobody
    # says "delete page 2" about text they want read back to them.
    #
    # `_NO_PREP` IS LOAD-BEARING AND WAS ADDED AFTER A MEASURED FALSE ARM. The
    # first cut bridged verb to noun with a plain `[^.!?]{0,20}?`, and
    # "extract the text FROM page 3" — a READ, and one of the app's commonest
    # requests — armed `pdf_arrange` + `pdf_split` and NOTHING that reads. A
    # preposition between the verb and "page" means the pages are where the
    # object IS, not what the object IS; "extract the data from pages 3-5" is the
    # same sentence. Adjectives and counts still bridge fine ("delete the last
    # two pages", "pull out the first 3 pages"), because they modify the pages
    # rather than relocating the verb's object.
    #
    # THE TARGET EVIDENCE COMES FROM EITHER SIDE OF THE NOUN, which is why this
    # rule has two alternatives instead of one lookahead. "extract pages 3-5 INTO
    # A NEW pdf" names it after; "pull out the FIRST 3 pages of the return" and
    # "take the LAST 2 pages" name it before, and a forward-only test misses that
    # whole (equally common) half — the same mistake the apply-spec rule above
    # records making with its noun lookahead. Both alternatives bridge through
    # `_NO_PREP`, so "extract the 3 tables ON page 2" stays a read.
    #
    # v1.196.0 round 5 fronts both with `_imperative()`. Measured leaks these
    # close, each a plain question that armed a PDF writer:
    #   "what happens when you extract pages 3-5 into a new pdf?"
    #   "if you delete page 2, what happens to the numbering?"
    #   "the client asked whether we should delete page 2"
    #   "explain how to delete page 2 from a pdf"
    # ...while "delete page 2, it's not needed" — which round 4's negation scan
    # killed — is admitted, because the word before the verb is the start of the
    # message and not the word "not" three clauses later.
    (
        re.compile(
            _imperative()
            + r"(?:extract|pull|take|keep|copy|separate|isolate|split|save)\b"
            rf"{_NO_PREP}(?:"
            r"\bpages?\b(?!\s*numbers?\b)"
            r"(?=[^.!?]{0,40}(?:\d|\binto\b|\bseparate\b|\bnew\b|\bown\b))"
            rf"|\b(?:\d+|first|last|final|only)\b{_NO_PREP}"
            r"\bpages?\b(?!\s*numbers?\b))",
            re.IGNORECASE,
        ),
        {"pdf_arrange": 8, "pdf_split": 6},
    ),
    (
        # The negative lookahead is not decoration: "remove the page NUMBERS
        # from the footer" and "delete the page BREAKS" are formatting asks
        # about a word processor's furniture, not page-level PDF surgery, and
        # both would otherwise arm a file writer. Measured — both stay empty.
        re.compile(
            _imperative()
            + r"(?:delete|remove|drop|discard|strip|cut)\b"
            rf"{_NO_PREP}\bpages?\b(?!\s*(?:numbers?|breaks?|counts?)\b)",
            re.IGNORECASE,
        ),
        {"pdf_arrange": 8},
    ),
    # --- Word documents: change the words, keep the paper (C-03) ----------
    # `docx_edit` is the only verb that keeps a letter's letterhead, styles and
    # numbering, so a change request about a Word document must reach it —
    # `write_document` (which scores on the same sentences) RETYPES the file,
    # which is the loss C-03 exists to fix. Imperative-gated like every other
    # mutator in this module: "why was the fee changed in the letter?" arms
    # nothing, and `read_document` rides along because an edit starts by
    # finding the text.
    (
        re.compile(
            _imperative()
            + r"(?:change|replace|update|edit|amend|revise|correct|fix|swap|"
            r"substitute|reword|retitle)\b[^.!?]{0,80}?"
            r"\b(?:letter|memo|memorandum|agreement|contract|engagement|docx|"
            r"word\s+doc\w*|letterhead|header|footer|paragraph|heading|clause)\b",
            re.IGNORECASE,
        ),
        {"docx_edit": 9, "read_document": 4},
    ),
    # --- PowerPoint decks: change the words, keep the look (idea 32-c) ----
    # `pptx_edit` keeps a saved deck's theme, layouts and pictures byte for
    # byte; `write_document` would retype it. Imperative-gated like the Word
    # rule above ("why did you change slide 3?" arms nothing). A deck OPEN in
    # PowerPoint is the live tools' (`wants_live_slides`, armed by the lanes).
    (
        re.compile(
            _imperative()
            + r"(?:change|replace|update|edit|amend|revise|correct|fix|swap|"
            r"substitute|reword|retitle)\b[^.!?]{0,80}?"
            r"\b(?:slides?|deck|presentation|pptx|powerpoint)\b",
            re.IGNORECASE,
        ),
        {"pptx_edit": 9, "read_document": 4},
    ),
    # --- put a document's earlier version back (idea 34-a) ----------------
    # The versions the canvas keeps. Imperative-gated like every writer here
    # ("why did you restore version 1 of the report?" arms nothing), and it
    # needs BOTH a version word and a document word, so "restore version 2 of
    # the workflow" stays `workflow_put_back`'s. The list rides along: "the
    # one before your change" is found by reading it.
    (
        re.compile(
            _imperative()
            + r"(?:put\s+back|restore|roll\s+back|revert|go\s+back\s+to|"
            r"bring\s+back|switch\s+back\s+to)\b"
            r"(?=[^.!?\n]{0,100}?\bversions?\b)"
            r"(?=[^.!?\n]{0,100}?(?:\b(?:document|doc|docx|report|letter|memo|"
            r"draft|markdown|word\s+file)\b|\.(?:docx|md)\b))",
            re.IGNORECASE,
        ),
        {"restore_document_version": 9, "document_versions": 5},
    ),
    # --- compare two documents (C-07) -------------------------------------
    # NO imperative gate: `compare_documents` only reads, and "what changed
    # between last year's return and this year's?" is a question that IS the
    # request. It still needs a document word in the sentence, or "compare
    # these two quotes" (a web question) would arm it.
    (
        re.compile(
            # `compar\w*`/`differ\w*` rather than a hand-listed set of endings:
            # "what's DIFFERENT between last year's and this year's" and "how do
            # these two DIFFER" are the everyday phrasings, and the first cut
            # (compare|difference|differences) scored neither. `diffs?` keeps the
            # noun without letting `diff\w*` match "difficult".
            r"\b(?:compar\w*|differ\w*|diffs?|"
            r"what(?:'s|\s+has|\s+have)?\s+changed)\b"
            r"[^.!?]{0,80}?\b(?:documents?|files?|versions?|drafts?|returns?|"
            r"letters?|sheets?|spreadsheets?|workbooks?|statements?|reports?|"
            r"pdfs?|docx|xlsx|last\s+year|this\s+year|prior\s+year)\b"
            r"|\b(?:documents?|files?|versions?|drafts?|returns?|letters?|"
            r"sheets?|spreadsheets?|workbooks?|statements?|reports?)\b"
            r"[^.!?]{0,40}?\b(?:compar\w*|differ\w*|diffs?)\b",
            re.IGNORECASE,
        ),
        {"compare_documents": 9, "read_document": 4},
    ),
    # --- fill in a PDF form (C-09) ----------------------------------------
    # The filler writes a file, so it takes the imperative gate; the reader
    # that NAMES a form's fields is a plain read and gets its own rule below.
    (
        re.compile(
            _imperative()
            + r"(?:fill|complete|populate|prepare)\b[^.!?]{0,60}?"
            r"\b(?:forms?|w-?9|w-?4|w-?8\w*|8879|1099|9465|2848|941|1040|"
            r"application|questionnaire|intake)\b",
            re.IGNORECASE,
        ),
        {"pdf_form_fill": 9, "pdf_form_fields": 7},
    ),
    (
        # "what does this form ask for?", "which boxes are blank?" — naming the
        # fields is the answer, and arming the filler would be a mutator on a
        # question.
        re.compile(
            r"\b(?:fields?|boxes|blanks)\b[^.!?]{0,40}?\b(?:forms?|pdf)\b"
            r"|\b(?:forms?|pdf)\b[^.!?]{0,40}?\b(?:fields?|blanks)\b",
            re.IGNORECASE,
        ),
        {"pdf_form_fields": 7},
    ),
    # --- spreadsheets -----------------------------------------------------
    (
        re.compile(rf"\b({_XL_NOUNS})\b", re.IGNORECASE),
        # NO `excel_edit` HERE (v1.196.0 round 4). This rule fires on the mere
        # MENTION of a spreadsheet noun, so it used to hand the EDITOR to
        # "what does this spreadsheet say?" — measured, with an .xlsx attached,
        # arming excel_edit on a plainly read-only question. That was harmless
        # while arming only offered a tool the model could ignore; it stopped
        # being harmless when the attachment consent gate began treating an
        # armed name as `session_allow` with no approval card. A bare noun is
        # topic, never intent: the editor is awarded by the rules below that
        # require a change VERB (and, for a figure, a numeric target).
        {"excel_query": 9, "excel_profile": 8, "excel_read": 7, "file_search": 3},
    ),
    # --- reproduce a sheet's STRUCTURE elsewhere (v1.196.0) ---------------
    # "apply this layout to the workbook" reached NOTHING before this wave:
    # `excel_apply_spec` was absent from `AUTO_SAFE_TOOLS` and no rule ever
    # awarded it a point, in EITHER lane. The set above now carries it (see the
    # note there and the paired `agents/runtime._WRITE_TIER` entry) and this is
    # the scoring half.
    #
    # THE RULE IS WRITTEN AGAINST REAL SENTENCES, not against the tool's
    # dictionary key: `excel_apply_spec` as a WORD appears in none of them. Both
    # word orders match, because both are how the request is actually phrased —
    # "apply the firm's standard layout to this workbook" and "take the spec
    # from last year and apply it to this worksheet". The verb may also sit
    # AFTER the workbook noun ("review the workbook and apply ... to it"), which
    # is why the noun requirement is a start-anchored lookahead over the whole
    # message rather than a proximity window: a forward-only `(?=.*noun)` placed
    # at the verb misses every sentence that named the workbook first, which was
    # the commonest phrasing in the set this was measured on.
    #
    # `excel_sheet_spec` RIDES WITH IT, and that is not padding. `apply_spec`
    # takes a `spec` object that `excel_sheet_spec` produces — its own
    # description says "Feed the spec to excel_apply_spec to reproduce the sheet
    # elsewhere" — so arming the applier alone is the same shape as arming a
    # listing tool that cannot see the folder: a tool present but structurally
    # unable to do the job it was armed for. It is READONLY, so it adds no tier.
    #
    # THE REVERSED BRANCH TAKES THE NARROWER VERB LIST on purpose: "use" and
    # "match" are everyday words, and reading them BACKWARDS from a structure
    # noun ("the format ... use") over-matches ordinary prose, while the strong
    # verbs (apply/reproduce/replicate/recreate/mirror) do not.
    #
    # MEASURED SLOT COST — the honest statement, and the first draft of this
    # comment got it WRONG by guessing at it ("file_search is the only tool
    # displaced"). Swept over 48 sentences against the pre-rule selector: TEN
    # change, all ten of them this rule's own class, and NOTHING ELSE in the
    # corpus moves — no other sentence gains, loses or reorders a single tool.
    # The cap is 6 and the excel family already fills five slots, so two
    # additions always cost two. WHICH two depends on the noun the user used:
    #   * "workbook"/"sheet"/"cells" (7 of the 10) — `file_search` (3) drops.
    #     Right trade: the sentence names the workbook the user is looking at,
    #     so finding it is not the hard part.
    #   * "spreadsheet"/"xlsx" (3 of the 10) — those words ALSO fire the
    #     doc-noun rule above (`read_document` 6, `file_search` +4), which
    #     lifts `file_search` to 7 and pushes `excel_edit` (6) and
    #     `read_document` (6) off instead. Also right, and worth stating
    #     plainly: the user asked to REPRODUCE A STRUCTURE, which is exactly
    #     `excel_apply_spec`'s job and not `excel_edit`'s cell-by-cell one, and
    #     `excel_read`/`excel_profile`/`excel_query` read a workbook better than
    #     `read_document`'s flattening does. Note what this means for consent:
    #     on those three the number of MUTATING tools armed does not rise at all
    #     — one workbook writer is swapped for another.
    #
    # THAT CONSENT NOTE IS ABOUT *THIS MODULE ONLY*, and it is scoped here
    # because an earlier draft let it be read as a property of the app. This
    # function scores the SENTENCE. `daemon/chat_turn._resolve_armed_tools` runs
    # a SECOND pass that arms from the ATTACHMENT'S TYPE (v1.196.0), filtered
    # through `AUTO_SAFE_TOOLS` — so admitting `excel_apply_spec` to that set
    # above also admits it there, where no sentence rule is consulted at all.
    # Measured: "thanks!" + `client_fees.xlsx` arms BOTH `excel_edit` and
    # `excel_apply_spec`. Nothing in this file bounds that; if you are reasoning
    # about consent, read that pass too.
    #
    # v1.196.0 round 5 fronts BOTH branches' verbs with `_imperative()`. Measured
    # leak: "what does it mean to apply a layout to a workbook?" armed
    # `excel_apply_spec` (and, since the round-4 repair below awards them
    # together, `excel_edit`) on a definition question. Every sentence in
    # `tests/test_autoselect_gaps_v1196._APPLY_SPEC_SENTENCES` is unaffected —
    # nine open with the verb and the tenth reaches it through "and apply".
    (
        re.compile(
            rf"\A(?=[\s\S]*\b(?:{_XL_NOUNS})\b)[\s\S]*?"
            r"(?:" + _imperative()
            + r"(?:apply|reproduce|replicate|re-?create|mirror|match|use)\b"
            r".{0,40}"
            r"\b(?:spec|layout|format(?:ting|s)?|template|styling|structure)\b"
            r"|\b(?:spec|layout|format(?:ting|s)?|template|styling|structure)\b"
            r".{0,40}?" + _imperative()
            + r"(?:apply|reproduce|replicate|re-?create|mirror)\b)",
            re.IGNORECASE,
        ),
        # `excel_edit` RIDES ALONG, and that is the CONSENT INVARIANT, not a
        # convenience (v1.196.0 round 4 repair). The claim made for adding
        # `excel_apply_spec` to the auto-allow set was never "it is harmless" —
        # it is a MUTATOR — but "it reaches no request the equally-mutating
        # `excel_edit` could not already reach", so a user whose Auto toggle was
        # consent for `excel_edit` is not handed a new class of turn.
        #
        # That used to hold because BOTH this rule and the bare spreadsheet rule
        # keyed on `_XL_NOUNS`, and that one awarded `excel_edit`. Round 4 had to
        # take the editor off the bare rule (a noun is topic, not intent: it was
        # arming the editor on "what does this spreadsheet say?"), which would
        # have left `excel_apply_spec` reaching FURTHER than `excel_edit` — a
        # widening, arriving as a side effect of a narrowing. Awarding both from
        # the ONE rule that matches is a stronger guarantee than the old
        # shared-constant argument: they now cannot diverge by construction,
        # because a single match awards them together.
        {"excel_apply_spec": 9, "excel_sheet_spec": 8, "excel_edit": 6},
    ),
    # --- editing a sheet's STRUCTURE (v1.196.0 round 4) --------------------
    # Measured through `chat_turn._resolve_armed_tools` with `client_fees.xlsx`
    # attached: "add a column for the tax rate" armed
    # ['read_document', 'excel_profile', 'excel_query', 'excel_read'] — every
    # READ verb of the workbook table and NO editor, because the round-3 consent
    # gate asks THIS function whether the request wanted a change and the
    # sentence scored none. It scored none because the spreadsheet rule above
    # keys on `_XL_NOUNS`, and a user asking for a column says "column", not
    # "spreadsheet": they are looking at the file they just attached.
    #
    # THE NOUNS ARE EXACTLY THE ONES `_XL_NOUNS` DOES NOT HOLD — column, row,
    # tab, header — and that is a deliberate exclusion, MEASURED BOTH WAYS
    # rather than argued, because the first draft of this comment argued it and
    # got the arithmetic wrong. The claim it made ("with `cells|sheet|formulas`
    # included, 'update cell B2 to 500' moves to an `excel_edit`-led list") is
    # FALSE: that sentence does not move at all, because `update` is not one of
    # this rule's verbs. What actually happens when those three nouns are added,
    # swept over the 105-row corpus plus six probe sentences: SIX sentences
    # change and every one of them changes ORDER ONLY — "delete the sheet",
    # "rename the sheet to Q1", "insert a formula in C4", "add a cell for the
    # rate", "remove the formulas" all arm the SAME tools with `excel_edit`
    # promoted to the lead. Not one new sentence is reached, because
    # `_XL_NOUNS` already scored the whole excel family on every one of them.
    # That is the v1.173.0 possessive-store trap exactly ("a full-weight rule
    # here does not widen the vocabulary — it DOUBLE-SCORES the sentences that
    # already matched"), and reordering rows this unit was not chartered to
    # touch is a cost with no coverage on the other side of it. Note honestly
    # what that leaves: "delete the sheet" still LEADS with `excel_query`, which
    # is a wrong door. Fixing that is a lead-calibration change to the
    # spreadsheet rule, not a noun this rule should quietly duplicate.
    #
    # `excel_read` rides at 3 because an editor with no reader beside it is the
    # "armed but structurally unable" shape §1 of the test file is about: the
    # model has to see the sheet's shape before it can add a column to it. Not
    # `excel_query`/`excel_profile` — those are computed-figure tools and the
    # sentence asked for a structural edit — and deliberately not `excel_query`
    # for a second reason: this rule must not become a second member of the
    # "awards excel_edit AND excel_query" family the apply-spec consent
    # invariant identifies the spreadsheet rule by.
    #
    # v1.196.0 round 5 fronts it with `_imperative()`. This rule's verbs are the
    # most ordinary words in the module and it leaked the hardest: "should I add
    # a column for the tax rate?", "did they add a column?", "I wonder if you
    # could add a column", "can excel add a column automatically?" and "don't add
    # a column for the tax rate" all armed `excel_edit`. Note the last two: one
    # was missed by round 4's guard because the enquiry branch was `\A`-anchored,
    # the other caught by it — and the position test refuses BOTH with the same
    # single check on the word before the verb.
    (
        re.compile(
            _imperative()
            + r"(?:add|insert|append|remove|delete|drop|rename|reorder|"
            r"resize|widen|hide|unhide|freeze|fill\s+in|populate)\b"
            r"[^.!?]{0,30}?\b(?:columns?|rows?|tabs?|headers?)\b",
            re.IGNORECASE,
        ),
        {"excel_edit": 8, "excel_read": 3},
    ),
    # --- changing a FIGURE in a sheet (v1.196.0 round 4) -------------------
    # "change the fee for Belmont to 3000" + `client_fees.xlsx` armed
    # ['read_document', 'excel_profile', 'excel_query', 'excel_read'] — the same
    # shape as the rule above and the harder half of it, because this sentence
    # names NO spreadsheet noun AT ALL. It is the phrasing the live ledger is
    # full of, and it is an anaphor: "the fee" is a cell in the workbook the user
    # is looking at.
    #
    # THE PRECISION IS CARRIED BY THREE REQUIREMENTS TOGETHER, and none of them
    # is sufficient alone: a CHANGE verb, a FIGURE noun (the vocabulary of a
    # workbook cell — fee/amount/total/rate/balance/price...), and a NUMERIC
    # target after `to`. "change the meeting to 3pm" has the verb and a numeral
    # and no figure noun; "change the wording to be more formal" has the verb and
    # neither; "what do these fees add up to?" has the noun and no change verb.
    # All three measured empty of `excel_edit`.
    #
    # THE NUMERIC TARGET IS THE HONEST LIMIT, stated rather than glossed (the
    # NEVER SILENTLY DEGRADE rule applies to a rule's own reach). Measured, these
    # do NOT fire and arm nothing at all: "change the fee for Belmont to whatever
    # we billed last year", "change the client name in row 4 to Belmont LLC"
    # (`change` is not one of the structure rule's verbs either, so nothing above
    # catches it — an earlier draft of this comment claimed it did, and that was
    # wrong), "update the totals". A non-numeric target is routinely a sentence
    # about prose ("change the rate description to something plainer"), and a
    # workbook MUTATOR is the wrong thing to be wrong about, so this rule is
    # deliberately narrower than the request it serves. The unreached phrasings
    # are listed in `tests/test_autoselect_gaps_v1196.py::_STILL_OPEN`.
    #
    # v1.196.0 round 5 fronts it with `_imperative()`. Measured leak: "the memo
    # says to change the fee for Belmont to 3000" — a REPORT of an instruction,
    # armed the editor. So did "we should never change the fee ... to 3000",
    # which round 4 caught only because the message contained the word "never";
    # the position test catches it because the word before the verb is "never".
    (
        re.compile(
            _imperative()
            + r"(?:change|update|set|correct|fix|adjust|bump|raise|lower|"
            r"increase|decrease)\b[^.!?]{0,30}?"
            r"\b(?:fees?|amounts?|totals?|subtotals?|rates?|balances?|prices?|"
            r"costs?|values?|figures?|salar(?:y|ies)|hours|units|"
            r"quantit(?:y|ies)|qty)\b[^.!?]{0,25}?\bto\s+(?:\$|\d)",
            re.IGNORECASE,
        ),
        {"excel_edit": 8, "excel_read": 3},
    ),
    # --- a NAMED CELL, with a value to put in it (v1.196.0 round 4 repair) ----
    # "update cell B2 to 500" used to reach `excel_edit` through the BARE
    # `_XL_NOUNS` rule (`\bcells?\b` is one of its nouns) — the same rule that
    # handed the editor to "what does this spreadsheet say?". Dropping the
    # editor from there closed that leak and cost this phrasing, so it is
    # awarded here instead, where a change VERB and a target VALUE are both
    # required and a bare mention cannot qualify.
    #
    # AWARDS `excel_edit` ALONE, at the weight the bare rule used to give it (6).
    # Folding `cells?` into the figure rule above would have been shorter and was
    # measurably wrong: that rule also awards `excel_read`, so the extra points
    # re-ordered the armed list for every named-cell request and broke two
    # pinned orderings. A rule that restores one tool must not perturb the rank
    # of the others.
    #
    # v1.196.0 round 5 makes TWO changes. (1) `_imperative()` fronts the verb —
    # "remind me how to update cell B2 to 500" armed the editor on a request for
    # INSTRUCTIONS. (2) `write`, `correct` and `fix` are GONE from the verb list.
    # They are not cell-edit verbs, and `write` in particular is an ordinary
    # authoring word that sits in imperative position all the time: measured,
    # "can you write a note about which cells changed to 500" armed `excel_edit`
    # — a polite, genuinely imperative request that asks for PROSE. The position
    # test cannot save that one and was never meant to; the verb list is the
    # right place for it. Nobody says "write cell B2 to 500". (`put` and `enter`
    # stay: "put 500 in cell B2", "enter 3000 in the fee cell".)
    (
        re.compile(
            _imperative()
            + r"(?:change|update|set|adjust|bump|raise|lower|"
            r"increase|decrease|put|enter)\b[^.!?]{0,30}?"
            r"\bcells?\b[^.!?]{0,25}?\bto\s+(?:\$|\d|\"|')",
            re.IGNORECASE,
        ),
        {"excel_edit": 6},
    ),
    # --- the WORKBOOK ITSELF as the object of a change (v1.196.0 round 5) ------
    # THE OTHER HALF OF THE ROUND-4 REPAIR, and the larger half. Round 4 took
    # `excel_edit` off the bare `_XL_NOUNS` rule because a noun is TOPIC and not
    # INTENT ("what does this spreadsheet say?" was arming the editor). That
    # closed a real consent leak and cost SIXTEEN genuine change requests, of
    # which exactly one had a failing test —
    # `tests/test_brain_reach_v1173.py::test_a_store_noun_in_passing_never_
    # evicts_the_sentences_own_tool` went RED on "our records show a $500
    # payment; add it to the spreadsheet and total by client" and stayed red
    # through round 4. The other fifteen were silent.
    #
    # TWO RULES, because the class splits cleanly in two and the two need
    # different shapes:
    #
    #   (a) DESTINATION — something goes INTO the workbook. "add the new client
    #       TO the workbook", "put the payment IN the spreadsheet", "copy last
    #       year's numbers INTO the spreadsheet". Verb, then a bridge, then a
    #       preposition and the noun.
    #   (b) DIRECT OBJECT — the workbook IS what is being changed. "clear the
    #       sheet", "rename the sheet to Q1", "sort the spreadsheet by client",
    #       "tidy up this spreadsheet", "fix the formulas in the sheet". Verb,
    #       determiner, noun, no preposition in between.
    #
    # `(?!\s+up\b)` ON THE DESTINATION VERBS IS LOAD-BEARING. The phrasal "add
    # up to" collides head-on with "add ... to <spreadsheet>" and is everywhere
    # in this domain: "add up the fees in the spreadsheet" is a COMPUTATION, and
    # `excel_query` is what should answer it. Measured — with the lookahead it
    # arms no editor; without it, it arms one.
    #
    # THE BRIDGE IS TEMPERED, not a plain `.{0,30}`. "write a note ABOUT the fees
    # IN the spreadsheet" is prose about a workbook, not an edit to one, and a
    # plain bridge armed the editor on it. Excluding the prepositions that
    # RELOCATE the verb's object (of/about/from/on/for/with/regarding) keeps
    # `in`/`into`/`onto`/`to` — the ones that name a DESTINATION — as the only
    # way across.
    #
    # NO READER RIDES ALONG, and that is not an oversight: both rules require a
    # noun from `_XL_NOUNS`, so the bare spreadsheet rule above has ALREADY
    # awarded `excel_query`/`excel_profile`/`excel_read` on every sentence either
    # of these can match. Adding `excel_read: 3` here (as the structure and
    # figure rules do — their nouns are column/row/fee, which `_XL_NOUNS` does
    # NOT hold) would double-score a reader to 10 and put it AHEAD of the editor
    # on a request to edit. That is the v1.173.0 possessive-store trap, and it
    # was measured on this exact rule before the reader was dropped.
    #
    # THE WEIGHT IS 10, ABOVE `excel_query`'s 9, and it is the only lead this
    # unit deliberately moves. The module's own round-4 note conceded the point
    # and left it: "'delete the sheet' still LEADS with `excel_query`, which is a
    # wrong door." A local model takes the tool at the top (the v1.174.0
    # evidence run), and on "clear the sheet" the query engine cannot do what was
    # asked. The lead moves ONLY on sentences these two rules match — a change
    # verb in imperative position with the workbook as its object — and the
    # corpus sweep in `tests/test_autoselect_gaps_v1196.py` pins that nothing
    # else moved.
    (
        re.compile(
            _imperative()
            + r"(?:add|append|put|insert|record|enter|log|write|paste|type|"
            r"copy|move|transfer)\b(?!\s+up\b)"
            r"(?:(?!\b(?:of|about|from|on|for|with|within|inside|regarding)\b)"
            r"[^.!?]){0,30}?"
            r"\b(?:to|in|into|onto)\s+(?:the|this|that|my|our|a|an)\s+"
            rf"(?:{_XL_NOUNS})\b",
            re.IGNORECASE,
        ),
        {"excel_edit": 10},
    ),
    (
        re.compile(
            _imperative()
            + r"(?:clear|wipe|blank|delete|remove|erase|drop|rename|re-?order|"
            r"re-?sort|sort|re-?format|format|tidy(?:\s+up)?|clean(?:\s+up)?|"
            r"fix|repair|correct|update|edit|modify|amend|revise|"
            r"fill(?:\s+in)?|populate|rebuild|restructure|reorgani[sz]e)\b"
            r"\s+(?:the|this|that|my|our|these|those)\s+(?:\w+\s+){0,2}"
            rf"(?:{_XL_NOUNS})\b",
            re.IGNORECASE,
        ),
        {"excel_edit": 10},
    ),
    # --- formula work / statement structure -------------------------------
    (
        re.compile(
            r"\b(formulas?|=sum|subtotal|validate|verify|reconcile|"
            r"financial statement|balance sheet|income statement|p&l|"
            r"trial balance|accounts? (?:added|removed|changed))\b",
            re.IGNORECASE,
        ),
        {"excel_formula_check": 7, "excel_sheet_spec": 5, "excel_accounts_diff": 5,
         "excel_profile": 4},
    ),
    # --- computed figures over sheets ------------------------------------
    (
        re.compile(
            r"\b(sum|total|average|mean|count|how (?:much|many)|breakdown|"
            r"by (?:client|month|category|vendor|account))\b",
            re.IGNORECASE,
        ),
        {"excel_query": 5, "excel_profile": 3},
    ),
    # --- confined Python data & office script sandbox (v1.807.0, P0-2) ----
    # `run_data_script` runs pure-Python scripts in a zero-network confined
    # child process (`INPUT_DIR` read-only, `OUTPUT_DIR` writable) to
    # transform CSV/JSON/tabular data and build formatted Excel (.xlsx) or
    # PDF deliverables. Imperative-gated (member of `_CHANGE_TOOLS` and
    # `agents/runtime._WRITE_TIER`), so read-only questions and reported
    # speech never arm it and read-only agents never gain it.
    (
        re.compile(
            _imperative()
            + r"(?:run|execute|use|write)\b[^.!?\n]{0,40}?\b(?:a\s+)?"
            r"(?:python\s+)?data\s+script\b"
            r"|" + _imperative()
            + r"(?:analy[sz]e|transform|clean|parse|aggregate|pivot|process|"
            r"crunch|build|generate|create|export)\b[^.!?\n]{0,50}?"
            r"\b(?:csv|tsv|datasets?|data\s+(?:files?|tables?|sets?)|"
            r"formatted\s+(?:excel|xlsx|workbooks?|spreadsheets?|pdfs?))\b"
            r"|" + _imperative()
            + r"(?:run|write|use)\b[^.!?\n]{0,30}?\bpython\b[^.!?\n]{0,50}?"
            r"\b(?:csv|tsv|json|excel|xlsx|spreadsheets?|workbooks?|pdfs?|data|tables?)\b",
            re.IGNORECASE,
        ),
        {"run_data_script": 8},
    ),
    # --- PII redaction ----------------------------------------------------
    # SPLIT IN TWO IN v1.196.0 round 5, and this was a hole nothing had ever
    # gated. The rule fires on the bare NOUN "pii", so it awarded `redact_pii` —
    # which WRITES a `.redacted` file and is a `_WRITE_TIER` member on the agent
    # lane — to every sentence that merely mentioned redaction. Measured:
    #   "please do not redact the pii in this return"  -> redact_pii
    #   "why did you redact the ssn?"                  -> redact_pii
    #   "don't redact anything"                        -> redact_pii
    # Round 4's `_NOT_A_REQUEST` would have caught two of those, and it never
    # ran on them: `redact_pii` was absent from `_CHANGE_TOOLS`, which the
    # round-4 pin test justified only for the two MEMORY writers. It is in the
    # set now, and the split is what makes the set mean something.
    #
    # THE READ-ONLY HALF KEEPS THE WHOLE VOCABULARY. `redact_scan` writes
    # nothing — it is the confirm-first step — and a question about redaction
    # deserves it, so it stays on the ungated rule with `read_document` and
    # `file_search`. Only the writer moves behind the position test. It also
    # keeps its RANK: 10 vs 9 means `redact_scan` still leads its own sentence
    # (`_INTENT_LEADS` pins "redact the pii in these returns"), and the scan-then
    # -redact order is the app's highest-consequence path being careful on
    # purpose.
    (
        re.compile(
            r"\b(redact|pii|anonymi[sz]e|de.?identif(?:y|ied)|mask|scrub|"
            r"saniti[sz]e)\b",
            re.IGNORECASE,
        ),
        {"redact_scan": 10, "read_document": 5, "file_search": 4},
    ),
    (
        re.compile(
            _imperative()
            + r"(?:redact|anonymi[sz]e|de.?identify|mask|scrub|saniti[sz]e)\b",
            re.IGNORECASE,
        ),
        {"redact_pii": 9},
    ),
    # --- memory: recall + note-taking (v1.141.0) --------------------------
    # Intent words for remembering/recalling. The bare word "memory" (as in
    # "memory usage of the process" — a diagnostics question, not a recall
    # request) deliberately does NOT fire; the memory-noun branch requires a
    # possessive ("your/my/our memory") because that phrasing is about what
    # the assistant/user knows, never about RAM. remember/recall/note(s)/
    # "what do we know" carry the rest of the intent.
    #
    # v1.173.0 adds ``ltm_search`` here: this rule owned the memory VOCABULARY
    # but armed only the federated reader and the writer, so the one tool that
    # goes straight at the knowledge bases was missing from the very sentences
    # that ask for them. It stays BELOW ``recall`` — recall federates every
    # store (files, notes, graph, past conversations) and must keep the first
    # slot when a message is memory-ish.
    (
        re.compile(
            r"\b(remember|recall|notes?|what do (?:we|you) know|"
            r"(?:your|my|our) memor(?:y|ies))\b",
            re.IGNORECASE,
        ),
        {"recall": 8, "ltm_search": 6, "ltm_append": 5},
    ),
    # --- a STATED PREFERENCE (v1.279.0) -----------------------------------
    # ``remember_preference`` sat in AUTO_SAFE_TOOLS since v1.141.0 with no
    # rule awarding it — and membership without a rule arms NOTHING (see the
    # note at the end of this table). So "from now on keep answers short" in
    # chat reached no memory at all, while the same sentence inside an agent
    # run became a weight-5 lesson. The vocabulary is the shape of a lasting
    # instruction about HOW the user wants things done, not a one-off ask:
    # "from now on", "always/never <do>", "I prefer", "call me". A one-off
    # ("always" inside "is it always taxable?") costs one offered tool slot
    # the model may ignore; the brief tells it what counts.
    (
        re.compile(
            r"\b(?:from now on|going forward|in (?:the )?future|"
            r"(?:i|we) (?:would |'d )?prefer|i'?d prefer|i (?:really )?like (?:it|my|when|things)|"
            r"call me|my name is|remember that i|"
            r"(?:please )?always (?:use|write|answer|reply|respond|give|format|keep|make|include|"
            r"start|end|put|send|call|address|sign|speak|talk)|"
            r"never (?:use|write|answer|reply|respond|give|format|include|call|send|address|sign)|"
            r"don'?t (?:ever )?(?:use|write|give|include|call|send|address|sign)|"
            r"stop (?:using|writing|giving|including|calling|sending))\b",
            re.IGNORECASE,
        ),
        {"remember_preference": 7},
    ),
    # --- the GENERAL calling vocabulary (v1.173.0) ------------------------
    # The user's words: "multiple agents are to utilize this centralized brain,
    # so much of what long-term details are needed should be ALWAYS REACHABLE.
    # Also for calling it, terms like 'search your memory' or 'look into the
    # history' would be more general for all the users, not just myself."
    #
    # v1.172.x accreted THIS firm's nouns ("firm docs", "hermes brain"). A
    # brain shared by many agents has to answer to the words ANY user would
    # say, or long-term knowledge is reachable only by the person who named it.
    #
    # (a) A STORE NOUN under a possessive — "search your memory", "look into
    #     your memory", "check your notes", "your knowledge", "our records".
    #     No verb is required (the same call the wiki rule above makes): a
    #     possessive plus a store noun is already a statement about what WE
    #     hold. It cannot be the RAM sense ("memory usage of the process" has
    #     no possessive) and it cannot be a stranger's filing cabinet.
    #
    #     THE WEIGHTS ARE SMALL ON PURPOSE, and this is the whole subtlety of
    #     the rule. `memor(y|ies)` and `notes?` are ALREADY owned by the
    #     v1.141.0 rule above, so a full-weight rule here does not widen the
    #     vocabulary — it DOUBLE-SCORES the sentences that already matched, and
    #     the cap is 6. Measured at 8/7: "redact the pii in my notes pdf and
    #     save a new file in the folder" lost `redact_pii` (the user asked to
    #     redact and only `redact_scan` was armed — the v1.153.2 failure where
    #     the reply announces work no armed tool can do), "our records show a
    #     $500 payment; add it to the spreadsheet" lost `excel_edit`, and
    #     "extract the tables from the pdf of my notes and check the formulas
    #     in the sheet" lost `excel_formula_check`. This rule's job is to ADD
    #     the nouns the old rule never had (`knowledge`, `records`, `archives`,
    #     "the team's notes") and to nudge, not to outrank the verb the user
    #     actually wrote. Deleting the overlapping nouns instead is NOT the fix:
    #     "check your notes for the retention policy" then loses recall's first
    #     slot to `read_document`, because the nudge is what wins that tie.
    #     A possessive store noun does appear in pure declaratives with no
    #     lookup intent ("our records show a $500 payment", "to the best of my
    #     knowledge the return was filed"). At 3/2 that costs two read-only
    #     tools on a sentence that armed nothing else, and cannot cost a slot on
    #     a sentence that did — which is the only harm worth preventing.
    (
        re.compile(
            r"\b(?:your|our|my|the (?:shared|team'?s|firm'?s|company'?s))\s+"
            r"(?:own\s+|long[-\s]?term\s+|internal\s+|saved\s+|stored\s+)?"
            r"(?:memor(?:y|ies)|knowledge|notes?|records?|archives?)\b",
            re.IGNORECASE,
        ),
        {"recall": 3, "ltm_search": 2},
    ),
    # (b) The verb-shaped asks that name no store at all. Every alternative is
    #     anaphoric ("it"/"that") or first-person-plural ("we"/"you" = this
    #     assistant) — it refers to something ALREADY IN PLAY, which is what
    #     makes it a memory question instead of a web one:
    #       "look it up" / "look that up"  — deliberately NOT the web rule's
    #         `look up X`, which names an external subject and keeps its own
    #         sentence ("look up the IRS phone number online" must stay a web
    #         search; pinned both ways in tests/test_brain_reach_v1173.py).
    #       "what do we have on the Henderson file" / "what do you have on X"
    #       "dig up ..." / "pull up what we have"
    #
    #     `recall` is weighted 7, one BELOW the web rule's 8, and that single
    #     point is load-bearing. "look it up ON GOOGLE" and "look it up ONLINE"
    #     match this rule AND the web rule; at equal weight recall won the
    #     alphabetical tiebreak, so an unambiguous web request led with the
    #     brain. Both tools still arm (the anaphor may well point at something
    #     we already hold), but when the user names the web the web goes first.
    #     Nothing else changes: with no web marker present this rule is the only
    #     one firing, so "look it up" is still exactly `recall` + `ltm_search`.
    (
        re.compile(
            r"\blook\s+(?:it|that|this|them|these|those)\s+up\b|"
            r"\bwhat (?:do|does) (?:we|you) have\b|"
            r"\bwhat have (?:we|you) got\b|"
            r"\bdig\s+(?:up|out)\b|"
            r"\bpull\s+up\s+(?:what|everything|anything|all)\b",
            re.IGNORECASE,
        ),
        {"recall": 7, "ltm_search": 6},
    ),
    # (c) "look into the history" / "search the history" — the user's other
    #     example. TWO surfaces answer to that word and they are not the same
    #     thing: ``history_search`` reads THIS APP's own threads, ``ltm_search``
    #     reads the knowledge bases, ``recall`` federates both. The phrase names
    #     the past record without saying which, so it arms all three,
    #     history-first, rather than guessing (a wrong single pick reads to the
    #     user as "we never discussed that").
    #
    #     PRECISION, decided case by case: the article must sit directly
    #     against the noun, which keeps out every history that is NOT our
    #     record — "the BROWSER history", "the GIT history", "the REVISION
    #     history" all fail the match because the intervening word is not one
    #     of the conversation nouns. And an "of" immediately after means the
    #     word is a TOPIC, not a place to look ("look into the history OF the
    #     S-corp election"), so the lookahead drops it.
    #
    #     Two asymmetries were fixed after v1.173.0's first cut, both of which
    #     sent a question about the user's OWN record to the internet — the
    #     precise failure this wave exists to remove:
    #       * `look`/`dig`/`comb`/`go back` accepted a preposition but
    #         `search`/`check`/`review`/`scan` had to sit against the article,
    #         so "look through the history" matched and "search THROUGH the
    #         history" did not — and since the web rule owns the bare verb
    #         `search`, that sentence armed web_search and nothing else.
    #       * the conversation nouns were singular-only: "search our message
    #         history" reached the thread index, "search our messageS history"
    #         went to the web. Both are the same sentence.
    (
        re.compile(
            r"\b(?:(?:search|check|review|scan)"
            r"(?:\s+(?:back\s+)?(?:through|in|into))?|"
            r"look\s+(?:in|into|through|back\s+(?:in|through|at))|"
            r"dig\s+(?:in|into|through)|go\s+back\s+through|"
            r"comb\s+through)\s+"
            r"(?:the|our|your|my|this)\s+"
            r"(?:(?:conversation|chat|message|thread|session)s?\s*)?"
            r"histor(?:y|ies)\b(?!\s+of\b)",
            re.IGNORECASE,
        ),
        {"history_search": 8, "recall": 7, "ltm_search": 4},
    ),
    # --- the KNOWLEDGE-BASE vocabulary (v1.172.0) -------------------------
    # A live report: "it has no access to the wikis — blind as a bat." The
    # bases were registered and `recall` was armable, but NOTHING here matched
    # the word people actually use. "What does our wiki say about X" armed no
    # tool at all and answered from thin air — the worst possible failure for
    # a question that names a source. These nouns are unambiguous (a wiki /
    # handbook / runbook / knowledge base IS a store to look in), so they arm
    # BOTH the memory bases and file search: a "wiki" is a markdown vault for
    # one user and a folder of docs for the next, and the model should be able
    # to reach whichever it is rather than guess.
    #
    # The possessive list is deliberately concrete rather than "any word +
    # docs": it was widened after testing against a real firm's wiki, where
    # "look in the FIRM docs for the client template" armed nothing at all —
    # the vocabulary has to be the user's, not the developer's. "the/our
    # brain" is here for the same reason: it is what people call the store
    # once it has a name (the bases here are literally `brain` and
    # `hermes-brain`), and the definite article keeps it away from "brain
    # surgery" prose.
    (
        re.compile(
            r"\b(wikis?|knowledge ?base|documentation|handbooks?|runbooks?|"
            r"playbooks?|(?:the|our|company|team|internal|firm|office|practice) docs|"
            r"(?:the|our|my|hermes) brains?)\b",
            re.IGNORECASE,
        ),
        {"recall": 8, "ltm_search": 7, "file_search": 6},
    ),
    # --- past conversations (v1.142.0) ------------------------------------
    # "what did we decide about X", "find the thread where we discussed Y",
    # "when did we talk about Z" — a question about THIS APP'S OWN history,
    # which is exactly what history_search reads. THREE alternatives:
    #
    # 1. an asking verb AND a conversation noun within 30 chars. Deliberately
    #    narrow — "search the web", "find the file", "search my documents for
    #    the S-corp election" and "search my notes for X" carry no conversation
    #    noun and must NOT fire (pinned by negative tests; the last two are the
    #    adversarial pair, since they differ from a real hit by ONE word).
    # 2. ``<wh-word> did we`` — "WHAT did we decide about the S-corp election",
    #    "when did we settle on the 15th", "why did we drop that client", "how
    #    did we handle this last year". This is the form the tool's own
    #    description leads with, and enumerating verbs missed it: the first cut
    #    listed discuss/talk/say, so "what did we DECIDE about X" — the spec's
    #    headline example — armed nothing at all. Interrogative + "did we" is
    #    past-tense by construction and cannot be about a file or a web page,
    #    so it is high-precision without a verb list to keep chasing.
    # 3. the same verb group after "we", for phrasings that skip the wh-word
    #    ("find where we agreed on the fee").
    (
        re.compile(
            r"\b(?:find|search|which|what)\b.{0,30}"
            r"\b(?:conversations?|chats?|threads?|"
            r"we\s+(?:discuss|talk|say|said|decid|agree|settl|conclud|chose))"
            r"|\b(?:what|when|which|where|why|how) did we\b",
            re.IGNORECASE,
        ),
        {"history_search": 8},
    ),
    # --- earlier WORK, by folder (v1.547.0, next leaps 13-a) ----------------
    # "what did we do in this folder?", "what have we done on the price
    # list?", "have I worked on this before?", "the earlier work for
    # Hartleys": a question about what was DONE (Iron Jarvis's own record of
    # pieces of work: folder, date, outcome, files), which `work_history`
    # reads. Narrow on purpose: a doing verb in the past after "did/have we"
    # ("what did we DECIDE" stays history_search's alone, "what do we do
    # about X" is advice, not the record), and "you" is left out ("what did
    # you do?" right after a reply is about that reply).
    (
        re.compile(
            r"\b(?:what|which)\s+(?:work\s+|things?\s+)?(?:did|have|had)\s+(?:we|i)\s+"
            r"(?:already\s+|just\s+|ever\s+)?"
            r"(?:do|done|work(?:ed)?\s+on|finish(?:ed)?|made|written|wrote|change[ds]?)\b"
            r"|\b(?:have|had|did)\s+(?:we|i)\s+(?:already\s+|ever\s+)?"
            r"(?:worked\s+on|work\s+on|done|do)\s+(?:this|that|it|these|those|anything|any\s+work)\b"
            r"[^.?!\n]{0,40}?\b(?:before|already|yet)\b"
            r"|\b(?:earlier|past|previous|prior|older)\s+work\b"
            r"|\bwork\s+(?:history|record|on\s+record)\b"
            r"|\bwhat\s+(?:was|has\s+been|got)\s+done\b",
            re.IGNORECASE,
        ),
        {"work_history": 8},
    ),
    # --- what is FILLING this chat (the intelligence plan, release 6) -------
    # "why is this chat getting full?", "what is filling this chat?", "what is
    # using up this conversation?", "how full is this chat?", "how much room
    # is left in this chat?", "is this chat running out of room?": a question
    # about the chat's own ROOM, which `chat_fullness` reads from Iron
    # Jarvis's record. Narrow on purpose (the held table is
    # tests/test_intel_06_chat_fullness.py HELD_ARM / HELD_NOT):
    # * the CHAT (conversation, thread) is the thing that is full or filling.
    #   "Long" is not "full" ("why is my chat so long to load", "so long
    #   winded"), and another thing with "chat" in its name is not the chat
    #   (`_CHAT_FULL_SUBJECT`: "the chat room at the venue", "the chat server");
    # * full OF something is not a question about room ("why is this chat
    #   full of typos"), except the one asking that is: "what is this chat
    #   full of"; "full screen" is not about room either;
    # * "my disk is getting full", "the inbox is full" and "fill in this
    #   form" arm nothing here.
    (
        re.compile(
            # why is this chat (getting / so / almost ...) full | filling up
            r"\b(?:why\s+(?:is|has|did)|how\s+come(?:\s+(?:is|has|did))?)\s+" + _CHAT_FULL_SUBJECT + r"\s+"
            r"(?:(?:getting|gotten|got|become|becoming|so|that|already|almost|nearly|this)\s+){0,2}"
            r"(?:full\b(?!\s+(?:of|screen)\b)|fill(?:s|ing|ed)?\s+up\b)"
            # what is filling (up) / using up / taking up (the room in) this chat
            r"|\bwhat(?:'s|\s+is|\s+has\s+been)\s+(?:filling(?:\s+up)?|using\s+up|taking\s+up|eating\s+up)\s+"
            r"(?:(?:all\s+)?(?:the\s+)?(?:room|space)\s+in\s+)?" + _CHAT_FULL_SUBJECT +
            # how full is this chat / is this chat (almost) full
            r"|\bhow\s+full\s+is\s+" + _CHAT_FULL_SUBJECT +
            r"|\bis\s+" + _CHAT_FULL_SUBJECT + r"\s+(?:(?:getting|almost|nearly|already|too)\s+)?full\b(?!\s+(?:of|screen)\b)"
            # how much room is left in this chat
            r"|\bhow\s+much\s+(?:room|space)\s+is\s+(?:left|free|used)\s+in\s+" + _CHAT_FULL_SUBJECT +
            # this chat is running out of room
            r"|" + _CHAT_FULL_SUBJECT + r"\s+(?:is\s+)?run(?:ning|s)?\s+out\s+of\s+(?:room|space)\b"
            # what is this chat full of
            r"|\bwhat\s+is\s+" + _CHAT_FULL_SUBJECT + r"\s+(?:full|filled\s+up)\s+(?:of|with)\b"
            # the fullness of this chat
            r"|\bfullness\s+of\s+" + _CHAT_FULL_SUBJECT,
            re.IGNORECASE,
        ),
        {"chat_fullness": 8},
    ),
    # --- what Iron Jarvis CHECKED (the intelligence plan, release 5) --------
    # "what did you check?", "what was checked?", "did you check the
    # totals?", "how do you know the spreadsheet is right?": a question
    # about Iron Jarvis's checks of its WORK in this chat, which
    # `checks_list` reads from its own record. Narrow on purpose:
    #   * "you"/"Jarvis" as the checker, in the past ("check my email" and
    #     "can you check the contract" ask for something to be done now);
    #   * what was checked must be the WORK (`_CHECKED_WORK`: totals,
    #     numbers, a file, a spreadsheet, a report ...), or a bare "it" /
    #     "that" that ends the question. "did you check the weather?", "have
    #     you checked the mail" and "what did you check in to the repo" are
    #     about something else and arm nothing here;
    #   * "how do I know <the work> is right", never "... is right for us".
    (
        re.compile(
            r"\b(?:what|which\s+(?:things?|files?|parts?|sheets?))\s+(?:did|have|has)\s+"
            r"(?:you|jarvis|iron\s+jarvis|it)\s+(?:actually\s+|really\s+|already\s+)?"
            r"(?:check|checked|double[\s-]?check(?:ed)?)\b(?!\s+(?:in|into|out|off|with)\b)"
            r"|\bwhat\s+(?:was|got|has\s+been|were)\s+(?:actually\s+|really\s+)?checked\b(?!\s+(?:in|into|out|off)\b)"
            r"|\b(?:did|have)\s+(?:you|jarvis|iron\s+jarvis)\s+(?:actually\s+|really\s+|already\s+|even\s+)?"
            r"(?:check|checked|double[\s-]?check(?:ed)?)\s+(?:"
            r"(?:(?:the|that|this|those|these|its|my|your|all\s+(?:of\s+)?the|any\s+of\s+the|all|any)\s+)?"
            r"(?:grand\s+|final\s+)?" + _CHECKED_WORK + r"\b"
            r"|(?:if|whether|that)\s+(?:it|they|this|that|the\s+" + _CHECKED_WORK + r")\b"
            r"|(?:it|them|that|this|those|these)(?=\s*(?:[?.!,;]|$)))"
            r"|\bhow\s+do\s+(?:you|i|we)\s+know\s+(?:that\s+)?(?:it|this|that|they|the\s+" + _CHECKED_WORK + r")\s+"
            r"(?:(?:is|are)\s+(?:right|correct|accurate)(?!\s+for\b)|adds?\s+up)\b"
            r"|\bwhat\s+(?:could|did)\s+(?:you\s+)?not\s+(?:be\s+)?check(?:ed)?\b"
            r"|\bwhat\s+(?:was|were)\s+not\s+checked\b",
            re.IGNORECASE,
        ),
        {"checks_list": 8},
    ),
    # --- saved workflows (v1.170.0) ---------------------------------------
    # "run my month-end workflow", "what workflows do I have" — the module is
    # reachable from chat. Only the READ-ONLY lister is auto-armed (see the
    # AUTO_SAFE_TOOLS note); with it in hand the model can name real saved
    # workflows instead of guessing, and workflow_run stays consent-gated.
    (
        re.compile(r"\bworkflows?\b", re.IGNORECASE),
        {"workflow_list": 7},
    ),
    # --- the app itself (v1.224.0) ------------------------------------------
    # "how do I turn on computer use", "where in the app is the undo page",
    # "what does the Reflex page do", "do I have a schedule for …" — questions
    # ABOUT Iron Jarvis or about the user's own things inside it. Narrow on
    # purpose: a bare "what is" must not arm a lookup on every chat question.
    #
    # v1.353.0 (G38): the questions a NEW user asks first. "What can you do?"
    # is the first suggestion pill on the empty chat, and it armed nothing —
    # the model answered from its own idea of itself instead of the Handbook.
    # So the rule also hears "what can/could you do", "what can you help me
    # with", "what are you able to do", "what are your capabilities"; the
    # how-do-I verbs a first week actually uses (connect, schedule, chat,
    # text, add, install, pair, send, automate — "how do I chat with you from
    # my phone", "how do I connect gmail", "how do I schedule something");
    # and "can I/you … from my phone / from my browser / on a schedule".
    # "what can you do ABOUT/TO …" is a request about something else, so it
    # is left out. The awarded tools are READ-ONLY lookups (AUTO_SAFE_TOOLS),
    # so a sentence that only looks like a question about the app costs a
    # schema and nothing else.
    #
    # v1.360.0 (lane 10B, the final re-audit's G38 regression): the how-do-I
    # branch (named ``guide_howdo``) armed the Handbook for ANY how-to — "how
    # do I connect my printer to wifi", "how do I send a wire transfer", "how
    # do I install node" — so a real model could spend a round on the
    # Handbook. That branch now counts only when its sentence is about Iron
    # Jarvis (:func:`_how_to_is_about_jarvis`: its name, "you" as the one
    # asked, "here" / "this app", a feature word of the Handbook / Everything
    # list, or a catalog app beside a connect verb). The other branches name
    # the app or ask it about itself, and stay as they were.
    (
        _GUIDE_RX,
        _GUIDE_WEIGHTS,
    ),
    # --- the app's HEALTH (v1.344.0, "Jarvis looks after itself") -----------
    # "something is broken", "why did that fail", "is the app healthy", "what
    # errors has the daemon logged", "my MCP pack is not loading", "the tool
    # failed, can you fix it", "why is the app slow". Before this rule a user
    # whose pack had died asked chat and got a guess, because the readers that
    # KNOW (`app_health`, `pack_status`, `run_doctor`) were armed by nobody —
    # the `history_search`/`view_image`/`rename_file` shape, again.
    #
    # READ-ONLY BY CONSTRUCTION, so the rule stays UNGATED (no `_imperative()`):
    # every tool it awards is a reader in `AUTO_SAFE_TOOLS`, and a question
    # about the app's health is exactly the sentence that wants one. The REPAIR
    # verbs ("restart the pack", "rescan providers") are a different rule in
    # `_ASK_RULES`, gated, because they change something.
    #
    # WEIGHTS: `app_health` at 8 leads a plain failure sentence; `run_doctor`
    # rides at 5 (the doctor's rows are the second thing to read); `pack_status`
    # at 4 is lifted past both by the pack rule below when a pack is named.
    (
        _FAILURE_RX,
        {"app_health": 8, "run_doctor": 5, "pack_status": 4},
    ),
    # A PACK is named: `pack_status` leads (it carries the reason, the fix and
    # the masked stderr tail; `app_health` only names the pack), `app_health`
    # rides beneath it for the rest of the picture.
    (
        _PACK_RX,
        {"pack_status": 9, "app_health": 4},
    ),
    # "what went wrong with my schedule", "why did the nightly run fail", "is my
    # workflow broken" — a failure question about one of the user's OWN records.
    # The rows live behind `app_search`/`app_status` (the Guide's lookups), so
    # those are what a question deserves; the record WRITERS (`schedule_update`,
    # `schedule_delete`, `workflow_schedule`, …) are ask tier in
    # `settings/records.py` and its `record_tools_for` refuses a question-shaped
    # message on its own side. Both orders, same clause.
    (
        re.compile(
            _RECORD_NOUN + r"[^.!?]{0,60}?" + _FAILURE_WORDS
            + r"|" + _FAILURE_WORDS + r"[^.!?]{0,60}?" + _RECORD_NOUN,
            re.IGNORECASE,
        ),
        {"app_search": 7, "app_status": 5},
    ),
    # --- YOUR BROWSER, read tier (v1.235.0) --------------------------------
    # WITHOUT THIS ENTRY THE THREE BROWSER TOOLS WERE REGISTERED AND ARMABLE BY
    # NOBODY. `AUTO_SAFE_TOOLS` is only the allowlist FILTER at the bottom of
    # `select_auto_tools` — selection needs a scoring rule, so membership alone
    # arms nothing, and the roster exemption that pointed at that membership as
    # proof of reachability was green over a dead path. Measured before this rule
    # landed: "what tabs do I have open in my browser?" -> [], "list my chrome
    # tabs" -> [], "is my browser connected to Jarvis?" -> []. That is exactly
    # the shape this module's own history names — history_search, view_image and
    # rename_file each shipped registered, permissioned and armed by nobody.
    #
    # NOT FRONTED WITH `_imperative()`, unlike the image rule below: all three
    # tools are `Reversibility.READONLY` / `RiskClass.READ`, so there is no
    # change to withhold from an ENQUIRY — "why did you list my tabs?" arming a
    # tab lister costs a schema and nothing else. Three gates sit ahead of any
    # disclosure and none of them is this selector's to open: `browser_access`
    # (ships `off`), a paired browser, and Chrome's site grant.
    #
    # FALSE ARMS, honestly stated. "tab" is an EXCEL word in this app ("the
    # summary tab of that workbook"), so a bare `tabs?` is deliberately NOT a
    # signal: it needs a wh-word/`list` in front of it, or "open"/"I have"
    # behind it. "edge" is left out of the browser list for the same reason —
    # "edge case", "cutting edge". A research sentence that happens to say "in
    # my browser" arms these three alongside `web_search`; that is a deliberate,
    # cheap over-name (this module's standing "over-naming beats over-arming"),
    # and a browser that is off refuses honestly at execute.
    (
        re.compile(
            # 1. the browser is NAMED.
            r"\b(?:browsers?|chrome|chromium|firefox|safari)\b"
            # 2. TABS, with a neighbour that makes them browser tabs.
            r"|\b(?:what|which|how\s+many|list)\b.{0,30}\btabs?\b"
            r"|\btabs?\b.{0,30}\b(?:open|i\s+have)\b"
            # 3. "what page am I on", "what am I looking at" — the sentence a
            #    user types INSTEAD of naming the browser at all.
            r"|\bwhat\s+page\s+(?:am\s+i|i.m)\b"
            r"|\bwhat\b.{0,20}\b(?:am\s+i|i.m)\b.{0,20}"
            r"\b(?:looking\s+at|viewing|browsing|reading)\b",
            re.IGNORECASE,
        ),
        # `browser_list_tabs` leads: "what am I looking at" is answerable from
        # the tab list too, while the reverse is not true. `browser_get_status`
        # rides lowest here and is lifted by the rule below, which is where the
        # sentences that are actually ABOUT the connection live.
        {"browser_list_tabs": 7, "browser_get_active_tab": 6, "browser_get_status": 5},
    ),
    # "is my browser connected?", "did the browser add-on pair?", "is chrome set
    # up with Jarvis?" — a question about the PLUMBING, where the status tool is
    # the answer and the tab lister is not. Accumulates on top of the rule above
    # (both fire on these sentences), which is what puts status first.
    (
        re.compile(
            r"\b(?:browsers?|chrome|chromium|firefox|safari|add.?on)\b.{0,40}"
            r"\b(?:connect|connected|pair(?:ed|ing)?|working|set\s?up|status|"
            r"hooked\s?up)\b",
            re.IGNORECASE,
        ),
        {"browser_get_status": 6},
    ),
    # --- YOUR BROWSER, reading the page (v1.236.0) -------------------------
    # THE INTERACTION THIS EXISTS FOR (D16): "what page do I have open and what
    # is it about?" — asked in a Build pane, answered without the user pasting a
    # URL. The Ship-1 rule above arms the tab LISTERS, which answer the first
    # half and cannot touch the second: a tab row is an id, a title and a URL.
    # Measured with only that rule in place, all three of the plan's own drive
    # sentences armed no page reader at all:
    #   "what does this page say"        -> ['browser_list_tabs', ...] (titles only)
    #   "read the page I have open"      -> []
    #   "summarise what I'm reading"     -> []
    # The middle one is the shape this module's history keeps repeating —
    # `AUTO_SAFE_TOOLS` membership without a scoring rule arms NOTHING, which is
    # how `history_search`, `view_image`, `rename_file` and then Ship 1's own
    # three tools each shipped registered and reachable by nobody.
    #
    # `browser_read_page` LEADS and `browser_get_active_tab` rides with it: the
    # reader needs no tab id (omitted means the active tab, resolved
    # server-side), but the model that has both can name the tab it read in the
    # same turn instead of describing an unattributed wall of text.
    #
    # FALSE ARMS, honestly stated. "the page" is also a PDF word in this app
    # ("summarise the page 3 table"), so a page reader can arm on a sentence
    # about a document. That is this module's standing "over-naming beats
    # over-arming": the reader costs a schema, the document tools armed by the
    # attachment pass keep their own slots, and a browser that is off — or one
    # nobody paired — refuses honestly at execute and names the remedy.
    (
        re.compile(
            # 1. an asking/reading verb, then the page the user is ON.
            r"\b(?:read|summari[sz]e|summarise|scan|skim|check|explain|"
            r"translate|what\s+does|what(?:'s|s| is)\s+(?:on|in)|"
            r"tell\s+me\s+about)\b"
            r"[^.?!]{0,40}\b(?:this|that|the|current|my)\s+(?:\w+\s+){0,2}"
            r"(?:page|tab|site|article)\b"
            # 2. the page named as the one in front of them, verb-first or not:
            #    "the page I have open", "the tab I'm on", "what I'm reading".
            r"|\b(?:page|tab|article|site)\s+(?:that\s+)?i(?:'m|\s+am|m)?\s+"
            r"(?:have\s+open|on|am\s+on|looking\s+at|reading|viewing)\b"
            r"|\bwhat\s+(?:i'm|i\s+am|im)\s+(?:reading|looking\s+at|viewing)\b"
            # 3. the identity question, which in practice is asked WITH the
            #    content question ("what page do I have open and what is it
            #    about?"). The tab listers are scored by the rule above; this
            #    adds the reader so the second half is answerable too.
            r"|\bwhat\s+page\s+(?:am\s+i|do\s+i\s+have|is\s+(?:this|open))\b",
            re.IGNORECASE,
        ),
        {"browser_read_page": 8, "browser_get_active_tab": 4},
    ),
    # The element registry: "what fields does this form have", "what can I
    # click", "list the links on this page". `browser_get_elements` is the tool
    # that answers those precisely; `browser_read_page` rides beneath it because
    # its `interactive` mode already returns the registry, so a model with both
    # can answer in one call when the page is small.
    (
        re.compile(
            r"\b(?:buttons?|links?|fields?|inputs?|checkboxes?|dropdowns?|"
            r"menus?|forms?)\b[^.?!]{0,40}\b(?:this|that|the|current)\s+"
            r"(?:\w+\s+){0,2}(?:page|form|site|tab|screen)\b"
            r"|\b(?:this|that|the|current)\s+(?:\w+\s+){0,2}(?:page|form)\b"
            r"[^.?!]{0,40}\b(?:buttons?|links?|fields?|inputs?|checkboxes?|"
            r"dropdowns?)\b"
            r"|\bwhat\s+can\s+i\s+(?:click|fill|type)\b",
            re.IGNORECASE,
        ),
        {"browser_get_elements": 7, "browser_read_page": 3},
    ),
    # A picture of the tab. Deliberately NARROW: it requires a browser/page word
    # beside the capture verb, because "take a screenshot" on its own is at
    # least as likely to mean the user's DESKTOP — which is `record_screenshot`
    # in `computeruse`, is not in `AUTO_SAFE_TOOLS`, and stays behind explicit
    # arming. Arming the browser's camera for a request about the screen would
    # send back a picture of the wrong thing, confidently.
    (
        re.compile(
            r"\b(?:screen\s?shot|screen\s?grab|capture|snapshot|picture\s+of)\b"
            r"[^.?!]{0,30}\b(?:page|tab|browsers?|chrome|site|window)\b"
            r"|\b(?:page|tab|browsers?|chrome|site)\b[^.?!]{0,30}"
            r"\b(?:screen\s?shot|screen\s?grab)\b",
            re.IGNORECASE,
        ),
        {"browser_screenshot": 7},
    ),
    # --- images -----------------------------------------------------------
    # v1.196.0 round 5 fronts this with `_imperative()` too: `image_convert` and
    # `image_resize` are `_CHANGE_TOOLS`, so "why did you resize the photo?" was
    # a silent grant of two file writers. `image_info` (READONLY) rides on the
    # gated rule rather than getting an ungated twin — it is armed by no other
    # rule, and losing it on an ENQUIRY about resizing costs a turn nothing the
    # `view_image` rule below does not already cover.
    (
        re.compile(
            _imperative()
            + r"(?:resize|convert|compress|shrink|scale)\b.{0,40}"
            r"\b(image|photo|picture|png|jpe?g|screenshot)s?\b",
            re.IGNORECASE,
        ),
        {"image_convert": 6, "image_resize": 6, "image_info": 3},
    ),
    (
        re.compile(
            r"\b(what(?:'s| is) (?:in|on)|describe|look at|read)\b.{0,30}"
            r"\b(image|photo|picture|screenshot)s?\b",
            re.IGNORECASE,
        ),
        {"view_image": 7},
    ),
]

# --- YOUR BROWSER: the acting rules that ADDRESS AN ELEMENT (v1.237.0) -------
#
# ONE PATTERN, TWO TIERS, and the pairing is the whole point of this list.
#
# `browser_click`, `browser_type` and `browser_press_key` each call
# `BrowserRuntime.prepare_action` with `need_snapshot=True` — section 8.6 of the
# implementation plan taken literally, "acting on a page nobody has read is
# acting blind" — so on a tab nothing has read they REFUSE, with a remedy that
# names exactly one tool: "No current snapshot for this tab. Call
# browser_read_page and retry with the new element ID."
#
# Ship 3's first cut scored the acting tool ALONE, and driving it is what showed
# the dead end. The ship's own live drive ("type a phrase into the search field
# and press Enter") armed `browser_type` and nothing else; the model called it;
# the tool refused STALE_SNAPSHOT; the model followed the remedy and called
# `browser_read_page` — and the v1.227.0 roster gate refused THAT, because the
# reader was not on the turn's roster ("`browser_read_page` is not one of this
# agent's tools — it was not run"). The turn ended with nothing done and no move
# left. An acting tool armed without the reader it structurally requires is not
# a capability; it is one refusal followed by another.
#
# So each rule scores into both tiers, and the two halves CANNOT be merged:
#
# * the ACTING tool into `_ASK_RULES` — visible but ungranted, so the call
#   pauses for the approval card the deny floor exists to raise;
# * `browser_read_page` into `_RULES` — READ, `allow` by default, no card.
#
# A name scored in `_ASK_RULES` that is not in `ASK_TIER_TOOLS` is dropped by
# the filter at the bottom of `select_ask_tools`, so the reader could not have
# been scored there; and it must never JOIN that tier either, because that tier
# means "ask the user first" and putting a card in front of looking is the
# opposite of what Ship 2 shipped.
#
# ONLY `browser_read_page`. The refusal names one tool, its default
# `interactive` mode is the one that carries element ids, and
# `browser_get_elements` already has its own rule above for the sentences that
# ask what is on a page — a second reader here would spend a schema slot of the
# arming cap on the same fact.
#
# NOT the other five acting rules. `navigate`, `create_tab`, `scroll`,
# `activate_tab` and `close_tab` all pass `need_snapshot=False`: none of them
# addresses an element, so none can dead-end this way, and arming a page reader
# for "go to example.com in my browser" would be a false arm on a sentence about
# a page nobody needs read.
_BROWSER_ELEMENT_RULES: list[tuple[re.Pattern[str], dict[str, int], dict[str, int]]] = [
    (
        # Clicking, pressing and submitting, on a PAGE.
        re.compile(
            r"\b(?:click|press|tap|hit|push|submit)\b[^.?!]{0,60}"
            r"\b(?:button|link|checkbox|tab|menu|page|form|site|browser|chrome)\b"
            r"|\b(?:click|press|tap|hit)\s+(?:on\s+)?(?:the\s+)?"
            r"[\\\"'“‘][^\\\"'”’]{1,60}[\\\"'”’]",
            re.IGNORECASE,
        ),
        {"browser_click": 8},
        {"browser_read_page": 7},
    ),
    (
        # Typing, filling and searching INTO something on a page. `press_enter`
        # is an argument of `browser_type`, so a "type X and hit enter" sentence
        # needs only the one tool; `browser_press_key` rides lower for the
        # sentences that press a key and type nothing.
        re.compile(
            r"\b(?:type|enter|fill|fill\s+in|fill\s+out|put)\b[^.?!]{0,60}"
            r"\b(?:field|box|form|input|search\s?(?:bar|box)?|page|site|browser|"
            r"chrome)\b"
            r"|\b(?:search|look\s+up)\b[^.?!]{0,40}\b(?:on|in)\b[^.?!]{0,20}"
            r"\b(?:this|that|the)\s+(?:\w+\s+){0,2}(?:page|site|tab)\b",
            re.IGNORECASE,
        ),
        # v1.400.9: a form is several fields, so the one-card batch rides
        # beside browser_type; both are ask-armed, never granted.
        {"browser_type": 8, "browser_fill_form": 7, "browser_press_key": 3},
        {"browser_read_page": 7},
    ),
    (
        # A bare key press: "press Enter", "hit Escape", "press Tab twice".
        # Named keys only — this is the one acting rule with no browser noun, so
        # it is bounded by a closed list of key names instead. "Enter the
        # amount" is a typing sentence and must not land here, which is why the
        # verb must be press/hit/tap and never "enter".
        re.compile(
            r"\b(?:press|hit|tap)\s+(?:the\s+)?"
            r"(?:enter|return|escape|esc|tab|space|backspace|delete|"
            r"arrow\s?(?:up|down|left|right)|page\s?(?:up|down))\b",
            re.IGNORECASE,
        ),
        {"browser_press_key": 7},
        {"browser_read_page": 7},
    ),
]

#: The reader half, appended to :data:`_RULES` so `select_auto_tools` scores it.
#: Appended rather than written out a second time: two copies of a regex this
#: shape drift, and a drifted copy fails SILENTLY — the acting tool still arms,
#: and only a live turn discovers the reader stopped riding with it.
_RULES.extend((rx, auto) for rx, _ask, auto in _BROWSER_ELEMENT_RULES)

#: The positional-branch group names each rule carries, in ``_RULES`` order.
#: Read off the COMPILED pattern rather than maintained by hand — a rule that
#: fronts three verbs with :func:`_imperative` (the convert rule does) gets three
#: names automatically, and a rule that fronts none gets an empty tuple and takes
#: the cheap ungated path in :func:`select_auto_tools`.
_RULE_POS_GROUPS: list[tuple[str, ...]] = [
    tuple(n for n in rx.groupindex if n.startswith(_POS_PREFIX)) for rx, _ in _RULES
]

#: A bound on the retry loop below. NOTHING BLOCKING RUNS ON THE EVENT LOOP
#: (the v1.153.1 rule): every refused position costs another scan of the rest of
#: the message, and a 4,000-character paste full of newlines could otherwise ask
#: for hundreds. Twelve is far past any real sentence and turns the worst case
#: into a constant. Exhausting it REFUSES (the rule awards nothing), because the
#: only positions left to try are ones the gate has already been declining.
#:
#: THAT LAST SENTENCE IS A SAFETY CLAIM AND IT HAD NO TEST. Making exhaustion
#: AWARD instead of refuse left all 196 tests green, while a real turn changes
#: answer: "his email said:" followed by twenty quoted bullets refuses today and
#: arms ``pdf_arrange`` under the mutation — a long quoted list is exactly the
#: input that runs the counter out, so the branch nothing covered was the branch
#: the bound exists for. ``test_a_long_quoted_list_exhausts_the_retries_and
#: _REFUSES`` in tests/test_change_intent_guard_v1196.py drives it.
_MAX_POSITION_RETRIES = 12


def _rule_fires(
    rx: re.Pattern[str], gates: tuple[str, ...], msg: str, cutbox: list[int]
) -> bool:
    """Does one scoring rule AWARD on *msg*? The imperative-position gate, in
    one place (v1.344.0) so :func:`select_auto_tools` and
    :func:`select_ask_tools` ask the same question of a gated rule — the ask
    tier's repair rule is fronted with :func:`_imperative` exactly like the
    image rule, and a second copy of this loop would drift.

    *cutbox* holds the offset of the first :data:`_ENQUIRY` marker (``-1`` =
    not scanned yet); it is a one-element list so the scan is paid at most
    once per message across every rule, lazily — only a GATED rule that fired
    through a POSITIONAL branch ever asks for it.
    """
    if not gates:
        return rx.search(msg) is not None
    # A GATED RULE, and the shape here is what keeps the gate off the hot
    # path. The FIRST search is exactly the one the ungated branch does, so a
    # rule that does not fire costs what it always did; only a rule that DID
    # fire pays for the marker scan, and only a rule whose match came through
    # a POSITIONAL branch pays for a retry.
    m = rx.search(msg)
    tries = 0
    while m is not None and tries < _MAX_POSITION_RETRIES:
        hit = next((g for g in gates if m.group(g) is not None), None)
        if hit is None:  # a CONTEXT-FREE branch matched: award, no context
            break
        if cutbox[0] < 0:
            found = _ENQUIRY.search(msg)
            cutbox[0] = found.start() if found else len(msg) + 1
        if _position_allows(msg, m.start(hit), m.group(hit), cutbox[0]):
            break
        # Retry from just AFTER the refused position rather than after the
        # whole match: a rejected match can be long enough to swallow a
        # legitimate later one, and `finditer` would skip it.
        m = rx.search(msg, m.start(hit) + 1)
        tries += 1
    return m is not None and tries < _MAX_POSITION_RETRIES


def select_auto_tools(
    text: str,
    *,
    attachments: list[str] | None = None,
    exclude: set[str] | frozenset[str] | None = None,
    cap: int = 6,
    max_tools: int | None = None,
    apps_on: "frozenset[str] | set[str] | tuple[str, ...] | list[str] | None" = None,
) -> list[str]:
    """Score *text* (the last user message) + attachment file names and return
    up to *cap* auto-armable tool names, best signal first. Tools in *exclude*
    (the user's explicit picks) are never repeated. Returns ``[]`` for plain
    conversation — no signal, no tools, no latency.

    *apps_on* (v1.358.0) — the catalog ids of the apps the message names
    that are CONNECTED (the chat lanes read them off the turn's grounding).
    Only a connected app takes a search like "search GitHub for …" over from
    the web; ``None`` (agents, the intent gate) reads as none connected.

    *max_tools* is the CAPABILITY ENVELOPE's arming budget (v1.202.0):
    ``envelope/profile.CapabilityProfile.max_tools()`` for the model answering
    this turn. ``None`` — no envelope cap (trusted/unmeasured profiles, and
    every pre-envelope caller) — leaves the selection byte-identical to
    v1.201.0. An int is folded in as ``min(cap, max_tools)`` and truncates at
    the SAME ranked slice today's *cap* does; a value ``<= 0`` means the
    envelope budget is already spent and selects nothing. See the comment at
    the fold below for the rationale and the explicit-picks contract.
    """
    # v1.202.0 — THE ENVELOPE CAP, folded into `cap` so it truncates at the one
    # slice that has always truncated (`ranked[:cap]` below). WHY IT EXISTS: a
    # measured local model picks from the top of a menu, and the menu's WIDTH is
    # itself a failure mode — the evidence run behind v1.174.0 (quoted at
    # `agents/runtime.arm_for_task`: "five `shell` calls where `read_file` was
    # sitting right there") shows a weak model choosing the wrong door simply
    # because it was offered. The envelope's `max_tools()` turns that from a
    # fixed guess (6 for everybody) into a measured band: a model that held the
    # native tool rung keeps today's cap (None), one that wobbled gets 4 or 3.
    #
    # TWO CONTRACTS RIDE ON THE FOLD, both directions preserved by construction:
    #
    # * EXPLICIT PICKS ARE NEVER THE ENVELOPE'S TO DROP. A "+" pick is a CONSENT
    #   STATEMENT — the interactive grant the permission engine's session_allow
    #   is built on (module docstring) — and a measured capability band is a
    #   statement about model SKILL. Skill evidence must not override consent:
    #   the user who armed five tools by hand gets five tools, however weak the
    #   model measured. That holds structurally here because this function
    #   returns AUTO slots only (explicit picks arrive via `exclude` and are
    #   never in the ranking), so `max_tools` can only ever shrink the auto
    #   contribution. Callers uphold the other half: pass the envelope's
    #   REMAINING budget after their explicit picks (`max_tools - len(explicit)`
    #   in `chat_turn._resolve_armed_tools`' shape), never a truncated explicit
    #   list — when the picks alone meet the band, the remainder is <= 0 and
    #   auto arming yields entirely while every pick survives.
    # * OVER-NAMING beats OVER-ARMING, exactly as with `cap` today. `cap` is an
    #   ARMING budget, not an intent verdict — the attachment consent gate
    #   (`documents/attachment_rag.change_verbs_wanted`, "THE SCORER IS RUN
    #   UNCAPPED") deliberately calls this function with the cap wide open so a
    #   verb the sentence genuinely scored is never invisible to consent just
    #   because unrelated tools outranked it. `max_tools` is the same kind of
    #   budget and takes the same treatment: intent-gate callers keep the
    #   default None, and the envelope narrows only what gets ARMED, never what
    #   the request is understood to have asked for.
    if max_tools is not None:
        cap = min(cap, max_tools)
    if cap <= 0:
        return []
    skip = set(exclude or ())
    scores: dict[str, int] = {}

    def bump(weights: dict[str, int]) -> None:
        for name, w in weights.items():
            scores[name] = scores.get(name, 0) + w

    msg = (text or "")[:4000]
    # lazy: the _ENQUIRY scan is only paid for if a gated rule matches. A
    # one-element list so `_rule_fires` can fill it in and the attachment pass
    # below can reuse the answer.
    cutbox = [-1]
    for (rx, weights), gates in zip(_RULES, _RULE_POS_GROUPS):
        if _rule_fires(rx, gates, msg, cutbox):
            # v1.354.0 (G39): the web rule stays quiet when its only signal
            # is a catalog app's name (the app is searched, not the web).
            if weights is _WEB_WEIGHTS and _web_signal_is_an_app(msg, tuple(apps_on or ())):
                continue
            # v1.360.0 (lane 10B, G38): a how-to question about something
            # else ("how do I install node") does not ask the Guide.
            if weights is _GUIDE_WEIGHTS and not _guide_fires(msg):
                continue
            bump(weights)
    cut = cutbox[0]
    if _URL_RX.search(msg):
        bump({"web_fetch": 9, "web_search": 3})
    if _PATH_RX.search(msg):
        bump({"read_file": 6, "file_search": 4, "list_files": 3})
        # v1.196.0: a typed path whose LAST SEGMENT carries no extension is a
        # folder ("C:\\Users\\VR\\clients\\2024"), and the only tool that can
        # list a real one is `list_folder` — `list_files` is workspace-confined.
        # Weighted at the reader's level rather than above it: the extension
        # test is a heuristic (extensionless files exist), so this nudges the
        # listing alongside the read, it does not replace it. One bump however
        # many folder-ish paths appear — a sentence naming three folders is not
        # three times the signal.
        if any(
            "." not in m.group(0).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            for m in _PATH_RX.finditer(msg)
        ):
            bump({"list_folder": 6})
    # v1.210.0: a bare source/config FILENAME ("main.py", "Cargo.toml") is a
    # read signal `_PATH_RX` cannot see (no separator). Same weights as the
    # typed-path reader above, READ tools only — naming a file is consent to
    # read it, and mutations stay with the change-verb machinery. One bump
    # however many filenames appear (the `_PATH_RX` convention: three names
    # are not three times the signal).
    if _CODE_FILE_RX.search(msg):
        bump({"read_file": 6, "file_search": 4})
    atts = attachments or []
    for name in atts:
        if _DOC_EXT_RX.search(name):
            bump({"read_document": 9})
        elif _IMG_EXT_RX.search(name):
            bump({"view_image": 9})
    # THE ATTACHMENT SIDE of the three office intents (C-03/C-07/C-09), and the
    # reason it cannot live in `_RULES`: the sentence a user types over an
    # attachment often names no file type at all — "replace Smith with Jones",
    # "fill this in", "what changed?" — so the RULE cannot tell which tool can
    # do it and the ATTACHMENT is the only thing that can. Weighted BELOW the
    # `read_document: 9` above, because reading is what every attachment turn
    # wants and this only adds the door that matches the file in hand.
    #
    # THE TWO WRITERS KEEP THE GATE (`_CHANGE_TOOLS`' contract): the verb must
    # stand before the first `_ENQUIRY` marker, which is test 1 of
    # :func:`_position_allows` ("a marker at or before *start* refuses") and is
    # what keeps "why did you change the fee?" from arming `docx_edit`. No
    # positional branch participates here, so tests 2 and 3 have nothing to say.
    # `compare_documents` is READ-ONLY and needs no gate — but it does need TWO
    # documents, or "what changed?" over a single file would arm a tool with
    # nothing to compare it to.
    if atts:
        if cut < 0:
            found = _ENQUIRY.search(msg)
            cut = found.start() if found else len(msg) + 1

        def _asked(rx: re.Pattern[str]) -> bool:
            m = rx.search(msg)
            return m is not None and m.start() < cut

        if any(_WORD_EXT_RX.search(n) for n in atts) and _asked(_EDIT_VERB_RX):
            bump({"docx_edit": 6})
        if any(_DECK_EXT_RX.search(n) for n in atts) and _asked(_EDIT_VERB_RX):
            bump({"pptx_edit": 6})  # idea 32-c: the same gate, for a deck
        if any(_PDF_EXT_RX.search(n) for n in atts) and _asked(_FILL_VERB_RX):
            bump({"pdf_form_fill": 6, "pdf_form_fields": 4})
        if _COMPARE_RX.search(msg) and (
            sum(1 for n in atts if _DOC_EXT_RX.search(n)) >= 2
        ):
            bump({"compare_documents": 6})

    # NO POST-PASS SUPPRESSION HERE ANY MORE (v1.196.0 round 5). Round 4 revoked
    # every `_CHANGE_TOOLS` member at this point whenever `_NOT_A_REQUEST`
    # matched. That guard is GONE, not moved: the discriminator was wrong in both
    # directions (see :func:`_imperative` for the measurements), and its removal
    # is also what gives the AGENT lane back what it lost — `arm_for_task` calls
    # this same function with no consent argument at all, so a revoke-based scan
    # applied here was pure capability loss on that side for zero safety gain.
    # Intent is now decided where it is scored, per rule, per verb.
    ranked = sorted(
        (
            (name, score)
            for name, score in scores.items()
            if name in AUTO_SAFE_TOOLS and name not in skip
        ),
        key=lambda kv: (-kv[1], kv[0]),
    )
    return [name for name, _ in ranked[:cap]]


# THE CALCULATOR RIDES ALONG, IT NEVER COMPETES (v1.465.0). `calculate` is not
# scored by the rules above and is not a member of AUTO_SAFE_TOOLS, so
# :func:`select_auto_tools` is exactly what it was. The chat lanes add it in a
# place of its own, outside the tool cap (`chat_turn._resolve_armed_tools`,
# beside the settings tools), when :func:`wants_calculator` says the turn will
# state figures; every built-in agent has it on its roster.

#: Tools whose turn states figures: a document being written or read.
_FIGURE_CARRIERS = frozenset({
    "write_document", "docx_edit", "pptx_edit", "read_document", "excel_query", "excel_read",
    "excel_edit", "excel_profile", "excel_apply_spec",
})

#: A request for arithmetic itself.
_ARITHMETIC_RX = re.compile(
    r"\b(?:calculat\w+|comput(?:e|es|ed|ing)|add(?:ed|ing)?\s+up|tot(?:al)?\s+up)\b"
    r"|\d\s?%\s+of\b|\bpercent(?:age)?\s+of\b"
    r"|\d\s?(?:[+*/\u00d7\u00f7]|plus|minus|times|divided\s+by)\s?\$?\d"
    r"|\d\s[-x]\s\$?\d",
    re.IGNORECASE,
)

#: v1.487.0: a question that asks for a quantity ("how much is that").
_HOW_MUCH_RX = re.compile(r"\bhow\s+(?:much|long|many)\b", re.IGNORECASE)
_NUMBER_RX = re.compile(r"\d+(?:[.,]\d+)?")

#: Everyday verbs that mean arithmetic only beside a number or a money word
#: ("work out the tax", never "work out the kids' schedule").
_LOOSE_ARITHMETIC_RX = re.compile(r"\b(?:work(?:ed|ing)?\s+out|sum\s+up|tally|figure\s+out)\b", re.IGNORECASE)

#: Money and measurement words: what a document about figures is about.
_FIGURE_WORD_RX = re.compile(
    r"\b(?:totals?|subtotals?|sums?|amounts?|expenses?|costs?|invoices?|budgets?|"
    r"revenues?|sales|profits?|loss(?:es)?|tax(?:es)?|payroll|balances?|fees?|"
    r"prices?|pricing|percent(?:age)?s?|margins?|interest|depreciation|"
    r"reimbursements?|refunds?|payments?|figures|numbers|averages?|variances?|"
    r"forecasts?|estimates?|quotes?|p&l|cash\s+flow)\b|\$\s?\d|\d\s?%",
    re.IGNORECASE,
)


#: LIVE EXCEL (v1.466.0). Words that mean "the workbook I have open", said
#: outright: these arm ``excel_live_look`` whether or not Excel is running
#: (the tool then says Excel is not open).
#: (The review's table: "my current cell phone plan", "the active cell phone
#: numbers" and "the current range of estimates" armed the Excel tools, so a
#: cell or a range counts only as the SELECTED / ACTIVE one and never before
#: "phone"; "the tab I'm on" is a browser's tab unless Excel is running.)
_LIVE_EXCEL_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:open|active|current|selected|highlighted)\s+(?:excel\s+)?(?:workbook|spreadsheet|worksheet|sheet)"
    r"|(?:active|selected|highlighted)\s+(?:cells?(?!\s+phones?\b)|range)"
    r"|(?:workbook|spreadsheet|worksheet|sheet|file)\s+(?:i|we)(?:\s+have|'ve\s+got|\s+got)\s+open"
    r"|(?:workbook|spreadsheet|worksheet|sheet|file)\s+(?:that\s+is|that's|which\s+is|i\s+have)\s+open\s+in\s+excel"
    r"|open\s+in\s+excel|in\s+my\s+(?:open\s+)?excel|live\s+excel|excel\s+(?:window|right\s+now)"
    r"|(?:cells?|range|rows?|columns?)\s+i(?:'ve|\s+have)?\s+(?:selected|highlighted)"
    r"|(?:cell|sheet)\s+i(?:'m|\s+am)\s+on"
    r")\b"
)
#: Spreadsheet talk that means the open workbook only WHILE Excel is running
#: and the message brings no file of its own. A bare "worksheet" is not in it
#: (an IRS worksheet is a form), and "excel at" is the verb.
_SHEET_TALK_RX = re.compile(
    r"(?i)\b(?:excel(?!\s+at\b)|workbook|spreadsheet|pivot\s*table"
    r"|this\s+(?:sheet|worksheet|tab|cell|column|row|formula)|(?:my|the)\s+formula\s+in|my\s+(?:selection|formula)"
    r"|tab\s+i(?:'m|\s+am)\s+on|[vxh]lookup|sumifs?|countifs?|rows?\s+\d{1,7}"
    r"|(?:cell|range)\s+\$?[a-z]{1,3}\$?\d{1,7})\b"
)
_RANGE_REF_RX = re.compile(r"\b[A-Z]{1,3}[1-9]\d{0,6}:[A-Z]{1,3}[1-9]\d{0,6}\b")
#: "column C" (the letter in capitals) and Excel's own error values.
_COLUMN_REF_RX = re.compile(r"\b[Cc]olumns?\s+[A-Z]{1,2}\b")
_EXCEL_ERROR_RX = re.compile(r"(?i)#(?:ref!|n/a|div/0!|value!|name\?|spill!|num!|null!)")
_NAMES_A_FILE_RX = re.compile(r"(?i)\.(?:xlsx|xlsm|xls|csv)\b")
#: A request for a NEW file ("make me a spreadsheet of...", "export this to
#: Excel") is the file tools' work: with Excel running it armed the tools that
#: change the workbook the user happens to have open.
_NEW_WORKBOOK_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:make|create|build|generate|draft|prepare|start|give)\s+(?:me\s+|us\s+)?(?:an?|one|another)\s+"
    r"(?:new\s+|blank\s+|fresh\s+|quick\s+|simple\s+|separate\s+)?(?:excel\s+)?(?:spreadsheet|workbook|excel\s+file|xlsx|file)"
    r"|(?:export|convert|save|download|turn)\s+(?:\S+\s+){0,6}?(?:to|as|into)\s+(?:an?\s+)?(?:new\s+)?(?:excel|xlsx|spreadsheet|workbook)"
    r")\b"
)


def wants_live_excel(text: str, excel_open: bool, has_files: bool = False) -> bool:
    """True when the message is about a workbook the user has OPEN in Excel
    (v1.466.0): it says so outright, or Excel is running, the message talks
    about a spreadsheet and it brings no file of its own (an attached or
    named file is what a file tool reads). Pure, linear."""
    msg = (text or "")[:4000]
    if _LIVE_EXCEL_RX.search(msg):
        return True
    if not excel_open or has_files or _NAMES_A_FILE_RX.search(msg) or _NEW_WORKBOOK_RX.search(msg):
        return False
    return bool(
        _SHEET_TALK_RX.search(msg) or _RANGE_REF_RX.search(msg) or _COLUMN_REF_RX.search(msg) or _EXCEL_ERROR_RX.search(msg)
    )


#: LIVE WORD (idea 32-a). Words that mean "the document I have open in Word",
#: said outright: these arm ``word_live_look`` whether or not Word is running
#: (the tool then says Word is not open).
_LIVE_WORD_RX = re.compile(
    r"(?i)\b(?:"
    r"open\s+in\s+(?:ms\s+|microsoft\s+)?word|in\s+my\s+(?:open\s+)?word\b|live\s+word|word\s+(?:window|right\s+now)"
    r"|(?:open|active|current)\s+word\s+(?:document|doc|file)"
    r"|(?:document|doc|file|letter|memo|report|draft)\s+(?:i|we)(?:\s+have|'ve\s+got|\s+got)\s+open"
    r"|(?:document|doc|file|letter|memo|report|draft)\s+(?:that\s+is|that's|which\s+is|i\s+have)\s+open\s+in\s+word"
    r"|(?:selected|highlighted)\s+(?:text|words|paragraphs?|sentences?)\s+in\s+word"
    r")\b"
)
#: Document talk that means the open document only WHILE Word is running and
#: the message brings no file of its own.
_DOC_TALK_RX = re.compile(
    r"(?i)\b(?:"
    r"this\s+(?:paragraph|sentence|section|heading|clause|bullet|wording|letter|memo|document|doc|draft|page)"
    r"|the\s+(?:selected|highlighted)\s+(?:text|paragraphs?|part|words|sentences?|section)"
    r"|(?:text|paragraphs?|words|part|sentences?|section)\s+i(?:'ve|\s+have)?\s+(?:selected|highlighted)"
    r"|what\s+i(?:'ve|\s+have)?\s+(?:selected|highlighted)"
    r"|my\s+(?:selection|document|draft|letter)"
    r"|the\s+(?:paragraph|sentence|heading|section)\s+i(?:'m|\s+am)\s+on"
    r"|track(?:ed)?\s+changes"
    r"|in\s+word(?!\s+(?:order|for|count|form))"
    r"|word\s+(?:document|doc|file)"
    r")\b"
)
_NAMES_A_DOC_RX = re.compile(r"(?i)\.(?:docx|docm|doc|rtf|odt|pdf)\b")
#: A request for a NEW document is the file tools' work, never the open one's.
_NEW_DOCUMENT_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:make|create|build|generate|write|draft|prepare|start|give)\s+(?:me\s+|us\s+)?(?:an?|one|another)\s+"
    r"(?:new\s+|blank\s+|fresh\s+|quick\s+|short\s+|simple\s+|separate\s+)?(?:word\s+)?(?:document|doc|file|letter|memo|docx)"
    r"|(?:export|convert|save|download|turn)\s+(?:\S+\s+){0,6}?(?:to|as|into)\s+(?:an?\s+)?(?:new\s+)?(?:word|docx|document)"
    r")\b"
)


def wants_live_word(text: str, word_open: bool, has_files: bool = False) -> bool:
    """True when the message is about a document the user has OPEN in Word
    (idea 32-a): it says so outright, or Word is running, the message talks
    about the document or what is selected in it, and it brings no file of its
    own (an attached or named file is what a file tool reads). Pure, linear."""
    msg = (text or "")[:4000]
    if _LIVE_WORD_RX.search(msg):
        return True
    if not word_open or has_files or _NAMES_A_DOC_RX.search(msg) or _NEW_DOCUMENT_RX.search(msg):
        return False
    return bool(_DOC_TALK_RX.search(msg))


#: LIVE POWERPOINT (idea 32-b). Words that mean "the deck I have open in
#: PowerPoint", said outright: these arm ``slides_live_look`` whether or not
#: PowerPoint is running (the tool then says PowerPoint is not open).
_LIVE_SLIDES_RX = re.compile(
    r"(?i)\b(?:"
    r"open\s+in\s+(?:ms\s+|microsoft\s+)?power\s?point|in\s+my\s+(?:open\s+)?power\s?point\b|live\s+power\s?point"
    r"|power\s?point\s+(?:window|right\s+now)"
    r"|(?:open|active|current)\s+(?:power\s?point\s+)?(?:deck|presentation|slide\s?show|slide\s+deck)"
    r"|(?:deck|presentation|slides|slide\s?show)\s+(?:i|we)(?:\s+have|'ve\s+got|\s+got)\s+open"
    r"|(?:deck|presentation|slides)\s+(?:that\s+is|that's|which\s+is|i\s+have)\s+open\s+in\s+power\s?point"
    r"|(?:selected|highlighted)\s+(?:text|words|shapes?|slides?|box)\s+in\s+power\s?point"
    r")\b"
)
#: Slide talk that means the open deck only WHILE PowerPoint is running and
#: the message brings no file of its own.
_SLIDE_TALK_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:this|that|the\s+current|the\s+selected|the\s+next|the\s+previous|the\s+last|the\s+first)\s+slides?"
    r"|slides?\s+\d{1,3}"
    r"|the\s+slide\s+i(?:'m|\s+am)\s+on"
    r"|(?:speaker|slide)\s+notes"
    r"|(?:add|insert|duplicate|copy|remove|delete|move)\s+(?:a|another|this|the|that)\s+(?:new\s+)?slide"
    r"|my\s+(?:deck|presentation|slides)"
    r"|this\s+(?:deck|presentation)"
    r"|in\s+power\s?point"
    r"|power\s?point\s+(?:deck|presentation|file)"
    r")\b"
)
_NAMES_A_DECK_RX = re.compile(r"(?i)\.(?:pptx|pptm|ppt|potx|ppsx|odp|pdf|key)\b")
#: A request for a NEW deck is the file tools' work (write_document makes one),
#: never the open one's.
_NEW_DECK_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:make|create|build|generate|write|draft|prepare|start|give)\s+(?:me\s+|us\s+)?(?:an?|one|another|some)\s+"
    r"(?:new\s+|blank\s+|fresh\s+|quick\s+|short\s+|simple\s+|separate\s+)?(?:power\s?point\s+)?"
    r"(?:deck|presentation|slides?|slide\s?show|pptx)"
    r"|(?:export|convert|save|download|turn)\s+(?:\S+\s+){0,6}?(?:to|as|into)\s+(?:an?\s+)?(?:new\s+)?"
    r"(?:power\s?point|pptx|deck|presentation|slides)"
    r")\b"
)


def wants_live_slides(text: str, powerpoint_open: bool, has_files: bool = False) -> bool:
    """True when the message is about a deck the user has OPEN in PowerPoint
    (idea 32-b): it says so outright, or PowerPoint is running, the message
    talks about a slide, its notes or the deck, and it brings no file of its
    own (an attached or named file is what a file tool reads). Pure, linear."""
    msg = (text or "")[:4000]
    if _LIVE_SLIDES_RX.search(msg):
        return True
    if not powerpoint_open or has_files or _NAMES_A_DECK_RX.search(msg) or _NEW_DECK_RX.search(msg):
        return False
    return bool(_SLIDE_TALK_RX.search(msg))


#: HANDS FOR ANY WINDOW (next leaps 35-a). A program on this PC named with a
#: window, screen or dialog of it, or a question about which programs or
#: windows are open. Arms ``desktop_windows`` and ``desktop_look`` (the tools
#: ask once per program and never touch the never list). A website, a tab or
#: Office (their own tools read them) is never this.
#: What a program shows (35-a review round 1) and the words after it that
#: make it a part of code or a size, not a program's window.
_DESKTOP_SHOWN = r"(?:window|dialog(?:\s+box)?|pop-?up|message\s+box)\b"
_DESKTOP_NOT_PART = r"(?!\s+(?:component|size|class|object|element|function|width|height|frame|title\s+bar\s+code))"
_DESKTOP_OPEN_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:which|what)\s+(?:programs?|apps?|applications?|windows)\s+(?:are|do\s+i\s+have|i\s+have|is)\s+(?:open|running)"
    r"|(?:programs?|apps?|applications?|windows)\s+(?:that\s+are\s+|i\s+have\s+)?open\s+on\s+(?:my|this|the)\s+(?:pc|computer|screen|desktop)"
    r"|what(?:'s|\s+is)\s+open\s+on\s+(?:my|this|the)\s+(?:pc|computer|screen|desktop)"
    r"|(?:read|look\s+at|check|see)\s+(?:the\s+|my\s+)?(?:open\s+)?(?:window|screen|dialog(?:\s+box)?)\s+(?:of|in|from)\s+(?:the\s+|my\s+)?\S+"
    r"|what(?:'s|\s+is|\s+does)\s+(?:in|on|showing\s+in|shown\s+in)\s+(?:the\s+|my\s+)\S+(?:\s+\S+)?\s+(?:window|dialog(?:\s+box)?)"
    # Review round 1, the way most people ask: "<program> window" with no
    # "program" or "of": "read the Notepad window", "what does the Notepad
    # window say", "what does the error message in Calculator say".
    r"|(?:read|look\s+at|check|see)\s+(?:the\s+|my\s+|that\s+)?(?:[\w.'-]+\s+){1,2}" + _DESKTOP_SHOWN + _DESKTOP_NOT_PART
    + r"|what(?:'s|\s+is|\s+does|\s+do)\s+(?:the\s+|my\s+|that\s+|this\s+)?(?:[\w.'-]+\s+){1,2}" + _DESKTOP_SHOWN
    + _DESKTOP_NOT_PART + r"\s+(?:say|show|says|shows|saying|showing|read|reads)"
    + r"|what\s+(?:does|do|did)\s+(?:the\s+|that\s+|this\s+)?(?:error\s+message|warning|dialog(?:\s+box)?|pop-?up"
    r"|message\s+box|window|screen)\s+(?:in|on|from)\s+(?!(?:the\s+|my\s+)?(?:e-?mails?|mail|messages?|chat|pdf|documents?"
    r"|files?|logs?)\b)(?:the\s+|my\s+)?(?:[\w.'-]+\s+)?[\w.'-]+\s+(?:say|show)"
    r")"
)
_DESKTOP_THING_RX = re.compile(
    r"(?i)\b(?:window|screen|dialog(?:\s+box)?|pop-?up|message\s+box|error\s+message|tab\s+page|panel|button|field|menu)s?\b"
)
_DESKTOP_PROGRAM_RX = re.compile(
    r"(?i)\b(?:program|app|application|software|desktop\s+app)s?\b(?!\s+(?:store|idea|developer|development))"
)
_DESKTOP_ASK_RX = re.compile(
    r"(?i)\b(?:what\s+(?:does|do|is|'s|are)|what's|read|look\s+at|check|tell\s+me|says?|shows?|showing|saying|see)\b"
)
_DESKTOP_NOT_RX = re.compile(
    r"(?i)\b(?:browser|website|web\s*site|web\s*page|webpage|url|chrome|edge|firefox|safari|tab\b|excel|word\s+(?:doc|document|file)"
    r"|powerpoint|spreadsheet|workbook|code|coding|repo|terminal|shell|command\s+line|phone)\b"
)


def wants_desktop(text: str) -> bool:
    """True when the message asks about another PROGRAM's window on this PC
    (next leaps 35-a): which programs or windows are open, or a program named
    beside a window, screen, dialog or control of it with a word that asks
    what it says. A website, a tab, Office files, code and the phone are other
    tools' work. Pure, linear."""
    msg = (text or "")[:4000]
    if _DESKTOP_NOT_RX.search(msg):
        return False
    if _DESKTOP_OPEN_RX.search(msg):
        return True
    return bool(
        _DESKTOP_THING_RX.search(msg) and _DESKTOP_PROGRAM_RX.search(msg) and _DESKTOP_ASK_RX.search(msg)
    )


#: Next leaps 35-b: words that ask Jarvis to DO something in a window
#: (press, type, choose, export ...). Not "check" or "look": those read.
_DESKTOP_ACT_RX = re.compile(
    r"(?i)\b(?:press|click|tap|hit|type|fill(?:\s+in|\s+out)?|enter|put|choose|select|pick|tick|untick"
    r"|export|save|print|submit|switch\s+to|close)\b"
)


#: A control named in an acting request (beside the 35-a window words).
_DESKTOP_CONTROL_RX = re.compile(
    r"(?i)\b(?:window|screen|dialog(?:\s+box)?|pop-?up|message\s+box|panel|button|field|menu|box|list"
    r"|drop-?down|check\s*box|tick\s*box|option)s?\b"
)
#: "In the Notes window", "of the Paint dialog": a program's window named the
#: way most people name it, with no word "program".
_DESKTOP_IN_WINDOW_RX = re.compile(
    r"(?i)\b(?:in|on|of|from)\s+(?:the\s+|my\s+|that\s+|this\s+)?(?:[\w.'-]+\s+){1,2}" + _DESKTOP_SHOWN
    + _DESKTOP_NOT_PART
)
#: Asking for a program to be WRITTEN is code, not a window to act in.
_DESKTOP_MAKE_RX = re.compile(
    r"(?i)\b(?:write|build|make|create|code)\s+(?:me\s+)?(?:a|an|the|my)\s+(?:\w+\s+)?(?:program|app|application|script)s?\b"
)


def wants_desktop_act(text: str, names: "list[str] | tuple[str, ...]" = ()) -> bool:
    """True when the message asks Jarvis to ACT in another program's window
    on this PC (next leaps 35-b): an acting word beside a program's window
    ("press Export in the Notes window"), a control and a program ("type 42
    in the amount box of the Calculator program"), or the name of a program
    Jarvis already asked about ("export last month's report in Notes"). A
    website, a tab, Office files, code, the phone and a request to write a
    program are other tools' work. Pure, linear in the text times the
    names."""
    msg = (text or "")[:4000]
    if _DESKTOP_NOT_RX.search(msg) or _DESKTOP_MAKE_RX.search(msg) or not _DESKTOP_ACT_RX.search(msg):
        return False
    if _DESKTOP_IN_WINDOW_RX.search(msg):
        return True
    if _DESKTOP_CONTROL_RX.search(msg) and _DESKTOP_PROGRAM_RX.search(msg):
        return True
    low = msg.casefold()
    for n in names:
        n = " ".join(str(n or "").split())
        if len(n) >= 3 and re.search(r"(?<![\w])" + re.escape(n.casefold()) + r"(?![\w])", low):
            return True
    return False


#: TRACING (v1.467.0): words that ask how a figure is built, what uses it,
#: or what would change it. They arm ``excel_trace`` only beside a
#: spreadsheet tool the turn already has (``_TRACE_CARRIERS``): on their own
#: these are everyday words ("where does this error come from").
_TRACE_CARRIERS = frozenset(
    {"excel_read", "excel_profile", "excel_query", "excel_formula_check", "excel_edit", "excel_live_look",
     "read_document"}
)
_TRACE_RX = re.compile(
    # The gaps stop at a "?" or a new line only: a cell is written Calc!B8 and
    # a file bank.xlsx, so a "!" or a "." is part of the very thing asked
    # about (the first live trial never armed the tool for that reason).
    r"(?i)\b(?:how\s+(?:is|was|are|were|did|do|does)\b[^?\n]{0,80}?\b(?:calculated|computed|worked\s+out|derived|built|arrived\s+at|come\s+up\s+with|get|got)"
    r"|where\s+(?:does|do|did)\b[^?\n]{0,80}?\bcome\s+from"
    r"|what\s+(?:feeds|drives|goes\s+into|makes\s+up|affects|depends\s+on|uses|is\s+behind)"
    r"|trace|precedents?|dependents?|what[\s-]?if|goal[\s-]?seek|break[\s-]?even|sensitivity"
    r"|what\s+(?:would|does|must|should|do|will)\b[^?\n]{0,80}?\b(?:need\s+to\s+be|have\s+to\s+be|come\s+to|become|happen)"
    r"|what\s+(?:would|will)\b[^?\n]{0,80}?\bbe\b[^?\n]{0,40}?\bif\b"
    r"|if\s+(?:i|we|you)\s+(?:change|changed|raise|raised|lower|lowered|set|increase|increased|decrease|decreased|cut|double|doubled)"
    r"|why\s+(?:is|does|do|are)\b[^?\n]{0,80}?(?:\#(?:REF|DIV|VALUE|N/A|NAME|NUM)|error|wrong|off|not\s+(?:match|add\s+up|tie))"
    r")"
)
_QUERY_TALK_RX = re.compile(
    r"(?i)\b(?:sum|total|totals|average|mean|count|how\s+(?:much|many)|breakdown|largest|smallest|top\s+\d+|"
    r"by\s+(?:client|month|category|vendor|account|region|customer|rep|product))\b"
)


def wants_excel_trace(text: str, picked: "list[str] | tuple[str, ...]") -> bool:
    """True when the turn already has a spreadsheet tool and the message asks
    how a figure is built or what would change it. Pure, linear."""
    if not _TRACE_CARRIERS.intersection(picked):
        return False
    return bool(_TRACE_RX.search((text or "")[:4000]))


#: MATCHING TWO LISTS (v1.469.0): words that ask for a reconciliation. Like
#: tracing, they arm ``excel_reconcile`` only beside a spreadsheet tool the
#: turn already has: "reconcile" is an everyday word too.
_RECONCILE_RX = re.compile(
    r"(?i)\b(?:reconcil\w*|bank\s+rec\b|tie[\s-]?outs?\b|ties?\s+(?:out|to|back)\b|unmatched|outstanding\s+(?:cheques|checks|deposits|items)"
    r"|(?:cheques|checks|deposits|items)\b[^?\n]{0,40}?\boutstanding\b"
    r"|deposits\s+in\s+transit|match(?:es|ed|ing)?\b[^?\n]{0,80}?\b(?:against|to|with)\b"
    r"|compare\b[^?\n]{0,80}?\b(?:statement|ledger|books|bank)\b[^?\n]{0,80}?\b(?:to|with|against)\b"
    r"|(?:missing|not)\s+(?:in|from|on)\s+the\s+(?:bank|books|ledger|statement))"
)


def wants_excel_reconcile(text: str, picked: "list[str] | tuple[str, ...]") -> bool:
    """True when the turn already has a spreadsheet tool and the message asks
    to match two lists. Pure, linear."""
    if not _TRACE_CARRIERS.intersection(picked):
        return False
    return bool(_RECONCILE_RX.search((text or "")[:4000]))

#: EXCEL'S OWN FEATURES IN A SAVED WORKBOOK (v1.469.0): a dropdown, a colour
#: rule, a frozen heading, a column width, a name, a table, a note, the print
#: layout, and the steps only Excel can do safely (sort, filter, insert or
#: delete rows and columns, a pivot table, a chart). The first live trial
#: asked for a dropdown and a sort in a saved file: ``excel_edit`` was not in
#: the list, so the model reached for the shell, failed, and said it had to
#: hand the work off. The "open it in Excel" answer lives in ``excel_edit``,
#: so it must be offered for those steps too.
_FEATURE_RX = re.compile(
    r"(?i)\b(?:drop[\s-]?downs?|data\s+validation|pick[\s-]?lists?"
    r"|conditional\s+format\w*|colou?r\s+(?:scale|rule)s?|highlight(?:s|ed|ing)?"
    r"|(?:colou?r|shade|mark|flag)\b[^?\n]{0,60}?\b(?:when|if|where|below|above|over|under|negative|greater|less)\b"
    r"|(?:un)?freeze|column\s+widths?|widen|auto[\s-]?fit|wider|narrower"
    r"|named?\s+ranges?|name\s+the\s+range|(?:into|as)\s+an?\s+(?:excel\s+)?table"
    r"|print\s+(?:area|set[\s-]?up|layout|titles?)|landscape|portrait|fit\s+(?:to|on)\s+(?:one\s+|a\s+)?pages?|page\s+breaks?"
    r"|(?:add|put|leave|attach)\s+(?:a\s+|an\s+)?(?:note|comment)s?\b"
    r"|(?:re-?)?sort|filter"
    # a chart or a pivot table is a THING too ("summarise the chart"): only
    # with a making verb in front
    r"|(?:add|make|create|build|insert|draw|plot|put|give\s+me|set\s+up)\b[^?\n]{0,40}?\b(?:pivot(?:\s*table)?s?|charts?|graphs?)"
    r"|pivot\s+(?:it|this|that|the|these|those)"
    r"|(?:insert|delete|remove)\s+(?:a\s+|an\s+|the\s+|\d{1,4}\s+)?(?:(?:blank|empty|new)\s+)?(?:rows?|columns?|sheets?|tabs?)"
    r"|rename\s+(?:the\s+)?(?:\w{1,30}\s+)?(?:sheet|tab))\b"
)
#: The sentence that holds the feature words must TELL, not ask how: "how do
#: I add a dropdown in Excel?" is a question for words, and a plain "don't
#: sort it" is an instruction not to act.
_FEATURE_ASKS_HOW_RX = re.compile(
    r"(?i)\A\W*(?:how\b|what\b|why\b|when\b|where\b|which\b|who\b|does\b|do\s+(?:i|we|you)\b|is\b|are\b|was\b|were\b"
    r"|did\b|has\b|have\b|explain\b|tell\s+me\b|show\s+me\s+how\b|should\b|can\s+(?:excel|i|we|it)\b|could\s+(?:excel|i|we|it)\b"
    r"|would\s+(?:excel|it)\b|will\s+(?:excel|it)\b)"
)
_FEATURE_NOT_RX = re.compile(r"(?i)\b(?:don'?t|do\s+not|never|without|no\s+need\s+to|instead\s+of)\s+(?:\w+\s+){0,3}\Z")
_FEATURE_CARRIERS = frozenset({"excel_read", "excel_profile", "excel_query", "excel_formula_check", "read_document"})
_SENTENCE_END_RX = re.compile(r"[?!\n]|\.(?=\s|\Z)")


def wants_excel_features(text: str, picked: "list[str] | tuple[str, ...]") -> bool:
    """True when the turn already has a spreadsheet READ tool for a file and
    the message tells Jarvis to add one of Excel's own features to it (or to
    sort, filter, insert, pivot or chart: ``excel_edit`` is where the "open it
    in Excel" answer comes from). Never for the workbook open in Excel with no
    file named (the live tools do that), never for a how-to question or a
    report about a change, never after "don't". Pure, linear."""
    if "excel_edit" in picked or not _FEATURE_CARRIERS.intersection(picked):
        return False
    t = (text or "")[:4000]
    if "excel_live_look" in picked and not _NAMES_A_FILE_RX.search(t):
        return False
    # A report ABOUT a change is not a request for one ("the instructions say
    # to rename the sheet", "the memo lists: * sort the spreadsheet"): the same
    # markers the imperative rules above use, over the whole text before the
    # feature words (:func:`_position_allows`, test 1).
    found = _ENQUIRY.search(t)
    cut = found.start() if found else len(t) + 1
    for m in _FEATURE_RX.finditer(t):
        if m.start() >= cut:
            break
        start = 0
        for e in _SENTENCE_END_RX.finditer(t, 0, m.start()):
            start = e.end()
        head = t[start:m.start()]
        if _FEATURE_ASKS_HOW_RX.search(head + t[m.start():m.end()]):
            continue
        if _FEATURE_NOT_RX.search(head):
            continue
        return True
    return False


#: PUTTING THINGS INTO A NEW FILE (v1.473.0). The creation rule above reads a
#: MAKING verb ("make a workbook", "save the totals to totals.xlsx"). The same
#: request said with a gathering verb named no tool that makes a file:
#: "put every payment row into one workbook called payments-check.xlsx",
#: "merge the statements into one Excel file", "collect the invoice numbers
#: into a spreadsheet", "put the totals in a Word document". Measured with a
#: real model on v1.473.0's first build: with no file tool in the turn it wrote
#: the workbook from the command line (a card per try, no Undo) and ran out
#: of steps with nothing saved. IN ITS OWN PLACE (``chat_turn.
#: _resolve_armed_tools``), like the calculator: no rule of this module scores
#: it, so ``select_auto_tools`` is byte-identical.
#:
#: Three shapes, each a gathering verb and then where it goes:
#:   * into / to / onto ONE or A (new) workbook, spreadsheet, document, file…
#:     — an INDEFINITE one: "the workbook" and "my spreadsheet" are files that
#:     already exist, and other tools own those;
#:   * IN a (new) one, only after a verb that takes a place (put, enter, list…);
#:   * a combining verb INTO a file's name ("combine these into all.xlsx").
#: Every scan is bounded (one sentence, 200 characters), so it is linear.
_NEW_FILE_KIND = (
    r"(?:excel\s+(?:file|workbook|spreadsheet|sheet)|word\s+(?:document|doc|file)"
    r"|(?:pdf|csv|text|markdown)\s+file|workbook|spreadsheet|worksheet|document|pdf|csv|file)"
)
_NEW_FILE_ONE = r"(?:a|an|one)\s+(?:(?:new|single|separate|fresh|combined|master|summary|blank)\s+){0,2}"
_NEW_FILE_RX = re.compile(
    r"(?i)\b(?:"
    r"(?:put|place|merge|combine|collect|gather|compile|consolidate|copy|dump|pull|stack|join"
    r"|tabulate|record|enter|store|list|summari[sz]e|total|roll\s+up|extract|paste)\b"
    r"[^.?!\n]{0,200}?\b(?:into|onto|to)\s+" + _NEW_FILE_ONE + _NEW_FILE_KIND + r"\b"
    r"|(?:put|place|enter|record|store|dump|paste|list|summari[sz]e|tabulate)\b"
    r"[^.?!\n]{0,200}?\bin\s+" + _NEW_FILE_ONE + _NEW_FILE_KIND + r"\b"
    r"|(?:merge|combine|consolidate|compile|collect|gather|stack|join)\b"
    r"[^.?!\n]{0,200}?\binto\s+[\"'“]?[\w-][\w.-]{0,80}\.(?:xlsx|csv|docx|pdf|md|txt)\b"
    r")"
)
#: Where the gathering verb may stand: at the start of its sentence, after a
#: polite lead-in ("please", "can you", "I need you to")…
_NEW_FILE_LEAD_RX = re.compile(
    r"(?i)\A\W*(?:(?:please|kindly|then|and|now|also|next|just|ok(?:ay)?|so|finally|first|second|third|jarvis|hey|hi)\W+){0,4}"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+|kindly\s+|also\s+|then\s+|just\s+){0,2}"
    r"|i\s+(?:need|want)\s+(?:you\s+)?to\s+|i(?:['’]d|\s+would)\s+like\s+(?:you\s+)?to\s+"
    r"|let['’]?s\s+|you\s+(?:can|should|may)\s+)?\Z"
)
#: …or after "and" / "then" / a comma in a sentence that has no subject of its
#: own before it ("add up the amounts and put them in a spreadsheet"; never
#: "they merged the lists and put them into one workbook").
_NEW_FILE_JOINED_RX = re.compile(r"(?i)(?:\b(?:and|then)|[,;:])\s*(?:then\s+|also\s+|please\s+){0,2}\Z")
_NEW_FILE_SUBJECT_RX = re.compile(r"(?i)\b(?:i|we|they|he|she|it|you|who|someone|somebody|everyone|nobody)\b")


def wants_new_file(text: str, picked: "list[str] | tuple[str, ...]") -> bool:
    """True when the message TELLS Jarvis to put things into a new file and
    the turn has no tool that makes or changes one. Never when the selector
    already picked such a tool (it understood the request: "merge these pdfs
    into one file" is ``pdf_arrange``'s), never for a question or a report
    about a change (the selector's own markers over the text before the
    words: "the memo says: put these into one workbook", a pasted email),
    never after "don't", never for a sentence about someone else doing it.
    Pure, linear."""
    if _CHANGE_TOOLS.intersection(picked):
        return False
    t = (text or "")[:4000]
    found = _ENQUIRY.search(t)
    cut = found.start() if found else len(t) + 1
    for m in _NEW_FILE_RX.finditer(t):
        if m.start() >= cut:
            break
        start = 0
        for e in _SENTENCE_END_RX.finditer(t, 0, m.start()):
            start = e.end()
        head = t[start:m.start()]
        # WHERE THE VERB STANDS decides it. A question ("how do I merge…",
        # "can I put…") and a "don't" never pass these two tests, so there is
        # no separate check for either.
        if _NEW_FILE_LEAD_RX.search(head):
            return True
        if _NEW_FILE_JOINED_RX.search(head) and not _NEW_FILE_SUBJECT_RX.search(head):
            return True
    return False


def live_excel_companions(text: str) -> "list[str]":
    """The read tools that go with ``excel_live_look`` for this message: they
    read the open workbook through a ``live:`` path, so they must be armed to
    be usable. Best first; the caller keeps to its ceiling."""
    msg = (text or "")[:4000]
    out = []
    if _TRACE_RX.search(msg):
        out.append("excel_trace")
    if _QUERY_TALK_RX.search(msg):
        out.append("excel_query")
    if _RECONCILE_RX.search(msg):
        out.append("excel_reconcile")
    return out


def wants_microapp(message: str, *, has_existing: bool = False) -> bool:
    """Delegate to ``microapps.arming.wants_microapp`` for chat side-canvas views."""
    from ..microapps.arming import wants_microapp as _wants_microapp

    return _wants_microapp(message, has_existing=has_existing)


def wants_calculator(text: str, picked: "list[str] | tuple[str, ...]") -> bool:
    """True when the turn will state figures the model should not work out in
    its head (v1.465.0): it asks for arithmetic, or it reads or writes a
    document and the message is about money or measurements. Pure, linear."""
    msg = (text or "")[:4000]
    if _ARITHMETIC_RX.search(msg):
        return True
    # v1.487.0: "14 rounds at 47 minutes each plus three 10-minute breaks, how
    # long is the whole thing?", "45 for a cut and 60 for colour, 12 of each,
    # how much is that" — worked out in the model's head (seen live).
    if _HOW_MUCH_RX.search(msg) and len(_NUMBER_RX.findall(msg, 0, 4000)[:2]) >= 2:
        return True
    about_figures = bool(_FIGURE_WORD_RX.search(msg))
    if about_figures and _LOOSE_ARITHMETIC_RX.search(msg):
        return True
    return about_figures and bool(_FIGURE_CARRIERS.intersection(picked))


#: SORTING A SCANNED PILE (v1.564.0, idea 31-a): "sort this", "sort out
#: these scans", never "sort these rows by date", "sort the transactions from
#: largest to smallest" or "sort these receipts into tax categories" (those
#: ORDER or GROUP what is in a file; they do not separate its documents, and
#: a sort turn holds the attachment's vision step). The verb and what it
#: takes; :func:`wants_stack` checks the word after it and the clause.
_STACK_SORT_RX = re.compile(
    r"(?i)\bsort(?:\s+out|\s+through)?\s+(this|these|that|those|it|them|the|my|our)\b(?:\s+([\w'-]+))?"
)
#: What a sorted scan IS: "sort this scan", "sort my pile", "sort these pages".
_STACK_PILE_WORDS = frozenset({
    "scan", "scans", "scanned", "pile", "piles", "stack", "stacks", "pdf", "pdfs", "file", "document",
    "documents", "docs", "pages", "papers", "paperwork", "bundle", "batch", "lot", "mess", "mail",
})
#: Words that may follow "sort this" without naming another object: "sort
#: this for me", "sort this out please", "sort these into documents".
_STACK_FILLER_WORDS = frozenset({
    "for", "please", "pls", "out", "up", "apart", "into", "now", "and", "then", "so", "quickly",
    "thanks", "thank", "ok", "okay", "too", "as", "properly",
})
#: An ordering or grouping cue in the clause after the verb: by, from …
#: to, largest/smallest, oldest/newest, ascending/descending, alphabetically,
#: in order, into categories/groups/columns/months, "so the newest is first".
_STACK_ORDER_RX = re.compile(
    r"(?i)\b(?:by|alphabetical(?:ly)?|chronological(?:ly)?|numerical(?:ly)?|ascending|descending"
    r"|asc|desc|reverse|reversed|in(?:to)?\s+(?:[\w'-]+\s+){0,2}order"
    r"|from\s+(?:the\s+)?(?:largest|smallest|biggest|highest|lowest|oldest|newest|earliest|latest"
    r"|most|least|first|last|top|bottom|a)"
    r"|(?:largest|smallest|biggest|highest|lowest|oldest|newest|earliest|latest|cheapest|priciest)"
    r"\s+(?:to|first|on\s+top)"
    r"|so\s+(?:that\s+)?(?:[\w'-]+\s+){1,3}(?:is|are|comes?|goes?)\s+(?:first|last|on\s+top"
    r"|at\s+the\s+(?:top|bottom|end))"
    r"|into\s+(?:[\w'-]+\s+){0,2}(?:categor(?:y|ies)|groups?|buckets?|columns?|types?|accounts?|classes"
    r"|months?|years?|quarters?|weeks?))\b"
)
#: Where the clause after the verb ends (the ordering cue must be in it).
_STACK_CLAUSE_END_RX = re.compile(r"[.!?;\n]")
_STACK_CLAUSE_CHARS = 160
_STACK_OBJECT = (
    r"(?:it|them|this|these|that|those|up|out|apart"
    r"|(?:this|these|that|the|my|our)\s+(?:scan|scans|pile|stack|pdf|file|document|bundle|batch|lot))"
)
#: "split this into documents", "break it up into separate files".
_STACK_SPLIT_RX = re.compile(
    r"(?i)\b(?:split|separate|break|divide)(?:\s+" + _STACK_OBJECT + r"){0,3}\s+into\s+"
    r"(?:its\s+|their\s+|the\s+)?(?:separate\s+|individual\s+|single\s+|different\s+|own\s+)?"
    r"(?:documents|docs|files|pdfs|statements|letters|bills)\b"
)
#: "separate the documents", "separate out these statements".
_STACK_SEPARATE_RX = re.compile(
    r"(?i)\bseparate\s+(?:out\s+)?(?:the|these|its|each|all\s+the)\s+"
    r"(?:documents|docs|statements|letters|bills|forms)\b"
)
_STACK_NOT_RX = re.compile(
    r"(?i)\b(?:don'?t|do\s+not|never|no\s+need\s+to|without)\s+(?:[\w']+\s+){0,2}(?:sort|split|separate|break)\b"
)
#: A PDF named in the message itself.
_STACK_PDF_NAMED_RX = re.compile(r"(?i)\.pdf\b")


def wants_stack(text: str, has_pdf: bool) -> bool:
    """True when the message asks to sort a scanned pile into its documents
    (v1.564.0, idea 31-a): "sort this", "split this into documents",
    "separate the documents", with a PDF attached or named. It arms
    ``stack_plan``, which only reads and shows a plan; nothing is written
    until the user confirms the card. Pure, linear."""
    msg = (text or "")[:4000]
    if not (has_pdf or _STACK_PDF_NAMED_RX.search(msg)):
        return False
    if _STACK_NOT_RX.search(msg):
        return False
    if _STACK_SPLIT_RX.search(msg) or _STACK_SEPARATE_RX.search(msg):
        return True
    return any(_sorts_a_pile(msg, m) for m in _STACK_SORT_RX.finditer(msg))


def _sorts_a_pile(msg: str, m: "re.Match[str]") -> bool:
    """One "sort …" in ``msg`` asks to separate a pile, not to order what is
    in it: "the/my/our" takes a pile word ("sort my scans"); "this/these/it…"
    takes a pile word, a filler ("for me", "out") or nothing; and no ordering
    or grouping cue follows in the same clause. Bounded: one clause window
    per match."""
    det = m.group(1).lower()
    nxt = (m.group(2) or "").lower()
    if det in ("the", "my", "our"):
        if nxt not in _STACK_PILE_WORDS:
            return False
    elif nxt and nxt not in _STACK_PILE_WORDS and nxt not in _STACK_FILLER_WORDS:
        return False
    rest = msg[m.end(1):m.end(1) + _STACK_CLAUSE_CHARS]
    end = _STACK_CLAUSE_END_RX.search(rest)
    clause = rest[:end.start()] if end else rest
    return not _STACK_ORDER_RX.search(clause)


#: SORTING A MESSY FOLDER (idea 31-b): "sort my Downloads folder", "tidy up
#: this folder", "organize the files in my desktop", "sort these files into
#: folders". Never "sort the files in this folder by date" or "list my
#: downloads alphabetically" (those ORDER a listing; they move nothing).
_FOLDER_VERB = r"(?:sort(?:\s+out|\s+through)?|organi[sz]e|tidy(?:\s+up)?|clean\s+up|declutter)"
_FOLDER_NOUN = r"(?:folders?|director(?:y|ies)|downloads|desktop)"
_FOLDER_SORT_RX = re.compile(
    r"(?i)\b" + _FOLDER_VERB + r"\s+"
    r"(?:(?:all\s+)?(?:the\s+)?(?:files|stuff|things|mess)\s+(?:in|on)\s+)?"
    r"(?:(?:this|that|the|my|our)\s+)?(?:[\w'-]+\s+){0,2}?" + _FOLDER_NOUN + r"\b"
)
_FOLDER_INTO_RX = re.compile(
    r"(?i)\b" + _FOLDER_VERB + r"\s+(?:(?:this|these|the|my|our|all(?:\s+the)?|all\s+of\s+the)\s+)?"
    r"(?:files|stuff|documents|docs|downloads)\s+into\s+(?:(?:separate|sub|new|their\s+own|proper)[\s-]*)?folders\b"
)
#: An ordering cue after the folder: by date/name/size, alphabetically,
#: ascending, newest first. "By type" or "by year" groups into folders, so it
#: is a sort of the folder and stays.
_FOLDER_ORDER_RX = re.compile(
    r"(?i)\b(?:by\s+(?:the\s+)?(?:date|dates|name|names|size|sizes|time|modified|created|newest|oldest|length)"
    r"|alphabetical(?:ly)?|chronological(?:ly)?|ascending|descending|in\s+(?:reverse\s+)?order"
    r"|(?:newest|oldest|largest|smallest|biggest)\s+(?:first|on\s+top|to)|list(?:ing)?)\b"
)


def wants_folder_sort(text: str) -> bool:
    """True when the message asks to sort a messy FOLDER into tidy
    sub-folders (idea 31-b). It arms ``stack_plan``, which only reads and
    shows a plan; nothing is moved until the user confirms the card. Pure,
    linear."""
    msg = (text or "")[:4000]
    if _STACK_NOT_RX.search(msg):
        return False
    if _FOLDER_INTO_RX.search(msg):
        return True
    for m in _FOLDER_SORT_RX.finditer(msg):
        rest = msg[m.end():m.end() + _STACK_CLAUSE_CHARS]
        end = _STACK_CLAUSE_END_RX.search(rest)
        clause = msg[m.start():m.end()] + " " + (rest[:end.start()] if end else rest)
        if not _FOLDER_ORDER_RX.search(clause):
            return True
    return False


#: SORTING WHAT ARRIVES (idea 31-c): a file rule's OWN words (its task
#: template, each placeholder read as "it": ``reflex/router.rule_words``)
#: that put each new file in its place — "sort it", "sort the new files into
#: folders", "file them away", "organize each new scan", "move the new file
#: into its folder", "put new scans where they belong". Never "summarize the
#: new file", "move it to the archive folder" (one place for everything) or
#: "sort them by date" (an order, not a place). Review 3: a bare "sort",
#: "organize", "tidy" or "file" counts only when what it sorts is the file
#: that arrived ("sort it", "organize the incoming scans") and nothing else
#: follows in its clause but a place; never "organize the details of it
#: into my budget spreadsheet", "tidy up the formatting of it" or "file it
#: under the client name". Bounded, linear.
_ARRIVAL_OBJECT = (r"(?:it|them|this|these|that|those|each|every|any|all|the|new|incoming|arriving|arrived"
                   r"|files?|documents?|docs|scans?|pdfs?|statements?|bills?)")
#: Every word of what a bare verb sorts: the file that arrived, as a rule
#: names it ("it", "each new file", "the incoming scans").
_ARRIVAL_WORD = (r"(?:it|them|this|these|that|those|each|every|any|all|the|new|incoming|arriving|arrived|one|ones"
                 r"|files?|documents?|docs|scans?|pdfs?|statements?|bills?|downloads?|receipts?|invoices?|letters?)")
#: Up to three more words of the object ("the new file", "each one").
_ARRIVAL_MORE = r"(?:\s+[\w'-]+){0,3}?"
#: A file's own place: "its folder", "their own folders", "the right
#: subfolder", "the matching folder".
_ARRIVAL_HOME = (r"(?:(?:its|their)(?:\s+own)?|(?:the|a)\s+(?:right|correct|proper|matching|appropriate|relevant))"
                 r"\s+(?:place|(?:sub-?)?folder|home|spot)s?")
#: Where a file goes: "away", "where it belongs", "into its folder",
#: "into folders", "into separate subfolders".
_ARRIVAL_PLACE = (r"(?:away|where\s+(?:it|they)\s+belongs?|(?:in|into|to)\s+" + _ARRIVAL_HOME
                  + r"|(?:in|into)\s+(?:(?:separate|new|their\s+own|proper)\s+)?(?:sub-?)?folders)")
_ARRIVAL_SORT_RX = re.compile(
    r"(?i)\b(?:(?:sort(?:\s+out)?|organi[sz]e|tidy(?:\s+up)?|file|put|place)\s+" + _ARRIVAL_OBJECT + _ARRIVAL_MORE
    + r"\s+" + _ARRIVAL_PLACE + r"\b"
    r"|move\s+" + _ARRIVAL_OBJECT + _ARRIVAL_MORE
    + r"\s+(?:where\s+(?:it|they)\s+belongs?|(?:in|into|to)\s+" + _ARRIVAL_HOME
    + r"|(?:in|into)\s+(?:(?:separate|new|their\s+own|proper)\s+)?(?:sub-?)?folders)\b)"
)
#: A bare verb and the file that arrived, every word of it.
_ARRIVAL_BARE_RX = re.compile(
    r"(?i)\b(?:sort(?:\s+out)?|organi[sz]e|tidy(?:\s+up)?|file)(?:\s+" + _ARRIVAL_WORD + r"){1,4}(?![\w'-])"
)
#: What may follow a bare "sort it": the end of its clause, or the next part
#: of the sentence ("sort it and tell me", "sort it: it").
_ARRIVAL_BARE_END_RX = re.compile(r"(?i)\s*(?:$|[,:)\]]|(?:and|then|but|or|once|when|whenever|as|after|so)\b)")
_ARRIVAL_PLACE_RX = re.compile(r"(?i)\s*" + _ARRIVAL_PLACE + r"\b")
_ARRIVAL_BY_RX = re.compile(r"(?i)\s*by\b")


def wants_sort_arrivals(text: str) -> bool:
    """True when a FILE rule's own words (``reflex/router.rule_words``: its
    template, never the rendered task with a file's name in it) ask to sort
    what arrives into its place (idea 31-c, or a folder sort as 31-b reads
    it). The rule's run then holds ``stack_plan`` and ``files_move``
    (``agents/runtime.sort_rule_tools``). Pure, linear."""
    msg = (text or "")[:4000]
    if _STACK_NOT_RX.search(msg):
        return False
    if wants_folder_sort(msg):
        return True
    for m in _ARRIVAL_SORT_RX.finditer(msg):
        rest = msg[m.start():m.end() + _STACK_CLAUSE_CHARS]
        end = _STACK_CLAUSE_END_RX.search(rest, m.end() - m.start())
        clause = rest[:end.start()] if end else rest
        if not _FOLDER_ORDER_RX.search(clause):
            return True
    for m in _ARRIVAL_BARE_RX.finditer(msg):
        after = msg[m.end():m.end() + _STACK_CLAUSE_CHARS]
        end = _STACK_CLAUSE_END_RX.search(after)
        clause = after[:end.start()] if end else after
        if _ARRIVAL_BARE_END_RX.match(clause) or _ARRIVAL_PLACE_RX.match(clause):
            return True
        # "sort them by type" groups into folders; "by date" only orders.
        if _ARRIVAL_BY_RX.match(clause) and not _FOLDER_ORDER_RX.search(clause):
            return True
    return False


_SCRIPT_WORD = re.compile(r"[a-z0-9']+")
#: "each client", "every workbook", "all of the invoices", "across the files".
_SCRIPT_MANY = frozenset({"each", "every", "all", "across", "batch", "bulk"})
#: The things an office job has many of. Pages are not among them since
#: v1.471.0: the pages of one document are ONE read ("it is 10 pages").
_SCRIPT_THINGS = frozenset({
    "files", "file", "documents", "document", "docs", "pdfs", "pdf", "workbooks",
    "workbook", "spreadsheets", "spreadsheet", "sheets", "sheet", "tabs", "tab",
    "folders", "folder", "invoices", "invoice", "statements", "statement",
    "returns", "return", "reports", "report", "clients", "client", "customers",
    "customer", "vendors", "vendor", "accounts", "account",
    "receipts", "receipt", "contracts", "contract", "emails", "email",
    "records", "record", "transactions", "transaction", "bills", "bill",
    "payments", "payment", "entries", "entry", "items", "item", "months",
    "month", "quarters", "quarter", "years", "year", "companies", "company",
    # v1.471.0: the file kinds and forms an office has dozens of ("every
    # CSV", "all 30 K-1s" = "k" + "1s", "the W-2s" = "w" + "2s").
    "csv", "csvs", "xlsx", "scans", "scan", "images", "photos", "forms",
    "letters", "exports", "1s", "2s", "1099s", "1040s", "w2s", "k1s",
    # v1.471.1: an accountant's working papers ("all of the trial balances").
    "balances", "ledgers", "schedules", "memos", "budgets",
    # One of a form: "each W-2" reads "each" + "w" + "2", "every K-1" "k" + "1".
    "form", "w", "k", "1099", "1040",
})
#: The plural things: "all" and a count need MANY of something ("after all,
#: the statement is due" is one statement).
_SCRIPT_PLURAL = frozenset(w for w in _SCRIPT_THINGS if w.endswith("s"))
#: How far after "every" the thing may sit ("every one of the client files").
_SCRIPT_REACH = 5
#: "every day I get more email" is about time, not about many things.
_SCRIPT_NOT_NEXT = frozenset({
    "day", "week", "time", "morning", "night", "evening", "once", "now",
    "so", "good", "right", "set", "done", "fine", "day's", "the", "along",
    "month", "quarter", "year", "hour", "minute", "honesty",
})
#: "after all", "not at all", "above all", "in all honesty": "all" after one
#: of these is an idiom, unless a noun phrase follows ("look at all the
#: 1099s", "in all of the workbooks").
_SCRIPT_ALL_AFTER = frozenset({"after", "in", "at", "above"})
#: What opens a noun phrase after "all".
_SCRIPT_ALL_OPENS = frozenset({
    "the", "of", "these", "those", "my", "our", "your", "their", "his", "her",
    "its", "this", "client", "attached",
})
#: A count this high of one thing is a job for a script ("these 12 workbooks").
_SCRIPT_COUNT = 4
#: Counts said in words ("the six spreadsheets", "all twelve months").
_SCRIPT_NUMBER_WORDS = {
    "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "hundred": 100, "dozen": 12, "dozens": 24, "hundreds": 200,
}
#: A number after one of these points INTO one thing ("page 5", "line 12",
#: "box 14", "section 7", "Q4 2024"); it does not count things.
_SCRIPT_LOCATORS = frozenset({
    "page", "pages", "line", "lines", "box", "boxes", "section", "sections",
    "item", "step", "row", "rows", "column", "columns", "form", "schedule",
    "part", "chapter", "no", "number", "q1", "q2", "q3", "q4", "fy", "year",
    "version", "v", "rule", "exhibit", "note", "table", "figure",
    "paragraph", "article", "clause", "from", "since", "until", "in",
    "of", "at", "by", "is", "was", "are", "were", "on",
})
#: "which of these files", "how many of the statements".
_SCRIPT_OVER = frozenset({"which", "many"})

#: With that many files attached, a word that points at them makes the
#: message a request about all of them ("total these"). Attachments alone do
#: not: "thanks!" with four files asks for nothing.
_SCRIPT_POINTERS = frozenset({
    "these", "those", "them", "they", "all", "each", "every", "both",
    "attached", "attachments", "together", "combined", "across",
}) | _SCRIPT_THINGS


def _script_count(word: str) -> int:
    """The count a word says, or 0. A year names a time, not a count ("the
    2023 return")."""
    if word.isdigit() and len(word) < 6:
        n = int(word)
        return 0 if (len(word) == 4 and 1900 <= n <= 2100) else n
    return _SCRIPT_NUMBER_WORDS.get(word, 0)


def wants_tool_script(
    text: str, picked: "list[str] | tuple[str, ...]", attachments: int = 0
) -> bool:
    """True when the turn is the SAME read done many times (v1.470.0): the
    message speaks of each / every / all of some kind of thing, or names four
    or more of them, or brings that many files AND points at them ("total
    these"), and the turn already has a tool to read with (*picked*
    non-empty). Then `tool_script` rides along, so the model can do the reads
    in one script instead of one call each. One pass over the words: linear.

    v1.471.0 (measured on a labelled set written first, 68.3% right before):
    "all" and a count need a PLURAL thing; a number after "page", "line",
    "box", "section"… or a year is not a count; "after all", "in all
    honesty", "all of a sudden" are not quantifiers; "which of these files",
    "how many of the statements", "go through the statements one by one"
    and counts in words ("the six spreadsheets") are."""
    if not picked:
        return False
    # A possessive names the thing too: "each contract's renewal terms" is
    # about each CONTRACT (v1.471.1).
    words = [
        w[:-2] if w.endswith("'s") and w[:-2] in _SCRIPT_THINGS else w
        for w in _SCRIPT_WORD.findall((text or "")[:4000].lower())
    ]
    if attachments >= _SCRIPT_COUNT and any(w in _SCRIPT_POINTERS for w in words):
        return True
    for i, word in enumerate(words):
        ahead = words[i + 1: i + 1 + _SCRIPT_REACH]
        nxt = ahead[0] if ahead else ""
        prev = words[i - 1] if i else ""
        if word in _SCRIPT_MANY:
            if word == "all":
                # "after all", "in all honesty", "all right", "all of a sudden".
                if nxt == "of" and ahead[1:2] == ["a"]:
                    continue
                if prev in _SCRIPT_ALL_AFTER and not (
                    nxt in _SCRIPT_ALL_OPENS or nxt in _SCRIPT_THINGS or _script_count(nxt)
                ):
                    continue
                if nxt in _SCRIPT_NOT_NEXT and nxt != "the":
                    continue
                if any(w in _SCRIPT_PLURAL for w in ahead):
                    return True
                continue
            if nxt in _SCRIPT_NOT_NEXT and nxt != "the":
                continue
            things = _SCRIPT_PLURAL if word == "across" else _SCRIPT_THINGS
            if any(w in things for w in ahead):
                return True
            continue
        if word in _SCRIPT_OVER and nxt == "of" and any(w in _SCRIPT_PLURAL for w in ahead[1:4]):
            # "which of these files", "how many of the statements".
            if word == "which" or prev == "how":
                return True
        if word == "one" and nxt == "by" and ahead[1:2] == ["one"]:
            # "go through the statements one by one".
            if any(w in _SCRIPT_PLURAL for w in words[max(0, i - 8): i]):
                return True
        if word in ("loop", "iterate") and nxt in ("through", "over"):
            if any(w in _SCRIPT_THINGS for w in ahead[1:]):
                return True
        if _script_count(word) >= _SCRIPT_COUNT and prev not in _SCRIPT_LOCATORS:
            if any(w in _SCRIPT_PLURAL for w in ahead[:3]):
                return True
        if word in _SCRIPT_COMBINE and any(w in _SCRIPT_PLURAL for w in ahead):
            # "merge the statement files", "combine these CSVs": putting MANY
            # things together reads each of them (v1.473.0). Measured with a
            # real model: without the script tool it reached for the command
            # line and pandas, five cards for one workbook.
            return True
    return False


#: Verbs that put MANY things together (:func:`wants_tool_script`).
_SCRIPT_COMBINE = frozenset({
    "merge", "combine", "consolidate", "compile", "collate", "stack", "append",
})


#: ASK-TIER candidates (v1.187.0): tools worth SHOWING the model in an
#: interactive chat even though every call must be approved by the user first.
#: Deliberately not merged into AUTO_SAFE_TOOLS — that set is the auto-ALLOW
#: vocabulary and these must never ride it: they arm (join tool_specs) without
#: joining the turn's grant, so calling one pauses the turn for an approval
#: card. That gate is what makes visibility safe: before it, arming `shell`
#: here would have handed a headless-style silent grant to the exact tool the
#: deny floor exists to keep behind a human.
#:
#: THE EIGHT ACTING BROWSER TOOLS JOINED IN v1.237.0, and they joined HERE and
#: not :data:`AUTO_SAFE_TOOLS` for the reason this set exists. Every one of them
#: changes something in the browser the user is actually logged into — their
#: bank, their email, their client portal — so a call must PAUSE for the approval
#: card, and arming through the auto set would have granted the turn instead.
#: The read tools stay in the auto set; the acting eight are visible-but-ungranted
#: and no other spelling of "visible" would keep that gate.
ASK_TIER_TOOLS: frozenset[str] = frozenset(
    {
        "shell",
        "repl",
        "browser_activate_tab",
        "browser_scroll",
        "browser_create_tab",
        "browser_close_tab",
        "browser_click",
        "browser_type",
        "browser_press_key",
        "browser_navigate",
        # v1.400.9: a whole form in one call — page-acting, so ask tier.
        "browser_fill_form",
        # SELF-REPAIR (v1.344.0). `pack_restart` kills and respawns a pack's
        # child process (irreversible — a call that was mid-flight is gone);
        # `provider_rescan` re-detects providers and can change which model
        # answers next. Both are ASK tier and `core/trust.LOW_TRUST_DENY`
        # members, so they are visible here and carded on every call; the
        # READERS they pair with (`app_health`, `pack_status`, `run_doctor`)
        # live in `AUTO_SAFE_TOOLS`, never here.
        "pack_restart",
        "provider_rescan",
        # MEDIA IN CHAT (v1.346.0). `generate_media` sends a prompt to a hosted
        # service and can SPEND there, so it is ASK tier and visible-but-
        # ungranted; its own `spend_check` lets a free quote (a Maker
        # allowance) run without the card and prices the card otherwise.
        "generate_media",
        # v1.444.0: rename / move / copy ONE file the browser downloaded -
        # outside the work folder, so a card every time (tools/download_tools).
        "download_manage",
        # Next leaps 41-c: send THIS chat to a paired computer
        # (peers/hand_over_tool). It sends the chat's words and files away,
        # so a card every time ("Allow once" only).
        "send_to_computer",
    }
)

#: Signals that a task genuinely wants host reach. CONSERVATIVE ON PURPOSE:
#: a false arm costs schema context and — if the model bites — a click the
#: user did not need to make, and the measured local-model failure mode is
#: choosing `shell` while `read_file` sits beside it (the v1.178.0 lesson).
#: Bare "run"/"start" are everyday office words ("run through the numbers"),
#: so each rule needs a second word that names the HOST, not the errand.
#: Next leaps 41-c: what follows "my" in "send this chat to my ..." that is
#: never a paired computer (a place in this app or the files, or a person).
_NOT_A_COMPUTER = (
    r"(?!(?:archives?|folders?|projects?|notes?|notebooks?|inbox|drafts?|files?|documents?|docs|"
    r"downloads|lists?|team|teams|boss|manager|colleagues?|friends?|wife|husband|partner|clients?|"
    r"customers?|e-?mail|mail|phone|drive|onedrive|dropbox|calendar|workspace|memory|favou?rites|"
    r"bookmarks|trash|bin|records?)\b)"
)

_ASK_RULES: list[tuple[re.Pattern[str], dict[str, int]]] = [
    # v1.444.0: rename / move / copy / organize a file the browser downloaded.
    (_DOWNLOAD_ACT_RX, {"download_manage": 9}),
    (
        re.compile(
            r"\b(?:run|execute|launch)\b.{0,40}\b(?:command|script|terminal|"
            r"shell|\.(?:ps1|bat|cmd|sh|py|exe))",
            re.IGNORECASE,
        ),
        {"shell": 8},
    ),
    (
        re.compile(
            r"\b(?:install|uninstall|pip|npm|winget|choco|git\s+(?:clone|pull|"
            r"push|status|commit)|npx|pnpm|docker)\b",
            re.IGNORECASE,
        ),
        {"shell": 8},
    ),
    (
        re.compile(r"\b(?:command line|command prompt|powershell|cmd\.exe|bash)\b", re.IGNORECASE),
        {"shell": 6},
    ),
    (
        re.compile(
            r"\b(?:python|pandas|dataframe|numpy)\b|\bcalculate\b.{0,40}\b(?:from|"
            r"across|every|all)\b",
            re.IGNORECASE,
        ),
        {"repl": 5},
    ),
    # --- YOUR BROWSER, acting on it (v1.237.0) ----------------------------
    #
    # THE INTERACTION THESE EXIST FOR: "click the Sign in button", "type my email
    # into the form", "scroll down and tell me what it says". Ship 2 armed the
    # readers from the auto set; without a rule here the acting eight would be
    # registered, permissioned and reachable by nobody — the shape this module's
    # history keeps repeating (`history_search`, `view_image`, `rename_file`, and
    # Ship 1's own three tools each shipped that way).
    #
    # Verified by DRIVING `select_ask_tools` AND `select_auto_tools` with real
    # sentences, never by asserting membership: membership is what those four
    # tools already had, and driving only the ask half is what let Ship 3 arm an
    # acting tool whose first call could only refuse (see
    # :data:`_BROWSER_ELEMENT_RULES`).
    #
    # Every rule needs a browser NOUN as well as its verb, and that is the whole
    # design. "click" is an everyday word in this app ("click through the
    # numbers", "the client clicked accept in Karbon"), "type" is what a user
    # does to a message box, and "open" is a document verb. A bare verb rule
    # would arm a page-acting tool on office chatter — which is not the usual
    # cheap over-name this module accepts, because the cost is not a wasted
    # schema but an approval card in front of an action the user never asked
    # about, and a user who dismisses cards is a user who has stopped reading
    # them.
    #
    # The three rules that ADDRESS AN ELEMENT live in
    # :data:`_BROWSER_ELEMENT_RULES`, above `_RULE_POS_GROUPS`, because each one
    # scores into BOTH tiers and one pattern cannot be maintained in two places.
    *((rx, ask) for rx, ask, _auto in _BROWSER_ELEMENT_RULES),
    (
        # Going somewhere: "go to example.com in my browser", "navigate to the
        # login page", "open https://portal.example". `browser_navigate` leads
        # and `browser_create_tab` rides with it, because the difference between
        # them is whether the user keeps the page they are on — which the
        # sentence usually does not say and the model should choose.
        #
        # The gap class here is `[^?!\n]`, NOT the `[^.?!]` every other rule in
        # this module uses. A URL CONTAINS DOTS: under the usual class
        # "go to example.com in my browser" matched nothing at all, because the
        # dot in the host ended the gap before "in my browser" was ever reached
        # — and that is the exact sentence this rule exists for.
        # H-19: "in the Jarvis browser" too (07-a's Handbook sentence, "open
        # portal.example in the Jarvis browser", armed no page opener).
        re.compile(
            r"\b(?:navigate|browse)\s+to\b"
            r"|\b(?:go\s+to|open|pull\s+up|visit|load)\b[^?!\n]{0,60}"
            r"\b(?:in|on)\s+(?:my|the)\s+(?:jarvis(?:['’]s)?\s+)?(?:browser|chrome|chromium)\b"
            r"|\b(?:go\s+to|open|visit|load|pull\s+up)\b[^?!\n]{0,20}"
            r"(?:\bhttps?://|\bwww\.)",
            re.IGNORECASE,
        ),
        {"browser_navigate": 7, "browser_create_tab": 6},
    ),
    (
        # A NEW tab, specifically: "open a new tab", "open that in another tab".
        # Scored on its own so the tool that KEEPS the user's current page leads
        # the one that replaces it; the two ride together in the rule above,
        # where the sentence does not say which the user meant.
        re.compile(r"\b(?:new|another|second|separate)\s+tab\b", re.IGNORECASE),
        {"browser_create_tab": 8, "browser_navigate": 4},
    ),
    # --- the three LOCAL_UI moves, scored ONE VERB PER RULE ----------------
    #
    # Written as one rule first, and measured: "close that tab" armed
    # `browser_scroll` ahead of `browser_close_tab`, because a single rule awards
    # every tool it names whatever the sentence actually said and the highest
    # fixed weight then wins. Splitting them is what lets the VERB decide, and
    # nothing else can. Each stays ask-tier despite changing no page: a tab
    # closing under the user's hands is startling even when it is harmless, and
    # it is the one state in this capability that no retry restores.
    (
        re.compile(
            r"\bscroll\b[^?!\n]{0,40}\b(?:page|tab|down|up|top|bottom|site|"
            r"further|more)\b|\bscroll\s+(?:down|up|to)\b",
            re.IGNORECASE,
        ),
        {"browser_scroll": 8},
    ),
    (
        re.compile(
            r"\b(?:switch|jump|move|flip)\b[^?!\n]{0,20}\b(?:to|back|over)\b"
            r"[^?!\n]{0,40}\btabs?\b"
            r"|\bbring\b[^?!\n]{0,40}\btabs?\b[^?!\n]{0,20}"
            r"\b(?:front|forward|up)\b"
            r"|\b(?:activate|focus)\b[^?!\n]{0,20}\btabs?\b",
            re.IGNORECASE,
        ),
        {"browser_activate_tab": 8},
    ),
    (
        re.compile(r"\bclose\b[^?!\n]{0,30}\btabs?\b", re.IGNORECASE),
        {"browser_close_tab": 8},
    ),
    # --- SELF-REPAIR (v1.344.0): "restart the github pack", "reload the pack",
    # "fix the pack", "re-detect providers", "rescan providers". FRONTED WITH
    # `_imperative()` like the image rule, because both tools CHANGE something
    # (a child process is killed and respawned; the provider table is rebuilt)
    # and a repair verb inside a question or a report is not a request for one:
    # "why did the provider rescan fail?" and "the memo says to restart the
    # github pack" must arm neither. The gate is the one `select_auto_tools`
    # uses (`_rule_fires`), so an ask rule reads imperative mood exactly the
    # way an auto rule does. Each rule needs its NOUN beside the verb — "fix"
    # and "restart" are everyday words ("fix the formula", "restart the
    # numbering") — and the readers ride from `_RULES` on the same sentence, so
    # a model that restarts a pack can also read what the restart said.
    (
        re.compile(
            _imperative()
            + r"(?:restart|re-?start|reload|re-?load|retry|re-?try|fix|repair|"
            r"bounce|kick|relaunch|re-?launch)\b[^.!?]{0,30}"
            r"\b(?:packs?|mcp|tool\s+packs?|mcp\s+servers?)\b",
            re.IGNORECASE,
        ),
        {"pack_restart": 8},
    ),
    (
        re.compile(
            _imperative()
            + r"(?:re-?detect|re-?scan|rescan|redetect|re-?check|refresh|"
            r"look\s+again\s+for|detect)\b[^.!?]{0,30}"
            r"\b(?:providers?|models?|connections?|clis?|endpoints?)\b",
            re.IGNORECASE,
        ),
        {"provider_rescan": 8},
    ),
    # --- MEDIA IN CHAT (v1.346.0): a media-MAKING imperative — "make a logo",
    # "generate an image of a sunset", "draw me a picture", "create a 10 second
    # video", "compose a jingle", "produce a voiceover", "animate this logo".
    # FRONTED WITH `_imperative()` like the write-document rule: the verbs are
    # ordinary English and a REPORT of a request is not a request ("the memo
    # says to make a logo", "why did the video fail") — the gate refuses
    # those. A LOOK at media is not a making either: "show me a picture of",
    # "find an image of", "what does X look like" name no making verb and so
    # arm nothing; nor does editing what exists ("make a copy of this image",
    # "make the picture bigger", "resize the photo" — the two lookaheads).
    # The tool is ASK tier: visible to the model, carded unless its own
    # spend check says the generation is free.
    (
        re.compile(
            _imperative()
            + r"(?:make|generate|create|draw|render|design|compose|produce|"
            r"animate|paint|sketch|illustrate)\b"
            r"(?:(?!\b(?:copy|copies|backup|list|folder|resize|resized|smaller|"
            r"bigger|larger|convert|version|caption|description|summary|"
            r"mockup\s+of\s+the\s+existing)\b)[^.!?\n]){0,40}?"
            r"\b(?:images?|pictures?|photos?|photographs?|illustrations?|logos?|"
            r"posters?|thumbnails?|artwork|icons?|banners?|wallpapers?|videos?|"
            r"clips?|animations?|songs?|music|tracks?|jingles?|soundtracks?|"
            r"voices?|narrations?|voice-?overs?|sound\s+effects?|sfx)\b"
            r"(?!\s+(?:bigger|smaller|larger|brighter|darker|sharper|lighter|"
            r"wider|transparent|square|round|look|black\s+and\s+white|"
            r"into|to\s+a|as\s+a|folder|file))",
            re.IGNORECASE,
        ),
        {"generate_media": 9},
    ),
    (
        # A song is WRITTEN ("write me a song about spring", "record a jingle")
        # — the music nouns only, so "write a caption for the photo" and
        # "write a blog post with images" stay with the document tools.
        re.compile(
            _imperative()
            + r"(?:write|record|sing)\b[^.!?\n]{0,40}?"
            r"\b(?:songs?|jingles?|soundtracks?|theme\s+(?:song|tune)|music)\b",
            re.IGNORECASE,
        ),
        {"generate_media": 8},
    ),
    (
        # Next leaps 41-c: "send this chat to my desk", "hand this conversation
        # over to my laptop". The chat (or conversation) must be named beside
        # the verb and a TO must follow, so "send the file to Ana" and "move
        # this chat to the Archive" (no computer word, no "my") arm nothing.
        # A paired computer has the name its owner gave it, so any "my <name>"
        # arms it, except the places and people a chat is moved or sent to
        # that are never a computer (_NOT_A_COMPUTER): "move this chat to my
        # archive / folder / project" arms nothing.
        re.compile(
            _imperative()
            + r"(?:send|hand|move|pass|transfer|continue|carry\s+on\s+with)\b[^.!?\n]{0,12}?"
            r"\b(?:this|the|our)\s+(?:chat|conversation|thread|(?:coding\s+)?session)\b[^.!?\n]{0,12}?"
            r"\b(?:over\s+)?(?:to|on)\s+(?:(?:my|our)\s+(?:other\s+)?" + _NOT_A_COMPUTER + r"[\w-]{2,40}"
            r"|the\s+other\s+(?:computer|pc|machine|laptop|desktop))\b",
            re.IGNORECASE,
        ),
        {"send_to_computer": 8},
    ),
]

#: The positional-branch group names each ask rule carries, in ``_ASK_RULES``
#: order — read off the compiled pattern exactly as :data:`_RULE_POS_GROUPS`
#: is, so a gated ask rule is gated by construction and an ungated one takes
#: the cheap path.
_ASK_RULE_POS_GROUPS: list[tuple[str, ...]] = [
    tuple(n for n in rx.groupindex if n.startswith(_POS_PREFIX)) for rx, _ in _ASK_RULES
]


def select_ask_tools(text: str, *, cap: int = 2) -> list[str]:
    """ASK-TIER counterpart of :func:`select_auto_tools` (v1.187.0).

    Returns up to *cap* :data:`ASK_TIER_TOOLS` names the message signals a
    genuine need for, best signal first — for the INTERACTIVE lane only. The
    caller must arm these as visible-but-ungranted (in ``tool_specs``, never in
    the turn's allow overrides), so a call pauses for the user's approval.

    A SEPARATE FUNCTION rather than a flag on ``select_auto_tools``, because
    the two answers go to different places: one list becomes grants, the other
    becomes questions, and a caller that conflates them has silently armed the
    host shell. Two return values with opposite security meaning deserve two
    names.
    """
    if cap <= 0:
        return []
    scores: dict[str, int] = {}
    msg = (text or "")[:4000]
    cutbox = [-1]
    for (rx, weights), gates in zip(_ASK_RULES, _ASK_RULE_POS_GROUPS):
        if _rule_fires(rx, gates, msg, cutbox):
            for name, w in weights.items():
                scores[name] = scores.get(name, 0) + w
    # v1.448.0 (Wave A "chat configures everything", A1): a click, a press or
    # typing asked for IN A DESKTOP PROGRAM ("click the Submit button in the
    # QuickBooks desktop app for me") is no page action — the desktop reading
    # (``daemon.page_doors.asks_desktop_control``, the one that gives the
    # model its plain "not offered" line) wins, and no browser tool is
    # ask-armed for it: an armed browser_click would send the model at a
    # page that is not there. Imported here, not at the top: page_doors
    # reaches connectors.app_names, which imports this module.
    if any(n.startswith("browser_") for n in scores):
        try:
            from ..daemon.page_doors import asks_desktop_control

            if asks_desktop_control(msg):
                for name in [n for n in scores if n.startswith("browser_")]:
                    del scores[name]
        except Exception:  # noqa: BLE001 — a fault keeps the older arming
            pass
    ranked = sorted(
        ((n, s) for n, s in scores.items() if n in ASK_TIER_TOOLS),
        key=lambda kv: (-kv[1], kv[0]),
    )
    return [name for name, _ in ranked[:cap]]


def tools_named_in_playbook(
    instructions: str,
    *,
    exclude: set[str] | frozenset[str] | None = None,
    cap: int = 6,
    max_tools: int | None = None,
) -> list[str]:
    """Safe-set tools a SKILL's playbook explicitly names, in first-mention order.

    Invoking a skill with "/" says what the user wants far more precisely than
    the sentence they typed, but auto-arming only ever read that sentence. So
    "/pii-redaction" + "skill for the attached" armed NOTHING: the playbook told
    the model to call ``redact_scan``, the tool was not in its tool list, and the
    only honest move left was to tell the user to switch to Agent mode. The
    skill knows its own tools — read them off it.

    Restricted to :data:`AUTO_SAFE_TOOLS` on purpose. A tool name appearing in
    prose is a weak signal, and it must never be enough to hand a skill ``shell``
    or computer control; those stay behind explicit arming.

    *max_tools* (v1.202.0) is the same envelope arming budget
    :func:`select_auto_tools` takes, with the same semantics — ``None`` is
    byte-identical to v1.201.0, an int folds in as ``min(cap, max_tools)`` at
    the same truncation slice, and it only ever shrinks THIS function's
    playbook slots, never the user's explicit picks (those arrive via
    *exclude*). It is here because a "/"-invoked skill fills the same armed
    list the sentence pass fills, under the same `_MAX_ARMED_TOOLS` — an
    envelope that capped the sentence pass but not the playbook pass would be
    a band a skill invocation silently walks around.
    """
    # v1.202.0: envelope fold — see the block comment in `select_auto_tools`
    # for the full rationale (a weak model choosing `shell` over `read_file`
    # from a wide menu is the measured failure mode the band exists for).
    if max_tools is not None:
        cap = min(cap, max_tools)
    if cap <= 0 or not instructions:
        return []
    skip = set(exclude or ())
    text = instructions[:8000]
    hits: list[tuple[int, str]] = []
    for name in AUTO_SAFE_TOOLS:
        if name in skip:
            continue
        m = re.search(rf"\b{re.escape(name)}\b", text)
        if m:
            hits.append((m.start(), name))
    hits.sort()
    return [name for _, name in hits[:cap]]


# --------------------------------------------------------------------------- #
# v1.420.0 (C6.1): the CODING OFFER — a door, never a hand-off.
# --------------------------------------------------------------------------- #
#: Where a coding task is best done. v1.426.0 (Wave 6, E2): Chat › Code — the
#: coding session the owner uses, Iron Jarvis's own harness with the user's
#: chosen model working in a folder (the chat page's Code view,
#: ``/chat?view=code``; it was Build › Code, ``/terminals?view=code``, which
#: opened EMPTY: the request was retyped). The dashboard carries the user's
#: request into the Code view's start composer when the door is pressed
#: (``dashboard/lib/codingStart`` — this tab's sessionStorage, never the
#: address), with the chat's project folder chosen; nothing is sent until the
#: user presses Send. ``dashboard/lib/codingStart.CODING_OFFER_HREF`` is this
#: address (tests/test_coding_offer_start_v14260 holds the two equal).
CODING_OFFER_HREF = "/chat?view=code"
CODING_OFFER_LABEL = "Work on this in a coding session (Chat › Code)"
#: The software things a "build me a …" asks for. A word that is also a
#: physical or office thing is guarded by what follows it ("a tool shed",
#: "a game plan", "a website logo"); "script" counts only with a language
#: before it ("a python script" — "write me a script" is a film or a speech).
_SOFTWARE_THING = (
    r"(?:apps?|application|web\s*app|website|web\s*site|site|webpage|web\s+page"
    r"|landing\s+page|game|bot|chat\s*bot|discord\s+bot|cli|command[\s-]+line\s+tool"
    r"|api|back\s*end|front\s*end|plugin|plug-in|extension|add-?on|library"
    r"|package|server|microservice|prototype|mvp|saas"
    r"|(?:python|bash|powershell|node|javascript|js|typescript|shell|ruby|go|rust)\s+"
    r"(?:script|program|tool|app|cli))"
)
_NOT_SOFTWARE_AFTER = (
    r"(?!\s+(?:shed|box|belt|kit|chest|list|plan|schedule|budget|outline|ideas?|names?"
    r"|logos?|copy|description|pitch|proposal|map|visit|tour|trip|night|show|review"
    r"|reviews|recommendations?|suggestions?|of|cords?|leads?|ladders?|requests?|forms?"
    r"|icons?|logs?|rooms?|racks?|summary|summaries|checklists?"
    r"|in\s+(?:sharepoint|excel|word|powerpoint|notion|canva|wix|squarespace"
    r"|google\s+(?:sheets|docs|slides|sites)))\b)"
)
#: The polite or "can you" lead-in an imperative may open with.
_OFFER_LEAD_IN = (
    r"(?:\A|[.!?\n]\s*)\s*(?:(?:please|now|ok(?:ay)?|hey|jarvis|so)[\s,]+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:want|need)\s+you\s+to\s+"
    r"|i['’]?d\s+like\s+you\s+to\s+|help\s+me\s+|let['’]?s\s+|go\s+ahead\s+and\s+)?"
)
#: v1.433.0: "make the app start with Windows", "make the app use a green
#: theme", "make the app darker" — "make THE app <do / look like something>"
#: is about how THIS app behaves (a setting), not a request to build software:
#: no coding door. Only the definite "the / this app" followed by a
#: settings-like verb, "itself", or a word about how it looks; "make me an app
#: that starts with Windows" and "make my app start faster" (the user's own
#: software) still get the door.
#: v1.433.0 review: "the Iron Jarvis app", "the Jarvis app" and "the desktop
#: app" are this app too; and a sentence that names the code the app is
#: written in ("make the app use React and TypeScript", "… it's a react todo
#: app I am writing") is the user's own software, so the door stays. Only
#: words that name CODE: never one of this app's own settings words (an API
#: key, an endpoint, a node, Docker for commands, its database).
_CODE_NAMED_AHEAD = (
    r"(?![^.!?\n]{0,200}?\b(?:react|vue|angular|svelte|next\.js|nuxt|typescript"
    r"|javascript|python|java|kotlin|swift|flutter|dart|rust|golang|php|ruby|rails"
    r"|django|flask|fastapi|node\.js|html|css|tailwind|sql|sqlite"
    r"|postgres(?:ql)?|mysql|mongodb|codebase|components?|front\s*-?\s*end"
    r"|back\s*-?\s*end|compile|unit\s+tests?)\b)"
)
_APP_SETTING_AHEAD = (
    r"(?!make\s+(?:the|this)\s+(?:(?:iron\s+)?jarvis\s+|desktop\s+)?(?:app|application)\s+"
    r"(?:(?:always|never|automatically|just|also|not|to|itself)\s+)?"
    r"(?:(?:start|open|launch|use|look|show|run|keep|stop|remember|turn"
    # v1.434.0 (chat-first plan, Wave 2 group E, B1.4): how the APP behaves
    # on this PC — "make the app autostart", "make the app minimize to the
    # tray" — Wave 1 left these offering a coding session.
    r"|auto-?start|auto-?launch|minimi[sz]e|maximi[sz]e|hide|close|quit|exit|restart|sleep"
    r"|wake|notify|speak|talk|ask|sit|stay|pin|mute)(?:s|es|d|ed|ing)?"
    r"|dark|darker|light|lighter|bright|brighter|dim|dimmer|big|bigger|small|smaller"
    r"|large|larger|loud|louder|quiet|quieter"
    r"|green|blue|red|purple|black|white|gr[ae]y|pink|orange|yellow)\b"
    + _CODE_NAMED_AHEAD + r")"
)
#: "build me a …" / "write an app that …" / "can you make me a website".
_BUILD_ME_RX = re.compile(
    _OFFER_LEAD_IN
    + _APP_SETTING_AHEAD
    + r"(?:build|write|make|create|code|develop|program|scaffold|spin\s+up)"
    r"(?:\s+(?:me|us))?\s+(?:a|an|the|my|our|some|one)\s+"
    r"(?:(?!(?:of|for|about|with|to|from|on|in|that|which)\b)[\w'’-]+\s+){0,3}?"
    + _SOFTWARE_THING + r"\b" + _NOT_SOFTWARE_AFTER,
    re.IGNORECASE,
)
#: A task on a REPOSITORY: an acting verb, then (in the same sentence) the
#: user's repo / codebase or a GitHub address — "fix the failing test in my
#: repo", "add a README to github.com/acme/site". Never a question ("what is
#: a repository") and never "a repository of knowledge".
_REPO_WORDS = (
    # v1.455.0 (readiness Wave G, item 23): the repo may have its NAME before
    # the word ("my ClosePilot repo", "the iron-jarvis repository").
    r"(?:\b(?:my|our|the|this|that)\s+"
    # Review (v1.455.0): never a store of the person's own documents, photos
    # or mail — "my photo repo", "my Dropbox repository", "my tax-docs
    # repository" are folders of files, not code. The name's LAST part is
    # read ("our tax-tools repository" and "the client-portal repo" are code).
    r"(?:(?!(?:of|for|in|on|at|to|with|and|or|a|an|the)\b)"
    r"(?![\w.'’-]{0,40}?\b(?:photos?|pictures?|images?|videos?|music|documents?|docs?|files?|papers?|records?"
    r"|forms?|templates?|contracts?|receipts?|invoices?|scans?|pdfs?|spreadsheets?|reports?|notes?|archives?"
    r"|backups?|e-?mails?|mail|tax(?:es)?|clients?|recipes?|knowledge|dropbox|onedrive|sharepoint|box|google"
    r"|g?drive|onenote|outlook|notion|evernote|icloud)\s)"
    r"[\w.'’-]{1,40}\s+)?"
    r"(?:git\s*hub\s+|git\s+|local\s+|project\s+)?"
    r"(?:repo|repos|repository|codebase|code\s+base)\b(?!\s+of\b)"
    r"|\bgithub\.com/[\w.-]+/[\w.-]+)"
)
_REPO_TASK_RX = re.compile(
    _OFFER_LEAD_IN
    + r"(?:fix|refactor|add|implement|update|change|edit|debug|clean\s+up|work\s+on"
    r"|go\s+through|build|migrate|upgrade|port|rewrite|document|write\s+tests\s+(?:for|in)"
    r"|set\s+up|bump|rename|remove|delete|speed\s+up|optimi[sz]e)\b"
    r"[^.!?\n]{0,120}?" + _REPO_WORDS,
    re.IGNORECASE,
)


def coding_offer(text: str) -> "dict[str, str] | None":
    """The door a chat reply may carry for a CODING task (v1.420.0, C6.1):
    ``{"href", "label"}`` into Chat › Code when *text* asks to build a piece
    of software ("build me a todo app", "write me an app", "can you make me a
    website") or names a task on a repository ("fix the failing test in my
    repo", "add a README to github.com/acme/site"); ``None`` otherwise — a
    question about software ("how do I build an app", "what is a
    repository"), office work ("make me a spreadsheet", "build me a budget"),
    a physical thing ("build me a shed") or a script that is words ("write me
    a script for my wedding toast").

    ONLY AN OFFER: the chat still answers; nothing is handed off and no tool
    is armed by it. The shape is a ``daemon.doors`` entry, so a lane can add
    it to its doors list beside the Connect door. Pure; never raises."""
    try:
        t = str(text or "")[:4000]
        if not t.strip():
            return None
        if _BUILD_ME_RX.search(t) or _REPO_TASK_RX.search(t):
            return {"href": CODING_OFFER_HREF, "label": CODING_OFFER_LABEL}
        return None
    except Exception:  # noqa: BLE001 — no offer beats a broken turn
        return None


# --------------------------------------------------------------------------- #
# THE TEAM OFFER (v1.455.0, readiness Wave G, item 26)
# --------------------------------------------------------------------------- #
#: The Agents page's mission door (``app/agents/page.tsx``: no ``?mission=``
#: opens the "one objective" composer). ``from=chat`` is ignored by the page's
#: router and keeps this door's address its own, so the dashboard knows to
#: carry the request into the composer (``dashboard/lib/missionStart``, which
#: holds the two equal).
MISSION_OFFER_HREF = "/agents?from=chat"
MISSION_OFFER_LABEL = "Give this to the team as an objective"
#: A long request: shorter than this is one task for one reply.
MISSION_MIN_CHARS = 200
#: How many separate pieces of work make a team's objective.
MISSION_MIN_PARTS = 3
#: The work verbs a PART opens with (an order, never a pasted note's noun).
_MISSION_VERB = (
    r"(?:research|find|look\s+up|compare|draft|write|summari[sz]e|review|analy[sz]e|prepare|create|build"
    r"|make|collect|gather|check|verify|reconcile|update|email|send|list|organi[sz]e|outline|plan|calculate"
    r"|estimate|translate|proofread|edit|rewrite|format|pull|extract|compile|put\s+together|identify|rank"
    r"|score|test|audit|map|design|propose|recommend|investigate|read|go\s+through|tally|categori[sz]e)"
)
#: A numbered or bulleted line that opens with a work verb.
_MISSION_LIST_PART = re.compile(
    r"(?m)^[ \t]{0,8}(?:\d{1,2}[.)]|[-*•])[ \t]+(?:then[ \t]+|also[ \t]+|please[ \t]+)?" + _MISSION_VERB + r"\b",
    re.IGNORECASE,
)
#: A piece of a sentence that opens with a work verb, after a sentence end,
#: a semicolon, "then", "and then", "after that", "next", "finally", "also".
_MISSION_CLAUSE_PART = re.compile(
    r"(?:^|[.!?;:\n]\s*|,\s*(?:and\s+)?(?:then\s+)?|\b(?:and\s+then|then|after\s+that|afterwards|next|finally"
    r"|also|first|second|third|lastly)\s*,?\s+|\b(?:can|could|would|will)\s+you\s+|\bi\s+(?:need|want)\s+you\s+to\s+)"
    r"(?:please\s+)?" + _MISSION_VERB + r"\b",
    re.IGNORECASE,
)


_MISSION_PAYLOAD = re.compile(
    r"\b(?:this|these|the\s+following)\s+"
    r"(?:e-?mails?|text|messages?|paragraphs?|letters?|drafts?|memos?|posts?|repl(?:y|ies)|transcripts?)\b"
    r"|\b(?:rewrite|translate|proofread|summari[sz]e|reword|shorten|fix\s+the\s+grammar\s+(?:in|of))\s+"
    r"(?:this|the\s+following|below)\b",
    re.IGNORECASE,
)
#: Review (v1.455.0): more of the shapes a team's objective is NOT, each read
#: on the request's first 300 characters (bounded, linear):
#: * someone else's words pasted to be answered — "Draft a reply to the email
#:   below:", "Here's an email from the client, what do they want?";
_MISSION_PASTED = re.compile(
    r"\b(?:e-?mails?|messages?|letters?|notes?|memos?|texts?|transcripts?|threads?)\s+(?:below|above)\b"
    r"|\bhere(?:['’]s|\s+is|\s+are)\s+(?:an?|the|my|his|her|their|our|some)\b"
    r"|\b(?:reply|respond|answer|write\s+back)\s+to\s+(?:this|the|that|an?|his|her|their|[\w-]+['’]s)\s+"
    r"(?:e-?mail|message|letter|note|text)",
    re.IGNORECASE,
)
#: * a question about HOW to do the work — "Can you explain how I should
#:   research…", "How should we…";
_MISSION_HOW = re.compile(
    r"\b(?:explain|tell\s+me|teach\s+me|show\s+me|walk\s+me\s+through)\s+(?:how|what|why|when|which)\b"
    r"|\bhow\s+(?:should|do|would|could|can|might)\s+(?:i|we)\b",
    re.IGNORECASE,
)
#: * the person telling, not asking — "Just so you know…", "No need to do
#:   anything", "Yesterday I had to research…", "I already drafted…";
_MISSION_TELLING = re.compile(
    r"\b(?:just\s+so\s+you\s+know|fyi|for\s+context|for\s+your\s+information|no\s+need\s+to\s+do"
    r"|(?:don['’]?t|do\s+not)\s+(?:do|start)\s+anything|nothing\s+(?:to\s+do|for\s+you\s+to\s+do))\b"
    r"|^(?:yesterday|last\s+(?:week|month|night|year|friday|monday)|earlier\s+today|this\s+morning)\b"
    r"|\b(?:i|we)\s+(?:had\s+to|already|have\s+already|used\s+to|spent\s+(?:the|all|my))\b",
    re.IGNORECASE,
)
#: * a coding task with no repository named (the coding offer reads a
#:   repository or a program to build) — "…write tests in settings.test.tsx,
#:   then review the diff", "fix the function, update the docstring".
_MISSION_CODE = re.compile(
    r"\b(?:pull\s+requests?|unit\s+tests?|failing\s+tests?|test\s+suite|lint(?:er|ing)?\s*(?:errors?|warnings?)?"
    r"|refactor\w*|docstrings?|type\s+hints?|stack\s+traces?|the\s+diff|readme|code\s*base|source\s+code"
    r"|merge\s+(?:the|my|this)\s+(?:pr|branch|pull)|(?:the|this)\s+(?:function|component|endpoint))\b"
    r"|\b[\w/\\-]{1,120}\.(?:py|tsx?|jsx?|java|cs|go|rs|rb|php|cpp|kt|swift|sql|sh|ps1)\b",
    re.IGNORECASE,
)


def mission_offer(text: str) -> "dict[str, str] | None":
    """The door a chat reply may carry for a LONG MULTI-PART request: ``{"href",
    "label"}`` to the Agents page's objective composer, with the request
    carried there by the dashboard — at least :data:`MISSION_MIN_CHARS`
    characters and :data:`MISSION_MIN_PARTS` separate pieces of work, each
    opening with a work verb (a numbered or bulleted list, or sentences and
    "then … then …" clauses). ``None`` for a question, a one-task request, a
    coding task (that has its own offer) or a pasted note whose lines are not
    orders.

    ONLY AN OFFER: the chat still answers; nothing is started or handed off,
    and no tool is armed by it. Pure; never raises."""
    try:
        t = str(text or "")[:4000]
        if len(t.strip()) < MISSION_MIN_CHARS:
            return None
        if coding_offer(t) is not None:
            return None
        head = t.lstrip()[:120].lower()
        # A real question ("Should I research … or …?") — never a polite
        # request ("Can you research X, compare Y, then draft Z?").
        if re.match(r"(?:what|why|how|who|when|where|which|is|are|do|does|did|should|would\s+it)\b", head) and (
            "?" in t[:400]
        ):
            return None
        # A pasted payload ("Rewrite this email: …") holds the orders of the
        # person who wrote it, not the user's.
        if _MISSION_PAYLOAD.search(head):
            return None
        # Review (v1.455.0): pasted words to answer, a "how should I"
        # question, the person telling rather than asking, a coding task.
        head300 = t.lstrip()[:300]
        if _MISSION_PASTED.search(head300) or _MISSION_HOW.search(head300) or _MISSION_TELLING.search(head300):
            return None
        if _MISSION_CODE.search(t):
            return None
        listed = len(_MISSION_LIST_PART.findall(t))
        clauses = len(_MISSION_CLAUSE_PART.findall(t))
        if max(listed, clauses) < MISSION_MIN_PARTS:
            return None
        return {"href": MISSION_OFFER_HREF, "label": MISSION_OFFER_LABEL}
    except Exception:  # noqa: BLE001 — no offer beats a broken turn
        return None
