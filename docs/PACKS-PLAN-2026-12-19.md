# Plug-in plan: add any app, repo or artifact to Iron Jarvis as a plug-in

Written 2026-12-19 against master v1.769.0. Fourth shape, updated 2026-12-20
against origin/master v1.775.0 after the owner's feedback to add a Popular
plug-ins discovery section directly below the installed list on `/plugins`,
and to reconcile changes that landed in v1.775.0. It replaces the pasted
brief "a unified, composable plugin architecture". Small releases, one at a
time, each with one number that says it is done. Each needs your yes.

## What you asked for, in your words

> "What I want is for users to have the ability to plug in other projects
> they want to utilize within IJ. [...] I want it to be simple and easy for
> the user while maintaining the security they want."

> "You've focused too much on the memory and not the overall idea of adding
> other apps, repo or artifacts as plugins."

## The idea, in one paragraph

**Anything you point at can become a plug-in.** You say "plug in" and give
Jarvis an address, a file or folder, or the name of an app. Jarvis reads it,
works out what it is and what it could do for you inside Jarvis, and shows
one card in plain words. After your yes it is **one plug-in**: one row, one
switch, one Remove, usable from chat. You never have to know whether it is
wired as tools, a skill, a memory or a screen. That is Jarvis's job.

## Where it lives (the owner's decision, 2026-12-19)

> "I'd make the plugins door part of the left pane at the top below
> everything with the appropriate logo next to it. This will allow the user
> to toggle on or off plugins they added based on the need and project."

So **Plug-ins is a row in the left pane, under Everything, with a plug icon
beside its name.** The left pane's rows become Chat, Build, Everything,
Plug-ins. Opening it shows:

1. **Your plug-ins** — every plug-in you added, each with one switch (for the
   project or folder you are in) and the box that adds a new one from any
   address, file, folder or name.
2. **Popular plug-ins** (the owner's addition, 2026-12-20) — directly below
   your installed list, a compact two-column discovery grid with a **Show all
   →** link (reaching the full Directory and public list search) and a quick
   way to view **Practice & Accounting** apps too. Each row shows a crisp
   local brand logo (`BrandGlyph`), name, an honest verified/pinned badge
   (only where real provenance exists), a one-line summary, a metadata line
   in Iron Jarvis's own vocabulary (`Connection · By Google`,
   `Hosted extension · By Notion`, `Extension · By GitHub`,
   `Built in · Iron Jarvis` — never the retired words "connector" or
   "integration"), and a **`+`** quick-add press that opens the connect or
   sign-in card right on `/plugins` without bouncing the user into Settings.

**The switch follows the work.** Each plug-in is on or off for the project
or folder you are in, so a plug-in you need for one job is not in the way
of another. One more choice on the row says "on everywhere".

This replaces two things the plan said before: "no new sidebar item", and
"one box on the Connections page". It also moves "on only in the folders you
name" from the last release into the first one a user sees.

It runs against the rule the left pane follows today (three rows; Projects
and Settings were moved out of that column to icons at its foot in v1.766.0
and v1.770.0). The owner's decision is the newer one; P1 changes that rule,
its tests and the Help page that names "the three places".

## What you can plug in

| You point at | For example | What Jarvis works out |
|---|---|---|
| **An app** | An online service you sign in to; a service that has a programming interface but is in no list; a program installed on this PC; another AI tool | The safest way in that exists for it: its listed sign-in, its interface, its own window, or its command line |
| **A repo** | A GitHub project, or a project folder on this PC | What kind of project it is, how it starts, and which few things in it are worth having |
| **An artifact** | A finished thing somebody made: a mini app or page, a script, a spreadsheet template, a skill or a workflow file, something a Jarvis agent built and kept | Whether it is know-how, a tool to run, or a screen to open |

## What a plug-in can give Jarvis

A plug-in is any mix of these four. The card lists the ones that apply.

| It gives | Meaning | How it is held underneath |
|---|---|---|
| **Things Jarvis can do** | New actions in chat and in agents' work | An extension (a program run apart), a web service, a signed-in connection, or a program on this PC Jarvis may use |
| **Know-how** | Instructions Jarvis follows for a kind of job | A skill, a workflow, an agent |
| **Knowledge** | Something Jarvis can look things up in | A memory base |
| **A screen** | A mini app or page you open inside Jarvis | A sealed frame (new: see P5) |

So "my customer memory" is not its own feature. It is a plug-in that gives
knowledge. A GitHub project that does one job is a plug-in that gives things
Jarvis can do. A mini app somebody built is a plug-in that gives a screen.

## Where this stands today

Updated against `origin/master` (v1.775.0) on 2026-12-20. Every piece below
exists; what is missing is bringing discovery onto `/plugins` and putting the
one add door and project switches in front of them.

