"""Connection specs — the static catalog of connectable LLM providers.

A :class:`ConnectionSpec` declares *how* a provider is connected (API key vs
OAuth 2.0 + PKCE vs browser session), the public endpoints needed for OAuth, and
human-facing help text. Specs carry **no** secret values — only the *name* of the
vault entry a credential is stored under. The actual credential always lives in
the encrypted :class:`~iron_jarvis.secrets.manager.SecretsManager`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Connection methods understood by the registry.
METHODS = ("api_key", "oauth", "browser")

#: Cloud drive providers whose desktop sync clients can place a local synced
#: folder on this PC (:func:`discover_synced_cloud_folders`).
CLOUD_SYNC_PROVIDERS: tuple[str, ...] = ("onedrive", "google_drive", "dropbox")

#: Maximum size of a desktop sync client metadata file (e.g. Dropbox info.json)
#: that :func:`discover_synced_cloud_folders` will read.
_SYNC_META_MAX_BYTES = 65_536


@dataclass
class ConnectionSpec:
    """Declarative description of a connectable provider (no secrets)."""

    provider: str
    display_name: str
    method: str  # "api_key" | "oauth" | "browser" — the PRIMARY connect method
    auth_url: str = ""
    token_url: str = ""
    scopes: list[str] = field(default_factory=list)
    docs_url: str = ""
    key_help: str = ""
    key_secret_name: str = ""
    #: Embedded PUBLIC OAuth client id (a native/PKCE app id shipped by the
    #: provider's own CLI) so a user can "log in with their account" with NO app
    #: registration. Overridable via the ``<provider>_oauth_client_id`` secret.
    oauth_client_id: str = ""
    #: Help text for the account-login (OAuth) option, when distinct from key_help.
    oauth_help: str = ""
    #: Redirect URI REGISTERED for the embedded public client. OAuth servers
    #: hard-reject any unregistered redirect_uri ("Redirect URI ... is not
    #: supported by client"), so when riding a provider's own public CLI client
    #: this MUST be one of ITS registered values — the daemon's localhost
    #: callback only works for user-registered custom apps.
    oauth_redirect_uri: str = ""
    #: Provider-specific extra query params for the authorization URL (e.g.
    #: Google's ``access_type``/``prompt``, Anthropic's ``code=true``
    #: manual-code switch). NOT hardcoded in the OAuth client — Google-isms sent
    #: to other providers can invalidate the whole authorize request.
    oauth_extra_auth_params: dict[str, str] = field(default_factory=dict)
    #: Body encoding for token exchange/refresh: "form" (the RFC 6749 default)
    #: or "json" (Anthropic's console token endpoint).
    oauth_token_format: str = "form"
    #: Manual-code flow: instead of redirecting to a local callback, the provider
    #: shows the user an authorization code (``code#state``) to paste back into
    #: the Connections page.
    oauth_manual_code: bool = False
    #: After the code exchange, mint a REAL API key from the login's ``id_token``
    #: via the RFC 8693 token-exchange grant (the OpenAI Codex flow) and store
    #: THAT as the credential — the account's access token itself is NOT accepted
    #: by the provider's inference API.
    oauth_key_exchange: bool = False
    #: Optional catalog connector id that shares the same underlying account
    #: (for example, ``onedrive`` OAuth memory indexing vs the locked
    #: ``microsoft_365`` connection that reads OneDrive files in Local-only chats).
    related_connector: str = ""
    #: Optional local desktop sync client key (one of :data:`CLOUD_SYNC_PROVIDERS`)
    #: whose synced folders on this PC can be browsed directly by document tools.
    local_sync_provider: str = ""
    #: False for vault-only preview connectors (``UNWIRED_PROVIDERS``) whose
    #: credentials can be stored ahead of live checks and callable app tools.
    tools_wired: bool = True
    #: Optional pre-connect honesty note shown before a user saves a credential.
    pre_connect_note: str = ""

    @property
    def supports_oauth(self) -> bool:
        """True when this provider can be connected by an OAuth account login.
        The client id may be embedded here (a public CLI app id) OR supplied by
        the registry's ``oauth_app`` resolver, so only the endpoints are required."""
        return bool(self.auth_url and self.token_url)

    @property
    def supports_api_key(self) -> bool:
        return bool(self.key_secret_name)


