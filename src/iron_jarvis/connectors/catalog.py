"""The Connector Marketplace catalog (CX-01) — and, since v1.357.0 (G82), the
ONE catalog of packs: the Tools page's ``GET /mcp/catalog`` is built from it
(:func:`mcp_catalog_rows`).

A single, curated gallery of everything Iron Jarvis can connect to — MCP servers
(Slack/GitHub/Postgres/…), OAuth apps (Drive/Dropbox/…), and API-key services
(Pixio) — each with a glyph, a plain-English *what this unlocks*, the permissions
it wants, and how it connects. The catalog carries NO secrets: a token the user
supplies is stored in the encrypted vault and injected at launch.

This module is pure data + light helpers (no I/O), so it imports cheaply and is
trivially testable. :mod:`iron_jarvis.connectors.service` turns a catalog entry
into a live connection and reports its status.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: How a connector is wired up.
CONNECT_VIA = ("mcp", "oauth", "api_key")

#: What a single input field targets when connecting an MCP connector:
#: ``secret`` — stored in the vault, injected as an env var of the same name;
#: ``env``    — a non-secret env var set inline (e.g. a team id);
#: ``arg``    — substituted for the ``<name>`` placeholder in ``args`` (e.g. a
#:              folder path or database URL).
FIELD_KINDS = ("secret", "env", "arg")


@dataclass(frozen=True)
class Option:
    """One answer to a field that is a plain CHOICE (v1.356.0, G60).

    ``value`` is exactly what the pack reads (the field's env var is set to
    it, so every door that already writes a field's value — the Directory's
    Connect, the chat's ``app_connect`` — writes the right thing); ``label``
    and ``help`` are the words the card shows; ``key`` is a short stable name
    for the doors that need one (the app's sign-in job id)."""

    value: str
    label: str
    help: str = ""
    key: str = ""


@dataclass(frozen=True)
class Field:
    """One value the user supplies to connect an MCP connector."""

    name: str          # env var name (secret/env) OR the <name> arg placeholder
    label: str
    help: str = ""
    kind: str = "secret"
    optional: bool = False
    # v1.356.0 (G60): a field the user ANSWERS rather than types — the card
    # shows these as a plain choice, and a value outside them is refused
    # (connectors.service.pack_body). Empty for every typed field.
    options: list[Option] = field(default_factory=list)


@dataclass(frozen=True)
class Connector:
    """One entry in the marketplace gallery."""

    id: str
    name: str
    category: str
    glyph: str          # an emoji shown on the card
    blurb: str          # one line: what it is
    unlocks: str        # plain-English: what you can do once connected
    connect_via: str    # "mcp" | "oauth" | "api_key"
    scopes: list[str] = field(default_factory=list)  # permissions, plain-ish
    docs_url: str = ""
    # -- mcp --
    command: str = ""
    args: list[str] = field(default_factory=list)
    fields: list[Field] = field(default_factory=list)
    # -- oauth / api_key (routes through the ConnectionRegistry) --
    provider: str = ""  # a ConnectionSpec provider id
    # v1.353.0 (G45): a one-time setup this app needs OUTSIDE Iron Jarvis,
    # said on the card BEFORE Connect (Gmail's package reads a Google OAuth
    # client the user registers themselves; it used to be one clause of the
    # blurb, and Drive's said nothing until the press failed). For an OAuth
    # app it is met once an OAuth client is registered, so the gallery shows
    # it only while `oauth_client_configured` is False (connectors.service).
    needs: str = ""
    # v1.353.0 (G43): an honest word about the PACKAGE itself — npm marks
    # it "no longer supported" and no maintained replacement with the same
    # settings has been verified yet. Shown on the card; the pack still
    # installs, so it stays connectable.
    package_note: str = ""
    # -- link (a card that points at the page that sets it up; LINK_CARDS) --
    href: str = ""
    action: str = ""
    # -- a server reached over the network instead of a program run here --
    # v1.355.0 (G44): ``transport`` "http" (or "sse") with ``url`` is a REMOTE
    # server — GitHub's own is one — and ``command``/``args`` stay empty. Its
    # token is the field named ``auth_field``, sent as ``Authorization:
    # Bearer <token>`` (vaulted as ``mcp.<id>.auth.value`` by the one add door,
    # mcp/pack_door.py). "stdio" (the default) keeps every other card exactly
    # as it was.
    transport: str = "stdio"
    url: str = ""
    auth_field: str = ""
    # v1.355.0 (G44): packages this card USED to run. An imported copy of one
    # (a Claude Desktop config still naming @modelcontextprotocol/server-github)
    # is described by this card's blurb (routes/agents.catalog_blurbs).
    replaces: list[str] = field(default_factory=list)
    # -- v1.356.0 (G60): settings the pack ALWAYS starts with (not asked) --
    # Plain env values every connect writes beside the fields' answers
    # (connectors.service.pack_body). In the ENVIRONMENT rather than in
    # ``args`` when a value carries characters a Windows launcher shim would
    # read as its own (``|`` ``^``): npx is a .cmd, run through cmd.exe.
    env: dict[str, str] = field(default_factory=dict)
    # -- v1.356.0 (G60): an app that SIGNS IN on this PC --
    # The pack's own program run once more with these extra arguments is its
    # sign-in (a device-code login that prints a web address and a code). It
    # runs in a Build pane (terminals/ai_clis.SETUP_LAUNCHES), with exactly
    # the pack's command, arguments and settings plus these — the sign-in
    # asks for what the pack will use (signin_argv / signin_env).
    signin_args: list[str] = field(default_factory=list)
    # Whose account the sign-in is for, in the press's words ("Microsoft").
    signin_name: str = ""
    # -- v1.428.0: an app LOCKED DOWN for client data --
    # ``locked`` names a ``connectors.locked_pack`` package: the program is
    # installed ONCE from the lock Iron Jarvis ships (every package pinned by
    # version and sha512) and runs as ``node <entry>`` — never ``npx`` at its
    # newest. Its settings come from the card's own rules
    # (``connectors.service.LOCKED_RULES``), and ``local_only`` marks every
    # tool it loads as usable only in a turn on the user's own models.
    locked: str = ""
    local_only: bool = False
    # -- v1.357.0 (G82): the Tools page's catalog is built from THIS file --
    # The id of this pack's row in ``GET /mcp/catalog`` (the name the Tools
    # page saves the pack under), "" when the Tools page does not offer it.
    # Usually the card's own id; Sequential Thinking's Tools row has always
    # been "sequentialthinking" (``connectors.service.PACK_ALIASES`` lights
    # this card from a pack saved under that name).
    tools_id: str = ""
    # Where the server comes from, as the Tools card's source chip says it:
    # "reference" (an official reference server) or "integration" (the
    # company's own). Read only for a row the Tools page shows.
    provenance: str = ""
    # -- v1.358.0 (lane 8D): a SEPARATE version of something built in --
    # The Directory says "Built in, nothing to connect: Files & documents,
    # Web, …" (:data:`BUILT_IN_TOOLS`); a card that offers a second, separate
    # way to do one of those things names it here, in that line's own words,
    # and says how it differs (``built_in_note``). The Directory shows such a
    # card under its own fold ("Separate versions of built-in tools"), never
    # beside the apps as if the thing were missing until connected.
    built_in: str = ""
    built_in_note: str = ""
    # -- next leaps 45-c: an extension its company HOSTS, signed in to on that
    # company's own page (45-a's ``mcp/sign_in``), never with a pasted token.
    # Only :data:`HOSTED` entries set it.
    sign_in: bool = False
    # -- next leaps 45-c: the date (YYYY-MM-DD) this HOSTED entry was last
    # tried live: its address answered with its sign-in description, and
    # 45-a's ``sign_in.discover`` read from the company's own server a
    # sign-in page on that company's host, a registration Iron Jarvis can use
    # and S256. The plan's risk for idea 45: no well-known entry ships
    # without one (``test_every_hosted_entry_carries_the_date_it_was_checked``).
    checked: str = ""
    # -- plug-in plan P1a.5: who publishes or maintains this app/server, shown
    # as "By <maker>" in the Popular plug-ins grid below /plugins.
    maker: str = ""


#: Real maker / publisher names for every curated catalog & hosted entry.
MAKER_BY_ID: dict[str, str] = {
    "github": "GitHub",
    "postgres": "PostgreSQL",
    "filesystem": "Iron Jarvis",
    "sentry": "Sentry",
    "slack": "Slack",
    "gmail": "Google",
    "microsoft_365": "Microsoft",
    "notion": "Notion",
    "google_maps": "Google",
    "google_drive": "Google",
    "onedrive": "Microsoft",
    "dropbox": "Dropbox",
    "box": "Box",
    "fetch": "Iron Jarvis",
    "brave_search": "Brave",
    "memory": "Iron Jarvis",
    "sequential_thinking": "Iron Jarvis",
    "stripe": "Stripe",
    "quickbooks_online": "Intuit",
    "xero": "Xero",
    "taxdome": "TaxDome",
    "karbon": "Karbon",
    "sharefile": "ShareFile",
    "docusign": "DocuSign",
    "pixio": "Pixio",
    "linear": "Linear",
    "browser_addon": "Iron Jarvis",
    "git": "Model Context Protocol",
    "everything": "Model Context Protocol",
    "playwright": "Microsoft",
}

#: Ordered popular entries shown in the two-column Popular plug-ins grid below
#: the installed list on /plugins (plug-in plan P1a.5).
POPULAR_IDS: tuple[str, ...] = (
    "google_drive",
    "gmail",
    "microsoft_365",
    "slack",
    "notion",
    "github",
    "linear",
    "sentry",
    "stripe",
    "dropbox",
    "onedrive",
    "box",
)

#: Practice & Accounting entries shown in the second tab of the discovery grid.
PRACTICE_IDS: tuple[str, ...] = (
    "quickbooks_online",
    "xero",
    "taxdome",
    "karbon",
    "sharefile",
    "docusign",
)


def connector_maker(c: "Connector") -> str:
    """Who publishes or runs this entry ("Google", "Microsoft", "Notion", ...)."""
    return c.maker or MAKER_BY_ID.get(c.id, "")


def verified_info(c: "Connector") -> tuple[bool, str]:
    """Honest trust indicator derived strictly from real catalog metadata:
    pinned locked installs, live-checked hosted servers, or the maker's own
    official server. Never a decorative badge."""
    maker = connector_maker(c) or c.name
    if c.locked:
        return True, "Pinned by Iron Jarvis for client data"
    if c.sign_in and c.checked:
        return True, f"Official server by {maker} · Checked {c.checked}"
    if c.provenance == "integration":
        return True, f"Official server by {maker}"
    return False, ""


#: v1.358.0 (lane 8D): what works with nothing to connect, in the words the
#: Directory's "Built in, nothing to connect" line says them
#: (``DirectoryPage.tsx``'s ``BUILT_IN``; pinned equal). A card's
#: ``built_in`` is one of these.
BUILT_IN_TOOLS: tuple[str, ...] = ("Files & documents", "Web", "Images", "Spreadsheets", "Memory")


def is_remote(connector: "Connector") -> bool:
    """True for a card whose server is reached over the network (G44)."""
    return str(connector.transport or "").lower() in ("http", "sse") and bool(connector.url)


#: How a LINK card is wired: it is not connected here at all — its one action
#: opens the page that sets it up. Not in :data:`CONNECT_VIA` and never in
#: :data:`CATALOG`, so every connect / test / disconnect door (and the chat's
#: app_connect, which reads :func:`get_connector`) still sees only real
#: connectors.
LINK = "link"

#: v1.353.0 (G43): the words for a package npm marks "no longer supported".
OLDER_PACKAGE_NOTE = "Uses an older package its makers no longer update."


# --------------------------------------------------------------------------- #
# The catalog. Grouped by category (order preserved for the gallery).
# --------------------------------------------------------------------------- #
_GH = "https://github.com/settings/tokens"

#: Box's server, frozen as it was the day it shipped (v1.460.0). The PyPI
#: package ``mcp-server-box`` 0.1.2 (2025-06-05) is the last one Box published
#: (its GitHub repository is discontinued in favour of Box's hosted server,
#: which needs a Box admin's integration and an OAuth sign-in), and it names
#: its libraries without upper bounds, so ``uvx mcp-server-box`` today pulls a
#: ``box-ai-agents-toolkit`` that no longer has ``box_claude_ai_agent_ask``
#: and the server dies at import. Measured on this PC, each piece needed:
#: ``--exclude-newer 2025-06-06`` resolves every library as of that day;
#: ``--with boxsdk==3.14.0`` adds the old SDK the package imports but never
#: declared; ``--python 3.13`` because the package needs 3.13+ and June-2025
#: ``pydantic-core`` has no build for 3.14 (uv fetches 3.13 when missing).
#: With it the server answers ``tools/list`` with 30 tools. A row saved with
#: the old line is repaired at boot (``mcp/package_fixes``).
BOX_ARGS: tuple[str, ...] = (
    "--python",
    "3.13",
    "--exclude-newer",
    "2025-06-06",
    "--with",
    "boxsdk==3.14.0",
    "mcp-server-box==0.1.2",
)
#: The line every Box row was saved with before v1.460.0.
BOX_OLD_ARGS: tuple[str, ...] = ("mcp-server-box",)

#: v1.355.0 (G44): GitHub's own maintained server, hosted by GitHub and
#: reached over Streamable HTTP. Read off github/github-mcp-server's README
#: (2026-10-19): `"type": "http", "url": "https://api.githubcopilot.com/mcp/"`
#: with `"Authorization": "Bearer <personal access token>"`. The reference
#: @modelcontextprotocol/server-github it replaces is "no longer supported" on
#: npm. Nothing to install on this PC. The Tools page's catalog is built from
#: this same card (v1.357.0, G82: :func:`mcp_catalog_rows`).
GITHUB_MCP_URL = "https://api.githubcopilot.com/mcp/"
#: The reference package the GitHub card ran before (G43's "older package").
GITHUB_OLD_PACKAGE = "@modelcontextprotocol/server-github"

#: v1.356.0 (G60): Microsoft 365 through Softeria's maintained server
#: (npm @softeria/ms-365-mcp-server, MIT, github.com/Softeria/ms-365-mcp-
#: server; 0.170.2 read 2026-10-19). Its README: `--login` runs the DEVICE
#: CODE sign-in in a terminal (a web address and a code are printed), tokens
#: are kept in an encrypted file under %APPDATA%\ms-365-mcp-server with the
#: key in the OS credential store, and the RUNNING server re-reads that cache
#: before every use (its disk-coherency cache plugin, dist/auth.js) — so a
#: sign-in finished in a Build pane is seen by the connected pack without a
#: restart.
MS365_PACKAGE = "@softeria/ms-365-mcp-server"
#: The tools the card turns on (the server's ENABLED_TOOLS regex). Chat arms a
#: connected app's tools as ONE group of at most 24 (daemon/chat_turn
#: ``_MAX_CONNECTOR_TOOLS``, taken in name order), and the server's presets
#: are far wider (`outlook` + `onedrive` = 108 tools, the calendar's day view
#: past the 24th name) — so this is the everyday set: these 18 plus the six
#: sign-in tools the server always adds (login, logout, verify-login,
#: list-accounts, select-account, remove-account) = 24, measured by starting
#: the real 0.170.2 server and listing its tools. Requests Calendars.ReadWrite,
#: Contacts.Read, Files.Read, Mail.ReadWrite and Mail.Send (its own
#: `--list-permissions` with this filter).
MS365_TOOLS: tuple[str, ...] = (
    # Calendar
    "get-calendar-view",
    "list-calendar-events",
    "get-calendar-event",
    "create-calendar-event",
    "update-calendar-event",
    # Outlook mail
    "list-mail-messages",
    "get-mail-message",
    "read-mail-text",
    "list-mail-folders",
    "create-draft-email",
    "send-mail",
    # Contacts
    "list-outlook-contacts",
    # OneDrive
    "search-onedrive-files",
    "list-drives",
    "get-drive-root-item",
    "list-folder-files",
    "get-drive-item",
    "download-bytes",
)
#: The filter as the server reads it (`ENABLED_TOOLS`, matched per tool name).
MS365_ENABLED_TOOLS = "^(" + "|".join(MS365_TOOLS) + ")$"
#: Which Microsoft sign-in authority the server uses (`MS365_MCP_TENANT_ID`,
#: environment only — the server has no flag for it). The README: personal
#: accounts must use "consumers" ("as of June 2026, refresh tokens issued via
#: the default 'common' authority are rejected at the first refresh, so
#: sessions die roughly an hour after login"); a work or school account keeps
#: the server's own default, "common". Work features beyond these tools
#: (Teams, SharePoint) would need --org-mode; this card turns none of them on.
MS365_TENANT_ENV = "MS365_MCP_TENANT_ID"
MS365_WORK = "common"
MS365_PERSONAL = "consumers"

CATALOG: list[Connector] = [
    # ---------------- Developer ----------------
    Connector(
        id="github",
        name="GitHub",
        category="Developer",
        glyph="🐙",
        blurb="Repos, issues, and pull requests.",
        unlocks="Search repositories, read and open issues & PRs, review diffs, and "
        "manage your GitHub — all from chat and agents, through GitHub's own server.",
        connect_via="mcp",
        scopes=["Repositories", "Issues & pull requests", "Code search"],
        docs_url=_GH,
        fields=[
            Field(
                "GITHUB_PERSONAL_ACCESS_TOKEN",
                "GitHub personal access token",
                help=f"Create a token (repo scope) at {_GH}.",
            )
        ],
        # v1.355.0 (G44): GitHub's maintained server, reached over the network
        # (nothing to install), so no "older package" note any more.
        transport="http",
        url=GITHUB_MCP_URL,
        auth_field="GITHUB_PERSONAL_ACCESS_TOKEN",
        replaces=[GITHUB_OLD_PACKAGE],
        tools_id="github",
        provenance="integration",
    ),
    Connector(
        id="postgres",
        name="Postgres",
        category="Developer",
        glyph="🐘",
        blurb="Query your database in plain English.",
        unlocks="Explore schemas and run read-only SQL against a Postgres database "
        "by describing what you want — no hand-written queries.",
        connect_via="mcp",
        scopes=["Read-only SQL", "Schema inspection"],
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/postgres",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-postgres", "<connection>"],
        fields=[
            Field(
                "connection",
                "Connection string",
                help="e.g. postgresql://user:pass@host:5432/dbname",
                kind="arg",
            )
        ],
        package_note=OLDER_PACKAGE_NOTE,
    ),
    Connector(
        id="filesystem",
        # v1.357.0 (G82): one name on both surfaces — the Tools page's plain
        # words ("Filesystem" was this card's alone).
        name="Files & folders",
        category="Developer",
        glyph="📁",
        blurb="Read & write files in a folder you choose.",
        unlocks="Give agents scoped access to a specific folder — read, write, and "
        "organize files there (nothing outside it).",
        connect_via="mcp",
        scopes=["Read files", "Write files (chosen folder only)"],
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-filesystem", "<folder>"],
        fields=[Field("folder", "Folder path", help="Absolute path to allow", kind="arg")],
        tools_id="filesystem",
        provenance="reference",
        # v1.358.0 (lane 8D): files are built in; this is a second, fenced one.
        built_in="Files & documents",
        built_in_note=(
            "Iron Jarvis already reads and writes your files without this. "
            "This is a separate folder tool, fenced to the one folder you pick."
        ),
    ),
    Connector(
        id="sentry",
        name="Sentry",
        category="Developer",
        glyph="🛡️",
        blurb="Triage errors and issues.",
        unlocks="List and inspect Sentry issues, see stack traces, and understand "
        "what's breaking — straight from chat.",
        connect_via="mcp",
        scopes=["Read issues & events"],
        docs_url="https://docs.sentry.io/product/sentry-mcp/",
        command="npx",
        args=["-y", "@sentry/mcp-server"],
        fields=[
            Field("SENTRY_AUTH_TOKEN", "Sentry auth token", help="An org auth token from Sentry settings.")
        ],
    ),
    # v1.353.0 (G43): "Browser (Puppeteer)" is gone from here. npm marks
    # @modelcontextprotocol/server-puppeteer "no longer supported", and the
    # app already drives the user's OWN browser through its add-on, so the
    # Directory offers that instead: the "browser_addon" LINK card below,
    # whose action opens Settings › Connections › Browser. A pack the user
    # already added as "puppeteer" keeps working and shows as "Added by you".
    # ---------------- Communication ----------------
    Connector(
        id="slack",
        name="Slack",
        category="Communication",
        glyph="💬",
        blurb="Read channels and post messages.",
        unlocks="Search your Slack workspace, read channel history, and post or "
        "reply to messages on your behalf.",
        connect_via="mcp",
        scopes=["Read channels & messages", "Post messages"],
        # v1.353.0 (G43): the maintained server. The reference
        # @modelcontextprotocol/server-slack is "no longer supported" on npm;
        # the official servers README names Zencoder's as its maintainer, and
        # `npm view` (2026-10-18) confirmed it reads the SAME two settings,
        # SLACK_BOT_TOKEN and SLACK_TEAM_ID, speaks stdio by default and has
        # one bin, so `npx -y` runs it with the same arguments.
        docs_url="https://github.com/zencoderai/slack-mcp-server",
        command="npx",
        args=["-y", "@zencoderai/slack-mcp-server"],
        fields=[
            Field("SLACK_BOT_TOKEN", "Slack bot token", help="A xoxb-… bot token from your Slack app."),
            Field("SLACK_TEAM_ID", "Slack team id", help="Your workspace/team id (T…).", kind="env"),
        ],
    ),
    Connector(
        id="gmail",
        name="Gmail",
        category="Communication",
        glyph="✉️",
        blurb="Read, search, and send email.",
        unlocks="Search your inbox, read and summarize threads, draft and send email.",
        connect_via="mcp",
        scopes=["Read mail", "Send mail"],
        docs_url="https://github.com/GongRzhe/Gmail-MCP-Server",
        command="npx",
        args=["-y", "@gongrzhe/server-gmail-autoauth-mcp"],
        # v1.353.0 (G45): said BEFORE Connect (it was the blurb's last clause).
        needs="Needs a one-time Google developer setup",
    ),
    # ---------------- Productivity ----------------
    Connector(
        # v1.356.0 (G60): Outlook mail, the calendar and OneDrive. Signs in
        # with the account's own Microsoft sign-in (a web address and a code,
        # shown in a Build pane by the card's Sign in) — no developer setup.
        # ONE plain choice says which kind of account, because the two sign
        # in through different Microsoft authorities (MS365_TENANT_ENV): a
        # wrong guess either refuses the sign-in or (a personal account on
        # "common") ends it an hour later.
        # v1.428.0 (the user's decision: a firm holding client information):
        # LOCKED DOWN — read and draft only, ONE account, the firm's own app
        # when given, the program from Iron Jarvis's own lock, and its mail
        # only ever on the user's own models (connectors/ms365.py).
        id="microsoft_365",
        name="Microsoft 365 (Outlook, Calendar, OneDrive)",
        category="Productivity",
        glyph="📅",
        blurb="Your Outlook email, calendar and OneDrive files, read and drafted on your own models.",
        unlocks="Ask what's on your calendar, find and read email, save a reply as a "
        "draft (you send it from Outlook), and find files in OneDrive — from chats "
        "that run on your own models.",
        connect_via="mcp",
        scopes=[
            "Read calendar events",
            "Read email and save drafts (never sends)",
            "Read contacts",
            "Read OneDrive files",
        ],
        docs_url="https://github.com/Softeria/ms-365-mcp-server",
        command="node",
        args=[],
        replaces=[MS365_PACKAGE],
        locked="ms365",
        local_only=True,
        fields=[
            Field(
                MS365_TENANT_ENV,
                "Which Microsoft account?",
                help="Pick the kind you sign in to Outlook with.",
                kind="env",
                options=[
                    Option(
                        MS365_WORK,
                        "Work or school account",
                        help="One your workplace or school gave you.",
                        key="work",
                    ),
                    Option(
                        MS365_PERSONAL,
                        "Personal account",
                        help="Outlook.com, Hotmail or Live.",
                        key="personal",
                    ),
                ],
            ),
            Field(
                "MS365_MCP_EXPECTED_USERNAME",
                "Your Microsoft email",
                help="Only this account can sign in. Any other account is refused and its sign-in deleted.",
                kind="env",
            ),
            Field(
                "MS365_MCP_CLIENT_ID",
                "Your firm's app ID (needed for a work account)",
                help="The Application (client) ID of the app your Microsoft 365 admin registered "
                "for Iron Jarvis (the Handbook has the steps). A personal account can leave it empty.",
                kind="env",
                optional=True,
            ),
        ],
        signin_args=["--login"],
        signin_name="Microsoft",
    ),
    Connector(
        id="notion",
        name="Notion",
        category="Productivity",
        glyph="📝",
        blurb="Search and edit your Notion.",
        unlocks="Search, read, create, and update Notion pages and databases from "
        "chat — turn conversations into docs.",
        connect_via="mcp",
        scopes=["Read pages & databases", "Create & update pages"],
        docs_url="https://developers.notion.com/docs/mcp",
        command="npx",
        args=["-y", "@notionhq/notion-mcp-server"],
        fields=[
            Field("NOTION_TOKEN", "Notion integration token", help="An internal integration token (ntn_…) shared with your pages.")
        ],
    ),
    Connector(
        id="google_maps",
        name="Google Maps",
        category="Productivity",
        glyph="🗺️",
        blurb="Places, directions, geocoding.",
        unlocks="Look up places, get directions and travel times, and geocode "
        "addresses via the Google Maps APIs.",
        connect_via="mcp",
        scopes=["Places", "Directions", "Geocoding"],
        docs_url="https://console.cloud.google.com/google/maps-apis/credentials",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-google-maps"],
        fields=[Field("GOOGLE_MAPS_API_KEY", "Google Maps API key", help="A Maps Platform API key.")],
        package_note=OLDER_PACKAGE_NOTE,
    ),
    # ---------------- Storage ----------------
    Connector(
        id="google_drive",
        name="Google Drive",
        category="Storage",
        glyph="📂",
        blurb="Search & ingest Drive files.",
        unlocks="Connect a Google Drive so its files can be searched and pulled "
        "into long-term memory and chat.",
        connect_via="oauth",
        scopes=["Read Drive files"],
        provider="google_drive",
        docs_url="https://console.cloud.google.com/apis/credentials",
        # v1.353.0 (G45): shown only while no OAuth client is registered.
        needs="Needs a one-time Google developer setup",
    ),
    Connector(
        id="onedrive",
        name="OneDrive",
        category="Storage",
        glyph="☁️",
        blurb="Search & ingest OneDrive files.",
        unlocks="Connect OneDrive so its files can be searched and ingested into "
        "memory.",
        connect_via="oauth",
        scopes=["Read/write files"],
        provider="onedrive",
        docs_url="https://portal.azure.com",
        needs="Needs a one-time Microsoft developer setup",
    ),
    Connector(
        id="dropbox",
        name="Dropbox",
        category="Storage",
        glyph="🗄️",
        blurb="Search & ingest Dropbox files.",
        unlocks="Connect Dropbox so its files can be searched and ingested into "
        "memory.",
        connect_via="oauth",
        scopes=["Read files"],
        provider="dropbox",
        docs_url="https://www.dropbox.com/developers/apps",
        needs="Needs a one-time Dropbox developer setup",
    ),
    Connector(
        id="box",
        name="Box",
        category="Storage",
        glyph="📦",
        blurb="Manage your Box files.",
        # v1.353.0 (G42/G45): no mechanism word on the card, and the helper
        # program it needs (uv) is the card's own "Needs uv" line, said only
        # when this PC lacks it.
        unlocks="Search, read, and manage files in Box, through Box's own server.",
        connect_via="mcp",
        scopes=["Read & manage files"],
        docs_url="https://developer.box.com",
        # v1.460.0: Box's own PyPI server (0.1.2, June 2025) is discontinued
        # and its unpinned libraries moved on, so a plain `uvx mcp-server-box`
        # fails at start (ImportError). The launch line freezes every library
        # at the day it shipped; see BOX_ARGS.
        command="uvx",
        args=list(BOX_ARGS),
        fields=[
            Field("BOX_CLIENT_ID", "Box client id", help="From a Box custom app."),
            Field("BOX_CLIENT_SECRET", "Box client secret", help="From a Box custom app."),
        ],
        tools_id="box",
        provenance="integration",
    ),
    # ---------------- Data & Web ----------------
    Connector(
        id="fetch",
        name="Fetch web pages",
        category="Data & Web",
        glyph="🌐",
        blurb="Fetch & clean web pages.",
        unlocks="Fetch any URL and return clean, readable content for the agent — "
        "no token required.",
        connect_via="mcp",
        scopes=["Fetch web pages"],
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/fetch",
        command="uvx",
        args=["mcp-server-fetch"],
        tools_id="fetch",
        provenance="reference",
        # v1.358.0 (lane 8D): reading the web is built in; this is a second
        # page reader.
        built_in="Web",
        built_in_note=(
            "Iron Jarvis already searches the web and reads pages without this. "
            "This is a separate page reader."
        ),
    ),
    Connector(
        id="brave_search",
        name="Brave Search",
        category="Data & Web",
        glyph="🔎",
        blurb="Private web search.",
        unlocks="Search the web with Brave for fresh, cited results the agent can "
        "read and summarize.",
        connect_via="mcp",
        scopes=["Web search"],
        docs_url="https://brave.com/search/api/",
        command="npx",
        # Brave's OWN server — the upstream @modelcontextprotocol/server-brave-
        # search was deprecated (archived; connects but advertises no tools).
        args=["-y", "@brave/brave-search-mcp-server"],
        fields=[Field("BRAVE_API_KEY", "Brave Search API key", help="From the Brave Search API dashboard.")],
    ),
    Connector(
        id="memory",
        # "Long-term memory" is the app's OWN memory (the Memory page); this
        # pack is a separate graph (v1.355.0) — one name on both surfaces.
        name="Knowledge graph",
        category="Data & Web",
        glyph="🧠",
        blurb="A persistent knowledge graph.",
        unlocks="Give the agent a durable knowledge-graph memory it can grow and "
        "query across sessions — no token required.",
        connect_via="mcp",
        scopes=["Read/write graph memory"],
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/memory",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-memory"],
        tools_id="memory",
        provenance="reference",
        # v1.358.0 (lane 8D): memory is built in; this is a second, separate
        # store.
        built_in="Memory",
        built_in_note=(
            "Iron Jarvis already remembers things in its own memory without this. "
            "This is a separate knowledge graph."
        ),
    ),
    Connector(
        id="sequential_thinking",
        name="Step-by-step reasoning",
        category="Data & Web",
        glyph="🪜",
        blurb="Structured step-by-step reasoning.",
        unlocks="A scratchpad tool that lets the agent reason through hard problems "
        "one deliberate step at a time — no token required.",
        connect_via="mcp",
        scopes=["Reasoning scratchpad"],
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/sequentialthinking",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-sequential-thinking"],
        # The Tools page has always saved this pack as "sequentialthinking".
        tools_id="sequentialthinking",
        provenance="reference",
    ),
    # ---------------- Payments ----------------
    Connector(
        id="stripe",
        name="Stripe",
        category="Payments",
        glyph="💳",
        blurb="Look up customers & payments.",
        unlocks="Query customers, payments, invoices, and subscriptions in Stripe "
        "in plain English (use a restricted key).",
        connect_via="mcp",
        scopes=["Read customers, payments, invoices"],
        docs_url="https://docs.stripe.com/mcp",
        command="npx",
        args=["-y", "@stripe/mcp", "--tools=all"],
        fields=[
            Field("STRIPE_SECRET_KEY", "Stripe secret key", help="Prefer a RESTRICTED key (rk_…) from the Stripe dashboard.")
        ],
    ),
    # ---------------- Practice & Accounting ----------------
    Connector(
        id="quickbooks_online",
        name="QuickBooks Online",
        category="Practice & Accounting",
        glyph="📒",
        blurb="Client books, invoices, and financial reports in QuickBooks Online.",
        unlocks="Connect QuickBooks Online so Iron Jarvis can look up client accounts, "
        "invoices, customers, and financial reports using your firm's Intuit app.",
        connect_via="oauth",
        scopes=["Read & manage QuickBooks accounting data"],
        provider="quickbooks_online",
        docs_url="https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/oauth-2.0",
        needs="Needs a one-time Intuit developer app",
    ),
    Connector(
        id="xero",
        name="Xero",
        category="Practice & Accounting",
        glyph="📊",
        blurb="Ledgers, invoices, bank transactions, and reports in Xero.",
        unlocks="Read your chart of accounts, contacts, invoices, bank transactions, "
        "and financial reports in Xero through Xero's own extension.",
        connect_via="mcp",
        scopes=["Read & manage Xero accounting records", "Read financial reports"],
        docs_url="https://github.com/XeroAPI/xero-mcp-server",
        command="npx",
        args=["-y", "@xeroapi/xero-mcp-server"],
        fields=[
            Field(
                "XERO_CLIENT_ID",
                "Xero client ID",
                help="From a Xero Custom Connection in the Xero Developer Portal.",
                kind="env",
            ),
            Field(
                "XERO_CLIENT_SECRET",
                "Xero client secret",
                help="Secret for your Xero Custom Connection.",
                kind="secret",
            ),
        ],
        needs="Needs a Xero Custom Connection in the Xero Developer Portal",
    ),
    Connector(
        id="taxdome",
        name="TaxDome",
        category="Practice & Accounting",
        glyph="🧾",
        blurb="Client accounts, tax pipelines, and documents in TaxDome.",
        unlocks="Connect TaxDome with your firm's API key to review client accounts, "
        "tax work pipelines, invoices, and document status.",
        connect_via="api_key",
        scopes=["Clients & contacts", "Tax pipelines & tasks", "Invoices & documents"],
        provider="taxdome",
        docs_url="https://help.taxdome.com/",
        needs="Needs a TaxDome API key from TaxDome Settings",
    ),
    Connector(
        id="karbon",
        name="Karbon",
        category="Practice & Accounting",
        glyph="📋",
        blurb="Practice work items, client tasks, and email timelines in Karbon.",
        unlocks="Connect Karbon with your firm's API access key to review client "
        "work items, tasks, and practice timelines.",
        connect_via="api_key",
        scopes=["Work items & tasks", "Clients & contacts"],
        provider="karbon",
        docs_url="https://developers.karbonhq.com/",
        needs="Needs API access enabled in Karbon Settings",
    ),
    Connector(
        id="sharefile",
        name="ShareFile",
        category="Practice & Accounting",
        glyph="🗂️",
        blurb="Secure client portals and tax document exchange in ShareFile.",
        unlocks="Connect Progress ShareFile so Iron Jarvis can work with client "
        "portal folders and tax document exchanges.",
        connect_via="oauth",
        scopes=["Read & organize client portal files"],
        provider="sharefile",
        docs_url="https://api.sharefile.com/docs/",
        needs="Needs a one-time ShareFile OAuth client setup",
    ),
    Connector(
        id="docusign",
        name="DocuSign",
        category="Practice & Accounting",
        glyph="✍️",
        blurb="Engagement letters, Form 8879s, and e-signature envelopes.",
        unlocks="Connect DocuSign to check envelope signing status, find completed "
        "agreements, and track signature requests.",
        connect_via="oauth",
        scopes=["Read envelope status", "Manage e-signature envelopes"],
        provider="docusign",
        docs_url="https://developers.docusign.com/platform/auth/",
        needs="Needs a one-time DocuSign developer app",
    ),
    # ---------------- AI & Media ----------------
    Connector(
        id="pixio",
        name="Pixio",
        category="AI & Media",
        glyph="🎨",
        blurb="Generate images, video, and audio.",
        unlocks="Power the Creative gallery and the pixio_* tools — generate and "
        "edit images, video, and music.",
        connect_via="api_key",
        scopes=["Generate media"],
        provider="pixio",
        docs_url="https://beta.pixio.myapps.ai",
    ),
]

