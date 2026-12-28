"""Secrets Manager (§7, §10) — the shared, Fernet-encrypted credential vault.

Uses a Fernet key persisted beside the store (``<home>/secrets/.secrets.key``,
generated on first use) to encrypt every value at rest. Plaintext is
returned **only** by the explicit, server-side ``get``/``get_oauth`` methods;
``list`` exposes metadata (name/kind/description) but never the value.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import Engine, func
from sqlmodel import Session, select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger
from .models import SecretRecord

#: Recognised secret kinds (free-form ``kind`` is allowed; these are the canon).
KINDS = ("api_key", "oauth", "token", "password", "generic")

_log = get_logger("secrets")


class SecretsManager:
    """Encrypted-at-rest store for API keys, OAuth logins, and tokens.

    The Fernet key lives at ``<home>/secrets/.secrets.key`` (created with the
    directory on first use). Values are
    encrypted on write into ``SecretRecord.enc_value`` and only decrypted by the
    server-side ``get``/``get_oauth`` accessors.
    """

    def __init__(self, home: str | Path, engine: Engine) -> None:
        self.root = Path(home) / "secrets"
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine = engine
        # C8-C7: serialize key rotation against concurrent writes/reads so a
        # set() cannot encrypt under a superseded key during rotate_key().
        self._lock = threading.RLock()
        # DC-P1-4: cache only the Fernet instance and key_valid() verdict keyed
        # by (mtime_ns, size, ino) — NEVER plaintext secrets.
        self._fernet_lock = threading.RLock()
        self._fernet_cache: tuple[int, int, int, Fernet] | None = None
        self._key_valid_cache: tuple[int, int, int, bool] | None = None
        # Reconcile a key rotation interrupted by a crash (a leftover .new file).
        try:
            self._recover_key()
        except Exception:  # noqa: BLE001 — recovery must never block boot
            _log.exception("secrets key recovery failed")

    def _invalidate_key_cache(self, *, fernet: bool = True) -> None:
        with self._fernet_lock:
            if fernet:
                self._fernet_cache = None
            self._key_valid_cache = None

    @staticmethod
    def _key_stat(key_path: Path) -> tuple[int, int, int] | None:
        try:
            st = os.stat(key_path)
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    @staticmethod
    def _atomic_write_key(path: Path, data: bytes) -> None:
        """Write a keyfile crash-safely (unique temp + os.replace) with 0600 perms
        so the Fernet key is never world-readable."""
        import os
        import tempfile

        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            os.chmod(tmp, 0o600)  # owner-only before it becomes the live key
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _key_file_decrypts(self, key_path: Path) -> bool:
        """True if the key at ``key_path`` decrypts a stored secret (or none exist)."""
        if not key_path.exists():
            return False
        with session_scope(self.engine) as db:
            row = db.exec(select(SecretRecord).limit(1)).first()
            enc = row.enc_value if row is not None else None
        if enc is None:
            return True
        try:
            Fernet(key_path.read_bytes()).decrypt(enc.encode("utf-8"))
            return True
        except Exception:  # noqa: BLE001
            return False

    def _recover_key(self) -> None:
        """Finish or discard a rotation interrupted between commit and key promote.

        A leftover ``.secrets.key.new`` means rotate_key didn't complete its final
        atomic promote. Decide by trial-decrypt which key matches the DB ciphertext:
        current already works → drop ``.new``; ``.new`` works (commit landed) →
        promote it; neither but ``.bak`` works (commit never landed) → restore .bak."""
        import os

        key_path = self.root / ".secrets.key"
        new_path = key_path.with_name(key_path.name + ".new")
        bak = key_path.with_name(key_path.name + ".bak")
        with self._lock:
            if not new_path.exists():
                return
            recovered = False
            if self._key_file_decrypts(key_path):
                recovered = True  # promote already happened (or wasn't needed)
            elif self._key_file_decrypts(new_path):
                os.replace(new_path, key_path)  # commit landed; finish the promote
                self._invalidate_key_cache()
                recovered = True
            elif bak.exists() and self._key_file_decrypts(bak):
                self._atomic_write_key(key_path, bak.read_bytes())  # commit never landed
                self._invalidate_key_cache()
                recovered = True
            try:
                os.unlink(new_path)
            except OSError:
                pass
            if recovered:
                try:
                    os.unlink(bak)
                except OSError:
                    pass

    # -- encryption ---------------------------------------------------------
    def _fernet(self, *, force_reload: bool = False) -> Fernet:
        key_path = self.root / ".secrets.key"
        with self._fernet_lock:
            sig = self._key_stat(key_path)
            if sig is None:
                self._fernet_cache = None
                self._key_valid_cache = None
                # First run (no key, no secrets) → generate. But if encrypted secrets
                # ALREADY exist while the key is gone (e.g. a key-less restore), a new
                # key can't decrypt them — generating silently masks the loss. We still
                # generate so the daemon BOOTS (never brick the process the user needs
                # to recover from), but log loudly; the lost state is then surfaced by
                # ``key_valid()`` / the /diagnostics ``secrets_key_valid`` flag.
                if self._has_secret_rows():
                    _log.error(
                        "secrets key %s is MISSING but encrypted secrets exist — "
                        "generating a new key; stored credentials cannot be decrypted "
                        "until the original .secrets.key is restored (re-enter keys to "
                        "fix). See /diagnostics secrets_key_valid.",
                        key_path,
                    )
                key_bytes = Fernet.generate_key()
                self._atomic_write_key(key_path, key_bytes)  # 0600, not world-readable
                f = Fernet(key_bytes)
                new_sig = self._key_stat(key_path)
                if new_sig is not None:
                    self._fernet_cache = (new_sig[0], new_sig[1], new_sig[2], f)
                return f

            cached = self._fernet_cache
            if not force_reload and cached is not None and cached[:3] == sig:
                return cached[3]

            key_bytes = key_path.read_bytes()
            f = Fernet(key_bytes)
            if cached is not None and cached[:3] != sig:
                self._key_valid_cache = None
            self._fernet_cache = (sig[0], sig[1], sig[2], f)
            return f

    def _has_secret_rows(self) -> bool:
        with session_scope(self.engine) as db:
            return db.exec(select(SecretRecord).limit(1)).first() is not None

    def key_valid(self) -> bool:
        """True if the stored key can actually decrypt an existing secret.

        Returns True when there are no secrets yet (nothing to validate). A real
        trial-decrypt of one row catches the lost/mismatched-key condition that
        ``.secrets.key`` *existence* alone cannot — the one signal that reveals a
        key-less restore (vs. a freshly regenerated wrong key reading as present)."""
        key_path = self.root / ".secrets.key"
        with self._lock:
            sig = self._key_stat(key_path)
            if sig is not None:
                with self._fernet_lock:
                    kv = self._key_valid_cache
                    if kv is not None and kv[:3] == sig and kv[3] is True:
                        return True
            else:
                # Missing key file must bust both caches immediately so a key-less
                # restore (e.g. unlinked .secrets.key) is detected on the next call.
                self._invalidate_key_cache()

            with session_scope(self.engine) as db:
                row = db.exec(select(SecretRecord).limit(1)).first()
                enc = row.enc_value if row is not None else None
            if enc is None:
                return True
            try:
                self._decrypt(enc)
                valid = True
            except Exception:  # noqa: BLE001 — InvalidToken (or any decrypt failure)
                valid = False
            new_sig = self._key_stat(key_path)
            if new_sig is not None:
                with self._fernet_lock:
                    self._key_valid_cache = (new_sig[0], new_sig[1], new_sig[2], valid)
            return valid

    def _encrypt(self, value: str) -> str:
        return self._fernet().encrypt(value.encode("utf-8")).decode("utf-8")

    def _decrypt(self, token: str) -> str:
        encoded = token.encode("utf-8")
        try:
            return self._fernet().decrypt(encoded).decode("utf-8")
        except InvalidToken:
            # DC-P1-4 Windows 15.6 ms tick guardrail: a 44-byte Fernet key
            # overwritten in place within the same OS clock tick can share
            # (mtime_ns, size, ino). Invalidate and re-read once before raising.
            key_path = self.root / ".secrets.key"
            if not key_path.exists():
                raise
            self._invalidate_key_cache()
            return self._fernet(force_reload=True).decrypt(encoded).decode("utf-8")

    def rotate_key(self) -> int:
        """Re-encrypt every secret under a fresh Fernet key, CRASH-SAFELY.

        Staging order so a crash at any point is recoverable on next boot
        (:meth:`_recover_key`): the new key is persisted to ``.secrets.key.new`` and
        the old key backed up to ``.secrets.key.bak`` BEFORE the DB commit, then the
        new ciphertext is committed, then ``.new`` is atomically promoted to the
        live key and ``.bak`` is unlinked. Serialized by ``self._lock`` (and SQLite
        ``BEGIN IMMEDIATE`` for cross-process safety) so concurrent ``set()`` calls
        cannot encrypt under the superseded key (C8-C7)."""
        key_path = self.root / ".secrets.key"
        new_path = key_path.with_name(key_path.name + ".new")
        bak = key_path.with_name(key_path.name + ".bak")
        with self._lock:
            old = self._fernet()
            new_key = Fernet.generate_key()
            new = Fernet(new_key)
            is_sqlite = getattr(getattr(self.engine, "dialect", None), "name", "") == "sqlite"
            count = 0
            if is_sqlite:
                with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
                    try:
                        with Session(bind=conn) as db:
                            rows = list(db.exec(select(SecretRecord)))
                            for r in rows:
                                plain = old.decrypt(r.enc_value.encode("utf-8"))
                                r.enc_value = new.encrypt(plain).decode("utf-8")
                                db.add(r)
                            db.flush()
                            count = len(rows)
                        # Persist new key (staged) + back up the old one BEFORE
                        # committing the new ciphertext, so a crash leaves a
                        # recoverable (.new + .bak) state.
                        if key_path.exists():
                            self._atomic_write_key(bak, key_path.read_bytes())
                        self._atomic_write_key(new_path, new_key)
                        conn.exec_driver_sql("COMMIT")
                    except Exception:
                        try:
                            if getattr(getattr(conn, "connection", None), "in_transaction", False):
                                conn.exec_driver_sql("ROLLBACK")
                        except Exception:  # noqa: BLE001
                            pass
                        try:  # commit failed → DB still holds OLD ciphertext; drop staged key
                            os.unlink(new_path)
                        except OSError:
                            pass
                        if key_path.exists():
                            try:
                                os.unlink(bak)
                            except OSError:
                                pass
                        raise
            else:
                with session_scope(self.engine) as db:
                    rows = list(db.exec(select(SecretRecord)))
                    for r in rows:
                        plain = old.decrypt(r.enc_value.encode("utf-8"))
                        r.enc_value = new.encrypt(plain).decode("utf-8")
                        db.add(r)
                    count = len(rows)
                    if key_path.exists():
                        self._atomic_write_key(bak, key_path.read_bytes())
                    self._atomic_write_key(new_path, new_key)
                    try:
                        db.commit()
                    except Exception:
                        try:
                            os.unlink(new_path)
                        except OSError:
                            pass
                        if key_path.exists():
                            try:
                                os.unlink(bak)
                            except OSError:
                                pass
                        raise
            # Commit landed (DB now holds NEW ciphertext) → promote the new key atomically.
            os.replace(new_path, key_path)
            self._invalidate_key_cache()
            # C8-C7: remove superseded master key backup once promotion succeeded.
            try:
                os.unlink(bak)
            except FileNotFoundError:
                pass
            except OSError:
                _log.warning("could not remove superseded secrets key backup %s", bak, exc_info=True)
            return count

    # -- write --------------------------------------------------------------
    def set(
        self,
        name: str,
        value: str,
        kind: str = "generic",
        description: str = "",
    ) -> SecretRecord:
        """Upsert by ``name``: encrypt ``value`` into ``enc_value``, bump ``updated_at``."""
        with self._lock:
            enc = self._encrypt(value)
            with session_scope(self.engine) as db:
                row = db.exec(select(SecretRecord).where(SecretRecord.name == name)).first()
                if row is None:
                    row = SecretRecord(
                        name=name, kind=kind, description=description, enc_value=enc
                    )
                else:
                    row.kind = kind
                    row.description = description
                    row.enc_value = enc
                    row.updated_at = utcnow()
                db.add(row)
                db.commit()
                db.refresh(row)  # re-load expired attrs before the session closes
                self._invalidate_key_cache(fernet=False)
                return row

    def set_oauth(
        self, name: str, token: dict, description: str = ""
    ) -> SecretRecord:
        """Store an OAuth token dict (JSON-encoded then encrypted), kind=``oauth``."""
        return self.set(
            name, json.dumps(token), kind="oauth", description=description
        )

    # -- read (server-side only) -------------------------------------------
    def get(self, name: str) -> str | None:
        """Decrypt and return the plaintext value, or ``None`` if absent.

        NEVER raises on a mismatched / regenerated key (v1.226.0): the first
        decrypt of a key-less restore used to happen DURING boot (Notion LTM in
        build_platform, the calendar poller and the Slack socket in lifespan),
        so ``InvalidToken`` escaped, "Application startup failed", and the
        packaged daemon crash-looped under Electron's restart ladder — with the
        ``/diagnostics secrets_key_valid`` flag meant to surface exactly this
        loss unreachable. A secret the key cannot open reads as absent; the
        loss is logged ONCE per process and ``key_valid()`` carries the truth.
        """
        with self._lock:
            row = self._resolve_row(name)
            if row is None:
                return None
            try:
                return self._decrypt(row.enc_value)
            except InvalidToken:
                self._warn_undecryptable_once(name)
                return None

    def _warn_undecryptable_once(self, name: str) -> None:
        if getattr(self, "_warned_undecryptable", False):
            return
        self._warned_undecryptable = True
        _log.error(
            "secret %r cannot be decrypted with %s — the key was regenerated or "
            "restored from another install; stored credentials read as ABSENT "
            "until the original .secrets.key is restored or the keys are "
            "re-entered. See /diagnostics secrets_key_valid.",
            name,
            self.root / ".secrets.key",
        )

    def get_oauth(self, name: str) -> dict | None:
        """Decrypt and JSON-parse an OAuth token dict, or ``None`` if absent."""
        raw = self.get(name)
        return json.loads(raw) if raw is not None else None

    # -- metadata -----------------------------------------------------------
    def exists(self, name: str) -> bool:
        return self._resolve_row(name) is not None

    def delete(self, name: str, *, case_insensitive: bool = False) -> bool:
        """Delete a secret by name; returns True if at least one row was removed.

        When ``case_insensitive=True`` (and ``name`` is not an internal ``__``
        key), also deletes any case-variant rows that :meth:`get` would match
        via its case-insensitive fallback (e.g. removing ``OPENAI_API_KEY`` when
        disconnecting ``openai_api_key``).
        """
        with self._lock:
            with session_scope(self.engine) as db:
                if case_insensitive and name and not name.startswith("__"):
                    rows = list(
                        db.exec(
                            select(SecretRecord).where(
                                func.lower(SecretRecord.name) == name.lower()
                            )
                        )
                    )
                    if not rows:
                        return False
                    for row in rows:
                        db.delete(row)
                    db.commit()
                    self._invalidate_key_cache(fernet=False)
                    return True
                row = db.exec(select(SecretRecord).where(SecretRecord.name == name)).first()
                if row is None:
                    return False
                db.delete(row)
                db.commit()
                self._invalidate_key_cache(fernet=False)
                return True

    def list(self) -> list[dict]:
        """List secrets as metadata only — NEVER includes the decrypted value."""
        with session_scope(self.engine) as db:
            rows = list(db.exec(select(SecretRecord).order_by(SecretRecord.name)))
        return [
            {
                "name": r.name,
                "kind": r.kind,
                "description": r.description,
                "has_value": True,
                "updated_at": r.updated_at,
            }
            for r in rows
        ]

    # -- internals ----------------------------------------------------------
    def _resolve_row(self, name: str) -> SecretRecord | None:
        row = self._find(name)
        if row is None and name and not name.startswith("__"):
            # Safe case-insensitive fallback ONLY when exact lookup misses
            # (e.g. a user stored "OPENAI_API_KEY" while the app looks up
            # "openai_api_key"). Exact-case matches always win above.
            row = self._find_case_insensitive(name)
        return row

    def _find(self, name: str) -> SecretRecord | None:
        with session_scope(self.engine) as db:
            return db.exec(
                select(SecretRecord).where(SecretRecord.name == name)
            ).first()

    def _find_case_insensitive(self, name: str) -> SecretRecord | None:
        low = name.lower()
        with session_scope(self.engine) as db:
            return db.exec(
                select(SecretRecord)
                .where(func.lower(SecretRecord.name) == low)
                .order_by(SecretRecord.updated_at.desc())
            ).first()