def generic_oauth_spec(
    provider: str,
    *,
    auth_url: str,
    token_url: str,
    display_name: str = "",
    scopes: list[str] | None = None,
    docs_url: str = "",
) -> ConnectionSpec:
    """Build an OAuth :class:`ConnectionSpec` for an arbitrary provider.

    Lets callers wire up any standards-compliant OAuth 2.0 + PKCE provider
    without hard-coding it into :data:`BUILTIN_SPECS`.
    """

    return ConnectionSpec(
        provider=provider,
        display_name=display_name or provider.replace("_", " ").title(),
        method="oauth",
        auth_url=auth_url,
        token_url=token_url,
        scopes=list(scopes or []),
        docs_url=docs_url,
    )


#: Built-in, ready-to-connect providers.
BUILTIN_SPECS: dict[str, ConnectionSpec] = {
    # Anthropic and OpenAI are API-KEY-ONLY here. The subscription (Claude
    # Pro/Max, ChatGPT/Codex) is used the SANCTIONED way — by inheriting the
    # login you already performed in the provider's own CLI (`claude` / `codex`),
    # never by this app minting its own account token. So there is deliberately
    # NO embedded-public-client OAuth flow on these two cards: the app never runs
    # a claude.ai / ChatGPT login on your behalf. See providers/adapters/
    # subprocess_cli.py (the inherited-CLI adapters) and the router alias that
    # routes a keyless Claude/OpenAI request to the logged-in CLI.
    "anthropic": ConnectionSpec(
        provider="anthropic",
        display_name="Anthropic (Claude)",
        method="api_key",
        docs_url="https://console.anthropic.com/settings/keys",
        key_help=(
            "Paste an Anthropic API key (sk-ant-…) for direct API use. Or skip "
            "this: if you're logged into the Claude CLI (`claude`) on this "
            "machine, Iron Jarvis inherits that subscription login automatically "
            "— no key needed."
        ),
        key_secret_name="anthropic_api_key",
    ),
    "openai": ConnectionSpec(
        provider="openai",
        display_name="OpenAI",
        method="api_key",
        docs_url="https://platform.openai.com/api-keys",
        key_help=(
            "Paste an OpenAI API key (sk-…) for direct API use. Or skip this: if "
            "you're logged into the Codex CLI (`codex`) on this machine, Iron "
            "Jarvis inherits that ChatGPT subscription login automatically — no "
            "key needed."
        ),
        key_secret_name="openai_api_key",
    ),
    "xai": ConnectionSpec(
        provider="xai",
        display_name="xAI (Grok)",
        method="api_key",  # xAI uses API keys today (OpenAI-compatible api.x.ai)
        docs_url="https://console.x.ai",
        key_help="Get a key at console.x.ai",
        key_secret_name="xai_api_key",
        # OAuth-READY: leave auth_url/token_url/oauth_client_id unset so this is
        # key-only for now. The moment xAI publishes a public OAuth/PKCE client,
        # set those three here (or override via the xai_oauth_client_id secret) and
        # "Log in with your account" lights up through the SAME registry path used
        # by Anthropic/OpenAI — no other code change needed.
        oauth_help="xAI uses an API key today; account login activates once xAI ships a public OAuth client.",
    ),
    # v1.355.0 (G46): Gemini TAKES AN API KEY. The card used to offer only the
    # account login, which first needs an OAuth client the user registers in
    # Google Cloud Console — while the key most Gemini users have (Google AI
    # Studio: ``AQ.…`` since 2026-05-28, ``AIza…`` before) could not be
    # pasted. The key is now the primary way
    # (``method="api_key"``, so the card's chip says "API key"); the login
    # stays for whoever set one up (``supports_oauth`` keeps the endpoints).
    # ``providers/google_key.is_google_api_key`` decides which header the
    # stored credential rides; the registry still prefers a login token when
    # one is stored, exactly as before.
    "google": ConnectionSpec(
        provider="google",
        display_name="Google (Gemini)",
        method="api_key",
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scopes=[
            # Authorizes generateContent on the Generative Language API. The
            # ``.retriever`` scope only covers semantic retrieval, so an access
            # token minted with it is rejected (401) by generateContent.
            "https://www.googleapis.com/auth/generative-language",
            "openid",
            "email",
        ],
        docs_url="https://aistudio.google.com/apikey",
        key_help=(
            "Paste a Gemini API key from Google AI Studio: "
            "aistudio.google.com/apikey (a new key starts AQ., an older one AIza)."
        ),
        key_secret_name="google_api_key",
        oauth_help=(
            "Logging in with your Google account needs an OAuth 2.0 Client ID "
            "you create in Google Cloud Console first."
        ),
        # Google-specific authorize params (moved out of the generic OAuth client):
        # offline access_type + forced consent are what make Google return a
        # refresh_token; other providers reject or ignore these.
        oauth_extra_auth_params={"access_type": "offline", "prompt": "consent"},
    ),
    "openrouter": ConnectionSpec(
        provider="openrouter",
        display_name="OpenRouter",
        method="api_key",  # one key routes every lab's models (OpenAI-compatible)
        docs_url="https://openrouter.ai/settings/keys",
        key_help=(
            "Get a key at openrouter.ai — one key routes hundreds of models "
            "from every lab (model ids are namespaced, e.g. "
            "x-ai/grok-code-fast-1 or openrouter/auto)."
        ),
        key_secret_name="openrouter_api_key",
    ),
    "custom": ConnectionSpec(
        provider="custom",
        display_name="Custom endpoint",
        method="api_key",
        key_help=(
            "Any OpenAI-compatible inference API: Ollama Cloud "
            "(https://ollama.com), LM Studio, vLLM, llama.cpp server, a private "
            "gateway... Set the base URL in Settings (custom_base_url) + the "
            "default model (custom_model); the key here is OPTIONAL — keyless "
            "local servers work without connecting one."
        ),
        key_secret_name="custom_api_key",
    ),
    # --- Creative media (NOT an LLM) ------------------------------------------
    # Pixio powers the pixio_* agent tools + the Creative gallery's publish
    # button. The secret name is the bare "pixio" the tools already resolve.
    "pixio": ConnectionSpec(
        provider="pixio",
        display_name="Pixio (creative media)",
        method="api_key",
        docs_url="https://beta.pixio.myapps.ai",
        key_help=(
            "Generate images, video, and audio (the Creative gallery + the "
            "pixio_* agent tools). Keys look like pxio_live_… — get one at "
            "beta.pixio.myapps.ai."
        ),
        key_secret_name="pixio",
    ),
    "mock": ConnectionSpec(
        provider="mock",
        display_name="Demo model (scripted)",  # v1.357.0: lib/demoWords DEMO_MODEL_LABEL
        method="api_key",
        key_help="No key required — always connectable for offline testing.",
        key_secret_name="mock_api_key",
    ),
    # --- Cloud STORAGE providers (memory/RAG sources, NOT LLMs) --------------
    # Connected as OAuth apps so a Drive/OneDrive/Dropbox folder can be a
    # long-term-memory source (see ltm/sources.py CLOUD_DRIVE_KINDS). They use a
    # DISTINCT provider id from any LLM (e.g. Gemini's "google") so credentials
    # never collide. There's no public CLI client to ride for storage, so the
    # user registers their own OAuth app (a "Desktop"/"Mobile & desktop" client
    # that permits a localhost redirect) and supplies its client id/secret via
    # the <provider>_oauth_client_id / _oauth_client_secret vault entries — the
    # daemon then rides its own localhost callback + refreshes tokens as usual.
    "google_drive": ConnectionSpec(
        provider="google_drive",
        display_name="Google Drive (memory)",
        method="oauth",
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/drive", "openid", "email"],
        docs_url="https://console.cloud.google.com/apis/credentials",
        oauth_help=(
            "Connect Google Drive to search and index its files into a memory base. "
            "Register a 'Desktop app' OAuth client in Google Cloud Console and "
            "paste its client id and secret. If Google Drive for desktop is already "
            "synced to a folder on this PC, document tools can also work directly "
            "in that local folder with no cloud sign-in."
        ),
        # offline access_type + forced consent are what make Google return a
        # refresh_token (so the connection survives token expiry).
        oauth_extra_auth_params={"access_type": "offline", "prompt": "consent"},
        local_sync_provider="google_drive",
    ),
    "onedrive": ConnectionSpec(
        provider="onedrive",
        display_name="OneDrive (memory)",
        method="oauth",
        auth_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
        # offline_access is what yields a refresh_token on Microsoft identity.
        scopes=["Files.ReadWrite", "offline_access", "openid"],
        docs_url="https://portal.azure.com",
        oauth_help=(
            "Connect OneDrive to search and index its files into a memory base. "
            "Note: if you already connected Microsoft 365 (Outlook, Calendar, OneDrive), "
            "that connection already reads your OneDrive files in Local-only chats "
            "using your firm's Microsoft 365 sign-in — you only need this separate "
            "OAuth connection to index OneDrive into a memory base, and you can also "
            "open your local synced OneDrive folder on this PC directly. Register an "
            "app in Entra ID (Azure AD) with a 'Mobile and desktop' platform and a "
            "http://localhost redirect, then paste its client id and secret."
        ),
        related_connector="microsoft_365",
        local_sync_provider="onedrive",
    ),
    "dropbox": ConnectionSpec(
        provider="dropbox",
        display_name="Dropbox (memory)",
        method="oauth",
        auth_url="https://www.dropbox.com/oauth2/authorize",
        token_url="https://api.dropboxapi.com/oauth2/token",
        scopes=[
            "files.metadata.read",
            "files.content.read",
            "files.content.write",
        ],
        docs_url="https://www.dropbox.com/developers/apps",
        oauth_help=(
            "Connect Dropbox to search and index its files into a memory base. "
            "Create an app at dropbox.com/developers/apps with a http://localhost "
            "redirect and paste its app key and secret. If Dropbox is already synced "
            "to a folder on this PC, document tools can also work directly in that "
            "local folder."
        ),
        # token_access_type=offline is Dropbox's switch for issuing a refresh token.
        oauth_extra_auth_params={"token_access_type": "offline"},
        local_sync_provider="dropbox",
    ),
    # --- CPA practice & accounting connections (NOT LLMs) --------------------
    "quickbooks_online": ConnectionSpec(
        provider="quickbooks_online",
        display_name="QuickBooks Online",
        method="oauth",
        auth_url="https://appcenter.intuit.com/connect/oauth2",
        token_url="https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
        scopes=["com.intuit.quickbooks.accounting", "openid", "email"],
        docs_url="https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/oauth-2.0",
        oauth_help=(
            "Connect QuickBooks Online using an OAuth 2.0 app you register in the "
            "Intuit Developer Portal with a http://localhost redirect, then paste "
            "its client id and secret."
        ),
        tools_wired=False,
        pre_connect_note=(
            "Vault preview only: credentials can be saved now, but live verification "
            "and chat tools for QuickBooks Online are not wired yet."
        ),
    ),
    "taxdome": ConnectionSpec(
        provider="taxdome",
        display_name="TaxDome",
        method="api_key",
        docs_url="https://help.taxdome.com/",
        key_help=(
            "Paste your TaxDome API key from TaxDome API settings. "
            "The key stays encrypted in the Iron Jarvis vault."
        ),
        key_secret_name="taxdome_api_key",
        tools_wired=False,
        pre_connect_note=(
            "Vault preview only: credentials can be saved now, but live verification "
            "and chat tools for TaxDome are not wired yet."
        ),
    ),
    "karbon": ConnectionSpec(
        provider="karbon",
        display_name="Karbon",
        method="api_key",
        docs_url="https://developers.karbonhq.com/",
        key_help=(
            "Paste your Karbon API access key from Karbon Settings › API Applications. "
            "The key stays encrypted in the Iron Jarvis vault."
        ),
        key_secret_name="karbon_api_key",
        tools_wired=False,
        pre_connect_note=(
            "Vault preview only: credentials can be saved now, but live verification "
            "and chat tools for Karbon are not wired yet."
        ),
    ),
    "sharefile": ConnectionSpec(
        provider="sharefile",
        display_name="ShareFile",
        method="oauth",
        auth_url="https://secure.sharefile.com/oauth/authorize",
        token_url="https://secure.sharefile.com/oauth/token",
        docs_url="https://api.sharefile.com/docs/",
        oauth_help=(
            "Connect Progress ShareFile using an OAuth 2.0 client registered in your "
            "ShareFile API portal (api.sharefile.com), then paste its client id and secret."
        ),
        tools_wired=False,
        pre_connect_note=(
            "Vault preview only: credentials can be saved now, but live verification "
            "and chat tools for ShareFile are not wired yet."
        ),
    ),
    "docusign": ConnectionSpec(
        provider="docusign",
        display_name="DocuSign",
        method="oauth",
        auth_url="https://account.docusign.com/oauth/auth",
        token_url="https://account.docusign.com/oauth/token",
        scopes=["signature", "extended"],
        docs_url="https://developers.docusign.com/platform/auth/",
        oauth_help=(
            "Connect DocuSign using an OAuth 2.0 app created in DocuSign Apps and Keys "
            "with a http://localhost redirect, then paste its integration key (client id) "
            "and secret."
        ),
        tools_wired=False,
        pre_connect_note=(
            "Vault preview only: credentials can be saved now, but live verification "
            "and chat tools for DocuSign are not wired yet."
        ),
    ),
}