| You point at | Today | What is missing |
|---|---|---|
| An online app in the Directory (`connectors/catalog.py`) | Works, from Settings › Connections › Apps & tools (`CATALOG` + 6 Practice & Accounting apps added in v1.775.0: QuickBooks Online, Xero, TaxDome, Karbon, ShareFile, DocuSign) plus `HOSTED` sign-in extensions (Notion, Linear, Sentry with verified check dates) | Surfacing a **Popular plug-ins** two-column grid directly below your installed list on `/plugins`, adding `maker`/`popular` metadata, expanding local brand SVGs in `BrandGlyph.tsx` (only 12 exist today), and adding missing popular apps (Google Calendar, Google Sheets, Google Docs, Canva, Atlassian, Figma) |
| An extension on the official public MCP registry (`connectors/public_list.py`) | Already searches `registry.modelcontextprotocol.io` with prompt-guard filtering and strict launch checks, behind Settings › Connections › Apps & tools | Reaching it directly from `/plugins` via **Show all →** (and from P1c/P1d's box) |
| An app with a programming interface, in no list | A web service can be added by hand, field by field (`integrations/hookups.py`) | Jarvis reading the app's own description of its interface and proposing the few calls worth having |
| A program on this PC | Jarvis can read and use its windows after you allow that program once (`desktop/programs.py`) | Nothing ties it to "plug in"; a command-line program cannot be added without hand work |
| A GitHub project that is an extension | Works if you know its start command (`mcp/pack_door.py`) | Jarvis working the command out from the project |
| A GitHub project that is anything else | Only skill text is read from GitHub; nothing is ever run (`skills/github_import.py`) | Everything |
| A script a Jarvis agent built | Kept, and chat can already find and re-run it (`codelab/`: `code_search`, `code_run`) | One from outside cannot come in |
| A mini app or page from outside | The sealed frame exists: the animated backgrounds are outside pages shown shut off from the app and the network (`BackgroundLayer.tsx`) | A frame you can click in, and a way for the page to ask Jarvis for something |
| "What have I plugged in?" | Shipped in P1a (v1.772.0): `/plugins` row in the left pane + `plugin_list` in chat | Per-project switching (P1b), Popular plug-ins below the list (P1a.5), and the one add box (P1c/P1d) |

## How it stays safe (holds from the first release)

1. **Looking never runs anything.** Jarvis reads files at one exact version.
   Nothing from the thing you pointed at runs before your yes.
2. **What you approved is what runs.** It is pinned to what the card showed.
   A newer version is a new card that says what changed.
3. **It never runs inside Iron Jarvis.** A program is its own process with a
   time limit. A screen is a sealed frame. Neither can crash the app, read
   your sign-in to it, or reach another chat.
4. **It starts as closed as it can work.** No keys. Only the folder you
   give it. The network only if the card said so, and only to the places it
   named. A plug-in that must use a program on this PC cannot be shut in;
   the card says so, in those words, before you decide.
5. **It can never give itself permission.** What it adds starts where any
   new tool starts: asked for, and anything that changes something is held
   back until you say yes.
6. **Its words are data.** Text that says "ignore your rules" changes
   nothing. It is scanned before a model sees it.
7. **A key is typed on the secure card** and kept in the vault. A plug-in
   that keeps its own logins may, if Jarvis never sees them; the card names
   who holds them.
8. **Local only is kept.** A plug-in that sends data off the PC is refused,
   by name, in Local only work.
9. **Off and gone are one press each.** Off keeps it and runs nothing.
   Remove takes every part of it away together, with Undo.

## The releases, in order

| Release | What you get | Done when | Keeping it calm |
|---|---|---|---|
| **P0. Groundwork** (v1.771.0) | Nothing on screen. One written format for "a plug-in and its parts", and one read that lists everything added to this Jarvis. | Checked on the installed app's real data and inside the packaged program. | No surface. |
| **P1. The one door** (five small releases, P1a, P1a.5, P1b to P1d: see "P1, ready to build") | A **Plug-ins** row in the left pane, under Everything, with a plug icon. It lists what you added, each with a switch for the project or folder you are in, shows a **Popular plug-ins** two-column discovery grid directly below it (with `+` quick-add and **Show all →**), and has the box that adds any new one. "Plug in ..." in chat does the same. The box takes an address, a file, a folder or an app's name. Jarvis says what it is and sets it up through whichever way already exists. What it cannot do yet, it says by name: "This is a command-line program. I cannot plug those in yet." Every plug-in is one row with one switch and one Remove. "What have I plugged in?" works in chat. | Thirty fresh requests across apps, repos and artifacts, none used for tuning: at least 27 named for what they are, none set up as the wrong thing, none run before the yes. Popular plug-ins connect in place via `+` with bundled local icons and zero vocabulary violations. Remove takes every part away and Undo puts every part back. A plug-in switched off for a folder: none of its tools reach a model in that folder's chats, runs, schedules or night work, and all of them do in a folder where it is on. | One new row and one new page, by the owner's decision. Popular plug-ins below the installed list reuses the existing Directory and connect card. Nothing else new. |
| **P2. Any repo that is an extension** | Jarvis works out from the project how it starts, what it brings and what it needs. The card names the exact program and version, how many other packages it installs, and what it can reach. It runs shut in where it can: only the folder you choose, no network unless the card said so. One that must use a program on this PC is marked This PC, and the card says it is not shut in. | Ten real public projects never used for tuning: right program and tools for at least eight, and "I could not work out how to start this" for the rest. A project whose install step writes a marker file: no marker before your yes. A plug-in told to read a file outside its folder is stopped. Every package it installs matches the fingerprint taken when you said yes. | Same card. |
| **P3. Any repo or script that is not an extension** | A command-line program or a script. Jarvis proposes the few commands worth having ("count pages", "convert to CSV"), sets the project up shut off from the PC, tries each on a practice copy, and shows the card with what the tries did. | Ten real projects never used for tuning: a working tool for at least six. Nothing from the project runs outside the sealed room, before or after your yes. No sealed room on this PC: refused, with the reason. | Same card. |
| **P4. Any app with a programming interface** | Give the app's address. Jarvis reads the app's own description of its interface, proposes the few calls worth having, and starts with the ones that only read. | Ten real services never used for tuning: a call that works for at least seven. A call that changes something on the service is held back until you allow it. The key is asked for on the secure card only. | Same card. |
| **P5. An artifact with a screen** | A mini app or page opens inside Jarvis, in a sealed frame. A saved page cannot see Jarvis, your sign-in, your files or the network. A plug-in's own page may reach that plug-in's address and nothing else. To do anything it asks Jarvis, and that ask goes through the same gate as any tool. | A page that tries to read the app's sign-in, call the daemon, open a site or leave its frame: each stopped, and each named in a test. A page that needs nothing works with no question asked. | Opens where a preview opens today. No new sidebar item. |
| **P6. You choose how far it reaches** | Each plug-in shows one of three levels, and you can change it: **Sealed**, **This PC**, **May reach** the places the card named. It starts at the most closed level that works. | A Sealed plug-in that tries the network or a file outside its folder is stopped, and the chat is told by name. Widening is always a card. | One line on the row. |
| **P7. A newer version, and the one before** | "A newer version of X exists: 3 files changed." Yes updates. "Put back the version before" works. | Update, then put back: what runs is byte for byte the earlier one. Jarvis never updates by itself. | One notice per plug-in, with "stop this kind". |
| **P8. Hand a plug-in on** | "Make a plug-in of my month-end setup": several skills, a workflow and a tool leave as one folder you can keep, give away, or send to your paired computer, where it arrives as a card. | No key, no client's name and no path from this PC is in the folder: a test plants each and finds none. | One line in chat with the folder. |
| **P9. Jarvis suggests what to plug in** | When you ask twice for something Jarvis cannot do, the night review may find something that does it, read it, try it shut in, and leave one suggestion in Improvements with what it would be allowed to touch. | Fifteen real gaps never used for tuning: a working suggestion for at least nine, none asking for more reach than the gap needs. A suggestion never adds itself. | Capped per night like the others. |
| **P10. Housekeeping** | A plug-in that keeps failing is set aside with one notice. After an app update each one is checked again. | Five failures in a row switch it off once; the chat that hit it is told by name. One an update broke is off and named, never deleted. | One notice a day at most. |

## P1, ready to build

P1 is too large for one release, so it is five. Each one is complete by
itself, changes something you can see, and can be the last thing built for
a while with nothing left half done. Each needs its own yes.

| Release | What you notice, doing nothing differently | Done when |
|---|---|---|
| **P1a. The row and the page** *(shipped v1.772.0)* | A **Plug-ins** row under Everything, with a plug icon. Its page lists what you already added from outside: your extensions, web services, memory bases and programs on this PC, each with the switch it has today, and one quiet line for skills that came from elsewhere. "What have I plugged in?" works in chat. | The page and the chat answer list the same things the app's own pages list, on the installed app's real data. The row is one click from home. |
| **P1a.5. Popular plug-ins below the list** | Directly below your installed plug-ins on `/plugins`, a clean two-column **Popular plug-ins** section with **Show all →** (and a quick switch to **Practice & Accounting**). Each item shows a crisp offline-bundled brand logo, name + honest verified/pinned badge (only when backed by `HOSTED.checked`, `provenance="integration"`, or `locked`), one-line summary, `Kind · By <Maker>` in Iron Jarvis words (`Connection`, `Hosted extension`, `Extension`, `Built in`), and a **`+`** button (or quiet `Added` state) that opens the connect/sign-in card right on `/plugins` without leaving the page. | Every Popular row uses a local bundled SVG icon (no CDN requests) and real catalog metadata (`maker`, provenance). `vocabulary.test.ts` stays green (no "connector" or "integration" on screen). Pressing `+` connects through the existing door and refreshes the installed list above without navigating away; **Show all →** reaches the full Directory and public registry search. Missing popular apps (Google Calendar, Google Sheets, Google Docs, Canva, Atlassian, Figma) are added where an official OAuth or hosted MCP path is verified. |
| **P1b. On or off by project** | Each row's switch is for the project or folder you are in; a small menu on the page picks which one. "On everywhere" stays the starting point, so nothing changes until you switch something. From chat: "turn X off for this project". For kinds without a per-project switch yet (memory bases and programs on this PC), the row says plainly whether it is scoped per project or applies everywhere — never a silent mismatch. | Off for one folder: none of its tools are offered to a model, and a call to one is refused and recorded, in that folder's chats, agent runs, coding sessions, schedules and night work. On in another folder: all of them work. Proven through the tool gate itself. Memory bases and PC programs either honor the same project scope or state their global scope explicitly on the row. |
| **P1c. The box that reads** | The box on the page, and "plug in ..." in chat, take an address, a file, a folder or an app's name. Jarvis says what it is and what it would give, on one card. Nothing is set up or run yet; the card says so. | Thirty fresh requests across apps, repos and artifacts, none used for tuning: at least 27 named for what they are, none run, none fetched beyond reading. |
| **P1d. The box that adds** | The card's yes sets the thing up through the way that already exists (an app in the Directory, an extension whose start is known, a program on this PC, a skill or workflow file). It becomes one row. Remove takes every part away, and Undo puts every part back. What cannot be added yet is refused by name. | None of the thirty set up as the wrong thing. All parts or none. Remove then Undo: every part is back, byte for byte (`kits/lifecycle.py`'s `remove_kit` fixed to move-for-Undo rather than `shutil.rmtree`). |