#: v1.353.0 (G43): cards that point somewhere instead of connecting here. The
#: gallery lists them after the catalog (``connectors.service.list_connectors``);
#: their one action opens ``href``. Kept OUT of :data:`CATALOG` on purpose:
#: :func:`get_connector` answers only connectable entries, so a link card can
#: never reach a connect / test / disconnect door or the chat's app_connect.
LINK_CARDS: list[Connector] = [
    Connector(
        id="browser_addon",
        name="Your browser",
        category="Data & Web",
        glyph="🧭",
        blurb="Let Jarvis read and act in the browser you already use.",
        unlocks="Open pages, read them, click and fill in forms in your own "
        "browser, through the Iron Jarvis browser add-on.",
        connect_via=LINK,
        scopes=["Read pages", "Click and type"],
        # Settings › Connections › Browser through its old address, which
        # redirects there. The card lives INSIDE Settings
        # (/settings?section=connections-apps), and a link to
        # /settings?section=… only changes the address bar: SettingsHome
        # reads its section once, on mount, and the App Router keeps a page
        # mounted across a search-param change (measured on the running
        # dashboard). The old address goes through another route, so the
        # page mounts again on the Browser section.
        href="/computeruse",
        action="Set up the browser add-on",
    ),
]

#: v1.353.0 integrate: names a model (or an old Handbook) may still use for
#: the browser — "puppeteer" was a catalog entry until G43 — mapped to the
#: link card that now stands for it. Read by :func:`get_link_card` only:
#: ``get_connector`` still answers real connectors alone.
LINK_ALIASES: dict[str, str] = {
    "puppeteer": "browser_addon",
    "browser": "browser_addon",
}