@dataclass(frozen=True)
class SyncedDriveFolder:
    """One locally synced Cloud Drive folder discovered on this PC."""

    provider: str  # "onedrive" | "google_drive" | "dropbox"
    label: str
    path: str
    source: str    # "env" | "home" | "config"


def _norm_folder_key(path: Path) -> str:
    """Stable deduplication key for a local folder path."""
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    return resolved.casefold() if os.name == "nt" else resolved


def _add_synced(
    out: list[SyncedDriveFolder],
    seen: set[str],
    provider: str,
    label: str,
    candidate: Path,
    source: str,
) -> None:
    try:
        if not candidate.is_dir():
            return
        resolved = candidate.resolve()
    except OSError:
        return
    key = _norm_folder_key(resolved)
    if key in seen:
        return
    seen.add(key)
    out.append(SyncedDriveFolder(provider=provider, label=label, path=str(resolved), source=source))


def _dropbox_config_paths(env: Mapping[str, str], home: Path) -> list[Path]:
    paths: list[Path] = []
    for var in ("LOCALAPPDATA", "APPDATA"):
        base = str(env.get(var, "") or "").strip()
        if base:
            paths.append(Path(base) / "Dropbox" / "info.json")
    paths.append(home / ".dropbox" / "info.json")
    return paths