**What each one touches** (for whoever builds it):

- **P1a.** *(Shipped v1.772.0 — see "P1a: where it stands" below.)*
- **P1a.5.** Backend: add `maker: str = ""` and `popular: bool = False` (plus
  optional `popular_rank: int`) to `Connector` in `connectors/catalog.py`,
  expose them plus real verification provenance (`verified`, `verified_note`
  derived from `HOSTED.checked`, `provenance="integration"`, or `locked`) in
  `GET /connectors` (and include `HOSTED` sign-in entries cleanly so Notion,
  Linear, Sentry, etc. show one-click sign-in). Expand `BrandGlyph.tsx` with
  bundled local Simple Icons SVGs for every popular & Practice & Accounting
  connector (Slack, Microsoft 365, OneDrive, Linear, QuickBooks Online, Xero,
  TaxDome, Karbon, ShareFile, DocuSign, plus any newly verified popular apps
  such as Google Calendar, Google Sheets, Google Docs, Canva, Atlassian,
  Figma). Dashboard: new `components/plugins/PopularPlugins.tsx` mounted
  below `PluginsList` on `app/plugins/page.tsx`, reusing the existing connect
  / `AppSignIn` / OAuth / API-key card inline or in a drawer so `+` never
  bounces the user to Settings, and **Show all →** opens the full Directory +
  `PublicList` search. Strictly follow `VOCABULARY.md` (`Connection`,
  `Hosted extension`, `Extension`, `Built in` — never `Connector` or
  `Built-in integration`).