def get_link_card(connector_id: str) -> Connector | None:
    """The LINK card *connector_id* names (its id or an alias), or None."""
    key = (connector_id or "").strip().lower()
    key = LINK_ALIASES.get(key, key)
    return next((c for c in LINK_CARDS if c.id == key), None)

#: Category display order for the gallery.
CATEGORY_ORDER = [
    "Developer",
    "Communication",
    "Productivity",
    "Storage",
    "Data & Web",
    "Payments",
    "Practice & Accounting",
    "AI & Media",
]


#: Next leaps 45-c ("add Notion" from chat): well-known extensions their
#: company HOSTS on the web, added by their address and signed in to on that
#: company's own page (``sign_in``: 45-a's dynamic registration, nothing to
#: register and no token to paste). Each address is the one its company
#: documents for remote MCP clients (``docs_url``). Kept OUT of
#: :data:`CATALOG` on purpose, like :data:`TOOLS_ONLY`: the Directory's
#: Connect, ``app_connect`` and the lookup's Directory entries still see only
#: their own cards. Chat's ``mcp_server_add`` reads them by name
#: (:func:`hosted_entry`), and the lookup's Directory line for a card of the
#: same id says the chat can add this one instead
#: (``capability_search.extensions.directory_line``).
HOSTED: list[Connector] = [
    Connector(
        id="notion",
        name="Notion",
        category="Productivity",
        glyph="📝",
        blurb="Search and edit your Notion, hosted by Notion.",
        unlocks="Search, read, create, and update Notion pages and databases, "
        "through the extension Notion runs itself.",
        connect_via="mcp",
        docs_url="https://developers.notion.com/docs/mcp",
        transport="http",
        url="https://mcp.notion.com/mcp",
        sign_in=True,
        checked="2026-12-17",
    ),
    Connector(
        id="linear",
        name="Linear",
        category="Productivity",
        glyph="📐",
        blurb="Issues and projects in Linear, hosted by Linear.",
        unlocks="Find, create, and update Linear issues, projects, and comments, "
        "through the extension Linear runs itself.",
        connect_via="mcp",
        docs_url="https://linear.app/docs/mcp",
        transport="http",
        url="https://mcp.linear.app/mcp",
        sign_in=True,
        checked="2026-12-17",
    ),
    Connector(
        id="sentry",
        name="Sentry",
        category="Developer",
        glyph="🛡️",
        blurb="Triage errors and issues, hosted by Sentry.",
        unlocks="List and inspect Sentry issues, see stack traces, and understand "
        "what's breaking, through the extension Sentry runs itself.",
        connect_via="mcp",
        docs_url="https://docs.sentry.io/product/sentry-mcp/",
        transport="http",
        url="https://mcp.sentry.dev/mcp",
        sign_in=True,
        checked="2026-12-17",
    ),
]


