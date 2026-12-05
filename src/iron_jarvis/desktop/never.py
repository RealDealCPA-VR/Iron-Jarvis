"""What Jarvis never touches on this PC (next leaps 35-a, D-35.1).

A FIXED list, decided BY CODE before any read of a window: the daemon checks
it before it asks the child to read (``desktop/tools.py``), and the child
checks it again on the window it is about to read (``desktop_worker.py``), so
a window handle Windows gave to another program in between is refused too.
The user may ADD programs to it (Settings › Permissions & ledger › Programs,
the ``desktopnever`` rows in :mod:`.programs`) and can never take one off: the
classes below are code, and no route, tool or setting removes them.

The classes (each with the words a refusal says):

* ``iron_jarvis``   Iron Jarvis's own windows.
* ``sign_in``       Windows sign-in, the lock screen, and the prompts that ask
                    for a password or for administrator rights.
* ``security``      Windows Security.
* ``settings``      the Settings app, whole: which page is open cannot be known
                    without reading it, and its Privacy and security, Accounts
                    and Windows Update pages are on the list.
* ``credentials``   Credential Manager and the stored passwords dialogs.
* ``admin``         the registry editor, the management consoles (certificates,
                    group policy, users) and the user-accounts tools.
* ``passwords``     password managers, by program and by publisher.
* ``terminals``     terminals and shells: typing there would run commands
                    outside the shell tool's guards.
* ``browsers``      web browsers: Your browser and the Jarvis browser are the way.
* ``unknown``       a window whose program cannot be told (a frame Windows
                    draws for an app whose own process is not found, or a
                    program running as administrator that cannot be looked
                    into): refused, never guessed.

Inside a window that may be read, a PASSWORD field's value is never read
(``IsPassword``), and neither is a field whose name reads as a password, a
card, a bank account or a one-time code (:func:`sensitive_field`): the field is
listed with its name and "(not read)".

Pure and dependency-free (``re`` only): the child imports it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Iterable

# --------------------------------------------------------------------- classes --

#: Program file names (lower case) per class.
_EXES: dict[str, frozenset[str]] = {
    "iron_jarvis": frozenset({"iron jarvis.exe", "ironjarvis.exe", "ironjarvis-daemon.exe"}),
    "sign_in": frozenset({
        "logonui.exe", "lockapp.exe", "consent.exe", "credentialuibroker.exe", "credwiz.exe",
        "winlogon.exe", "useraccountbroker.exe",
    }),
    "security": frozenset({
        "sechealthui.exe", "securityhealthhost.exe", "securityhealthsystray.exe", "msascui.exe",
        "smartscreen.exe",
    }),
    "settings": frozenset({"systemsettings.exe", "systemsettingsadminflows.exe"}),
    "credentials": frozenset({"keymgr.exe", "rundll32.exe", "control.exe"}),
    "admin": frozenset({
        "regedit.exe", "regedt32.exe", "mmc.exe", "gpedit.exe", "secpol.exe", "certmgr.exe",
        "lusrmgr.exe", "netplwiz.exe", "useraccountcontrolsettings.exe", "azman.exe", "certlm.exe",
    }),
    "passwords": frozenset({
        "1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe",
        "dashlane.exe", "nordpass.exe", "keeperpasswordmanager.exe", "keeper.exe", "roboform.exe",
        "robotaskbaricon.exe", "enpass.exe", "proton pass.exe", "protonpass.exe", "stpass.exe",
        "pwsafe.exe", "passwordsafe.exe", "bitdefenderpasswordmanager.exe", "passbolt.exe",
    }),
    "terminals": frozenset({
        "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe", "windowsterminal.exe", "wt.exe",
        "openconsole.exe", "conhost.exe", "bash.exe", "sh.exe", "wsl.exe", "wslhost.exe", "mintty.exe",
        "conemu.exe", "conemu64.exe", "cmder.exe", "alacritty.exe", "wezterm-gui.exe", "wezterm.exe",
        "hyper.exe", "tabby.exe", "putty.exe", "kitty.exe", "mobaxterm.exe", "termius.exe", "warp.exe",
        "git-bash.exe", "ubuntu.exe", "debian.exe", "kali.exe", "fluent terminal.exe", "fluentterminal.exe",
    }),
    "browsers": frozenset({
        "msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe",
        "iexplore.exe", "arc.exe", "waterfox.exe", "librewolf.exe", "chromium.exe", "thorium.exe",
        "zen.exe", "floorp.exe", "palemoon.exe", "seamonkey.exe", "duckduckgo.exe", "yandex.exe",
        "browser.exe", "tor.exe", "mullvadbrowser.exe", "sidekick.exe", "maxthon.exe", "comet.exe",
    }),
}

#: Window classes Windows uses for these kinds, whatever the program file.
_CLASSES: dict[str, frozenset[str]] = {
    "terminals": frozenset({
        "consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow", "mintty",
        "virtualconsoleclass", "puttyconfigbox", "putty",
    }),
    "sign_in": frozenset({"credential dialog xaml host", "lockscreencontrollerproxywindow"}),
    "browsers": frozenset({"mozillawindowclass", "ieframe"}),
}

#: Publishers (the company a program names itself after, lower case): a
#: substring match. Refusing more is the safe side of a match.
_PUBLISHERS: dict[str, tuple[str, ...]] = {
    "passwords": (
        "agilebits", "1password", "bitwarden", "lastpass", "dominik reichl", "keepassxc", "dashlane",
        "nordpass", "nord security", "keeper security", "siber systems", "roboform", "enpass", "sinew",
        "proton ag", "sticky password", "lamantine", "passbolt",
    ),
}

#: Words in a program's own name (its description) that place it in a class.
_PRODUCT_WORDS: dict[str, tuple[str, ...]] = {
    "passwords": ("password manager", "password safe", "password vault", "passwords manager"),
    "terminals": ("terminal", "command prompt", "powershell"),
    "browsers": ("web browser",),
}

#: Window titles that name a security page hosted by a general program (the
#: File Explorer frame holds Control Panel's pages; rundll32 holds dialogs).
_TITLES: dict[str, tuple[str, ...]] = {
    "credentials": ("credential manager", "stored user names and passwords", "windows credentials"),
    "security": ("windows security", "windows defender", "security and maintenance", "bitlocker"),
    "admin": ("user accounts", "registry editor", "local users and groups", "group policy",
              "certificates", "local security policy", "user account control"),
}

#: General hosts whose windows are judged by their title (:data:`_TITLES`).
GENERAL_HOSTS = frozenset({"explorer.exe", "dllhost.exe", "taskhostw.exe", "svchost.exe"})

#: The plain words each class is refused with ("Jarvis never reads <words>.").
CLASS_WORDS: dict[str, str] = {
    "iron_jarvis": "Iron Jarvis's own windows",
    "sign_in": "Windows sign-in, the lock screen or a prompt for a password or administrator rights",
    "security": "Windows Security",
    "settings": "the Settings app (its privacy, accounts and update pages are on the list, and which page is "
                "open cannot be known without reading it)",
    "credentials": "Credential Manager or the stored passwords dialogs",
    "admin": "the registry editor, the management consoles or the user-accounts tools",
    "passwords": "password managers",
    "terminals": "terminals and shells (typing there would run commands outside the shell tool's guards)",
    "browsers": "web browsers (Your browser and the Jarvis browser are the way to work in a website)",
    "unknown": "a window whose program it cannot tell",
    "yours": "a program you added to the list of programs Jarvis never touches",
}

#: The classes in the order Settings lists them (``unknown`` and ``yours``
#: are not on that list: the first is a rule, the second the user's own rows).
LISTED: tuple[str, ...] = (
    "passwords", "sign_in", "security", "settings", "credentials", "admin", "terminals", "browsers",
    "iron_jarvis",
)

#: The fixed list's lines that are about FIELDS, not whole windows (35-a
#: review round 1, D-35.1 "passwords, payments"): no window is refused for
#: them; :func:`sensitive_field` keeps their contents unread in every program.
LISTED_FIELDS: tuple[tuple[str, str], ...] = (
    ("private_fields", "the contents of password and payment fields in any program (card numbers, security "
                       "codes and bank account numbers): they are listed by name only"),
)

#: Hosts that draw another program's window (a Store app's frame): the real
#: program is the one that owns the content.
FRAME_HOSTS = frozenset({"applicationframehost.exe"})


@dataclass(frozen=True)
class NeverHit:
    """Why a window is never touched: its class and the sentence."""

    key: str
    words: str

    def refusal(self) -> str:
        return f"Jarvis never reads {self.words}. Nothing was read."


def _low(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def exe_of(path: Any) -> str:
    """The program file's name, lower case ("" for none)."""
    text = str(path or "").replace("/", "\\").rstrip("\\")
    return text.rsplit("\\", 1)[-1].casefold() if text else ""