- **P1b.** Read first: nothing narrows tools by project today. An
  extension's switch is one flag for the whole app (`mcp/tools.pack_enabled`),
  and a tool call knows its folder (`ctx.workspace`) while sessions, chats
  and workflows carry `project_id`. So: one small table (which thing, which
  project or folder, on or off; no row means "as everywhere"), read in ONE
  place, the tool registry's gate (`tools/registry.invoke`), and in the step
  that builds a turn's tool list so the model is not offered what would be
  refused. Coding sessions are handed extensions through `hosted/`: that
  hand-off must read the same table. Settle before coding: (1) whether every
  way work starts (both chat lanes, agent runs, schedules, night work, coding
  sessions) carries its project or folder to the gate (where one does not,
  "as everywhere" applies and the page says so); (2) whether **memory bases**
  and **programs on this PC** get per-project rows in P1b or stay explicitly
  labeled *"Always searched (all projects)"* / *"PC-wide"* until a later
  slice. Note: `src/iron_jarvis/kits/lifecycle.py` (added in v1.775.0) is
  labeled "P1b" in its docstring, but it is kit install/remove storage (P1d),
  not per-project toggling.
- **P1c.** A reader with no model call for the easy cases (a GitHub address,
  a file's type, a folder's contents, a name in the Directory or `HOSTED`
  list, or a match in `connectors/public_list.py`), and one model call to
  describe the rest, with the thing's text handled as data. The card is the
  approval card the app already has. It writes a `plugin.json` (P0's format)
  and nothing else.
- **P1d.** Wire the kit store (`src/iron_jarvis/kits/lifecycle.py`, which
  landed unwired in v1.775.0) to the add/remove doors. Each part goes in
  through the door its kind has today, so that door's rules hold. **Fix
  required before wiring:** `lifecycle.remove_kit()` currently calls
  `shutil.rmtree(kit_dir)` directly; change it to move into a reversible
  trash/undo folder recorded in the undo journal so Remove is a move, never a
  delete, and Undo puts every part back byte for byte.

**How it is built, so a stop loses nothing.**

- One release at a time, in the order above. No release depends on an
  unfinished one.
- Work is committed on the branch after every step that passes its tests,
  so stopping at any point leaves a branch that still passes.
- A doer builds and a separate reviewer checks (the `ij-lane` way), on a
  model no larger than Opus; the main session only checks the result.
- Before each release starts, the session reads how much usage is left. If
  there is not room to finish that release with its review, it does not
  start it, and says so.
- Tests on this PC are only the files a release touches; the full suite
  runs on GitHub on the branch before the push.

**Nothing is waiting on the owner for P1a to P1d** except the yes for each.
C1 (downloading Node or Python) is needed for P2, not before.

## Three real things, traced (2026-12-19, reading only)

Each was read at one exact version. Nothing was installed or run.

**A repo: Microsoft's MarkItDown** (`github.com/microsoft/markitdown`,
version `3ad018d`, MIT licence, 233 files). It turns files and web pages
into plain text. It holds four packages; one is already an extension
(`markitdown-mcp`) and one is a command-line program.