def _hosted_key(text: str) -> str:
    """*text* folded for :func:`hosted_entry`: lower case, letters and digits
    only, a trailing "'s", "extension", "app", "mcp" or "server" dropped
    ("Notion's extension" -> "notion")."""
    import re

    words = re.findall(r"[a-z0-9]+", str(text or "").lower().replace("’", "'").replace("'s", ""))
    while words and words[-1] in ("extension", "app", "mcp", "server", "connector", "integration"):
        words.pop()
    while words and words[0] in ("the", "my", "our", "a", "an"):
        words.pop(0)
    return "".join(words)


def hosted_entry(text: str) -> Connector | None:
    """The :data:`HOSTED` entry *text* names: its id or name ("notion",
    "Notion", "the Notion extension"), or its exact address (a trailing "/"
    aside). None for anything else, never a guess."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 200:
        return None
    if raw.lower().startswith(("http://", "https://")):
        want = raw.rstrip("/").lower()
        return next((c for c in HOSTED if c.url.rstrip("/").lower() == want), None)
    key = _hosted_key(raw)
    if not key:
        return None
    return next((c for c in HOSTED if key in (c.id.replace("_", ""), _hosted_key(c.name))), None)


def get_connector(connector_id: str) -> Connector | None:
    return next((c for c in CATALOG if c.id == connector_id), None)


def field_dict(f: Field) -> dict:
    out = {"name": f.name, "label": f.label, "help": f.help, "kind": f.kind, "optional": f.optional}
    if f.options:
        # v1.356.0 (G60): a field the card shows as a plain choice. Only a
        # choice field carries the key, so every other field's dict is what
        # it always was.
        out["options"] = [
            {"value": o.value, "label": o.label, "help": o.help} for o in f.options
        ]
    return out


# --------------------------------------------------------------------------- #
# v1.356.0 (G60): a plain choice, and an app that signs in on this PC.
# --------------------------------------------------------------------------- #
def choice_field(c: Connector) -> Field | None:
    """The card's one CHOICE field (the answer its sign-in must carry), or
    None. A card has at most one; the first wins."""
    return next((f for f in c.fields if f.options), None)


def option_for(f: Field, value: str) -> Option | None:
    """The option of choice field ``f`` whose value is ``value`` (exactly),
    else None."""
    return next((o for o in f.options if o.value == value), None)


def signin_launch_id(connector_id: str, key: str = "") -> str:
    """The Build set-up job id of an app's sign-in (``terminals/ai_clis.
    SETUP_LAUNCHES``): ``microsoft-365-signin-work`` — one job per choice,
    because each answer signs in a different way."""
    base = f"{connector_id.replace('_', '-')}-signin"
    return f"{base}-{key}" if key else base


def signin_argv(c: Connector) -> list[str]:
    """The sign-in's command line: the pack's own command and arguments, then
    ``signin_args``. Never anything the pack does not run. A LOCKED card's
    program is a path on this PC: its line here only names it; the pane types
    the saved pack's own (``connectors.service.locked_signin``)."""
    if c.locked:
        return [c.command, f"<{c.name}: Iron Jarvis's locked copy>", *c.signin_args]
    return [c.command, *c.args, *c.signin_args]