def _extra_names(extra: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in extra or ():
        name = _low(item)
        if name:
            out.append(name)
    return out


def matches_extra(facts: dict[str, Any], extra: Iterable[Any]) -> bool:
    """Whether one of the user's own additions names this program: its file
    name (with or without ``.exe``), its full path, or its own name."""
    names = _extra_names(extra)
    if not names:
        return False
    exe = exe_of(facts.get("path"))
    stem = exe[:-4] if exe.endswith(".exe") else exe
    full = _low(str(facts.get("path") or "").replace("/", "\\"))
    product = _low(facts.get("product"))
    for want in names:
        w = want.replace("/", "\\")
        if w in (exe, stem, full, product) or (w.endswith(".exe") and w == exe):
            return True
    return False


def never_hit(
    facts: dict[str, Any],
    extra: Iterable[Any] = (),
    own_pids: Iterable[int] = (),
) -> NeverHit | None:
    """The class that keeps Jarvis out of this window, or None.

    ``facts``: ``path`` (the program file), ``publisher``, ``product`` (its
    own name), ``title``, ``cls`` (the window class), ``pid``, and
    ``unresolved`` (a frame host whose program was not found). ``extra``: the
    user's own additions. ``own_pids``: Iron Jarvis's processes. Pure; never
    raises."""
    try:
        return _never_hit(facts or {}, extra, own_pids)
    except Exception:  # noqa: BLE001 — a check that fails is a refusal
        return NeverHit("unknown", CLASS_WORDS["unknown"])


def _never_hit(facts: dict[str, Any], extra: Iterable[Any], own_pids: Iterable[int]) -> NeverHit | None:
    path = str(facts.get("path") or "")
    exe = exe_of(path)
    try:
        pid = int(facts.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    pids = {int(p) for p in (own_pids or ()) if str(p).strip().lstrip("-").isdigit()}
    if pid and pid in pids:
        return NeverHit("iron_jarvis", CLASS_WORDS["iron_jarvis"])
    if facts.get("unresolved") or not exe or exe in FRAME_HOSTS:
        return NeverHit("unknown", CLASS_WORDS["unknown"])
    cls = _low(facts.get("cls"))
    title = _low(facts.get("title"))
    publisher = _low(facts.get("publisher"))
    product = _low(facts.get("product"))
    for key in LISTED:
        if exe in _EXES.get(key, ()):
            return NeverHit(key, CLASS_WORDS[key])
        if cls and cls in _CLASSES.get(key, ()):
            return NeverHit(key, CLASS_WORDS[key])
        if publisher and any(p in publisher for p in _PUBLISHERS.get(key, ())):
            return NeverHit(key, CLASS_WORDS[key])
        if product and any(p in product for p in _PRODUCT_WORDS.get(key, ())):
            return NeverHit(key, CLASS_WORDS[key])
    # Iron Jarvis's own window by its title: its app (a development run is
    # Electron's own program file) or a window titled exactly that.
    if title == "iron jarvis" or (exe == "electron.exe" and title.startswith("iron jarvis")):
        return NeverHit("iron_jarvis", CLASS_WORDS["iron_jarvis"])
    # A GENERAL host (File Explorer holds Control Panel's pages; a COM host
    # holds dialogs) showing a security page: judged by its title. Only these
    # hosts: a document named "user accounts" in an editor is not a page.
    if exe in GENERAL_HOSTS:
        for key in ("credentials", "security", "admin"):
            if title and any(t in title for t in _TITLES[key]):
                return NeverHit(key, CLASS_WORDS[key])
    if matches_extra(facts, extra):
        return NeverHit("yours", CLASS_WORDS["yours"])
    return None


def listed_words() -> list[dict[str, str]]:
    """The fixed list as Settings and ``desktop_programs`` show it."""
    return [{"key": k, "words": CLASS_WORDS[k]} for k in LISTED] + [
        {"key": k, "words": words} for k, words in LISTED_FIELDS
    ]


# ------------------------------------------------------------ sensitive fields --

#: A field whose NAME reads as one of these never has its value read.
_SENSITIVE_RX = re.compile(
    r"(?i)\b(?:"
    r"pass(?:word|code|phrase)s?|pwd|pin(?:\s*code)?|one[\s-]*time\s*(?:code|password)|otp|2fa|mfa"
    r"|verification\s*code|security\s*code|auth(?:entication)?\s*code"
    r"|card\s*(?:number|no\.?|#)|credit\s*card|debit\s*card|cvv2?|cvc2?|csc|expir(?:y|ation)\s*date"
    r"|iban|routing\s*(?:number|no\.?)|account\s*(?:number|no\.?|#)|sort\s*code|swift|bic"
    r"|social\s*security|ssn|secret(?:\s*key)?|api\s*key|access\s*token|private\s*key"
    r"|seed\s*phrase|recovery\s*(?:phrase|code|key)"
    r")\b"
)


def sensitive_field(name: Any = "", automation_id: Any = "", is_password: bool = False) -> bool:
    """Whether a field's value must never be read: a password field
    (``IsPassword``), or one whose name or automation id reads as a password,
    a card, a bank account, a one-time code or a key. Pure."""
    if is_password:
        return True
    for text in (name, automation_id):
        raw = str(text or "")[:200]
        if not raw:
            continue
        # "CardNumber" / "card_number" read as words too.
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])|[_\-.]+", " ", raw)
        if _SENSITIVE_RX.search(spaced):
            return True
    return False


def own_pids() -> set[int]:
    """This process and its parents (the desktop app that started the
    daemon). Never raises."""
    out = {os.getpid()}
    try:
        out.add(os.getppid())
    except Exception:  # noqa: BLE001
        pass
    try:
        import psutil  # noqa: PLC0415

        proc = psutil.Process(os.getpid())
        for parent in proc.parents()[:4]:
            out.add(int(parent.pid))
    except Exception:  # noqa: BLE001 — the names still refuse the windows
        pass
    return out


__all__ = [
    "CLASS_WORDS", "FRAME_HOSTS", "GENERAL_HOSTS", "LISTED", "LISTED_FIELDS", "NeverHit", "exe_of", "listed_words", "matches_extra",
    "never_hit", "own_pids", "sensitive_field",
]
