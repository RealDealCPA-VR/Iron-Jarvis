# Vocabulary — one name per concept

The rule: a user meets **one word per idea**, everywhere — on screen, in
search, and (phase 2) in the assistant's own sentences. Before v1.113.0 the
same Notion memory was a *base* where you created it, a *source* in the filter
beside it, a *brain* in directory copy, and a *connector* in chat's "+" menu.
Nobody hit an error; they hit hesitation — and hesitation never files a bug
report, it just stops opening the app.

`dashboard/__tests__/vocabulary.test.ts` enforces this table. If you're naming
something new, look here first; if the idea isn't here, add it here in the same
PR that ships it.

## The canon

| Concept | The one name | Retired words (kept as search aliases) |
|---|---|---|
| The program on this PC that does the work (what the window talks to) | **Iron Jarvis** | daemon |
| One piece of work Jarvis does for you: what a chat hands an agent, a step of an objective, a queued task for an agent, a schedule's fire, a task another Jarvis sent | **task**; one attempt at it is a **run** | job, assignment |
| Anything recall reads | **memory base** | source, memory source, brain, LTM |
| Anything the app talks to | **connection** | integration, connector |
| An MCP server (a connection that adds tools) | **extension** | plug-in, pack, tool pack, MCP pack, tool server (v1.455.0) |
| The built-in stand-in that answers when no AI model is chosen (provider id `mock`) | **demo model**; what it says is "a scripted demo, not real answers"; under one reply: "Demo answer. No AI model ran." | mock, offline mock, offline demo, offline model, simulated mode |
| One shell or CLI window on the Build page | **terminal** | pane |
| The chat page's other view (v1.406.0: the switch at its top reads **Chat \| Code**), where Jarvis writes, runs and checks code in a folder, one conversation per session | the view is **Code**; its list is **Coding sessions**; one of them is a **coding session** | IJ harness, harness, Build session |
| **Chat › Code**: the chat page's Code view (the row above), where Jarvis itself writes, runs and checks the code | **Code** under Chat; where a row must be told apart from Build's, one session is a **coding session (Jarvis)** | — |
| **Build › Code**: Build's Code view (v1.409.0; Build's switch reads **Code \| Terminal**), where the user's OWN Claude Code, Codex, Pi, OpenCode or Grok does the work and Iron Jarvis shows it and answers its questions as cards | **Code** under Build; one session is a **coding session (Claude Code)** / **(Codex)** / **(Pi)** / **(OpenCode)** / **(Grok)**, named by its tool | App view |
| A coding session's separate checkout of its own branch, beside the repository (v1.375.0) | **its own copy of the folder** | worktree |
| A Build › Code session that works on its own branch in its own copy of the folder, offered once per folder by the start box's question **Work on a new branch in this folder?** (22-b); Build › Code works in the folder itself unless the user says yes | **Work on a new branch** (the switch after the answer) | worktree session, isolated session |
| Under a settled Build › Code reply, committing the changed files with a message Iron Jarvis wrote from its own record, then opening a pull request (22-b) | **Commit**, **Open a pull request** | — |
| A coding reply whose tests Iron Jarvis ran itself, said under the reply from its own record (Build › Code, 22-a: "Checked by Iron Jarvis: 14 tests ran, 14 passed."); when they did not run, **Not checked:** and why | **Checked by Iron Jarvis** | verified (Build › Code) |
| Merging the night's passing branches into your main branch in one go, one by one with the tests after each, from Last night (25-a: "5 of 6 passed their tests." and the press **Merge all 5**; the result "Merged 5: main moved from a1b2c3 to d4e5f6."); a branch it merged reads **Merged** | **Merge all that passed**; done is **Merged** | Land all green, Landed, green |
| Two branches that change the same lines, so one cannot be merged on top of the other as it is (25-a: "Merging would clash in a.py.") | **clash** | conflict |
| One coding task done several ways at once (next leaps 23-a, D-23.1): your coding tools (Claude Code, Codex and the other signed-in ones, each in a Build › Code session of its own) and Jarvis on a model, each in its own copy of the folder; Chat › Code's chip **Council…** picks them, a **start card** says where each runs, what it costs and "About three times the usage of one reply" before anything starts (**Start**, **Cancel**), one card shows what each did and **the same check** Iron Jarvis ran in every copy; you **Keep** one or **Discard all** | **the council**; one try is an **attempt** ("The council will do this task 3 times"); a tool attempt's press is **Open its session** | race, Try on, Try on several models (Tonight's form keeps "Try it on several models" until 23-e) |
| Under the council's card, Iron Jarvis's pick among the attempts, worked out from its own record (the same check passed, no point left open, the reviewer's verdict, fewer lines changed, less time); it never presses Keep. Before it, the council's **reviewer** (the model team's Review member, else Claude Code or Codex) reads every attempt that passed, side by side, shown on the start card as one more seat (next leaps 23-b, D-23.2, D-23.4) | the line **Suggested: Codex.** with its reason and numbers ("It passed the same 14 tests and changed the fewest lines (12 against 48). The reviewer agrees."); none reads **No suggestion: no attempt passed its tests.**; the pick's column says **Suggested**; each column's **Review** fact reads **Approves it** or **Asks for changes: …**; the reviewer's own words fold under **The reviewer's view** ("In Codex's own words, not Iron Jarvis's"); while it reads: "Codex, the reviewer, is reading the 2 attempts that passed, side by side."; refused: **No reviewer: …** | winner, best attempt, judge, verdict, score (never shown) |
| The page of work as cards in lanes, with two views (24-a): **Coding**, every coding session from every tool, night task and open pull request; and **Agent runs**, as before. Reached from **Agent runs › Board**, Ctrl K, and **Open the Board** in a coding session's ⋯ menu | **Board**; the Coding view's lanes are **Queued**, **Working**, **Needs you**, **Ready to review** (changes not merged yet) and **Merged** | Session board, kanban (search words) |
| The program that keeps several Claude Code / Codex / Grok accounts and picks one for each call (Iron-Proxy) | on the coding surfaces: **your accounts** (the **Several accounts** card on Connections); when the program itself is meant: **the account manager** | Iron-Proxy (on the coding surfaces; it stays the program's own name on its Connections card and in its own errors) |
| A change the undo journal cannot reverse | **can't be undone** | no safe inverse |
| One day of everything Iron Jarvis changed, grouped by where each change came from, with how it was before and Undo for one or many (idea 40, phase 40-a): the Activity page's second tab, beside **Timeline** | **Your day**; its date moves with **Previous day** and **Next day**; a row's press is **Before and after**, whose two sides are **Before** and **Now**; ticking several makes the one main button **Undo these (3)**, whose one confirmation lists every change by name; the list of what has no Undo (a message sent, commands run), each with its own reason, is **Can't be undone**; the result is "**12 files put back**" and "**Not put back:** report.txt (it was changed again since…)" | timeline, rewind, snapshot (never shown for this view; a coding session's **Timeline** and **Rewind** keep their names) |
| Everything ONE chat reply changed (settings, keys, records, memory notes, files), in one quiet line under that reply, with Undo for one or all (idea 40, phase 40-b) | the line reads **Changed 3 things: 2 files, 1 setting** (one kind: **Changed 2 files**; more than it lists: **Changed more than 100 things**), then **· undone** or **· 1 undone**; its presses are **See them** / **Hide them** and **Undo all** (**Undo** when the reply changed one thing); the list says **Can't be undone** first, then each change with **Before and after** and **Undo** (**Confirm undo?**); Undo all's one confirmation is **Undo these 2 changes?** with "**Can't be undone, so they stay as they are:**" first and every change that goes back by name, newest first; the result is Your day's ("**2 changes put back.**", "**Not put back:** …"), a failure **Nothing was undone:** … | revert this reply, rewind, roll back (never shown) |
| How much Jarvis asks before it acts (the chat's chip, a coding session's picker, Settings › Approvals in chat), each named by what it does | **Ask before every action**, **Ask before commands** (the default), **Accept edits**, **Auto**, **Don't ask**; a coding session also offers **Plan**. The menu shows the names only; what each does shows beside it when the pointer rests on it (v1.430.0) | Ask first, Ask when risky, Ask before everything, Approve for me, Auto-approve, Auto mode, Auto (its own safety check) |
| A chat that keeps its words off the cloud | **Local only**: nothing leaves **this PC or your own network** without asking | — |
| A run the user (or Emergency stop) ended before it finished | **Stopped** (grey; its own lane on the Session board) | — |
| A coding session's reply drawn on one time axis, the tab beside Plan (v1.390.0): the model you talk to, each step it took, each helper with its model | **Timeline**; its pieces are **steps**, **model calls** and **helpers** (the run log's words) | trace, span, waterfall, orchestrator, LLM call, round (never shown) |
| The agents that take pieces of a coding session's or an objective's work, each on its OWN model (Settings › Model team, v1.394.0) | **model team**; one of them is a **team member** (a custom agent with one or more **roles**: read, code, review, test); the button that builds one from what is connected is **Make a starter team** | — |
| How a team member's pieces of work for one role went, and the one sentence that says why it was given a piece (v1.395.0) | its **record** for that role ("good (4 of 5 passed)", "no record yet"); the sentence is the **why** line ("Why: local: good record for reading") | routing decision, dispatch reason |
| Where a model runs, and what it costs (a team member's facts, the planner's list, Settings › Model team) | **this PC** / **your network** / **cloud**; **free** / **your plan** / **pay per use** | — |
| Anything Iron Jarvis knows how to do | **skill** | — |
| When something happens, an agent acts (the page at /reflex, v1.452.0) | **rule**; the page is **Rules** | reflex, reflexes |
| Running a rule or a schedule once so it reads for real and changes nothing, then listing what it would have written, moved, sent or run (leap 06-a; Run now, in the row's menu, runs it for real) | **rehearse**; one such run is a **rehearsal**; the press on its report is **Keep it** | Test (on Rules), dry run |
| What a rule is, on its card in chat and its row on Rules (leap 05-a): what starts it, what it does, the folder it works in and what it may do on its own; a rule may start when **a new file lands** in a folder (its watcher on Watchers says **Starts the rule** and its name) or when **a download finishes**; a rule that started 12 times in an hour **paused itself**, and its two answers are **Resume** and **Keep it paused**; an "Always" on a rule's run is **Always for this rule** | **When**, **Do**, **Where it works**, **Limits**; **paused itself**, **Resume**, **Keep it paused**; **Always for this rule** | automation (a search alias only; D-05.1), budget, envelope (never shown) |
| What a rule may do on its own, approved ONCE by pressing **Keep it** on its rehearsal (05-c): the folders it may write in and the steps it may take without asking; the rehearsal's card says it first ("**Keep it sets its limits:** …"), the row lists each kept OK under "**Allowed without asking on this rule:**" with **Remove**, and a run that reaches outside them stops and its row says **Needs you:** and why | **Limits** | budget, envelope (never shown) |
| A rule that starts when ANOTHER task falls short, and every way work starts by itself in one list (leap 05-b): the Rules page lists your rules and, in a second section, your schedules (each opens Schedules); the rule's signal is picked as **Another task fails** (which task: one of your schedules, a workflow, a rule's run, an agent run, any other task; and when it fails, finishes with part of it failed, ends needing you, or falls short in any way); the canvas's trigger node lists what already runs a workflow; a rule whose signal is not set up yet is refused with the page that sets it up ("A rule started by email needs a mailbox that listens."); such a rule may also run that schedule or workflow again, once ("try once more") | **Another task fails**; the section is **At a time**; the trigger node's list is **Runs it now**; chat's list is "what runs on its own"; the second try is **Run it once more** ("Then it runs the schedule “Nightly report” once more."); never "start" as a noun on screen: "what starts a rule", "rules started by email" | trigger kind, start (as a noun), run_ended (never shown) |
| The building blocks of a workflow that decide and repeat, worked out by Iron Jarvis itself with no model (idea 09; 09-a: If and For each, asked for in chat and shown on the canvas as boxes with their steps inside; 09-c: Wait until): an If checks a value from an earlier step and runs one of its two lanes; a For each runs its steps once for every file in a folder or every item of a list an earlier step found, at most 200 items a run unless it says otherwise, and an Agent step inside it is one model run per item (the card says so); Run history shows a For each as "14 of 14 done" with a row per item, and an If as the lane it took | **If**, with its lanes **Then** and **Otherwise**; **For each** ("**14 of 14 done**", "**At most** 200 items", "**Items at once**", "**If an item fails**", "**Work through**": "**Files in a folder**" or "**A list an earlier step found**"); **Wait until** (09-c) | branch, loop, poll, iterate, condition node (never shown) |
| A folder Iron Jarvis keeps an eye on, suggesting work when files change (/sentinels, v1.452.0) | **watcher**; the page is **Watchers** | sentinel, sentinels |
| A message that a schedule, watcher, goal, workflow, rule or run writes into the chat it was set up in (idea 39) | **report**; it stops with **Stop reporting**; a row that sends them says **Reports to** and the chat's name; a card says **Reports here** | callback, delivery |
| A big task started inside the chat that asked for it, and followed there (idea 39, 39-b): under a reply to a long request of several pieces of work, the main button **Start it here** (beside the old link to the team's page); under a request to build software, **Start a coding session here**; the card it leaves in the chat (a **Team objective** or a **Coding session**) says what the team or the reply is doing, takes a note while it works (**Add a note**, **Send note**: "Note sent. It is read at the next step."), has **Stop**, and links to **Open the full page** / **Open in Chat › Code**; the result comes home below it as its own line | **Start it here**; the card's box is **Add a note** | delegate, spawn (never shown) |
| The scripts and files agents made and kept (/artifacts, v1.452.0) | the page is **What agents made** | artifacts |
| The page that shows every model server you can reach (/fleet, v1.452.0) | **Model servers** | fleet, local fleet |
| One machine or program on your network that serves AI models (Ollama, LM Studio, vLLM, a LiteLLM proxy, the custom address in Settings; v1.455.0) | **model server**; in the model menu and receipts, **your model server** until you name it | endpoint, custom endpoint, node, fleet node |
| The models Iron Jarvis lists for running on your own computer, each marked against this PC, and downloaded from there (Model servers › Models, next leaps 43-a; chat's `model_library` and `model_download`) | **model library**; the page's tabs are **Servers** and **Models**; a model's mark is **Fits this PC (64 GB)**, **Tight**, **Too big** or **Fit not known**; a size is **measured** (read from where it downloads, just before it starts) or **about** (the list's own); the presses are **Download**, then **Start download** or **Not now**, and **Cancel** while it runs; the box is **Search Hugging Face** | catalog, pull, VRAM fit, model hub (never shown) |
| What everything cost, from Iron Jarvis's own record of each model call, broken down on Usage (next leaps 46-a; chat's `usage_report`, "what did the invoice rule cost this month?") | the card is **What it cost**; its switch is **By**: **Folder**, **Client**, **Automation**, **Agent**; each row keeps three figures apart: **Pay per use** (money, marked **measured**, the vendor's own figure, or **estimated**, from the price table; **price not known** when there is none), **Your plan** (tokens, never money) and **Free**; an automation's row says **Asked you twice**; the rows of nobody's work read **No folder**, **No client**, **Not an automation**, **Not linked to an agent** | actual, projected, attribution, breakdown (never shown) |
| What became of each coding tool and model's work in one folder, under each row of a coding session's model menu (next leaps 28-a; chat's `coding_record`, "which model does best in this folder?"): a piece is a reply that changed files or one attempt; it is **kept** when you commit, merge, open a pull request or keep the attempt, thrown away when you discard or rewind it | the line is **In this folder: kept 7 of 9, passed its checks 8 of 9**; under five decided pieces it adds **(too few to judge)**; work neither kept nor thrown away is **3 not decided yet** (never counted in an "of"); in chat it is the **coding record** | scoreboard, leaderboard, win rate, best model, score (never shown) |
| The page that lists every task an agent ran, step by step (/sessions, owner decision 34, v1.455.0) | the page is **Agent runs**; one of them is an **agent run** ("sessions" still finds it) | Sessions (as the page's name) |
| Something Iron Jarvis offers and then waits for your answer on: a preference it noticed, a skill draft, a change to an agent's instructions, a lesson, a memory tidy-up, a tool an agent asked for (v1.496.0) | **suggestion**; the page that lists them all is **Improvements** | inbox (a search alias only); older screens still say proposal in places |
| Finding notes, files and memories by what they are about, not only by their words, with a model on this PC or your own network, offered once with what it costs here, measured (idea 16, phase 16-a: Settings › Memory & you › Search by meaning, the same row on File Search, one suggestion on Improvements, one card under a reply) | **search by meaning**, done by a **search model**; the line reads **Search by meaning: off. It matches words for now.** or **Search by meaning: on, with nomic-embed-text on this PC.**; the cost line reads **Uses about 300 MB of memory while it works. Already on your disk.** (**Not measured** when the server does not say); the card's presses are **Turn it on**, **Not now** and **Use another model**; the row's are **Choose a search model**, **Use this one** (**In use** beside the one in use) and **Turn off**; with none found, **Get a model** and **Use a model server you run** | embeddings, embedding model, semantic search, built-in model (never shown) |
| The small search model that ships inside the installer, so search by meaning works offline on day one with nothing else set up (idea 16, phase 16-b: offered on the same card and row with its cost measured on this PC; under the small-cost limit it is turned on with one quiet line in the bell; the doctor's row checks it) | **the search model that comes with Iron Jarvis** (at the start of a line: **The search model that comes with Iron Jarvis**); its cost line reads **Uses about 58 MB of memory while it works. It came with Iron Jarvis (23 MB on your disk), so nothing is downloaded.**; the bell line reads **Search by meaning is on. About 58 MB while it works.** with **Turn off**; beside it in the list, **A bigger model reads more languages.** and **Get a bigger model** (the model library) | built-in model, bundled model, all-MiniLM-L6-v2, ONNX (never shown) |
| The look Iron Jarvis takes each night, while the PC is idle, at what went wrong during the day; it leaves suggestions in Improvements (Settings › Memory & you › Night review; idea 17, phase 17-a) | **night review**; its bell row reads "3 suggestions from yesterday's review", its line on Improvements "From last night's review: 3"; its off switch, **Tell me in the bell what the night review found**, sits under **In the bell** on the Notifications card | nightly reflection, night reflection (never shown) |
| The night review's news where you are: one line under the next chat reply (once, only while its bell row is unread) and, only if you turn it on, one count-only message to your phone (idea 17, phase 17-b) | the line reads **3 suggestions from last night. Open Improvements**; the phone's message **Iron Jarvis has 3 suggestions from last night.**; its switch, **Send the night review's count to my phone**, sits under **On your phone** on the Notifications card, with where it goes under it: **Goes to: Iron-Jarvis (Slack).** (or **No destination to send it to yet. Add one above.**), and **Left out: … (it gets only the alerts you chose).** for a destination limited to chosen alerts | morning line, digest, nightly report (never shown) |
| What happened since you accepted a suggestion (an agent's instructions, a new or improved skill, a working habit), counted from Iron Jarvis's own records, the tasks before and after (idea 18, phase 18-a) | a **result**; the part of Improvements under the waiting suggestions is **Results of changes you accepted**; a task done with no answered question, no nudge and no retry is done **without help**; under 5 tasks on a side it reads **Not enough work yet** (while its two weeks run), **Not enough work to tell** (after them) or **Not enough earlier work to compare** (too little before); one not counted yet reads **Not measured yet**; the words say **since** and **before**, never "because" | metric, impact, effect, verdict (never shown) |
| A result whose numbers say the change may be hurting (idea 18, phase 18-b), and the owner's two answers to it; nothing is undone without the owner's press | it reads **This change may be making things worse:** and its numbers ("4 of 10 without help since, 7 of 10 before."); its main button is **Undo this change** (a working habit's asks twice), the quiet one **Keep it** (the warning goes, the counting goes on); done, it reads **Undone on 3 April.** and what was put back; a kind with no way back here says **This one can't be undone here.** beside its own page's link; the night review's bell row and phone message say **1 change you accepted may be making things worse** (the count only) | rollback, regression, revert this suggestion (never shown) |
| The folder that holds a copy of Iron Jarvis's own source code, named in Settings › System (picked with the folder picker, read at once), and a suggested fix to Iron Jarvis's own code with its evidence (idea 21, phase 21-a: "Fixes to Iron Jarvis itself" on Improvements) | **source folder** (the row: **Iron Jarvis source folder**; its link **Name the source folder**); the item's answers **Fix it tonight** and **Not now**, its quiet press **Copy the report**; while Fix it tonight waits it says why in one sentence ("Name the folder that holds Iron Jarvis's source code, or copy the problem report to pass on.", **Switch on Self-development**), and with every reason met in this version: "This version of Iron Jarvis cannot fix itself at night yet, so nothing is queued: copy the report and give it to a coding session in your source folder." | repo, checkout, repo root, Self-development repo folder, maintainer task (never shown for this) |
| Something you asked for that Iron Jarvis had no feature for, kept on this PC (your words with any password or key hidden, removed after 90 days) and listed once you ask twice in 30 days (idea 20, phase 20-a) | the group on Improvements is **Things you asked for that Iron Jarvis can't do yet**; one reads **Asked 3 times, no tool: send a fax**, with one line per ask (its date and your words); its answers are **Keep as a note for the next version** and **Not needed** | miss, missed lookup, capability gap, feature request (never shown) |
| An extension that can do it (idea 20, phase 20-b): one you connected but did not turn on for this chat, found by Jarvis's lookup, or one in the Directory that is not connected | the card for a tool of an extension that is not on for this chat: **Use faxline for this chat?** (the extension by its name; **Allow for this chat** turns it on here, as the chat's **Tools** menu › **Connections** does; Deny keeps it out of this chat until Iron Jarvis restarts); one card per extension per chat between restarts; with every switch on, the line **Allowed for this reply only. faxline could not be turned on for this chat: all 6 of its connections are on. Turn one off in the Tools menu › Connections, then turn faxline on there.**; under a reply, the Directory's own door **Connect Slack in Settings**, opened at that extension's Connect step; on a missing item: **Here are two extensions that can:** and each by name, the item's link **Open Slack in the Directory** | extension tool, MCP tool, directory entry, unticked extension (never shown) |
| Another PC running Iron Jarvis that this one is linked to, so each can hand the other tasks (Settings › Connections › Your other computers, v1.497.0) | **paired computer**; the card is **Your other computers**; linking them is **pairing**, with a six-digit **pairing code** | peer (never shown) |
| What a paired computer may do on THIS one, one switch each, every one off for a new pairing (next leaps 41-a; turned on only by a press on the card, off from the card or from chat) | the switches by their words: **Send me tasks**, **Look up my work record**, **Ask me questions about tasks I send it**, **Hand me a whole chat**, **Start coding work here**, **Use my models**, **See and manage my models** (those not in this version yet are listed under **Coming in later versions**); the one line under a computer reads **desk may: send tasks.**, and the line under it **desk lets this computer: send tasks.** | permission, scope, peer switch (never shown) |
| A model on a paired computer's own model server that it lets this computer use (next leaps 42-a: its **Use my models** switch is on for this computer there; only models that stay on that computer's network, never a cloud one) | in the model menu the model reads **qwen3-coder · on desk** under **desk**, marked **your network**; the receipt says **answered by qwen3-coder on desk · your network**; on Model servers the server is **desk (paired computer)** with **Shared by a paired computer. What it shares is changed on that computer.**; while that computer's own work runs, the live line says **desk is busy with its own work. This message waits for a free slot there.**; on the card under the switch: **“Use my models” lets it pick the models on your own model servers, never a cloud one, in its model menu. Your own work goes first: its message waits for a free slot.**; that computer's own usage row reads **For laptop, a paired computer: ran on this PC** (or **your network**); a chat, a default or a run that still names one after that computer stopped sharing it is refused with **desk no longer shares its models with this computer.** and **Pick another model for this chat, and retry.** (a computer whose name was never known here: **A paired computer**) | peer model, remote model, relay, proxy, node, endpoint, fleet-peer id (never shown) |
| A task another AI app (Claude desktop, Claude Code, Codex) handed Jarvis over the connector, and the switch that lets it (next leaps 44-a; idea 44: off until the owner turns it on on the app's row under Other tools; turned off there, from a card in the bell or from chat) | the switch: **Let Claude desktop hand Jarvis tasks** (each app by its name); the run reads **From Claude desktop** wherever its origin is shown (every such task, as a filter: **From another app**) and **A task from Claude desktop** in the bell; the stop answer on its cards is **Stop requests from Claude desktop**; what goes back for client or Local only work is **Done. It used client work, so the result stays in Iron Jarvis:** and the link | work box, app task, MCP task (never shown) |
| Signing in to an extension reached by its web address, on that company's own page in the user's own browser (next leaps 45-a, idea 45; the sign-in is kept in the vault and renews itself) | the add door is **Paste its address**; the press is **Sign in with Notion** (the company by name), on the add door's answer and on the extension's row in Tools; while its page is open: **Waiting for your browser** (and **Open Notion's page again**, **Stop waiting**); done: **Signed in to Notion**; when it runs out: **needs you to sign in again**, with the same press; under a chat reply: **Sign in again in Tools** | OAuth, authorize, access token, client registration (never shown); HTTP server (the door's old name) |
| Where alerts go | **Notifications** (page) / **destination** (row) | channels |
| A destination you can talk back to | **two-way destination** | gateway, messaging platform |
| A photo, file or recording you send Jarvis from Telegram, Slack or email, kept on this PC (10-a) | a **file from your phone**; a recording is a **voice note**; it is kept in the dated **From your phone** folder in Documents › Iron Jarvis | — (voice message and voice memo stay search words) |
| A file Jarvis made for a message from your phone, sent back with the answer, and the buttons under a question on the phone (10-b) | **Send finished files to your phone** (the setting); the question's buttons are **Send** and **Keep it on the PC**; an approval's are **Approve** and **Deny**, and once pressed they read **Approved by you** / **Denied by you** (a press on an answered one: **That was already answered**) | — (attachment, upload and callback stay search words) |
| Where a night task's commands run on a PC with Docker or Podman (29-a): a room that holds only the task's own copy of the folder, with no network and none of your other files. Settings › Night shift says **Sealed room: ready (Docker)** or **Sealed room: not available on this PC: night tasks run as before.**, beside its switch **Night tasks in a sealed room**; the first night task in a folder asks once on Tonight (**Set it up**, **Not for this folder**; Settings' **Ask again** brings the card back; in chat, "set up the sealed room for this folder" answers it too); the morning row says "Its commands ran in a sealed room that held only this task's copy of the folder and had no network." only when every command ran there, else **Not sealed:** and why; a changed file that runs by itself once you take the work is listed ("Files that run by themselves once you take this work changed: …") | **sealed room**; a task whose every command ran in one is **sealed** | sandbox, container (never on screen for it; the one exception is Docker's own menu item, quoted as Docker names it, in the words that say how to fix Docker set up for Windows programs only: "Switch to Linux containers") |
| Coding work you start from your phone (12-a): `/code website: fix the contact form`, or the same words in a phone chat; Iron Jarvis asks on ONE card first, then it runs now on a branch of its own, inside the night shift's limits, and nothing is merged | **coding work from your phone**; the card's buttons are **Start** and **Not now**, and once pressed they read **Starting** / **Not started** (**Queued** when it waits for room); its row on Tonight says **From your phone** | — (remote coding stays a search word) |
| The one-tap connect gallery | **Directory** | marketplace |
| The one thing you ask the team to get done (the Agents page's New task; a project's screen; the bell's "Your objective is done") | **objective** | mission |
| Several agents answering one @-mention message in chat (each conversation is a *thread*, its seated agents the *panel*; pre-v1.308.0 rooms open read-only) | **round-table** | — |
| The user's own Chrome/Edge, driven by Jarvis | **Your browser** | browser bridge, chrome extension, browser agent |
| Iron Jarvis's own Microsoft Edge on this PC, with the sign-ins the user makes in it themselves (next leaps 07-a, idea 07) | **Jarvis browser**; its card's main press is **Open** (a window for the user to sign in; while it is open: **You have the Jarvis browser open.**); a site on its card has a switch and **Forget**; asked once per site: **Let the Jarvis browser open example.com?** | managed browser, headless browser |
| A skill recorded in the browser, run on a schedule in the Jarvis browser with nobody there, by its own steps (next leaps 07-b): the sidebar's review asks **What shows it worked?** (**Add a check**: **The address contains**, **The page says**, **The page shows a button named**; **Remove**); the schedule's row says **Runs the recorded task “Export my weekly report” in the Jarvis browser.**, with **Allow** (armed: **Allow on reports.example?**; then **May run with nobody there on reports.example**), **Check it** and **Picture**; a run ends **Done: …**, **Could not prove it finished: …**, **Needs you: …** (**Needs you: sign in to example.com**) or **Step 2 did not match: …**; the bell says **Recorded task done: <name>**, **Recorded task stopped: <name>** (Emergency stop) or **Recorded task needs a look: <name>**; on the Jarvis browser card a site shows **May run with nobody there** (armed: **Stop that?**) and the card says **Its downloads are saved in <folder>** | **recorded task**; the person's yes is **Allow**, and what it gives a site or a recording is **may run with nobody there**; the proof is the **checks** and the **Picture** | replay, macro, bot, headless, unattended, automation script (never shown) |
| The thing you load into Chrome so Jarvis can reach it | **browser add-on** | chrome extension, browser extension |
| A person or business the owner works for, known by its folders and confirmed by the owner (/clients, v1.499.0); a name Iron Jarvis noticed in the folders is only a suggestion until the owner says yes ("Is Hartleys a client?") | **client**; the page is **Clients**; the Memory section is **Your clients** | customer, account (never shown for a client; "customer" stays a search alias) |
| What Iron Jarvis did before, from its own record: each chat, coding session or agent run done in a folder, with its date, how it ended and its files (the Memory page's **Your work, by folder**; asked in chat or by an agent, the step reads **Looked up earlier work**, v1.547.0; an agent run told it before it starts lists it on its page as **Started with: Earlier work on record**, v1.554.0) | **earlier work**; one item is a **piece of work** | work history (the tool's own id, never shown) |
| The rows under a reply that asked about earlier work ("what did we do for Baker in March?", idea 13, phase 13-b, v1.581.0): one per piece of work with its kind, its day and how it stands; pressing a row opens it; the answer says "**3 pieces of work in March 2026, for Baker**"; the Memory page opened from a row says **That piece of work is not on record any more.** when it is gone, and shows a piece older than its lists under **The piece of work you opened is older than the work listed here:**; a client's page opened at a piece it does not list says **The piece of work you opened is not among the work listed here.** with **Open it in Memory** | the quiet label **Earlier work**; how a piece stands: **finished**, **failed**, **stopped**, **needs you**, **part failed** or **still open** (its recap has an Open line); the two quiet links **Files** and **Decisions** | — |
| One scanned PDF that holds several documents, split into separate named files after you check the plan (idea 31, "Sort this stack", phase 31-a, v1.564.0): the card under the reply is headed **Sort scan.pdf**; one row per **document** with its name, its **Folder** (inside the chat's folder) and its pages; pages the plan could not place are in **Not sure (pages 41-42).pdf**; pages this PC could not read are offered as **Read 4 more pages with Claude?** (one press sends at most 20: **Read 20 of 60 more pages with Claude?**); the one main button is **Confirm**; after it, **Wrote 8 documents from scan.pdf** with **Undo** | **sort** (the request, "sort this"); the result is **documents** | split, segment, boundary, stack plan (never shown) |
| The line above the chat's message box that names what is open in Excel and in Word (v1.468.0 for Excel; idea 32, "Live Word and PowerPoint", phase 32-a for Word), and a change made in the document open in Word | the **In front** line: **Excel is open: Budget.xlsx**, **Word is open: Letter.docx**; switched on, **Working with Excel: Sales!B4:B9 in Budget.xlsx** and **Working with Word: 6 words selected in Letter.docx**; its presses **Use it in this chat** (one switch for both) and **Stop**; a change's card is **Word changed** with **Undo** | Excel strip, Office panel, add-in pane (never shown) |
| A Word document or a markdown file opened beside the chat as a page you can select in, where a change asked for in chat touches only the selected part and every change is kept (idea 34, "Work on it together", phase 34-a; D-34.1: the last 50 versions of a document, or 30 days, on this PC only) | the **canvas**; under a selection **Selected: 1 table. Ask in the chat to change only this part.** with **Clear**; a part it cannot change says **This part can't be changed here:** and why; the version line **Version 3 of 3**, **made by Jarvis** or **yours**, its arrows **Earlier version** and **Later version**, **Changed after version 3** when the file changed since; an earlier version's one main button **Restore this version**; **Page view** shows the read-only preview and **Back to the canvas** returns | snapshot, Step back, revision, branch (never shown for this) |
| A meeting recording, a call or a voice memo (audio, or a video's sound) handed to a chat, turned into text and notes (idea 33, "Hand it a recording", phase 33-a): the card under the reply says **Turning speech into text on this PC: 12 of 40 minutes** while it works, then the counts (**5 decisions, 3 things you owe, 2 things they owe**), each item with its time (**[12:31]**) under **Decisions**, **Things you owe** and **Things they owe**, and how many were dropped by the check (**2 items were left out: their words are not in the recording near the time given.**); the two files are **<name> transcript.md** and **<name> notes.md**; when the notes would go to a model off this PC, the one main button is **Write the notes** ("Write the notes with Claude? The transcript (812 words) is sent to it. Nothing has been sent yet."); a long one comes home as a report **From your recording "meeting.m4a".**; the setting is **Recordings: who turns speech into text** | **transcript**; **notes**; the items are **decisions**, **things you owe**, **things they owe** (together, the open items of a recording) | meeting minutes, action items, todo, speech-to-text, STT (never shown) |
| The messages of a long chat from before its newest 200, read back a page at a time as you scroll up in it (idea 48, phase 48-a); since 48-b the same in a phone chat, in a coding session (Chat › Code) and on an old round-table's page (pressed there, as the page opens at its top), whose oldest messages are kept now too | **Earlier messages** (the line at the top of a long chat); the top of the chat is **Start of this chat** (of a coding session, **Start of this session**; of a round-table's page, which calls itself a conversation, **Start of this conversation**), or, where its first messages may have been deleted before they were kept (a chat that passed 200 messages before v1.499.4, or a phone chat, coding session or round-table made before 48-b; D-48.1's words), **Earlier messages were not kept before this version** | older messages, history, scrollback (never shown) |
| A search result opened AT the message it found (idea 48, phase 48-c): the line under the messages around it that loads the next ones down, and what a result whose message is gone says | **Later messages** (the line between the messages around a found one and the newest messages); **That message is no longer here.** | newer messages, deep link (never shown) |
| Where a figure in a reply came from: the page and line, paragraph, cell or line of the file Iron Jarvis read it from (idea 30, v1.549.0). Pressing the figure opens the file there; a figure with no record has a faint dotted line and its press says "No record of where this came from: Jarvis worked it out or wrote it itself." | **How this was worked out** (the heading above the place); the place in words is "Read from page 7, line 3 of statement.pdf." | provenance |
| The two pictures Iron Jarvis itself takes of the page open in a coding session's Browser, before a reply changes a screen file and after (R2.15, idea 27, v1.553.0) | **before and after pictures**, labelled **Before** and **After**; the press under the reply is **Show me**; typed, **show me it works**; the setting is **Take before and after pictures by themselves** (its cost: an **invisible browser** started once as each reply with the page open begins, and twice when it changes a screen file) | screenshot (that is the agent's own page_screenshot), evidence, proof, snapshot (never shown for these) |
| What was done, decided and left open in a folder the last time, shown when a NEW chat or coding session is in that folder, with the one press that goes on from there (idea 04, phase 04-a) | **Last time** (the card's heading, "Last time (18 Nov)"); its lines are **Done**, **Decided** and **Still open**; the press is **Continue**, which sends "Continue where we left off in this folder." and names the chat or session it starts after the work it continues ("Reconcile March bank statement (continued)"); when nothing is open and the last work is over 30 days old, one quiet line, **Last here: 12 Mar** | pick-up card, resume, recap card (never shown) |
| The box the desktop app opens over any program with its key (Ctrl+Shift+Space unless another app holds it; the tray's item), and the small window its answer appears in, which stays on top until Esc or its close button (R2.2, idea 36, 36-a) | **Quick Ask** (the box and the window); the window's one way onward is **Continue in the main window**, which opens the same chat there; the box says **The answer opens here.** | quick task (kept as a search word), Spotlight, quick window (never shown) |
| The three presses under the Quick Ask box that add something to the question, and the chip each leaves (R3.18, idea 36, 36-b): what you copied, a picture of the window you were in, a file (also by dropping it on the box). Nothing is read until you press; what was added goes as a file with the question | **What I copied**, **My screen**, **Add a file**; the chips read **Copied text, 1,240 characters**, **Copied picture**, **Screen picture**, or the file's name | — |
| A small chat on the right of any page that knows the page (R3.16, idea 38, 38-a): opened from the title bar's quiet icon or Ctrl K, closed until opened and then remembered on this device; a sheet over the whole screen on a phone. A schedule paused from it until a day reads so on its row and its card | **Chat beside** (as Excel already says); its one way onward is **Open in Chat**; the empty panel says **Ask about this page, or ask for a change to it.**; a schedule paused until a day reads **Paused until 1 January 2027** | side panel, assistant, ride-along (kept as search words) |
| What Iron Jarvis was GIVEN from memory for one chat reply (your preferences, a client's, earlier work and its recap, notes, earlier chats, agent runs, files, project knowledge), listed under the reply (R2.7, idea 15, v1.567.0); never a claim about what the answer relied on | **From memory** (the small box beside the reply, and its heading); the quiet line under the reply is **From memory: 3**; each item starts with its kind: **Your preference**, **Kept for this client**, **Earlier work**, **Recap of earlier work**, **Memory**, **Note**, **Earlier chat**, **Agent run**, **File**, **Project knowledge**; past the five the box lists, **and 2 more in the reply's details**, and past the 24 a reply lists, **and 4 more not listed here**; fixing an item is **That's wrong**, then **Save** or **Forget it** (or **Cancel**), then **Fixed.** or **Forgotten.** with **Undo**, and after Undo **Put back as it was.**; where nothing could be recorded, **This one can't be undone here.**; the setting is **Show what memory gave a reply** ("Show briefly after a reply" / "Only when I press"); 15-b (R3.20): every kind has **That's wrong**: the field reads **What is right** (a preference's: **The right preference**), the second press is **Forget it** (a memory entry), **Withdraw it** (a recap) or **Don't bring this up again** (a note, an earlier chat, an agent run, a file, earlier work, project knowledge), done is **Withdrawn.** or **Won't be brought up again.**, a correction of what is kept elsewhere adds **Your words are kept as a preference.**, a note adds **It is not changed where it is kept.** and offers **Open where it is kept**; the Memory page lists them under **Not brought up again**, each with **Use again** (then **It will be used again.** and **Undo**) | recall, receipts, "I used", past chat, blocklist, hidden, ignored, excluded (never shown for these) |
| What people wrote on the pull request a Chat › Code session opened, read from GitHub with your own sign-in and shown in the session (R2.16, idea 26): a comment on a line, or a review's own words. Nothing is sent to GitHub but by your press on Push and reply | **review comment**, marked **from GitHub** on its line in the Changes tab; the session's line reads "3 review comments from sam arrived."; the one button is **Answer these**; each comment has **Set aside** (its Undo, **Bring back**, in the folded line **Set aside (1)** under the card, which also holds **Answered with no change (1)**); the quiet off switch is **Stop telling me about comments here** (its Undo, **Tell me again**); who wrote it: **owner**, **member**, **collaborator**, **from outside the repository**, **bot**. 26-b (R3.10): each answer is a commit of its own; the card's one press that sends anything is **Push and reply** (it pushes the branch and posts each ticked reply exactly as shown; its tick **Send this reply**); a reply drafted from the record reads **Changed in abc1234.** or **No change made.**; under it **The model's reason:** with its tick **Add the model's reason**; a reply sent reads **Replied on GitHub**, one GitHub did not take **Not posted: …**; the note **Nothing leaves this PC until you press Push and reply.** | PR comment, review thread, feedback, post replies (search words only) |
| A GitHub issue handed to the night shift by its label (26-c, idea 26): while a folder's switch is on, Iron Jarvis reads its repository's open issues that carry the label jarvis with your own GitHub CLI; one you labelled joins tonight's list, one labelled by anyone else waits for your press. Nothing is written to GitHub; the pull request you open in the morning says "Closes #12" | the switch **Queue issues labelled jarvis** (folded under **GitHub issues** on Tonight); a task's row **From issue #12**; an issue labelled by someone else **Labelled by sam: queue it?** with **Queue it** and **Not now**; the link to the issue's own page **On GitHub**; asked in chat, an offer answered Not now is **set aside** (never offered again; its Undo puts it back); the task's own words **Work on GitHub issue #12.** | issue watcher, issue sync, label queue (search words only) |
| A workflow step that refers to a value nothing gave it (no earlier step, no value given at the start, no signal by that name): the step does not run and its line reads **could not run: no value for Client** (the intelligence plan, release 3) | **could not run: no value for** and the name | unresolved, template, placeholder, variable, reference (never shown) |
| A step of a larger task that was done but whose check did not run (the checking model failed, or its answer could not be read): on the result line **Done. 1 step could not be checked.**, on a status badge **Done, 1 step not checked**, beside the step **could not be checked**, in the bell "finished. 1 step could not be checked" (the intelligence plan, release 4) | **could not be checked** (a badge shortens it to **not checked**) | unverified, not independently verified, verifier unavailable, judge (never shown) |
| The short record of a finished AGENT RUN (Done, Decided, Open lines under the run in Memory and in later chats in its folder), offered once on Improvements before Work recaps cover runs (idea 14, phase 14-b) | **recap**, as for chats; the setting is **Work recaps: agent runs**; the suggestion reads **Write a recap when an agent run finishes?** under the group **Recaps of agent runs**, with **Turn it on** and **Not now** | run summary, run reflection (never shown) |
| Something still to do in a folder, carried from the checked recaps of earlier work there until it is closed (idea 04, phase 04-b) | **open item**; the card lists them under **Still open**, oldest first (**Show N more**), each with one press, **Continue** ("Continue with the open item I picked in this folder."), and a **⋯** menu with **Done** and **No longer needed**; where later work seems to have done one: **This may be done. Mark it done?** with **Mark it done** and **Not yet**; what was closed in the last 14 days is under **Closed lately** (folded), each with **Reopen**, a settled one reading **Settled in the work it came from** | todo, action item, follow-up (never shown) |
| A client's whole picture, at the top of a client's page: each of its folders holding earlier work, with the last work there and every open item there; and on a project's Activity, what is still open in its folder (idea 04, phase 04-c) | the section is **Where things stand** ("The last work and what is still open in each of these folders, as a new chat there would pick it up."); each folder reads **Last time (12 Mar): …** and **Still open**, with one quiet press, **Continue** ("Opens a new chat in this folder and sends "Continue where we left off in this folder.""), and the folders not shown are **and 2 more folders with earlier work**; with none, **No earlier work on record in these folders yet.**; a folder that could not be read says **This folder's earlier work could not be read just now.**; the new chat says **Nothing was sent: no earlier work in this folder is on record for this chat.** when there is nothing there for it to continue, **Nothing was sent: this chat sees different earlier work in this folder than the client's page showed. Work kept Local only is told only to a Local only chat.** when its card shows other work, and **Nothing was sent: this folder is inside the project this chat has open, and a new chat in a project is told the project's own work instead.** when the folder is inside the chat's project; a project's Activity shows **Still open in this folder** only when something is | client dashboard, status board (never shown) |
| A suggestion Iron Jarvis makes from its own record of your work, with the facts it is based on beside it: an open item that has waited, work that did not finish and was never picked up, new files a watcher saw (idea 03, phase 03-a); at most 3 a day, no model | the group on Improvements is **Things Iron Jarvis noticed in your work**; each has three answers, **Yes**, **No** and **Stop suggesting this kind**; the bell's quiet row reads **Iron Jarvis noticed something in your work · Review**; the settings are **Suggestions about your work**, **Suggest open items that have waited**, **Suggest work that did not finish**, **Suggest work for new files a watcher saw** and **Suggestions about your work: most in a day** | proposal, notice, insight, nudge (never shown) |
| The same suggestion where you are (idea 03, phase 03-b): one quiet line under ONE reply in a chat whose folder is exactly the suggestion's (never beside another question or the morning line), and, only if you turn it on, one message to the two-way destinations you talk to Iron Jarvis from, answered with a number; never for Local only work or a client's folder | the line shows the suggestion's own sentence, its facts and **Yes**, **No**, **Stop suggesting this kind**; answered, it reads **OK. Iron Jarvis won't suggest this again.** or **Started in that folder. Its result will come back to this chat.** (a Yes that opens a chat goes there); the setting names the service: **Send suggestions to Slack** (two read **Send suggestions to Slack and Telegram**; with none set up yet, **Send suggestions to my two-way destination**); the message reads **Iron Jarvis noticed something in your work:** and the sentence, then **1. Yes**, **2. No**, **3. Stop suggesting this kind**, **Reply with a number.** (a suggestion whose Yes opens a chat lists 2 and 3 only, and says the Yes is given on the PC); the bell's quiet row reads as read once its line showed in chat | phone (never in the setting's name; "to my phone" stays a search word), push, nudge, notice (never shown) |
| The list a plain chat's fullness meter opens, and its title: what takes up the chat's room, part by part (coding sessions call theirs **Context**; the intelligence plan, release 6) | **What is filling this chat** | context breakdown, context usage, tokens, prompt size (never shown) |
| The parts of that list, in a plain chat | **Your messages and the replies**, **Files you attached**, **What Iron Jarvis remembered**, **Your project and folder**, **Iron Jarvis's own instructions**, **Tools it was given**, **Room left** | messages tokens, attachments, memory block, system prompt, tool definitions, free space (a coding session keeps its own words) |
| How big a part of a chat is, in that list and in the chat's answer to "why is this chat getting full?" | **about N%** of the chat's room (a sliver is **less than 1%**); for a chat that holds more than its room, the first line is **This chat holds more than this model can read at once**, each part is its share of everything the chat holds, **Room left** reads **none**, and a tools row says **about N% of the room** | N tokens, N k, an exact count (every size is an estimate) |
| How much of a chat the model did not have to read again, when the model did not say | **did not report** how much it reused | 0% cached, cache miss, no cache |
| The step a chat, coding session or agent run shows when Iron Jarvis reads another part of a long result it kept whole (the intelligence plan, release 8) | **Read more of a long result** (while it runs, **Reading more of a long result**) | kept result, handle, truncation, cut (never shown) |
| The one line under a chat reply or a task's result that made or changed a file, saying what Iron Jarvis itself did and found (the words a coding reply already uses, now for documents, spreadsheets and tasks; the intelligence plan, release 5) | **Checked by Iron Jarvis:** … (pressing it lists the checks; each says who checked: **by Iron Jarvis**, or by the model's name) | verified, validated, linted, QA passed, validator (never shown) |
| A plain fact Iron Jarvis read from a made file or from its own record of the work, and nothing else: it could not open the file, a cell holds an error value, a test ran to its end and failed, a file the task had to make is not there | **Problem** ("Problem in the spreadsheet: C7 holds #DIV/0!"; "Iron Jarvis could not open “letter.docx”") | failed validation, lint error |
| Something Iron Jarvis worked out itself or was told by a model, said with no verdict (a total that differs from the plain list above it, a formula it works out to an error, an empty document, no text found, a reply that may name a file no step wrote, a step or a review a model did not pass); in the warning colour, on the same line and in its list | **Worth a look:** … ("Worth a look: B4 says 650 and the cells above it add up to 600") | wrong total, mismatch, discrepancy, anomaly, warning, heuristic, inferred |
| Something Iron Jarvis could not check on a made file (protected with a password, held open by another program, too large, a formula it could not work out, words or cells its reader does not read, a test run that did not finish or could not be run, the check ran out of time), on the same line | **Not checked:** … and why | unverified, not validated |
| What Iron Jarvis says of a spreadsheet's formulas when it worked them out itself and none came to an error (always so for a spreadsheet Iron Jarvis wrote; beside **no error cells**, said when the file stands by the results saved in it) | **its 3 formulas work out** | formulas validated, recalculated, evaluated |
| How much one of your own models can take in at once, as measured on Model servers (the intelligence plan, release 9; a page is 3,000 characters) | **Holds about N pages at once** / **Holds at least N pages at once** | context window, tokens (never shown) |
| How fast one of your own models writes, as measured | **Writes about N words a second** | tokens per second, throughput |
| Iron Jarvis asking a model that keeps stumbling in a more guided form, said on the reply | **guiding it step by step** | fallback, guided rung, strict JSON |
| A model's measured tool use, on its card | **Uses tools well** / **Uses tools when guided step by step** / **Does not use tools reliably** | native rung, tool-calling score |
| One of your own model servers that reuses a chat only when the whole request before it is sent again, so Iron Jarvis sends an earlier message again with what it first added beside it, where it can (never for a chat on Auto, a pane, or a message that came with a file's text); on the model's card and in chat's answer about the model, only while it is so (v1.630.0) | **Where it can, Iron Jarvis sends this model server a chat's earlier messages exactly as it sent them before, so the server can reuse them. Long chats on it get full sooner.** | prompt cache, KV cache, prefix reuse, cached tokens, kept notes (never shown; "notes" means memory notes) |
| The background row while Iron Jarvis tries a model when the PC is idle | **Trying your own models** | probe, battery, benchmark |
| The line on a skill suggestion whose text passed every check when it was written and holds no client name, contact detail or figure from the work (the intelligence plan, release 10) | **No client names, contact details or figures from your work are in it.** (never "no names": only clients' names are checked) | verified, sanitized, scrubbed, PII-free, redacted, anonymized, no names |
| The line on a new skill suggestion that the night review tried on a throwaway copy of the work before showing it, counted from the tries (the skill tryouts plan, release A) | **Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3.**; a miss adds **Where it fell short: …**; one of them is a **try** (the Handbook's word). After a fix (release B): **Tried on a copy of your files. First version: 1 of 3. After a fix to step 3: 3 of 3.**; a fix that did worse: **A fix to step 3 did worse, 0 of 3, so it was not kept.** Release C adds: **Your own model (qwen3:8b on this PC) did it 3 of 3.** | tryout, practice copy, version 2 (never shown) |
| The offer, once a skill is added, to run the tasks it fits on the owner's own model that did it 3 of 3 (the skill tryouts plan, release C) | **Use your own model for the skill: name?** with **Yes, use it** / **Not now**; the group is **Skills your own model can do**; "on this PC" / "on your network" | local LLM, offload, route, provider, pin (never shown) |
| Teaching a skill from one chat the owner chose: a Claude Code or Codex chat in Chat › Code, or an Iron Jarvis chat's ⋯ menu (the skill tryouts plan, release D1) | **Teach this to Iron Jarvis**; the card's first line **Taught from your Claude Code chat “title”.**; tries on the owner's model add **with qwen3:8b on this PC**. Release D2: a try's commands run in **the sealed room**; not tried: **Not tried yet: trying work that runs commands needs Docker or Podman running on this PC.** / **Not tried: its commands only run on Windows, and the sealed room where tries run commands is Linux.** | distill, candidate, harness, session file, transcript, container, sandbox (never shown) |
| The setting naming the model a taught skill is tried on and moves to (the skill tryouts plan, release D3) | **Move taught work to** (service:model); its offer **Use gpt-5 for the skill: name?** | migrate, target model, offload, route (never shown) |
| Where an improvement approved in Improvements shows in Activity › Your day | **In Improvements**; its row **changed a skill: the skill “name”** | skill_update, proposal approved, refine |
| Going back to a skill's text before an approved improvement | **put back** (Your day's **Undo**; the note: **The version before is kept: Activity › Your day can put it back.**) | revert, rollback, restore, version history |
| A second model account reading finished work after the owner's yes, once per reply or task that made or changed a file (the intelligence plan, 5b) | **double-check** (the setting: **Second model double-check**; the line: **Double-checked by <model>:** …) | second opinion (on screen), verifier, judge, review pass, cross-check, LLM check |
| The once-only question that offers it | the card's own words: **Use <model> to double-check finished work? It reads the request, the reply and the files' text. About one small request per task on <account>.**; buttons **Yes, double-check** / **No** | opt in, enable verification, consent dialog |
| A pass when not every file was read whole | **it found nothing wrong in the N of M files it read in full** | checked everything, all files verified |
| The line while it runs | **<model> is double-checking this…** | pending, in progress, verifying |
| Running a saved workflow or one try of a goal once so it reads for real and changes nothing, then listing what it would have written, sent, asked or run (leap 06-b; joins the rule and schedule row of 06-a) | **rehearse**; one such run is a **rehearsal**; the press on its report is **Keep it** | Test, dry run, simulate |
| The line on a workflow's rehearsal that ended at its question (leap 06-b) | **It stopped where it would ask you, so what comes after was not rehearsed: …** | paused, parked, halted |
| The line on a workflow's rehearsal that ended where it needed what a held step would have made (06-b review) | **It stopped where it would decide using / work through what “W” would have made** / **would read what “W” would have written** | guessed, assumed |
| The line on a paused goal's rehearsal (06-b review) | **This goal is paused, so it will not run until you resume it.** | inactive, disabled |
| A goal from chat that one of your own agents works on, in tries, until it is done, and that stops at its budget (leap 08-a): the chat card's two lines, who decides it is done, the part of the spend that check made, and the pause at the budget (its card, its one bell row, its one line in its chat) | **Who works on it** (one of your agents, or **Iron Jarvis**); **Done when** (in your words); who decides: "Jarvis checks it after each try: …, then a second model tries to prove it is not done (one small model call per try, counted in the budget)." or **Only you can mark this done** (its one press: **Mark done**, with an Undo; afterwards "You marked this done."); the check's part: **Checker** ("Checker: $0.03 of the $0.41 used, 4 checks"); the pause: "**Budget reached:** $5.00 of $5.00. **Add more?**" with the one press **Add budget**, and its bell row "Your goal … paused at its budget"; chat's tool says **Started a goal** | owner, budget exhausted, refute (never shown for this) |
| A goal's list of what to do, kept from one try to the next: each try takes the next items, adds what it found and records what it finished; a try that stopped mid-item has it handed back at the start of the next (leap 08-b); on the goal's Autonomy card, the Overview strip's pill, chat's goal_list (with the items that failed and why) and each try's run page | **its list** ("**Its list:** 3 done, 1 doing, 4 still to do, 1 failed"); the quiet press **Show the list** / **Hide the list**; its groups **Doing**, **Still to do**, **Failed**, **Done** ("and 12 more"); while it is read **Reading the list…**, and when it cannot be **The list could not be read just now. Show it again in a moment.**; on a try's run page **The goal's list** ("The goal's list · 1 of 4 done", with **1 doing**, **1 still to do**, **1 failed**, **all items done**); the Undo of a goal's delete says "and its list (8 items)" or **its list could not be brought back** | worklist, board, claim, todo, pending, in progress (never shown for this) |
| What a goal's try says where Continue, Rerun, Retry and Add context would be, on its run page, its board card and its restart card in the bell (H-3): its list is worked only by the goal's own tries, each checked against the goal's budget before it starts; the daemon refuses those doors in the same words | **This run is one try of a goal: only the goal's own tries go on with its list. Goals are on Autonomy.** ("Autonomy" opens the page) | retry the try, continue it here (never shown for this) |
| The press for the failed items of a goal's list on a try's run page, while the goal still has tries to come (H-3 review 3): it puts them back among still to do and starts nothing; the goal's next try takes them up, checked against the goal's budget before it starts | **Open the N failed items again** ("Open the 1 failed item again"); after it **Opened N items again: the goal's next try takes them up.** ("Opened 1 item again: the goal's next try takes it up.") | re-run, reset, retry now (never shown for this) |
| The line on any rehearsal where a step read after a change that was held (leap 06-b) | **Steps after the first change were worked out without it, so the real run may differ.** | guessed, simulated, approximate |
| The chat's activity line for the `rehearse` tool (was "Rehearsed a rule or a schedule") | **Ran a rehearsal** / **Running a rehearsal** | dry-ran, simulated |
| A repeated job saved as tool steps that need no model | **Runs the same way each time, uses no model** | deterministic, tool steps, fixed steps, model-free |
| The value that changes each time the job runs | **Which file?** (the question, in the user's words) | input, parameter, variable |
| A workflow's earlier saved steps | **Earlier versions** (the press on the Workflows page), **earlier version**, **Put back** | revision, rollback, restore, version history, snapshot |
| Works with no internet connection | **works offline** | air-gapped, no egress |
| Before a long task starts, whether its account would run out, and where it starts instead (next leaps 46-b: a coding session's first message, a row on Tonight, a queued task's row in an agent's inbox, a hand-off's start, a custom agent's card) | the sentence reads **This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). Account A has 25% left (measured 3 minutes ago). Starting on Account B.**, or **…, so it will likely run out about halfway. It resets at 3:40 PM.**; a row on Tonight or in an agent's inbox says when the read was made as a clock time, **(measured at 12:57 PM)** (another day: **(measured at Thu 12:57 PM)**), where a message says **(measured 3 minutes ago)**; Undo of an answer to a task cancelled since reads **…was cancelled before it started, so there is nothing to put back.** (Tonight) or **…was cancelled, so there is nothing to put back.** (an agent's task); a window whose length is not known is **a usage window**; a task that waits (Tonight, an agent's inbox) offers **Start anyway** and, when the reset time is known, **Wait for the reset**; with no answer it reads **It starts by itself when a read shows room, or after Account A's reset at 3:40 PM unless a read then still finds it short.** (no reset known: **Waits for your Start anyway, or for a new read that shows room.**), after Wait for the reset **You chose Wait for the reset: it starts by itself after Account A's reset at 3:40 PM, or sooner when a read shows room.**, after Start anyway **Starts on its account at the next chance (you chose Start anyway).**; an agent's later tasks read **Waits behind “Write the summary”, which waits for its account.**; an agent's card reads **At this rate it uses its allowance about the 20th (estimated from this month so far).** | forecast, projection, quota, burn rate (never shown) |

Two-way is a per-destination *upgrade*, not a new noun (decided in the
messaging plan, shipped v1.136.0): the toggle that creates one reads
**"Chat with Iron Jarvis from this destination"**. "Gateway" and "messaging
platform" never shipped as user-visible words, so they are not search aliases
in `lib/nav.ts` — they are retired-on-arrival; if one ever gets added to
search, it goes in as an alias only.

### mission → objective, and the round table moves to chat (v1.309.0)

Since v1.308.0 the Agents page is one composer: you give Jarvis **one
objective** and the team works it. The screen already said "objective"
("Recent objectives", "Your objective"), while search, the Guide and this
table still described the Agents page as a round table where agents "talk it
out" — so a user who typed what they saw found nothing, and the Guide
confidently described a screen that no longer exists. **objective** is the
user's word; "mission" survives in the URL (`/agents?mission=<id>`) and the
API (`/missions`) and is kept as a search alias. The round table did not
vanish — it is the panel that answers an `@`-mention in chat — so its row
stays, re-scoped to where it lives now.

### One unit of work, one demo, one Iron Jarvis (v1.357.0)

The readiness audit counted the names a new user met for ONE thing. A piece
of work was a session, a run, a task, an objective, a Mission, a job and an
assignment; the demo model had six names ("Mock answer", "offline mock",
"Simulated mode", "the offline demo", "the built-in offline model", "Demo
replies"); Build said terminal on one line and pane on the next; a dozen
error lines still said "the daemon". So:

- **task** is the unit of work. A **run** is one attempt at a task (a task
  that is retried has two runs). The team's one task is still an
  **objective** (row above). "Session" is the engine's record of a run and
  names the Advanced Sessions page. It is NOT retired yet: about 120 other
  lines still say it (the run page, the board, the bell's message row), so
  the scanner does not police it; folding those into task/run is a later
  wave's job, and this note goes when it ships.
- A task another Jarvis sent reads **From <caller>** wherever its origin is
  shown (origin `remote:<caller>`, `OriginChip.originLabel` and the bell).
- The **demo model** is the one name for the scripted stand-in, and every
  surface takes its words from `dashboard/lib/demoWords.ts`. Iron Jarvis's
  own sentences say the same: the note under a demo reply in chat (both
  lanes), a teammate's route note, the browser sidebar's line, the
  connections registry's name for the row and the refusals that need a real
  model. `tests/test_one_vocabulary_v13570.py` reads `demoWords.ts` and
  drives each one.
- **Iron Jarvis** is the program; a version too old for a feature is "this
  version of Iron Jarvis". A real file name (`daemon.log`) is a file name.
- **terminal** is one window on the Build page; the page itself is Build.
  The Windows toast and the update dialog say terminal (and background
  **task**) like the bell (`desktop/main.js`, pinned beside
  `lib/paneAsks.ts`).

`dashboard/__tests__/vocabulary.test.ts` now SCANS: every string literal and
JSX text node in `dashboard/app`, `components` and `lib` is read through the
TypeScript parser (`__tests__/helpers/retiredWords.ts`) and a retired word in
anything a user can read fails the test. Comments, ids, test ids, routes,
object keys, comparisons, matcher arguments and search aliases are not prose
and are skipped by rule. One shape cannot be told from an id and is not read:
a single lower-case word kept in a variable or an object value and shown
later (`{ mcp: "pack" }` then `{LABEL[k]}`) — write a label capitalised or in
a sentence and the scan sees it. The few deliberate uses are listed in the test's
allowlist, each with a one-line reason, and an allowlist entry that no longer
matches anything fails too (so a fixed line takes its entry with it).

### Beyond the dashboard (v1.358.0)

The dashboard scan reads only `dashboard/app`, `components` and `lib`, so the
words Iron Jarvis and its desktop shell write THEMSELVES still reached people
unchecked: the tray said "the daemon keeps stalling", the startup dialog's
title was "Iron Jarvis — daemon did not start", a schedule with no reason
pointed at "the daemon log". `tests/test_vocabulary_beyond_dashboard_v13580.py`
is the same rule on the other side, reading the SAME retired-word list
(`dashboard/__tests__/helpers/retiredWords.ts`, parsed, never copied):

- **desktop/main.js** — every string a person can read (tray tooltips,
  Windows notifications, dialogs, menu labels, the startup-failure reasons
  shown under "Details:"). Log lines (`desktopLog`, `fileLogger`, `console`)
  and ids with no space and no capital (`"daemon"`, `"pane:"`) are code and
  are skipped, exactly like the dashboard scan. The crash-loop words are also
  driven under node with the code's own label, because a `${label}` piece is
  invisible to a static read.
- **settings/schema.py** — every label, help line, option label, group name
  and placeholder (search aliases are kept on purpose and not read).
- **scheduling/run_outcome.py** and **comm/notifier.py** — every sentence
  they hold (docstrings, log calls, dict keys and comparisons are not read).

Its allowlist works like the dashboard's: each entry names its file, a piece
of its text and why, and an entry that no longer matches anything fails.
The program is **Iron Jarvis** in all of these; where the desktop has to tell
its two children apart, the window's own server is **the Iron Jarvis
dashboard**.

### Everything Iron Jarvis answers (v1.360.0)

The v1.358.0 scan still read a FIXED list of daemon files, so sentences
outside it reached people in retired words: the Status map's "N of M tool
packs running" and "N open panes", an extension's failure reason "the pack's
server couldn't be reached" (with a fix pointing at "Tools → Connected
packs"), the queue's "no assignment …" / "assign the job to a worker agent",
"This mission is still running", "no such connector", "check the daemon
logs". `tests/test_vocabulary_daemon_answers_v13600.py` widens it two ways,
so a new sentence is read the day it lands:

- **every sentence** in every `daemon/routes/*.py` (a glob, not a list), the
  extension failure words (`mcp/tools.py`), the import door
  (`mcp/import_config.py`, `import_sources.py`, `pack_door.py`), the request
  models' 422 sentences (`daemon/schemas.py`), the Directory's card lines
  (`connectors/service.py`) and the queue (`assignments/`);
- **every answer position** anywhere else in `src/iron_jarvis`: an
  exception's message (`HTTPException(detail=…)`, `ValueError("…")` — a route
  hands `str(exc)` back) and any value under an answer key (`detail`,
  `reason`, `fix`, `note`, `error`, `summary`, `title`, `message`, `hint`,
  `words`, `held_reason`, `blocked_reason`, `why`).

Its `ALLOW` holds the deliberate uses (a stored vault description the Secrets
page reads as a marker, a prompt only the model reads, the file name
`daemon.log`); its `PENDING` holds lines in files a wave's lane did not own,
reworded by the integrator and deleted with their fix. The words that
replaced the retired ones: an MCP server is an **extension** ("the
extension's server exited", "Tools → Connected extensions", "N of M
extensions running"); a Build window is a **terminal** ("N open terminals",
"This terminal's shell has ended — open a new terminal."); a queued unit of
work is a **queued task** ("no queued task 'x'", "the supervisor cannot take
a queued task"); the team's one task is an **objective** ("objective not
found"); a Directory row is a **connection** ("no such connection"). Ids,
keys, routes and API fields (`assignment_id`, `/assignments`, the
`pack_restart` tool) are the wire and keep their names. "plug-in" is retired
here but not on the scanner's word list, so the run-without-asking note
("extension tools") is pinned by hand.

### IJ harness → Coding sessions (harness gaps, after v1.388.2)

Build has two views. The second — where Jarvis works on code in a folder,
one conversation per session, and keeps going when you leave — shipped as
the **IJ harness** (v1.369.0), the engine room's name for the thing that
drives a coding model. The v1.388.0 re-audit (0g.6) found it on Build's view
switch, the view's sidebar, the bell ("A change to a harness file is
suggested") and two terminal refusals ("relaunch the harness"), and no Help
entry at all. The user's word is **Coding sessions** (confirmed 2026-10-25):
the switch reads "Terminals | Coding sessions", one session is "a coding
session", and "New session" stays inside the view. What runs in a Build
terminal (Claude Code, Codex) is **the coding tool** ("start the coding tool
again in the Build terminal"). Build's one-line blurb (Ctrl K, Everything,
Help) names both views.

The dashboard reads the name from ONE place, `dashboard/lib/buildWords.ts`,
so a different choice is a two-line change. "IJ harness" and "harness" stay
search aliases on Build (`lib/nav.ts`). "harness" is on the scanners' retired
list; the deliberate uses are allowlisted with a reason: the real
`.ironjarvis/harness` folder and its files (a folder name is a name), the
`/history` API's `harness` parameter, the `ironjarvis bench-harness`
developer command, and two programming-error messages no request can reach.
The wire is unchanged: the `harness/` package, `ij.build.shape` value
`"harness"`, test ids and routes. "Build session" (a session in Build) is not
retired yet; it is still written in the bell, the desktop notices and the
daemon's sentences, and a later wave folds it into "coding session".

### Coding sessions → Chat › Code (v1.406.0)

The user's decision (2026-10-29): Build keeps only the terminals, and the
coding sessions moved to the CHAT page, behind a switch at its top that
reads **Chat | Code**. The view is **Code** (`CODE_VIEW_NAME`), the list of
sessions is still **Coding sessions** (`CODING_SESSIONS_LIST`), one is still
**a coding session**, and where they live is written **Chat › Code**
(`CODING_SESSIONS_PLACE`). The notices that said "Build session" in the bell,
the desktop app and the daemon ("Your Build session finished", "A Build
session is waiting for your OK", "Open the Build session") now say "coding
session"; "Build session" survives only in code comments and the daemon's own
internal sentences. "IJ harness", "harness" and "coding session" are search
aliases on **Chat** now, and Ctrl K has a row for **Code** itself.

### Two Code views, told apart by the tool (v1.420.0)

v1.409.0 gave Build a **Code | Terminal** switch of its own: Build › Code is
the user's OWN Claude Code, Codex, Pi, OpenCode or Grok, driven from a view,
while Chat › Code is Jarvis writing the code itself. Both were "Code", and
Running now called a session of either "Coding session". The decision
(fix plan 2026-10-31, D6, accepted as proposed): both views keep the name
**Code** — each lives under its own page, and the page names it — and a row
that must tell them apart names the TOOL in brackets: **Coding session
(Jarvis)** for Chat › Code, **Coding session (Claude Code)** / **(Codex)** /
**(Pi)** / **(OpenCode)** / **(Grok)** for Build › Code
(`lib/buildWords.codingSessionWith`). A Build › Code row whose tool is not
known is a plain "Coding session" — never a guess. Build's blurb names the
terminals AND its Code view, and "code", "claude code" and "codex" find Build
in search ("code" finds Chat too).

The same wave retired the engine-room words the audit listed from the
dashboard: **worktree** → "its own copy of the folder", **Iron-Proxy** on the
coding surfaces → "your accounts" / "the account manager", **no safe
inverse** → "can't be undone", "Attaching to sessions…" → "Opening your
terminals…", and a stopped run left the red Failed lane for a grey
**Stopped** lane on the Session board. "worktree" and "no safe inverse" are
on the dashboard scan's `RETIRED_ON_SCREEN` list only, because the daemon's
own sentences (other lanes' files) still say them; each moves into `RETIRED`
(which the Python scans read too) when the daemon's last one is reworded.

The approval levels are named by what they do (decision D3): the default is
**Ask before commands** (it edits files freely and asks before a command; in
Build › Code "Ask first" asks before a file change too, so one name meant two
things), **Auto** decides each step with its own safety check (v1.420.0
named it "Auto (its own safety check)"; since v1.430.0 the menu shows names
only and that sentence is part of what the level does), and **Don't ask**
names what it covers and what still asks. The old words still find their
level in chat (`settings/tools._RETIRED_OPTION_WORDS`).

## Reserved

- **Pack** — reserved for the future staff-export bundle ("hand your setup to
  firm staff as a Pack", decided 2026-07-25). Do not use it for anything else;
  freeing this word was the point of renaming MCP packs away from "pack".

### plug-in → extension (v1.216.0)

From a UX review of the Tools page: *"'Plug-ins (MCP)' is insider jargon on a
first-run screen."* The word was chosen to free up "pack", which it did — but
it never told a first-time reader what the thing IS, and the page it leads is
the one place a new user meets the concept.

**extension** is the word the surrounding software already uses for "a separate
program that adds abilities" (browsers, editors, IDEs), so it arrives already
understood. The section that hosts them says *Extensions* and keeps the
protocol in a parenthetical for people who know it: MCP is the wire, not the
noun. "plug-in" joins "tool pack" as a retired word kept as a search alias, so
anyone who learned the old name still finds the page.

### Computer Control → Browser, and why the add-on is not an "extension" (v1.235.0)

Two things arrived at once and the second one nearly broke the rule above.

The page at `/computeruse` was called **Computer Control**, which described the
mechanism (a headless Chromium the app drives) rather than the thing the user
came for. It is now **Browser**, and it hosts two modes with two names: **Your
browser**, the Chrome the user is logged into, reached through an add-on they
load themselves; and **Jarvis browser**, a profile the app owns, which is phase
2 and says so. The route stays `/computeruse` — identities are contracts, see
the three-layer rule below.

The trap: the thing you load into Chrome is, in Chrome's own words, an
extension — and **extension** was already spent here on an MCP server
(v1.216.0, above). One word cannot mean two things on the same screen, and the
MCP meaning is older, load-bearing, and printed on a page users already know.
So the browser side yields: it is the **browser add-on** everywhere a user can
read it. Engineering identifiers keep Chrome's word (`extensions/chrome/`,
`extension_id`, `chrome-extension://`) because those are the wire, not the
noun.

## The three-layer rule

1. **What users read** (titles, labels, copy, tooltips, toasts) — follows this
   table, no exceptions.
2. **The wire** (API routes, request fields, config keys, source *names* like
   the builtin `brain`) — never renamed for vocabulary reasons; identities are
   contracts.
3. **What the model reads** (tool descriptions, system prompts) — should follow
   the table too, because the model's replies teach users vocabulary; migrate
   deliberately and re-test agent behaviour when you do (phase 2, open).

## Allowed exceptions

- Third-party concepts keep their own names: a **Slack channel** is Slack's
  word; a **Notion database** is Notion's.
- Identifiers shown as identifiers (the `brain` source id in a picker) are
  data, not prose.

## When search vocabulary changes

Every rename adds the OLD word to the page's `aliases` in `dashboard/lib/nav.ts`
— muscle memory must keep working forever. `nav.test.ts` pins the friction
aliases; extend it when you retire a word.