- Covered by P2. Jarvis would pick the extension, start it as
  `markitdown-mcp`, and get one tool: convert an address or file to text.
- What the trace found:
  1. **It needs Python 3.10 or later.** The packaged app ships none, so on a
     plain PC this cannot work without choice C1. C1 is not optional.
  2. **It installs many other packages** (`markitdown[all]`). "Nothing runs
     before your yes" still holds, but after the yes those packages come
     from strangers too. The card must count them and each must be pinned.
     Added to P2.
  3. **Its one tool reads any file or web address it is given**, and the
     project says itself that it runs "with your user's privileges". On
     today's code an extension is its own process but is not shut in. So
     "it starts closed" was not yet true for a repo. P2 now runs a repo
     shut in from its first release, not from P6.
  4. **Jarvis already reads these file types itself.** The door should say
     "Jarvis already does this" before offering to add a second way.

**An app: Asana** (in no list today; the Directory covered 25 apps at trace
time, now 30+ including Practice & Accounting). Its published description of
its interface (`github.com/Asana/openapi`, version `b3d899a`) lists 311 calls:
140 only read, 171 change something. Sign-in is a personal key or a sign-in
page.

- Covered by P4. Jarvis would propose a handful of the 140 that only read
  ("list my tasks", "search tasks"), ask for the key on the secure card, and
  hold the 171 back until you allow them one kind at a time.
- What the trace found:
  1. **311 calls cannot all be handed to a model.** P4 must use the finder
     that large extensions already use, not add 311 tools.
  2. **The description is 3.7 MB.** A program must read it, not a model.
  3. **The sign-in page needs an app registered with Asana.** Key first.
  4. **The door should first look for an extension the app's maker already
     publishes**, and prefer it over wrapping the interface by hand.

**An artifact.** Two real places were looked at, lists only, nothing opened.
The installed app keeps 195 things agents made and no kept scripts. Pages
and documents made in Claude are private to the account that made them.

- What the trace found:
  1. **An address will not work for these.** A Claude artifact's link opens
     only for you, signed in. Jarvis cannot fetch it. It has to come in as a
     file you saved, which P1's box already takes.
  2. **A document or sheet is not a plug-in.** It is a file, and Jarvis
     opens files today. Plugging in makes sense for an artifact that DOES
     something: a mini app or a page with buttons. That is P5.
  3. **The sealed frame already exists** (the animated backgrounds), so P5
     is smaller than it looked: make the frame clickable, and add the way to
     ask Jarvis.
  4. **A page made in Claude may lean on Claude** (its storage, its
     connectors, asking Claude). In Jarvis those asks go nowhere unless
     Jarvis answers them. The card must say which ones it will not answer.

## The owner's own project, walked through (2026-12-19, reading only)

The owner picked their **QuickBooks Desktop MCP**
(`github.com/RealDealCPA-VR/Quickbooks-MCP-Desktop`, public, version
`8aea659`). A walk-through is a dry run on paper: read the real thing and
write down what would happen if it were plugged in. Nothing was installed,
started or changed, and no login or setting value was read.

**Today.** It is already in the installed app, added by hand: the full path
to one particular Node program, the full path to the project's built file,
and six settings typed one by one. It is switched off.

**Under the plan.** Point at the folder or the GitHub address. The card says:

| | |
|---|---|
| What it is | Lets Jarvis work in QuickBooks Desktop on this PC |
| Gives Jarvis | 154 things it can do; a 360-line guide for using them; 5 ready workflows; its own page for logins |
| Needs | Node 20 exactly; QuickBooks Desktop; a company file you pick; one approval inside QuickBooks per file |
| Installs | 205 packages; 3 run their own set-up step; the project builds itself |
| May reach | This PC: QuickBooks and the company files. Not shut in |
| Logins | Kept by the plug-in itself, locked to your Windows account. Jarvis never sees them |

