# End-to-end acceptance tests (calm UI redesign)

`e2e/calm-ui.spec.ts` runs the brief's browser acceptance tests in a real
browser against a scratch stack:

| Test | What it proves |
|---|---|
| **T1** | `/` is a chat: at most 4 sidebar items, no dashboard / tiles / module grid, the composer focused on load |
| **T2** | every surface in `lib/surfaces.ts` is reached through the command palette **and** within 2 clicks from home |
| **T3** | a fresh, empty home opens to chat with no blocking modal and the mocked model answers a message |
| 390 px | `/`, `/settings` and `/everything` never pan sideways |

`e2e/ij-harness.spec.ts` (v1.369.0, IJ harness plan Phase 6) drives Build's
IJ harness view the same way:

| Test | What it proves |
|---|---|
| Session | Build → IJ harness → New session in a scratch folder → a reply whose one step writes `RESULT.md` (the demo model's scripted step) → Undo removes the file from disk |
| Rewind (v1.370.0) | on the demo model: a second message writes `RESULT.md`; **Rewind to here** first says what goes back (the file is still there), then removes it, puts the message back in the box and drops the reply; the demo model leaves no library suggestion |
| Terminal | the session's Terminal tab opens a normal Build terminal; the left pane's Terminals group opens it in the Terminals view, focused, and IJ harness comes back to the same session |
| Account limit | the Phase 5 account routes STUBBED in the browser (`page.route`, Phase 5's own shapes): the limit card's words, Resume when ready surviving a reload, Cancel, and the daemon's resume (the page rejoins the resumed turn and the card goes) |
| 390 px | the IJ harness and Terminals views never pan sideways; (v1.373.0) the `/` and `@` lists open above the box, inside the window, and Escape closes them without sending |
| `/` and `@` (v1.373.0) | on the demo model, a folder skill picked with `/` and a file picked with `@` ride a real turn, and the question the daemon saves names both |

`e2e/chat-one-live-line.spec.ts` (v1.700.0) shows a running chat reply as
ONE line. The demo model's reply is over in a moment, so the file serves the
reply's stream itself from a loopback server (the daemon's own frames, one
stage at a time; only the stream request is sent there): "Thinking…" with
nothing to open, "Reading harbor.xlsx…" with no row listed, a press that
shows both rows and the thinking and a second that folds them, "Working for
N s · read 1 file, searched the web" while the answer flows, then the
reply's own folded line. At 1280 and 390 px, no sideways pan.
`IJ_LIVE_LINE_OUT=<folder>` writes a screenshot per stage.

`e2e/sidebar-one-column.spec.ts` (v1.767.0) measures the sidebar as ONE
column: at 1280 px the title bar's lead part ends where the sidebar ends
(within half a pixel), has the sidebar's right line and no line under it, the
app's name is in the bar once with the place after it (Chat, then Build), and
the foot has one line above it and none between the icons and the status row;
hiding the sidebar makes the lead a plain part of the bar and Show brings the
column back. At 390 px the bar is plain and nothing pans sideways.
v1.768.0: the gap under the bar's lead (12 to 20 px) and under the last row (18
to 28 px), and Chat › Code's "Archived (N)" pinned within 16 px of the foot's
line with one session listed and one archived (made through the daemon).
`IJ_ONE_COLUMN_OUT=<folder>` writes a screenshot per state.