def signin_env(c: Connector, key: str = "") -> dict[str, str]:
    """The settings the sign-in runs with: the pack's fixed ``env`` and the
    chosen option's value under the choice field's name — exactly the env a
    connect with that answer saves (``service.pack_body``), so the sign-in
    asks Microsoft for what the pack will use. An unknown ``key`` adds no
    answer (the caller refuses it first)."""
    env = dict(c.env)
    f = choice_field(c)
    if f is not None and key:
        opt = next((o for o in f.options if o.key == key), None)
        if opt is not None:
            env[f.name] = opt.value
    return env


def signin_launches() -> list[dict[str, str]]:
    """Every app sign-in as a ``SETUP_LAUNCHES``-shaped row: ``id``, ``label``,
    ``command`` (the line typed), ``provider``, ``url``, ``app`` (the catalog
    id) and ``choice`` (the option key, "" for a card with no choice). The
    terminals catalog keeps its own copy of these rows; a test holds the two
    equal."""
    rows: list[dict[str, str]] = []
    for c in CATALOG:
        if not c.signin_args:
            continue
        f = choice_field(c)
        answers = [(o.key, o.label) for o in f.options] if f is not None else [("", "")]
        if c.locked:
            # v1.428.0: one sign-in; the saved pack carries the account kind.
            answers = [("", "")]
        for key, words in answers:
            label = f"{c.signin_name or c.name} sign-in"
            rows.append(
                {
                    "id": signin_launch_id(c.id, key),
                    # The pane's name: "Microsoft sign-in · Personal account".
                    "label": f"{label} · {words}" if words else label,
                    "command": " ".join(signin_argv(c)),
                    "provider": c.signin_name or c.name,
                    "url": c.docs_url,
                    "app": c.id,
                    "choice": key,
                }
            )
    return rows