**What it found.** This one project breaks five things the plan said.

1. **It cannot run shut in.** It drives a Windows program, and Jarvis's
   sealed room is a small Linux. "Runs shut in" cannot be the rule for every
   repo. A plug-in that must use a program on this PC gets the level **This
   PC**, and the card says in plain words that it is not shut in.
2. **It keeps its own logins.** The plan said every key goes in Jarvis's
   vault. A plug-in may keep its own, if Jarvis never sees them and the card
   says who holds them.
3. **Its screen is alive.** Its login page talks to the plug-in's own
   address on this PC. A fully sealed frame would show a dead page. P5 needs
   two kinds of screen: a saved page (sealed) and a plug-in's own page
   (allowed to reach that plug-in and nothing else).
4. **It gives three of the four things at once**: things to do, know-how and
   a screen. This is the case one card and one row were meant for, and the
   case the hand-added version loses: today only the tools arrive, not the
   guide.
5. **It does not say which of its 154 tools only read.** Jarvis cannot tell
   the 27 reports from the tools that change the books without reading each
   one. The door needs a careful default: all held back until looked at.

Also: its own instructions start it with "fetch the newest from GitHub each
time", the opposite of "what you approved is what runs". The plan's pin
replaces that. And "Node 20 exactly" means C1 must fetch the version a
project asks for, not just any.

## The word

You say "plugins", so the plan uses your word: on screen, anything you
plugged in is a **plug-in**. `VOCABULARY.md` retired "plug-in" as a second
name for an extension. Here it means something else, the whole thing you
added, of which an extension may be one part. That word-list change ships
with P1, and "Pack" is not used. In the code the record is a `kit`.

## Choices for you

Each has a recommendation, and the plan follows it unless you say otherwise.

| | The choice | Recommended |
|---|---|---|
| C1 | When a project needs Node or Python and the PC has neither (the packaged app ships neither) | Offer once to download it into Iron Jarvis's own folder from the official site, checked against its published fingerprint. Never installed for the whole PC. Without this, P2 and P3 only work on a PC that already has them. |
| C2 | May anything plugged in run inside Iron Jarvis itself? | No, in any release. Programs run apart; screens run in a sealed frame. |
| C3 | May Jarvis plug something in without asking? | No. It reads, sets up and tries by itself; adding is one card. |
| C4 | On a PC that cannot shut a program in | An extension runs as extensions do today, and the card says it is not shut in. Anything else (P3) is refused. |
| C5 | Which addresses are accepted | `github.com` and folders on this PC first. Other hosts one at a time. |
| C6 | Private projects | Later, through the GitHub sign-in that exists. Public first. |
| C7 | The order after P1 | P2, P3, P4, P5 as written. If mini apps matter more to you than command-line projects, P5 moves ahead of P3. |

## Not yet confirmed

- **What you mean by "artifacts".** I read it as finished things somebody
  made: a mini app or page, a script, a template, a skill or workflow file.
  If you mean something narrower (for example pages made in Claude), P5's
  test set changes, not the plan.
- **What "REA" is.** Its shape decides which release covers it.
- How many GitHub projects people want are extensions already. P2's test is
  written first to find out.
- Whether the sealed room on Windows can run a Node or Python project with
  its dependencies offline after one fetch. Read `sandbox/room.py` before P3.
- Whether the frame the Build preview uses today (`BrowserPreview.tsx`) is
  closed enough for an outside page. It is not written for one; P5 starts
  from the fully closed frame the backgrounds use (`BackgroundLayer.tsx`).

## Left out, on purpose

- Loading a plug-in's code into Iron Jarvis or its own pages.
- An open third-party marketplace or app store where strangers publish
  unvetted code. The **Popular plug-ins** section below your installed list
  (P1a.5) surfaces only Iron Jarvis's own curated Directory (`CATALOG` +
  `HOSTED`) and the existing safety-filtered public list search
  (`connectors/public_list.py`). Everything else comes from something you
  pointed at, Jarvis's suggestion, or your paired computer.
- Any new page or sidebar item beyond the one Plug-ins row and its page.
- Opening the context planner, the check-again loop, the model failover
  order or the tool gate to plug-ins. They run on every reply and the trust
  rules stand on them. A plug-in can never add a model provider or move work
  to one you did not choose.

## The pasted brief, answered plainly