`e2e/chat-waiting-where-you-are.spec.ts` (readiness 12B, G05) parks a chat
on its approval card (Permissions "Ask first" + the demo model's `write_file`)
with `window.Notification` recorded: the daemon's preflight allows the
`X-IJ-Viewer` header and the browser sends the stream's preflight once, not
per turn; on the chat page the card is the only notice, on another page of the
same window the bell lists it and pings once, a `/` ⇄ `/chat` remount with a
held (2.5 s) rejoin and a reload never ping, and a second window showing the
same chat keeps every bell quiet until it closes.

`e2e/memory-used-fix-fit.spec.ts` (next leaps 15-b) opens the "From memory"
box of a saved reply (a recap of three long lines, an earlier chat, a note)
at 390 × 844 and 1280 × 900: the box, a recap's "Which line is wrong?" picks
and every press and done row stay inside the box and the window; the chat
and the note are fixed through the real daemon, the recap fix is stubbed;
then the Memory page's "Not brought up again" card with Use again.
`IJ_MEMFIX_OUT=<folder>` writes a screenshot per step and the console errors.

`e2e/jarvis-browser-card-fit.spec.ts` (next leaps 07-a) opens the Jarvis
browser's card on Settings › Connections › Your browser at 390 × 844 and
1280 × 800: Off with no sites (what someone who does nothing sees), then
Read and act with two sites kept by the daemon's own route (one a long
name), then Forget's first press. No sideways pan, every part of the card
inside the window, no page or console error, and Edge is not started.
`IJ_JB_FIT_OUT=<folder>` writes the measurements and a screenshot per case.

`e2e/extension-lookup-fit.spec.ts` (next leaps 20-b) opens, at 390 × 844
and 1280 × 800: a missing request on Improvements naming two Directory
extensions (kept into the fresh database by the real `misses.keep`), the
first one's link to its Connect step, the Directory opened at a card's
Connect step (`?connect=<id>`, its key form open and in view), and the chat's
card that asks to use an extension (the daemon's own Ask-first card, with
only the frame's `use_extension` added in the browser), then "Allow for this
chat" with all six connections on. No sideways pan, every part inside the
window, every answer on the card reachable. `IJ_EXT_FIT_OUT=<folder>` writes
the measurements, a screenshot and the page's errors per case; `IJ_E2E_DB`
names the database of a daemon started on its own root.

`e2e/public-list-fit.spec.ts` (next leaps 45-b) opens the Directory at
390 × 844 and 1280 × 800, types `notes` in its search box (no request is seen
until Enter), presses Enter, and measures the line "Not here? Search all
public extensions" with what it sends, the results (a hosted one with a long
name and address; one on this PC whose description was left out and that
needs a key), Add's paste door rows and "Add selected", then the outcome with
"Sign in with Example Cooperative". The public list's answer, the paste
door's preview and its add are STUBBED in the browser; nothing reaches the
real list. No sideways pan, every part inside the window, no page error.
`IJ_45B_FIT_OUT=<folder>` writes the measurements, a screenshot per step and
the console errors.