def connector_dict(c: Connector) -> dict:
    """The catalog half of a connector as JSON (status is merged in by the
    service). Never includes secrets."""
    verified, verified_note = verified_info(c)
    return {
        "id": c.id,
        "name": c.name,
        "category": c.category,
        "glyph": c.glyph,
        "blurb": c.blurb,
        "unlocks": c.unlocks,
        "connect_via": c.connect_via,
        "scopes": list(c.scopes),
        "docs_url": c.docs_url,
        "fields": [field_dict(f) for f in c.fields],
        "provider": c.provider,
        # v1.353.0 (G45/G43): the setup it needs and a word about its package
        # ("" when none). For an OAuth app the service blanks `needs` once a
        # client is registered.
        "needs": c.needs,
        "package_note": c.package_note,
        # A LINK card's one action (both "" for every other card).
        "href": c.href,
        "action": c.action,
        # v1.358.0 (lane 8D): a separate version of something built in, and
        # how it differs ("" for every other card) — the Directory folds it.
        "built_in": c.built_in,
        "built_in_note": c.built_in_note,
        # Plug-in plan P1a.5: publisher name and honest trust indicator.
        "maker": connector_maker(c),
        "verified": verified,
        "verified_note": verified_note,
    }


# --------------------------------------------------------------------------- #
# v1.357.0 (G82): the Tools page's catalog (GET /mcp/catalog) is built HERE.
#
# There used to be a second table in daemon/app.py (``_MCP_CATALOG``) naming
# the same packs with other names, other copy and, once, a package npm never
# had (v1.350.1). Now every row the Tools page offers is a card in this file:
# a Directory card with ``tools_id`` set, or one of :data:`TOOLS_ONLY` below.
# A pack on both surfaces is ONE entry, so its name and words cannot drift.
#
# What the Tools page does NOT list, and why (pinned in
# tests/test_one_catalog_v13570.py): its add form takes typed values only — no
# account choice, no sign-in, no outside setup sentence — so a card that needs
# one of those (Gmail's Google developer setup, Microsoft 365's account choice
# and sign-in) and the apps that are not packs at all (sign-in drives, keys,
# the browser add-on link) live in the Directory alone. The Directory's other
# app cards are offered by the Tools page's "Add a tool" door (any package).
# --------------------------------------------------------------------------- #