def _discover_dropbox(
    env: Mapping[str, str], home: Path, out: list[SyncedDriveFolder], seen: set[str]
) -> None:
    for cfg_path in _dropbox_config_paths(env, home):
        try:
            if not cfg_path.is_file() or cfg_path.stat().st_size > _SYNC_META_MAX_BYTES:
                continue
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for account_key, label in (("business", "Dropbox (Business)"), ("personal", "Dropbox (Personal)")):
            entry = data.get(account_key)
            if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"].strip():
                _add_synced(out, seen, "dropbox", label, Path(entry["path"].strip()), "config")
    _add_synced(out, seen, "dropbox", "Dropbox", home / "Dropbox", "home")
    try:
        for child in sorted(home.iterdir(), key=lambda p: p.name.casefold()):
            if child.name.startswith("Dropbox (") and child.is_dir():
                _add_synced(out, seen, "dropbox", child.name, child, "home")
    except OSError:
        pass


def _discover_onedrive(
    env: Mapping[str, str], home: Path, out: list[SyncedDriveFolder], seen: set[str]
) -> None:
    for var, label in (
        ("OneDriveCommercial", "OneDrive (Work)"),
        ("OneDriveConsumer", "OneDrive (Personal)"),
        ("OneDrive", "OneDrive"),
    ):
        raw = str(env.get(var, "") or "").strip()
        if raw:
            _add_synced(out, seen, "onedrive", label, Path(raw), "env")
    _add_synced(out, seen, "onedrive", "OneDrive", home / "OneDrive", "home")
    try:
        for child in sorted(home.iterdir(), key=lambda p: p.name.casefold()):
            if child.name.startswith("OneDrive - ") and child.is_dir():
                _add_synced(out, seen, "onedrive", child.name, child, "home")
    except OSError:
        pass