`e2e/kept-note-fit.spec.ts` (next leaps 20-c) opens "Asked for, not in Iron
Jarvis yet" at the foot of Improvements at 390 × 844 and 1280 × 900, with
three notes kept into the fresh database by the real `misses.keep` and
`answer`: with no source folder named (the daemon's own read), Show the note
shows the daemon's own note on the card (measured), Copy for the makers then
puts exactly the text shown on the clipboard, and a note whose every way
names someone shows the refusal in the daemon's sentence and no Copy; with a source
folder named (each note's Build it tonight added in its wire shape), Build
it tonight says what it does, a note with nothing to send is blocked in
words, and two presses reach the scratch daemon, which refuses in its own
sentence. No sideways pan, every part of each card inside the window.
`IJ_NOTE_FIT_OUT=<folder>` writes the measurements, a screenshot and the
page's errors per case.

`e2e/day-story-fit.spec.ts` (next leaps 40-c) opens Activity › Your day ›
As it happened at 390 × 844 and 1280 × 900, with a day written into the
fresh database (two chats, one Local only, a schedule's run, a run that
needs you with a file change and two messages sent in a row, a reply's own
message sent, a report, a workflow's end, a run still going), read through
the daemon's own `GET /changes/day?story=1`:
every entry in time order, the chat's entry linked to its chat, each change
naming its chat or run beside its time, linked (a reply's change to its own
chat), each message sent at its own time naming its chat or run (the run's
two in a row as one span), each entry's words, the change row and the By place / As it happened
switch inside the window with no sideways pan, then By place shows 40-a's view and its address,
with no page error or React warning. `IJ_DAY_STORY_OUT=<folder>` writes the
measurements, a screenshot and the console per case.

`e2e/send-files-fit.spec.ts` (next leaps 10-c) opens "Send its files to
my phone" at 390 × 844 and 1440 × 900: on Schedules the add form (ticked,
then set to Don't notify: cleared, greyed and why), the row and Edit of a
task schedule that sends its files, and Edit of one set to Don't notify; on
Rules the row, the add form and Edit of a rule that runs an agent (all made
through the scratch daemon's own routes; nothing is sent). No sideways pan,
the box, its words and the row line inside the window.
`IJ_SEND_FILES_FIT_OUT=<folder>` writes the measurements and a screenshot
per case.

`e2e/other-computers-code-fit.spec.ts` (next leaps 12-c) opens Settings ›
Connections › Your other computers at 390 × 844 and 1280 × 800 with one
paired computer opened to its switches, "Start coding work here" on and two
folders, one a long Windows path with spaces (only `GET /peers` and the
card's `POST /peers/check` are stubbed, in the browser; nothing is pressed
that writes). No sideways pan, the folder list, each Remove, the box and Add
inside the window, and the page threw nothing. `IJ_PEER_CODE_FIT_OUT=<folder>`
writes the measurements, a screenshot per size and the console errors.

`e2e/sealed-room-bwrap-fit.spec.ts` (29-c) opens, at 390 × 844 and
1280 × 800, Settings › Night shift and a sealed session's Session tab with
the room bubblewrap makes (only `GET /build/night/room` and the session's
`GET /build/sessions/{id}/programs` are stubbed, in the browser, with the
daemon's own shapes): "Sealed room: ready (bubblewrap)", its note, a folder
that said no with "Use the sealed room", one that said yes, what the room
holds and that it has no page door. No sideways pan, every line inside the
window or the pane. `IJ_29C_FIT_OUT=<folder>` writes a screenshot per case.

`e2e/ready-to-rehearse-fit.spec.ts` (leap 06-c) opens "Ready to rehearse"
at 390 × 844 and 1440 × 900: the card under a reply that made a rule in
chat (a saved chat stubbed with the daemon's card), and the row line on
Rules, Schedules and Autonomy (a rule, a task schedule and a goal made
through the daemon's own routes, their list passed through with only the
row's `rehearse` set). No sideways pan; the card, the line and every press
inside the window. `IJ_REHEARSE_FIT_OUT=<folder>` writes the measurements
and a screenshot per case.

`e2e/coding-record-nightly-fit.spec.ts` (next leaps 28-c) opens This
folder's record from Chat › Code's model menu at 1280 × 800 and 390 × 844,
with the folder's real work and six nightly test rows seeded into the fresh
database through the daemon's own code (`scoreboard.note`, `replay.claim`,
`replay.finish`; only `/models` is stubbed): the model's "Nightly test:
passed 4 of 6" line and the switch "Test models on this folder's past changes
at night" inside the panel and the window, then the switch pressed (the real
`POST /build/scoreboard/nightly`), Undo inside the panel, and Undo pressed
(the real `POST /undo/{id}`), the daemon's own answer read after each. No
sideways pan; no model is asked anything and no nightly test runs.
`IJ_NIGHTLY_SHOTS=<folder>` writes a screenshot per case.

`e2e/model-menu-fit.spec.ts` (the model menu fits the window, 2026-10-24) opens
the composer's model menu with a `/models` answer as tall as the user's (15
providers, stubbed in the browser) from a new chat, a chat with messages and
the IJ harness (an empty session and one with a reply), at 1406 × 857,
1280 × 720, 1024 × 640 and 390 × 844: the menu's box is inside the window, the
browser hits it at its top and bottom edges (no parent clips it), the filter
box is on screen and takes the focus, the last row is reachable, nothing pans
sideways, and (the chat) a long provider's side panel fits too — on a phone
under its row, inside what the list shows. Every check is soft, so one run
reports every case; `IJ_MENU_FIT_OUT=<folder>` also writes each case's
measurements (JSON) and a screenshot. Its review cases (1406 × 857): the menu
follows its chip when the demo strip goes away, an open provider panel
follows the menu when the composer moves, an ancestor with a `transform` /
`backdrop-filter` cannot move the menu (the portal), the app's palette covers
an open menu, and the IJ harness's Ctrl+K from a row of the menu stays in it.

`e2e/composer-one-row-v1400.spec.ts` (v1.400.0, the composer's toolbar is
one row whatever model is picked) stubs `/models` with a short-named model,
the user's "Qwen3.8-27B (RTX)" with reasoning levels, two longer names and one
of 50 characters, and measures the toolbar of a new chat, a saved chat and the
IJ harness (one Build session per model) at 2000 × 1103, 1406 × 857,
1280 × 720, 1024 × 640 and 390 × 844: never a sideways pan, every control
inside the card and none over another; from a 640 px composer up, one
vertical centre, Send right-most and at least six characters of the model's
name, and once the toolbar has given anything up, no gap wider than about one
chip between its two groups. Its other cases: the user's own case on a light
theme (at 2000 × 1103 the WHOLE name "Qwen3.8-27B (RTX)" with only Web's word
given up; at 1024 × 640 the permission level and "Local" keep their words),
typing measuring nothing and leaving the row still, every toolbar menu opening
in place inside the window while the chips are compacted, the ORDER (the chips
give up their words one at a time — Web, Auto tools, "Local only" to "Local" —
and only then the model's name truncates, then the permission level), a short
name picked after a long one getting its own width back, the hysteresis (a few
pixels of jitter never flickers the chips' words), the user's case at 125 % and
150 % zoom, the IJ harness chip naming an Iron-Proxy account, and typing in
the IJ harness's box measuring nothing either.
`IJ_ROW_OUT=<folder>` writes each case's measurements and a screenshot.

`e2e/start-box-v1437.spec.ts` (v1.437.0, Chat › Code's new-session box
carries the session composer's own row) stubs `/models` (a Claude Code model
with reasoning levels, a local one with levels, one of 50 characters) and
`/build/accounts` (two Claude Code accounts), opens `/chat?view=code` and
measures the start box's toolbar — the permission chip, Try on, Team, the
effort chip, the model chip naming the account a model was picked under, and
Send — at 1440 × 900, 1280 × 720, 1024 × 640 and 390 × 844: never a sideways
pan, every control inside the card and none over another; from a 640 px card
up, one vertical centre and Send right-most. Try on with no folder says why
when pressed, inside the window.

`e2e/model-team-fit.spec.ts` (v1.394.0 review) opens Settings › Model team
with GET /team, /build/accounts and /team/starter stubbed to members and
accounts with long names, at 390 × 844 and 1280 × 720: every part of a
member's row (model, role boxes, account picker) and of a starter row sits
inside its own box and the page never pans sideways; the role boxes and the
account picker are reached with Tab alone.

`e2e/try-on-grouped-v1400-7.spec.ts` (v1.400.7) opens a coding session's
"Try on…" list with `/models` stubbed to the user's catalog (Claude Code and a
keyless Anthropic, Codex and a keyless OpenAI, the gateway reached as its
config slot and its fleet node with 30 names sent on to the cloud, the RTX
box), at 1280 × 720 and 390 × 844: one row per provider, local first, each
marked where it runs and no checkbox until one is opened; a provider's pop-out
is drawn where it sits (beside the list on the right on a wide window, under
its row on a phone), every model says local or cloud and the last of 32 is
reached by scrolling; a model is ticked from the keyboard; Escape closes the
pop-out, then the list; and the next message's `try_on` (caught in the
browser) carries the catalog pairs. `IJ_TRYON_OUT=<folder>` writes a
screenshot of each step.

`e2e/tonight-try-on-v1400-8.spec.ts` (v1.400.8) does the same for Coding
sessions › Tonight's "Try it on several models", at 1280 × 800 and
390 × 844, with the same stubbed catalog: one row per provider, a provider
opened IN PLACE under its row inside the form (never fixed to the window),
the last of 32 models reached by scrolling the list, a model ticked from the
keyboard, Escape closing the provider and leaving the form, Enter in the find
box sending nothing, no sideways pan, and the task's `try_on` (caught in the
browser) carrying the catalog pairs.

`e2e/plan-row-effort-pane-icons.spec.ts` (v1.401.2) opens a coding session on
Claude Code's plan default with `/models` stubbed to the real daemon's Claude
rows (the plan row has no label; the live picker marks Opus 5.5 as the CLI's
default and lists Extra for it), at 1280 × 800, 1600 × 900 and 390 × 844, each
on a session of its own: the model chip says "Opus 5.5" and the menu lists it
once with no "Your Claude plan"; the effort list is Low, Medium, High, Extra
and picking Extra saves `"reasoning":"xhigh"`; the six pane tabs show no word
at rest, still none just after the pointer arrives, the word after the pause,
inside the window and every clipping ancestor, gone when the pointer leaves,
and on the tab an arrow key focuses; the page never pans sideways.
`IJ_PANE_ICONS_OUT=<folder>` writes a screenshot of each step.

`e2e/build-code-working-sign.spec.ts` (Build › Code's "working" sign) stubs
the Code view's routes and checks the small ring above the message box at
1900 × 1000, 1280 × 800 and 390 × 844, on the default dark theme and on
Daylight: helpers at work show in the ring and a finished one is counted; the
ring rests 8 px under the last line of the conversation (never on it), inside
the window, with no sideways pan; the light is only ever seen at its step
places (it hops, it does not glide); when the helpers end, the message box,
the last line and the conversation's height are exactly where they were; a
reader who scrolled up still sees it 8 px above the message box with a pill
behind it; with "reduce motion" on nothing is animated; and it takes its
colours from the variables a theme the user made sets.
`IJ_SIGN_OUT=<folder>` writes a screenshot and a close-up of each case.
`IJ_SIGN_MEASURE=1` also runs a measurement (about four minutes): the
browser's own count of processor time with the ring standing still, as it
ships, and turning smoothly for contrast.

`e2e/in-front-deck-fit.spec.ts` (next leaps 32-c) opens the chat's In front
line naming a deck open in PowerPoint at 390 × 844 and 1440 × 900. No
PowerPoint runs and none is asked for: the scratch daemon's own /health is
passed through with `powerpoint_open` set in the browser, and GET
/office/live/now is answered in the browser with an 87-character deck name.
Off and on ("Working with PowerPoint: slide 3 of …") and back after Stop, the
name truncates inside the line, the line and every press stay inside the
window and nothing pans sideways; with the desktop app's bridge stood in for,
the press reads "Open beside PowerPoint" (just "Open beside" while Word is
named too) and asks for that program. `IJ_DECK_FIT_LOG=1` prints the
measurements. Start the scratch daemon with `IRONJARVIS_OFFICE_LIVE=off` and
`IRONJARVIS_OFFICE_SEEN=0`, so it never looks at the Office on the PC.

Run from `dashboard/`:

```bash
pnpm e2e                                   # or: npx playwright test
IJ_E2E_SHOTS=../docs/redesign/screens/after pnpm e2e   # also write the evidence screenshots
npx playwright test e2e/ij-harness.spec.ts             # just the IJ harness view
```

Playwright starts both servers itself:

- a daemon on **8807** with a FRESH home (`e2e/.home`, wiped each run by
  `e2e/fresh-home.mjs`) — its default model is the offline mock;
- a Next dev server on **8808**, building into `.next-e2e` (so it never
  collides with an everyday dev server's `.next`).

`IJ_E2E_DAEMON_PORT` / `IJ_E2E_WEB_PORT` move both (a second run beside one
already holding 8807/8808); the specs that call the daemon read the same
variable.

It never touches the live app (8787/8788). It uses the Edge installed on
this PC (`channel: "msedge"`, no browser download); set `IJ_E2E_CHANNEL`
to use another installed channel.

`e2e/phone-door.spec.ts` (next leaps 11-a) stands a real browser in for a
paired phone at 375 × 812. It starts a daemon of its own
(`e2e/phone-door-daemon.py`: its own root under `e2e/.home-phone`, ports
`IJ_E2E_PHONE_DAEMON_PORT` / `IJ_E2E_PHONE_PORT`, default 8817 / 8819, its
own made-up token, no provider keys), in which loopback stands in for
Tailscale and the phone's door listens on 127.0.0.1 only. The browser reaches
the door by a Tailscale-shaped name mapped to 127.0.0.1. The PC turns phone
access on and shows a code; the phone pairs through the door's real `/pair`
form (the browser sends its own Origin), lands on the real chat with no
sideways pan, sends a message the demo model answers through the door, makes
no request to the daemon's own port and sends no token; then the PC switches
it off, the next request is refused and the door's page says why.

`e2e/palette-do-it-fit.spec.ts` (next leaps 38-b) opens Ctrl K › Do it here
on Schedules at 390 × 844 and 1440 × 900. The real scratch daemon says
whether the words read as a change and keeps the day's From search chat.
Only the press's stream is served from a loopback server: first a question
card, held open, then the reply with its change card. Nothing is answered or
undone. At each size the card is inside the box and the window, a click
outside and an early Esc leave the question card on screen, the change card
and its Undo fit, and the page never pans sideways.
`IJ_PALETTE_DO_OUT=<folder>` writes the measurements and a screenshot per
stage.

`e2e/reply-pictures-fit.spec.ts` (next leaps 27-c) opens, at 390 × 844 and
1280 × 800: a Build › Code reply's before and after pictures of the
folder's page (one above the other on a phone, side by side on a wide
screen), Show me under the newest reply only and, pressed, its after
picture with the one-time offer; then Last night's picture of a night task
(at most 320 px wide on a wide screen), a sealed task's "No picture:" note,
and the picture opened full screen (Escape closes it and leaves the page
where it was). The Code view's routes, the night's summary (the contract
fixture) and the kept pictures are stubbed; nothing starts a coding tool or
a page. No sideways pan, every part inside the window.
`IJ_27C_FIT_OUT=<folder>` writes the measurements and a screenshot per case.

`e2e/hold-and-wake-lines-fit.spec.ts` (next leaps 37-c) opens, at 390 × 844
and 1280 × 800: Settings › System › Desktop app with Hold to talk's line
(on and started, and the longest one, a Linux Wayland desktop where pressing
twice is how the key works) under the talk key's line; then Settings ›
Models › Voice with the "Hey Jarvis" line listening with its processor
share, not available on this system (Linux) and stopped after three
failures. The desktop bridge and `/voice/wake/status` are stubbed; nothing
listens and no keyboard is watched. No sideways pan, each line inside the
window, its words the state's own. `IJ_VOICE_FIT_OUT=<folder>` writes the
measurements and a screenshot per case.

`e2e/app-workflow-fit.spec.ts` (next leaps 44-b) opens, at 390 × 844 and
1280 × 800: the Workflows page's run history, where a run Claude desktop
started reads "From Claude desktop" under its long name (a person's run says
nothing there), then the bell's card for Claude desktop asking to run a saved
workflow: who asks, the sentence with the saved name, how long the app waits,
Allow once, Deny, "Stop requests from Claude desktop" and "Open Workflows".
The pending asks and the run history are stubbed; nothing connects a real
app, nothing runs and nothing is pressed. No sideways pan, every part inside
the window. `IJ_44B_FIT_OUT=<folder>` writes the measurements and a
screenshot per case.

`e2e/app-links-fit.spec.ts` (next leaps 44-c) opens, at 390 × 844 and
1280 × 800, the Memory page's "Your work, by folder" with one folder open: a
task Claude desktop handed Jarvis reads "From Claude desktop, in the chat
“…”" (a link to the chat's row) and that chat reads "Handed to Jarvis: “…”"
(a link to the task), both with long titles. The folder list and its pieces
are stubbed; nothing connects a real app and nothing runs. No sideways pan,
both lines and both links inside the window (break: the line kept on one
line, 1 failed at 390). `IJ_44C_FIT_OUT=<folder>` writes the measurements
and a screenshot per size.

`e2e/sheet-chart-canvas-fit.spec.ts` (next leaps 34-c) opens workbooks and a
chart file made for the run (in a folder of their own under the system's
temporary folder, removed after) on the canvas beside the chat, at 390 × 844
with touch and at 1280 × 800, against the scratch daemon's REAL routes: a
range selected by press and drag, a cell typed into (two taps on the phone, a
double-click on the wide screen) and saved as version 2, a save refused
because the workbook changed on disk meanwhile (Copy what you typed), a
workbook holding a chart and one too big to change on the canvas (one line
each, no typing), then the chart and Select this chart. No sideways pan,
every line and press inside the window, no error thrown on the page.
`IJ_34C_FIT_OUT=<folder>` writes the measurements, a screenshot per step and
the page's console errors.

`e2e/canvas-typing-fit.spec.ts` (next leaps 34-b) opens a Word document made
for the run (in a folder of its own under the system's temporary folder,
removed after) on the canvas beside the chat, at 390 × 844 with touch and at
1280 × 800, against the scratch daemon's REAL document routes: typing into a
paragraph (two taps on the phone, a double-click on the wide screen) and into
a table cell, saved with Enter; the Versions list (who made each, its words
with no part's id, Compare, Restore this version); Compare's +1 −1 and Back
to the canvas; then Restore this version of the first. No sideways pan, every
row, press and compared line inside the window, no error thrown on the page.
In Edge's touch emulation a double tap also sends a double-click, so the
phone case does not prove the two-tap detector (the vitest does).
`IJ_34B_FIT_OUT=<folder>` writes the measurements, a screenshot per step and
the console's errors.

`e2e/desktop-task-fit.spec.ts` (next leaps 35-c) opens, at 390 × 844 and
1440 × 900, the Schedules row of a schedule that runs the recorded task
"Weekly note" in Notepad: what it runs, its typing step with the text it
types every time, its last run's long "Needs you" words with **Picture**,
**Allow** and **Check it**, then Allow's first press; after Allow's second
press, the row once allowed; then Settings › Programs' "May run with nobody
there" with **Turn off**, and its first press. The program's answers, the
saved task and one earlier run are written through the daemon's own code by
`e2e/desktop-task-seed.py` into the scratch home (a made-up program path,
never a real program or window); the schedule through its own route. Check it
is never pressed (it would list this PC's windows). No sideways pan, every
part of the row and of the program's line inside the window, no page or
console error but `next dev`'s hydration note for the Settings header.
`IJ_DT_FIT_OUT=<folder>` writes the measurements and a screenshot per case.

`e2e/emergency-stop-others-fit.spec.ts` (H-33) opens, at 390 × 844 and
1280 × 800, Emergency stop's line for each of your other computers that holds
coding work this computer sent: under the banner on the Autonomy page, and in
the strip across every other page (Settings). The scratch daemon's own GET
/autonomy is passed through with Emergency stop on and four lines in the
daemon's own words (stopped; partly stopped, partly not asked and not
answered, from a computer with a long name; could not be reached; still
asking). Nothing is turned on in the scratch daemon and no other computer is
asked. No sideways pan, every line and the strip's Turn off inside the
window. `IJ_H33_FIT_OUT=<folder>` writes the measurements and a screenshot
per case.

`e2e/recording-later-fit.spec.ts` (next leaps 33-c) opens, at 390 × 844 and
1280 × 800, the three places 33-c draws something: Model servers › Models'
card **Speech model for recordings** (not here, from the scratch daemon's own
answer; downloading and here, stubbed), a recording's card carrying the
once-only offer of the large speech model, and a later chat's reply whose
meeting times are presses (pressed once: the recording's record is stubbed).
Nothing is downloaded, heard or sent to a model. No sideways pan, every line
and press inside the window. `IJ_33C_FIT_OUT=<folder>` writes the
measurements and a screenshot per case.