#: Rows the Tools page offers that are NOT Directory cards — kept out of
#: :data:`CATALOG` on purpose (like :data:`LINK_CARDS`), so the Directory, the
#: chat's app matcher (``connectors.app_names``) and ``app_connect`` never see
#: them. Each says why in its comment.
TOOLS_ONLY: list[Connector] = [
    Connector(
        # A developer pack about this PC's own repositories, not an app the
        # user signs in to; chat's app matcher must not read "git" as an app.
        id="git",
        name="Git repositories",
        category="Developer",
        glyph="🌿",
        blurb="Read a local git repository.",
        unlocks="Read the history, diffs, and branches of a local git repo.",
        connect_via="mcp",
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/git",
        command="uvx",
        args=["mcp-server-git", "--repository", "<repo-path>"],
        tools_id="git",
        provenance="reference",
    ),
    Connector(
        # The Tools page's "Verify setup" action (a harmless test server), a
        # diagnostic rather than a capability.
        id="everything",
        name="Demo / connection test",
        category="Developer",
        glyph="🧪",
        blurb="A harmless test server.",
        unlocks="Exercises every MCP feature — handy to confirm the plumbing works "
        "before adding a real one.",
        connect_via="mcp",
        docs_url="https://github.com/modelcontextprotocol/servers/tree/main/src/everything",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-everything"],
        tools_id="everything",
        provenance="reference",
    ),
    Connector(
        # The Directory's browser door is the user's own browser through the
        # add-on (the "browser_addon" LINK card, v1.353.0 G43); a second
        # browser card there would ask a new user to pick between two.
        id="playwright",
        name="Browser control (Playwright)",
        category="Data & Web",
        glyph="🎭",
        blurb="Drive a separate browser.",
        unlocks="Drive a real browser — open pages, click, fill forms, screenshot. "
        "Microsoft's official Playwright MCP.",
        connect_via="mcp",
        docs_url="https://github.com/microsoft/playwright-mcp",
        command="npx",
        args=["-y", "@playwright/mcp@latest"],
        tools_id="playwright",
        provenance="integration",
    ),
]