def _discover_google_drive(
    env: Mapping[str, str], home: Path, out: list[SyncedDriveFolder], seen: set[str]
) -> None:
    raw = str(env.get("GOOGLE_DRIVE_DIR", "") or "").strip()
    if raw:
        _add_synced(out, seen, "google_drive", "Google Drive", Path(raw), "env")
    for name, label in (("Google Drive", "Google Drive"), ("My Drive", "Google Drive (My Drive)")):
        _add_synced(out, seen, "google_drive", label, home / name, "home")
    cloud_storage = home / "CloudStorage"
    try:
        if cloud_storage.is_dir():
            for child in sorted(cloud_storage.iterdir(), key=lambda p: p.name.casefold()):
                if child.name.startswith("GoogleDrive-") and child.is_dir():
                    _add_synced(out, seen, "google_drive", child.name, child, "home")
    except OSError:
        pass


def discover_synced_cloud_folders(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
    providers: Iterable[str] | None = None,
) -> list[SyncedDriveFolder]:
    """Discover locally synced OneDrive, Google Drive, and Dropbox folders on
    this PC without making any network calls or changing any files.

    ``env`` and ``home`` default to ``os.environ`` and ``Path.home()`` and can
    be injected for deterministic offline testing.
    """
    use_env = os.environ if env is None else env
    use_home = Path.home() if home is None else Path(home)
    wanted = set(CLOUD_SYNC_PROVIDERS if providers is None else providers)
    out: list[SyncedDriveFolder] = []
    seen: set[str] = set()
    if "onedrive" in wanted:
        _discover_onedrive(use_env, use_home, out, seen)
    if "google_drive" in wanted:
        _discover_google_drive(use_env, use_home, out, seen)
    if "dropbox" in wanted:
        _discover_dropbox(use_env, use_home, out, seen)
    return out