| The brief said | What this plan does |
|---|---|
| Extension interfaces for tools, skills, workflows, integrations, agents, memory, UI | The four things a plug-in can give, held in the formats that exist, under one written contract (P0). UI is the sealed screen (P5). |
| Reasoning strategies, verification, context management, model routing | Not open to outside code. |
| Jarvis inspects its runtime | P0's one read; from chat in P1. |
| Finds gaps; designs, builds, tries, installs and manages by itself | P9, with adding kept to one card (C3). |
| Dependency resolution | What a plug-in needs on the PC is named before anything is added (C1). |
| Scoped activation, hot reloading | On or off for each project or folder, from P1 (the Plug-ins row). Added and removed with no restart; never changed under a running chat. |
| Lifecycle, compatibility testing, transactional rollback | P1 (all parts or none, with Undo), P7 (versions), P10 (checked after every app update). |
| Fault isolation, least privilege | "How it stays safe", from the first release. |
| Unify existing mechanisms | One door, one card and one row over the stores that exist. No second registry, no second gate. |
| Language-independent contracts, ready for Rust | P0's contract files and examples. Nothing in the repository states a Rust plan today. |

## P0: where it stands

In the worktree `C:\Users\VR\Projects\ij-plugins`, branch
`feat/plugin-architecture`. Pushed to master as v1.771.0 on 2026-12-19, on
the owner's word; it reaches users only once the release run is green. The
owner had said yes the same day to changing its format by the eight points
the walk-throughs found.

- `src/iron_jarvis/kits/contract.py`: the format of `plugin.json` and its
  fixed refusal codes. A plug-in says: its parts (nine kinds, with a program
  on this PC and a saved page added); where it came from and exactly what
  was approved; what it needs on the PC and how many packages it installs;
  what it may reach; who holds its logins; the pages it serves itself.
- `src/iron_jarvis/kits/inventory.py`: the one read, over nine kinds.
- `contracts/kit/v1/`: three generated files and 114 hand-written examples.
- Two test files and a rule entry in `docs/rules/connections.md`.

Five trust rules are in the format itself, each with examples: a plug-in
never widens; holds no secret; stays in its own folder; names exactly what
was approved (a GitHub source is one full commit, never a branch); and says
narrowly what it may reach (whole host names, never "everywhere"; nothing
written means shut in).

Checked on 2026-12-19, on the changed format:

- 312 tests pass in four files (297 in the two new ones).
- 35 of 35 deliberate breaks turn the tests red. One example did not catch
  its break at first (two program names differing only by capitals); the
  example was fixed and then did.
- On the installed app's real data (read-only): every kind matches the
  app's own list. Programs on this PC: 0. Saved pages: 0.
- Inside a packaged build from the branch: its own Python gives all 114
  examples the answer they name, and the packaged daemon starts on a
  scratch folder and port with no start-up error.
- The full suite on GitHub passed on the branch before the push (35 of 35
  parts). The Linux build was not checked.

**What P0 does not do.** It describes a plug-in. It does not shut one in,
fetch one, or run one. "Sealed" on a manifest is a statement a later release
must enforce and prove.

## P1a: where it stands

Pushed to master as v1.772.0 on 2026-12-20, on the owner's word ("Release
it"); it reaches users once the release run is green.

