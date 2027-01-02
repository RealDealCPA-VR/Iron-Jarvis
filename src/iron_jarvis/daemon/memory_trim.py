"""Idle memory trimmer for the Iron Jarvis daemon (v1.837.0).

Reclaims transient SQLite page-cache allocations, cyclic Python heap objects,
cached OpenAPI schemas, and Windows working-set pages without touching any
live user state, active turns, or speed on warm paths:

* ``trim_idle_memory(engine, ...)`` runs non-blocking ``PRAGMA shrink_memory``
  (with a short ``busy_timeout=500`` so it never stalls behind an active
  writer), ``gc.collect()``, optional OpenAPI schema release, and best-effort
  Windows ``SetProcessWorkingSetSizeEx(GetCurrentProcess(), -1, -1, 0)``.
* ``idle_trim_loop(...)`` runs ONCE after boot settles (~30 s) and then AT MOST
  ONCE per idle window (120 s with zero active turns, runs, or requests),
  re-arming only when new activity occurs.
* Stateless and free of module-level ``Platform`` or ``Engine`` references.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import sys
import time
from typing import Any, Callable

from ..core.db import BUSY_TIMEOUT_MS

log = logging.getLogger("iron_jarvis.daemon.memory_trim")

#: Seconds after lifespan startup before the post-boot trim runs.
BOOT_SETTLE_S = 30.0
#: Seconds of zero daemon activity before an idle trim runs.
IDLE_AFTER_S = 120.0
#: Poll cadence while checking for idle windows.
CHECK_EVERY_S = 15.0
#: Short PRAGMA busy_timeout (ms) so idle shrink never blocks a live writer.
SHRINK_BUSY_TIMEOUT_MS = 500


def trim_os_working_set() -> bool:
    """Best-effort OS working-set trim (Windows only; safe no-op elsewhere).

    Calls ``SetProcessWorkingSetSizeEx(GetCurrentProcess(), -1, -1, 0)`` so
    Windows releases untouched resident pages back to the standby list without
    discarding live heap objects. Never raises.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetProcessWorkingSetSizeEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_uint32,
        ]
        k32.SetProcessWorkingSetSizeEx.restype = ctypes.c_int
        handle = k32.GetCurrentProcess()
        neg1 = ctypes.c_size_t(-1)
        return bool(k32.SetProcessWorkingSetSizeEx(handle, neg1, neg1, 0))
    except Exception:  # noqa: BLE001 — OS trim is strictly best-effort
        log.debug("OS working-set trim failed", exc_info=True)
        return False


def shrink_sqlite_memory(
    engine: Any,
    *,
    busy_timeout_ms: int = SHRINK_BUSY_TIMEOUT_MS,
) -> bool:
    """Run non-blocking ``PRAGMA shrink_memory`` on a file-backed SQLite engine.

    Uses a short ``busy_timeout`` so an active writer is never delayed, and
    restores the standard :data:`BUSY_TIMEOUT_MS` before returning the
    connection to the pool. Skips ``:memory:`` databases. Never raises.
    """
    if engine is None:
        return False
    url = getattr(engine, "url", None)
    database = str(getattr(url, "database", "") or "")
    if not database or database == ":memory:":
        return False
    try:
        with engine.connect() as conn:
            try:
                conn.exec_driver_sql(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
                conn.exec_driver_sql("PRAGMA shrink_memory")
            finally:
                try:
                    conn.exec_driver_sql(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_MS)}")
                except Exception:  # noqa: BLE001
                    pass
        return True
    except Exception:  # noqa: BLE001 — locked or closing DB is simply skipped
        log.debug("SQLite shrink_memory skipped", exc_info=True)
        return False


def trim_idle_memory(
    engine: Any,
    *,
    app: Any = None,
    shrink_sqlite: bool = True,
    collect_gc: bool = True,
    trim_os_ws: bool = True,
    os_trim_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Reclaim idle SQLite cache, Python GC garbage, cached OpenAPI schema,
    and OS working set. BLOCKING — call via ``asyncio.to_thread`` from async."""
    sqlite_shrunk = False
    gc_collected = 0
    openapi_cleared = False
    os_trimmed = False

    if app is not None and getattr(app, "openapi_schema", None) is not None:
        try:
            app.openapi_schema = None
            openapi_cleared = True
        except Exception:  # noqa: BLE001
            pass

    if shrink_sqlite and engine is not None:
        sqlite_shrunk = shrink_sqlite_memory(engine)

    if collect_gc:
        try:
            gc_collected = int(gc.collect())
        except Exception:  # noqa: BLE001
            gc_collected = 0

    if trim_os_ws:
        fn = os_trim_fn if os_trim_fn is not None else trim_os_working_set
        try:
            os_trimmed = bool(fn())
        except Exception:  # noqa: BLE001
            os_trimmed = False

    return {
        "sqlite_shrunk": sqlite_shrunk,
        "gc_collected": gc_collected,
        "openapi_cleared": openapi_cleared,
        "os_trimmed": os_trimmed,
    }


async def idle_trim_loop(
    engine: Any,
    *,
    app: Any = None,
    is_busy: Callable[[], bool],
    last_activity: Callable[[], float],
    boot_settle_s: float = BOOT_SETTLE_S,
    idle_after_s: float = IDLE_AFTER_S,
    check_every_s: float = CHECK_EVERY_S,
    clock: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], Any] = asyncio.sleep,
    os_trim_fn: Callable[[], bool] | None = None,
    on_tick: Callable[[bool, BaseException | None], None] | None = None,
    on_trim: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Lifespan loop that trims idle memory once after boot settles and once
    per idle window (zero active turns/runs/requests for ``idle_after_s``)."""
    trimmed_for_activity: float | None = None

    # 1. One-shot post-boot settle trim (after boot traffic quiets down).
    if boot_settle_s > 0:
        await sleep_fn(boot_settle_s)
    if not is_busy():
        try:
            snap_ts = float(last_activity())
            res = await asyncio.to_thread(
                trim_idle_memory,
                engine,
                app=app,
                os_trim_fn=os_trim_fn,
            )
            trimmed_for_activity = snap_ts
            if on_trim is not None:
                on_trim(res)
            if on_tick is not None:
                on_tick(True, None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("post-boot memory trim failed", exc_info=True)
            if on_tick is not None:
                on_tick(False, exc)

    # 2. Steady-state: trim at most ONCE per idle window, re-arming only on new activity.
    while True:
        await sleep_fn(max(0.01, float(check_every_s)))
        try:
            if is_busy():
                continue
            act_ts = float(last_activity())
            if trimmed_for_activity is not None and act_ts <= trimmed_for_activity:
                continue
            if float(clock()) - act_ts < float(idle_after_s):
                continue
            res = await asyncio.to_thread(
                trim_idle_memory,
                engine,
                app=app,
                os_trim_fn=os_trim_fn,
            )
            trimmed_for_activity = act_ts
            if on_trim is not None:
                on_trim(res)
            if on_tick is not None:
                on_tick(True, None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("idle memory trim failed", exc_info=True)
            if on_tick is not None:
                on_tick(False, exc)


__all__ = [
    "BOOT_SETTLE_S",
    "CHECK_EVERY_S",
    "IDLE_AFTER_S",
    "SHRINK_BUSY_TIMEOUT_MS",
    "idle_trim_loop",
    "shrink_sqlite_memory",
    "trim_idle_memory",
    "trim_os_working_set",
]
