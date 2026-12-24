<div align="center">

# <img src="desktop/assets/icon.png" alt="" width="56" height="56" align="absmiddle"> IRON JARVIS

[![Tests](https://github.com/RealDealCPA-VR/Iron-Jarvis/actions/workflows/release.yml/badge.svg)](https://github.com/RealDealCPA-VR/Iron-Jarvis/actions/workflows/release.yml)
[![Download](https://img.shields.io/badge/download-latest%20release-2ea44f)](https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest)
![Platforms](https://img.shields.io/badge/desktop-Windows%20%7C%20Linux%20%28preview%29-0078D4)
[![Docs](https://img.shields.io/badge/docs-Mintlify-5b4dff)](https://realdealcpa-ai-ij.mintlify.app)
[![License](https://img.shields.io/badge/license-Apache--2.0%20%2B%20Commons%20Clause-blue)](LICENSE)

### Put your AI to work — in the AI operating system you actually own.

**Your plans. Your local models. Your coding agents. Your files. One desktop app on your own PC.**

*Built inside an accounting firm for real client documents. No Iron Jarvis account, no cloud server, nothing to sign up for.*

[**Download for Windows & Linux**](https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest) · [**Documentation**](https://realdealcpa-ai-ij.mintlify.app) · [**The Handbook**](docs/HANDBOOK.md)

</div>

---

Claude Code writes code. Codex writes code. Antigravity, Grok, Pi and OpenCode each live in their own window. Local models sit on your GPUs. ChatGPT and Claude live in browser tabs. Every tool keeps its own memory, its own permissions, its own logins and no idea what the others just did.

**Iron Jarvis is the desktop layer that turns them into one system.** It gives every tool shared projects, strict client walls, memory that compounds across sessions, browser and desktop control, overnight coding in sealed rooms, and a verifiable receipt with **Undo** for everything that happened — on **your** computer.

Bring the **Claude** or **ChatGPT** plans you already pay for, any API key, or models running on your own GPUs. Or open it completely offline with the built-in demo model.

<div align="center">

![Chat reconciling Q4 bank statements with a native chart, sortable table, kept versions and an honest receipt](dashboard/proof/readme-chat.png)

*Client work in **Chat**: attached PDFs, a native chart and sortable table, a kept earlier version (**‹ 2 / 2 ›**), **Local only**, and an honest receipt showing which model answered, which tools ran and which files changed. (Sample data.)*

</div>

## Three jobs, one desktop app

| Surface | What it does for you |
|---|---|
| **🛠️ Code (`Build › Code` & `Chat › Code`)** | Run **Claude Code, Codex, Antigravity, Grok, Pi and OpenCode** side by side — or Jarvis's own coding harness on any local or cloud model — with live diffs, **The Council**, **Model Team**, **Checked by Iron Jarvis** test proof, **Night Shift** in sealed rooms, and multi-account rollover. |
| **📄 Office, Clients & Desktop** | Work directly on PDFs and live **Excel, Word and PowerPoint** files, genuinely **redact PII from PDFs**, isolate every client's notes and tasks under **Clients**, lock sensitive work to **Local only**, and let Jarvis read or act inside real desktop programs and browsers with per-app consent. |
| **🧠 Memory, Plug-ins & Your Whole Setup** | Delegate **Objectives** to specialist agents, let **Improvements** turn repeated work into tested skills, toggle **Plug-ins** per project (including zero-OAuth local cloud folders), control work from your **phone**, and pair your **other computers** to share models and offload tasks. |

<div align="center">

![Build Code driving real coding agents side by side with unified diffs and Checked by Iron Jarvis test proof](dashboard/proof/readme-build.png)

***Build › Code**: Claude Code, Codex, Antigravity and Grok in one workspace — live diffs, branch controls, and **Checked by Iron Jarvis** running the folder's own test suite independently after each reply. (Sample data.)*

</div>

---

## ✨ Highlights

### 🛠️ One home for every coding agent
- **Every coding agent, one workspace.** **Build › Code** drives **Claude Code, Codex, Antigravity, Grok, Pi and OpenCode** as the real tools underneath — keeping their own skills, slash commands and resumable history (`claude --resume` still works in a terminal). **Chat › Code** is Iron Jarvis's own coding harness on any model you connect, local servers included.
- **Your existing coding chats come with you.** Chats you had in Claude Code or Codex show up in Iron Jarvis's chat list and count toward memory in that folder. Switch coding tools mid-session without losing the thread, and work on **its own branch** with **Commit**, **Open a pull request**, and **Fix failed checks** right under the reply.
- **Checked by Iron Jarvis.** After a coding reply changes files, Iron Jarvis runs the folder's own test suite itself and prints the real result under the reply — never trusting a model that says *"tests pass"*.
- **The Council & Model Team.** Ask **the council** to tackle one tough task across several coding tools or models in parallel and have a reviewer compare the passing diffs. Or assign a **Model Team** with enforced **lead** (plans/checks, never edits), **worker** (writes code), and **reviewer** roles — trying your local models first.
- **Many accounts, one switch.** The bundled [Iron-Proxy](https://github.com/RealDealCPA-VR/Iron-Proxy) holds multiple Claude Code, Codex or Grok logins with live usage meters. When one account hits its limit, work waits for the reset or continues on another account in your group — never silently jumping to another provider.
- **Real tiled terminals too.** Live shells and CLIs keep running when you switch pages, with one-press **Check this folder** when a tool finishes editing.

### 🌙 Night Shift, in sealed rooms
- **Queue work tonight, review clean branches tomorrow.** Each overnight coding task runs on its own branch inside a **sealed room** (a built-in lightweight Linux sandbox on Windows with no Docker required; zero-download isolation on Linux).
- **Tonight's plan.** Before the night window opens, Iron Jarvis forecasts usage across your accounts and local models so tasks don't stall halfway through a limit.
- **Morning review, never auto-merged.** Secrets and huge files are screened out before committing. The morning summary pairs every branch with its test proof and **Merge all that passed**, **Settle it** (resolves branch clashes on a fresh branch and re-tests), **Open a pull request**, or **Throw away**. **Emergency stop** halts everything instantly.

### 📄 Built for real office, client & desktop work
- **Live Microsoft Office & documents.** Read and write PDF, Word, Excel, PowerPoint, CSV and Markdown. Edit selected cells in a live **Excel** sheet, selected text in **Word**, or slides in **PowerPoint** right beside the chat — and click any figure in a generated document to jump to the source it came from.
- **Real PDF PII redaction.** Deletes SSNs, EINs, account numbers and names from the actual PDF bytes (never a black box drawn over readable text) and re-reads every page to prove the text is gone.
- **Strict client walls.** **Clients** notices client folders, asks once to confirm, and keeps one client's notes, undo records, coding work and tasks strictly walled off from every other client.
- **Desktop programs, with guardrails.** Let Jarvis **read** or **act** inside real desktop windows on your PC — controlled per program (*No / Read only / Read and act*), with visible screen borders, password fields never read, an always-on **Stop Jarvis** button, and scheduled **recorded tasks**.
- **Creative studio.** Generate images, video, music and speech directly from chat or the Creative workspace.

### 💬 One chat that runs the whole app
- **Just ask.** *"Make a project for the Johnson audit."* *"Keep this chat on my PC."* *"Every Monday at 8, summarize unread client email."* Chat sets up settings, projects, agents, schedules, Plug-ins and Local only itself — showing a confirmation card first, with **Undo** on every change, and a one-press button to the exact page whenever a vendor login or admin step is needed.
- **Nothing gets lost.** No mode picker: quick questions answer fast, while multi-step file and tool work escalates automatically with the reason shown. Editing a prompt or pressing Try again preserves earlier replies (**‹ 1 / 2 ›**). Steer mid-reply, queue follow-ups (**Ctrl+Enter**), and **Continue** anything cut off by a restart.
- **Quick Ask & offline voice.** Press **Ctrl+Shift+Space** from any program to get answers right inside a compact overlay (attach clipboard, screen or files; close it mid-answer and it finishes in the background). Offline dictation (Vosk), natural local read-aloud you can interrupt by speaking, hold-to-talk from any app, and optional **"Hey Jarvis"** wake word all run locally with no cloud key.

<div align="center">

![Ctrl K command palette finding pages, skills, notes and Ask Iron Jarvis](dashboard/proof/readme-search.png)

***Ctrl K** reaches every page, skill, chat, note and buried setting, can run simple requests right inside the box, and always ends with **Ask Iron Jarvis**.*

</div>

### 🧠 Memory that compounds — and a Jarvis that improves itself
- **One you, every model.** The **You** page sets how answers should read across every cloud and local model. Say *"from now on…"* and it remembers; correct it the same way twice and it asks once whether to keep the rule.
- **Memory you can see, search and own.** Four memory layers plus **Add a memory base** (local folders, Obsidian vaults, Notion, cloud drives, SSH, or MCP memory servers) and one-step **import from ChatGPT, Claude, Gemini or Grok**. A **bundled offline search-by-meaning model** (`all-MiniLM-L6-v2`) indexes your memory and past chats locally from day one — all interactive in a **3D memory graph**.
- **Self-improving, on your terms.** **Improvements** notices tasks you repeat by the third time, drafts reusable skills (or zero-model automations), tests them in a sealed room before showing you, coaches custom agents, tracks whether accepted tweaks actually helped, and offers **Undo** if they didn't.

<div align="center">

![3D memory graph powered by the bundled local all-MiniLM-L6-v2 search model](dashboard/proof/readme-memory-graph.png)

*The **3D memory graph** powered by the bundled local `all-MiniLM-L6-v2` semantic model (no cloud keys): lessons, memories and notes linked by real semantic similarity (dashed) and your own manual links (solid).*

</div>

### 🔌 Plug-ins, browsers, phone & your other computers
- 🧩 **Plug-ins, in one place.** Every extension (MCP server), web service, memory base and desktop program lives on **Plug-ins** with per-project on/off switches, reach approvals and **Undo**. Import MCP servers straight from Claude Desktop, Claude Code, Codex, Cursor or VS Code (secrets go straight into the encrypted vault), or connect OneDrive, Google Drive or Dropbox in one click via local synced folders with zero OAuth.
- 🔁 **Two-way interop.** Let **Claude Desktop, Claude Code or Codex** invoke your saved Iron Jarvis workflows and PDF redaction directly through Iron Jarvis's built-in MCP bridge.
- 🌐 **Your own browser, as a capability.** The installer ships a small browser **add-on** for Chrome or Edge. Pair it and ask about the page in front of you, or let it click, type and navigate. Anything destructive or transactional stops and asks first, page text is treated as data, and whatever harness you pick in **Build** drives the *same* browser through the same gates. Need scheduled unattended runs? **Jarvis browser** keeps its own browser profile for **recorded tasks** with step-by-step proof.
- 💻 **Paired computers.** Link another PC running Iron Jarvis with a six-digit pairing code to borrow its local GPUs/models, send chats or coding sessions across machines, route queued work to whichever machine is free, and trigger Emergency Stop across all of them.
- 📱 **Your phone.** Install Iron Jarvis on your phone's home screen with push alerts, text it over **Telegram, Slack or email** behind a sender allowlist, send photos/files/voice notes and receive finished files back, or toggle **Remote** in **Chat › Code** to watch, steer and approve coding runs from anywhere.
- 🤖 **Objectives & automations.** Give the team one **objective** to split across specialist agents, hire budgeted custom agents, or build visual workflows, schedules, webhooks, **Rules** and folder **Watchers** — all rehearsed before running for real.
- 🖥️ **Your own GPUs, watched live.** First-class support for Ollama, LM Studio, vLLM, oMLX, TensorFold, Strata and any OpenAI-compatible server — live tokens/sec, VRAM, queues and context windows, with honest readouts instead of fake zeros.

### 🛡️ Trust you can verify
- 🧾 **The roster is the contract, no cloud by fallback, honest outcomes.** An agent or chat can only call the tools it was given; anything else is refused and logged as *not armed*. A local model that is down or errors refuses **by name** instead of failing over to a cloud API (`local_primary_policy = refuse` by default; Auto is the one route that may substitute). And every finished run carries an outcome beside its status (*completed*, *with failures* or *needs you*) taken from the ledger, never from the model's closing paragraph.
- **Built for sensitive work.** Turn on **Local only** and that chat stays on this PC or your own network; anything outward-facing asks first. **Microsoft 365** connects locked down: read and draft only, tamper-checked, one account, and only in Local only chats. Secrets go on a secure card straight into the Fernet-encrypted vault — never into chat, tool arguments or logs.
- **The bell** lists every run that is waiting for you, and an ask nobody answered ends up on the session's outcome (*needs you*), not in a forgotten corner.
- **Untrusted context stays data.** Web pages, attachments, project notes, outside skills, memory and tool results are screened for hidden instructions before a model sees them. Work arriving from your phone or touching flagged content runs with reduced powers.
- **Activity & Your day.** Every action, file write, token, cost and decision is recorded and replayable — with one-click **Undo** under replies and across your day.

---

## ⚡ Engineered to stay light — and proven offline

Measured on our own daily-driver PC and release CI:

- **65,600+ offline tests gate every release.** Over **51,800 backend tests** (30 CI shards) and **13,700 dashboard tests** (3 shards) run completely offline with zero API keys before any installer can publish. Check live status on the [Tests badge](https://github.com/RealDealCPA-VR/Iron-Jarvis/actions/workflows/release.yml).
- **Direct MCP extensions.** With four MCP extensions running, Iron Jarvis dropped from **19 processes to 8** and **774 MB to 415 MB RAM** by skipping idle npx/uvx wrappers (npx startup **0.5–0.7 s** vs 2.3–3.1 s).
- **0.08% idle CPU** across eight live Build terminals (down from pinning a full CPU core).
- **Rehearsed self-updates.** Every release rehearses updating cleanly from the prior version before publishing.

---

## 📦 Install

### 🪟 Windows desktop app (recommended, zero dependencies)

1. **Download** `Iron-Jarvis-Setup-<version>.exe` from the **[latest release](https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest)**. Ignore `.blockmap` and `latest.yml`; the updater uses those.
2. **Install.** Signed by **RealDealCPA.Ai LLC** ([how signing works](docs/SIGNING.md)). If Windows shows *"Windows protected your PC"* on a brand-new release, verify the publisher reads **RealDealCPA.Ai LLC**, then click **More info → Run anyway**.
3. **Connect a model.** If you're signed in to Claude Code or Codex, or running Ollama locally, the empty chat offers it in one press — it never chooses for you. You can also sign in to Claude Code, Codex or Grok inside the app, add an API key (Anthropic, OpenAI, Google Gemini, xAI, OpenRouter), or connect a local model server under **Settings → Connections**. Until you pick one, a **Demo replies** strip notes that answers come from the built-in demo model.

Iron Jarvis inherits your subscription through your logged-in CLI; it never sees your account password.

### 🐧 Linux desktop app (preview)

Download from the **[latest release](https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest)**:
- **`Iron-Jarvis-amd64.deb`** for Ubuntu, Debian and Mint
- **`Iron-Jarvis-x86_64.AppImage`** for any other x86_64 Linux distro (`chmod +x` and run)

Both pass the full Linux test suite and auto-update via `latest-linux.yml` (ignore `latest-linux.yml` when downloading).

### Day to day & recovery
- **Closing the window keeps Iron Jarvis in the tray** so schedules, watchers and Night Shift keep running. Reopen from the tray or with **Ctrl+Shift+J**; **Ctrl+Shift+Space** opens **Quick Ask** from anywhere.
- **Automatic updates** download in the background and install only when you click **Restart to update**. Prefer slower, vetted updates? Switch to **Stable** under **Settings → System**.
- **Your data lives in `%APPDATA%\Iron Jarvis`** (Windows) and survives updates and reinstalls.
- **If something looks wrong:** *"Iron Jarvis isn't responding"* only appears after two missed polls, and your chats and files are saved while it shows. Anything cut off by a restart waits in the bell with **Continue**. If it persists, quit from the tray and relaunch (or tray → **Restart Iron Jarvis**), then use **Settings → Maintenance → Copy diagnostics / Open logs folder**. CLI recovery commands (`ironjarvis doctor`, `repair`, `rollback`, `reset-config`, `backup` / `restore`) work even if the background service won't start.

### 💻 From source (Windows / Linux / macOS)

Requires **Python 3.12+**, [uv](https://docs.astral.sh/uv/), **Node 20+** and [pnpm](https://pnpm.io/).

```bash
git clone https://github.com/RealDealCPA-VR/Iron-Jarvis && cd Iron-Jarvis
uv sync --extra dev
cd dashboard && pnpm install && pnpm build && cd ..
uv run ironjarvis up          # starts Iron Jarvis + dashboard and opens your browser
```

No keys? `uv run ironjarvis demo` runs end to end with the built-in demo model. For self-hosted server deployments, see [`DEPLOY.md`](DEPLOY.md) (read the security checklist first).

---

## 🏗️ Under the hood

```
Desktop (Electron · Windows & Linux) ── tray · signed auto-updates · hotkeys · Quick Ask · wake word
   ├─ Dashboard (Next.js 15) ── Chat (Chat | Code) · Build (Code | Terminal) · Plug-ins · Memory Graph · Clients · Everything
   └─ Daemon (FastAPI, 127.0.0.1:8787, token-protected)
        ├─ Router       ── strict local refusal · circuit breaker · Iron-Proxy multi-account · paired PCs
        ├─ Coding       ── Claude Code · Codex · Antigravity · Grok · Pi · OpenCode · Council · Model Team · Night Shift (sealed rooms)
        ├─ Agents       ── Objectives · specialist roster · Improvements coach · trust posture · rehearsals
        ├─ Office & OS  ── PDF real redaction · live Excel/Word/PowerPoint · desktop programs · Your browser & Jarvis browser
        ├─ Tools & MCP  ── fail-closed permissions · Undo journal · sandbox · Plug-ins · outbound MCP bridge
        ├─ Memory       ── 4 layers · memory bases · bundled all-MiniLM-L6-v2 · Clients isolation · 3D graph
        └─ Automations  ── schedules · visual workflows · webhooks · Rules · Watchers · phone & two-way channels
   SQLite (WAL, self-healing migrations) · Fernet-encrypted vault · bundled Vosk offline STT & local TTS
```

## 📚 Learn more

- **[Documentation](https://realdealcpa-ai-ij.mintlify.app)** — quickstart, guides, trust model and setup walkthroughs.
- **[The Handbook](docs/HANDBOOK.md)** — exhaustive reference covering every surface, guarantee and recovery flow.
- **[Recommended settings](docs/RECOMMENDED-SETTINGS.md)** — a tuned daily-driver setup.
- **[All releases](https://github.com/RealDealCPA-VR/Iron-Jarvis/releases)** — Windows installers, Linux preview packages and release notes.

## License

**Free to use**, personally or inside your business, under [Apache 2.0 with the Commons Clause](LICENSE). You may use, modify and share it. You may **not sell it**, offer it as a paid or hosted service, or sell products whose value comes substantially from it. That makes it *source-available*, not OSI open source. Want a commercial license? Open an issue and ask.

<div align="center">

**Iron Jarvis** — *the AI operating system you actually own.*

</div>