- The left pane has a fourth row, **Plug-ins**, under Everything.
- The page `/plugins` lists what was already added from outside: extensions
  and web services with the switch they already had, memory bases ("Always
  searched"), programs with the Programs page's three answers, and skills
  from outside as one line. A press never moves a row.
- Chat answers "what have I plugged in?" from the same read (`plugin_list`,
  read-only).
- Nothing new is stored or decided. No switching by project, no add box.
- Checked: an independent review and two rounds of fixes; the installed
  app's data read-only (every row and on/off agreed with the app); a real
  browser on a scratch copy, at desktop and phone width; the full suite on
  GitHub, 35 of 35 parts on the final commit.
- Not checked: the installed app after the update, light themes, the Linux
  build, and how often a live model brings the chat answer for wordings the
  arming words miss.
- For the next release: a new route must be classed for a paired phone
  (`phone/census.ALLOWED` or `phone/allowed.REFUSED`); only the full suite
  catches it. The sidebar browser tests in `dashboard/e2e/` do not run on
  GitHub: run `calm-ui`, `sidebar-one-column` and `chat-code-switch` by hand
  after a left-pane change.

## Since P1a: what changed in v1.775.0 (2026-12-20)

Commit `76c802e96` (`origin/master` v1.775.0) touched three plug-in areas
outside the P1b plan:

- **`dashboard/components/plugins/PluginsList.tsx`** gained `Tools` and
  `Add plug-in` buttons in the header (`Add plug-in` currently navigates away
  to `/marketplace` → Settings › Connections › Apps & tools). P1a.5 replaces
  that bounce with the inline **Popular plug-ins** discovery grid + **Show
  all →** directly under the installed list.
- **`src/iron_jarvis/connectors/catalog.py`** added six Practice & Accounting
  connectors: QuickBooks Online, Xero, TaxDome, Karbon, ShareFile, DocuSign.
- **`src/iron_jarvis/kits/lifecycle.py`** landed (re-exported from `kits/`
  and `kits/inventory.py`) with `install_kit`, `enable_kit`, `disable_kit`,
  `remove_kit`, `list_installed_kits`, and `get_installed_kit`. Note two
  items to clean up before wiring it in P1d:
  1. Its docstring calls it "P1b", though it is kit install/remove storage
     (P1d) and does not implement per-project toggling (P1b).
  2. `remove_kit()` currently calls `shutil.rmtree(kit_dir)` directly instead
     of moving the kit aside for Undo; P1d must convert it to a reversible
     move before exposing any Remove route.

## P1a.5 through P10: built (v1.779.0, 2026-12-21)

Implemented on branch `feat/plugins-complete` off `origin/master` v1.778.0:

- **P1a.5 (Popular plug-ins below the installed list):** `connectors/catalog.py`
  carries real `maker`, `POPULAR_IDS`, `PRACTICE_IDS`, and honest `verified_info`;
  `BrandGlyph.tsx` adds offline Simple Icons marks + `BrandBadge`;
  `PopularPlugins.tsx` renders the two-column **Popular plug-ins** grid (with
  `Popular` | `Practice & Accounting` tabs, **Show all →**, honest verified
  tooltips, Iron Jarvis vocabulary, and inline `+` connect/sign-in modal)
  directly under the installed list on `/plugins`.
- **P1b (On or off by project):** `kits/scope.py` + `PATCH /plugins/scope` +
  project selector in `PluginsList.tsx`, enforced in ONE place
  (`ToolRegistry.invoke` and `ToolRegistry.specs` across both chat lanes and
  `agents/runtime.py`).
- **P1c & P1d (Read-only inspect box, transactional add, reversible Remove/Undo):**
  `kits/inspect.py`, `kits/door.py`, `kits/lifecycle.py` (`remove_kit` now moves
  to `.trash` + `restore_kit` restores byte-for-byte), and `PluginAddBox.tsx`.
- **P2, P3, P4 (MCP repos, CLI scripts, OpenAPI specs):** Handled read-only in
  `kits/inspect.py` (no code or postinstall runs before approval; Windows
  desktop dependencies labeled `This PC`; OpenAPI read/write split + compact
  finder for >12 operations; built-in overlap warnings).
- **P5 & P6 (Sealed screens & reach controls):** `kits/screens.py` +
  `PluginScreenFrame.tsx` (`sandbox="allow-scripts"`, strict CSP
  `connect-src 'none'`, `postMessage` asks routed through `ToolRegistry.invoke`)
  and `kits/reach.py` (`sealed` / `may_reach` / `this_pc`, widening requires
  approval, enforced alongside Local-only in `ToolRegistry.invoke`).
- **P7, P8, P9, P10 (Versioning/rollback, scrubbed bundles, gap suggestions,
  housekeeping):** `kits/versions.py`, `kits/bundle.py` (scrubs secrets,
  confirmed client names, and local PC paths), `kits/suggestions.py` (threshold
  2, nightly cap 2, never auto-installs), and `kits/housekeeping.py` (5-failure
  auto-disable + daily-capped notice + non-destructive post-update health check).
- Every new route under `/plugins/.+` is classified in `phone/allowed.REFUSED`.
- Verified locally: 131 Python tests (including `test_plugins_plan_complete.py`,
  `test_plugins_popular_p1a5.py`, `test_plugins_page_p1a.py`,
  `test_plugins_chat_p1a.py`, `test_leap11a_phone_refusals.py`,
  `test_vocabulary_daemon_answers_v13600.py`), 55 dashboard tests (including
  `vocabulary.test.ts`), `tsc --noEmit`, `next build`, `gen_agent_rules.py --check`,
  and `gen_dep_graph.py --check`.

## Start here (for the next session)

1. Start from a clean worktree on `origin/master` (v1.775.0 or newer; note
   that the main checkout `C:\Users\VR\Projects\Iron-Jarvis` was on
   `feat/other-tools-chats` on 2026-12-20).
2. **P1a.5 (Popular plug-ins below the installed list)** is next, after the
   owner's yes: add `maker` / `popular` / provenance metadata in
   `connectors/catalog.py`, expand offline SVG marks in `BrandGlyph.tsx`,
   render the two-column **Popular plug-ins** section with `+` inline connect
   and **Show all →** below `PluginsList` on `/plugins`, and verify any new
   popular apps (Google Calendar, Google Sheets, Google Docs, Canva,
   Atlassian, Figma) the owner wants included.
3. Then **P1b (on or off by project)** — settling whether memory bases and
   PC programs are scoped per project or explicitly labeled PC-wide — then
   **P1c (the box that reads)** and **P1d (the box that adds, converting
   `kits/lifecycle.py`'s `remove_kit` to move-with-Undo)**, each after its
   own yes.
4. Only the owner's repo was walked through with their own project. Their
   app and artifact were walked through with things I picked. Confirm `C1`
   (managed Node/Python) before P2, and `C7` (whether P5 Mini Apps moves
   ahead of P3 CLI repos) before P3.