def reconcile_onedrive_overlap(
    connected_providers: Iterable[str],
    mcp_server_names: Iterable[str],
) -> dict[str, Any]:
    """Explain the relationship between the ``onedrive`` OAuth memory-base
    connection and the locked ``microsoft_365`` extension so users and tools
    never confuse the two auth paths."""
    provs = {str(p or "").strip().lower() for p in connected_providers}
    mcps = {str(n or "").strip().lower() for n in mcp_server_names}
    m365 = "microsoft_365" in mcps
    onedrive = "onedrive" in provs
    if m365 and onedrive:
        note = (
            "Both Microsoft 365 (Outlook, Calendar, OneDrive) and OneDrive (memory) "
            "are connected. Microsoft 365 uses your firm's locked sign-in for Local-only "
            "chats, while OneDrive (memory) indexes folders into a memory base."
        )
    elif m365:
        note = (
            "Microsoft 365 is already connected and can read your OneDrive files in "
            "Local-only chats. You only need the separate OneDrive (memory) connection "
            "if you want OneDrive indexed into a memory base."
        )
    elif onedrive:
        note = (
            "OneDrive (memory) is connected for memory-base indexing. Connect "
            "Microsoft 365 if you also want Local-only Outlook, Calendar, and OneDrive tools."
        )
    else:
        note = (
            "Neither Microsoft 365 nor OneDrive (memory) is connected. You can still "
            "open a local synced OneDrive folder on this PC directly."
        )
    return {
        "overlap": bool(m365 and onedrive),
        "microsoft_365_connected": m365,
        "onedrive_oauth_connected": onedrive,
        "related_connector": BUILTIN_SPECS["onedrive"].related_connector,
        "note": note,
    }