#: The Tools page's row order (its grid keeps it inside "Enabled" and
#: "Available to add"). Every row's ``tools_id`` appears exactly once.
TOOLS_ORDER: tuple[str, ...] = (
    "filesystem",
    "fetch",
    "memory",
    "sequentialthinking",
    "git",
    "everything",
    "github",
    "playwright",
    "box",
)

#: The helper program a row's command needs, in the Tools card's words (its
#: chip reads "Needs Node"; the dashboard's ``Runtime`` type is exactly these).
TOOLS_RUNTIME: dict[str, str] = {"npx": "Node", "uvx": "Python (uv)"}


def tools_twin(c: Connector) -> str:
    """The id shared by a Directory card and the Tools row that saves the SAME
    pack under the SAME name, else "" (Sequential Thinking's two doors save it
    under two names, so they are not twins — the card lights from either)."""
    return c.id if (c.tools_id and c.tools_id == c.id and c in CATALOG) else ""


def _needs_line(c: Connector) -> str:
    """What the Tools page's add form will ask for, in the card's own field
    labels: "Needs your Box client id and Box client secret." ("" when the
    card asks for nothing typed by name — a folder is asked for in place)."""
    labels = [f.label for f in c.fields if f.kind in ("secret", "env") and not f.optional]
    if not labels:
        return ""
    words = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
    return f"Needs your {words}."


def tools_description(c: Connector) -> str:
    """The Tools card's words: the card's own ``unlocks`` (the same sentence
    the Directory shows) plus what the add form will ask for."""
    return " ".join(p for p in (c.unlocks.strip(), _needs_line(c)) if p)


def tools_row(c: Connector) -> dict:
    """One ``GET /mcp/catalog`` row, the shape the Tools page reads (the route
    adds ``runtime_ready``): id, name, description, command, args,
    ``env_keys`` (only when the form asks for any), ``transport``/``url``/
    ``auth_field`` for a server reached over the network, ``category`` (the
    source chip), ``needs`` (the helper program) and ``directory_twin``."""
    row: dict = {
        "id": c.tools_id,
        "name": c.name,
        "description": tools_description(c),
        "command": c.command,
        "args": list(c.args),
    }
    if is_remote(c):
        row.update({"transport": c.transport, "url": c.url, "auth_field": c.auth_field})
    keys = [f.name for f in c.fields if f.kind in ("secret", "env")]
    if keys:
        row["env_keys"] = keys
    row["category"] = c.provenance
    row["needs"] = "" if is_remote(c) else TOOLS_RUNTIME.get(c.command, c.command)
    # The Directory card that adds this same pack under the same name ("" for
    # a Tools-only row) — the Tools page's "Also in the Directory" link.
    row["directory_twin"] = tools_twin(c)
    return row


def tools_entries() -> list[Connector]:
    """Every entry the Tools page offers, in :data:`TOOLS_ORDER`."""
    by_id = {c.tools_id: c for c in [*CATALOG, *TOOLS_ONLY] if c.tools_id}
    return [by_id[t] for t in TOOLS_ORDER if t in by_id]


def mcp_catalog_rows() -> list[dict]:
    """The Tools page's catalog (``GET /mcp/catalog``), built from this file.
    Fresh dicts on every call — the route copies rows, but a caller that keeps
    the list can never write into a card."""
    return [tools_row(c) for c in tools_entries()]
