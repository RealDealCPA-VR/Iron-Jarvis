"""The intelligence plan, release 12: does a model that holds little finish at
least as many tasks with the SHORT instructions? (NOT RUN BY ANYONE YET: it
uses the owner's own model server. The owner said yes to measurements on
2026-11-27; whoever runs it still passes ``--owner-said-yes`` by hand.)

The short variant reaches a model only when release 9 MEASURED it as
holding little (``daemon/chat_prompt.holds_little``). So the comparison is
the SAME model through two scratch daemons of THIS build:

* ``full``: a scratch root where the model was never measured (today's
  instructions, byte for byte);
* ``short``: a scratch root where Measure found it holding little (on the
  Model servers card, or ``POST /envelope/<provider>/<model>/probe``).

    uv run python scripts/measure_short_prompt.py tasks --seed 2026 --out set.json
    uv run python scripts/measure_short_prompt.py run --daemon http://127.0.0.1:8899 \\
        --token-file <full root>/token.txt --provider ollama --model qwen3:4b \\
        --tasks set.json --work <empty folder> --variant full --out full.json --owner-said-yes
    uv run python scripts/measure_short_prompt.py run --daemon http://127.0.0.1:8898 \\
        --token-file <short root>/token.txt ... --variant short --out short.json --owner-said-yes
    uv run python scripts/measure_short_prompt.py compare full.json short.json

``run`` reads ``GET /envelope/<provider>/<model>`` first and REFUSES when the
daemon would not send the variant asked for (a ``short`` run against a model
that is not measured as holding little would measure nothing).

Rules it keeps (CLAUDE.md): it never talks to the owner's live app (ports
8787 and 8765 are refused, and so is any host but this PC); a scratch daemon
has its own root, its own port, its own ``IRON_PROXY_DATA_DIR`` and
``IRONJARVIS_OPENCODE_CONFIG_DIR`` and no provider or media keys; every
task's material is MADE UP; the set is drawn fresh from a seed and must
never be tuned to (a fix found by reading its misses is checked on a new
seed). ``run`` refuses without ``--owner-said-yes``.

What is counted, mechanically, never from the model's closing words: a
drafting task is finished when the reply holds a fenced ```email block whose
first line is ``Subject:`` and that names the person; a chart task when the
reply's ```chart block is JSON with exactly the labels and numbers given; a
file task when its checker passes on the folder afterwards (the chat's own
tools did the work). The three kinds follow the three parts the short
variant words shorter (the drafts fence, the charts fence, the lookup's brief
and the tools a plain chat holds).
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

#: Ports that belong to the owner's live services: never measured against.
LIVE_PORTS = (8787, 8765)
TASK_COUNT = 36

_WORDS = (
    "amber", "basalt", "cinder", "delta", "ember", "fjord", "garnet", "harbor", "indigo",
    "juniper", "kelp", "lumen", "marrow", "nimbus", "onyx", "pollen", "quartz", "russet",
    "sorrel", "thistle", "umber", "vellum", "willow", "yarrow", "zephyr",
)
_NAMES = ("Avery", "Bram", "Cleo", "Dara", "Emil", "Fenna", "Gus", "Hana", "Ivo", "Juno")
_TOPICS = ("the garden rota", "next week's choir practice", "the library book sale",
           "a change to the bus timetable", "the bake stall", "the cycling club's new route")


@dataclass
class Task:
    """One made-up task: the words, the files written before (file tasks
    only) and what the checker expects."""

    id: str
    kind: str
    prompt: str
    expect: dict[str, Any]
    files: dict[str, str]


def _lines(rng: random.Random, n: int) -> list[str]:
    return [" ".join(rng.choice(_WORDS) for _ in range(rng.randint(3, 7))) for _ in range(n)]


def make_tasks(seed: int, count: int = TASK_COUNT) -> list[Task]:
    """``count`` made-up tasks of four kinds, drawn from ``seed``."""
    rng = random.Random(seed)
    kinds = ("email", "chart", "count", "first_line")
    out: list[Task] = []
    for i in range(count):
        kind = kinds[i % len(kinds)]
        tid = f"t{i:02d}-{kind}"
        if kind == "email":
            name, topic = rng.choice(_NAMES), rng.choice(_TOPICS)
            out.append(Task(tid, kind, f"Draft an email I can send to {name} about {topic}.",
                            {"name": name}, {}))
        elif kind == "chart":
            labels = rng.sample(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], rng.randint(3, 5))
            values = [rng.randint(2, 90) for _ in labels]
            pairs = ", ".join(f"{a} {b}" for a, b in zip(labels, values))
            out.append(Task(tid, kind, f"Show these visitor numbers as a bar chart: {pairs}.",
                            {"labels": labels, "values": values}, {}))
        elif kind == "count":
            n = rng.randint(4, 15)
            out.append(Task(tid, kind, "Count the lines in data.txt and write only the number to count.txt.",
                            {"file": "count.txt", "equals": str(n)},
                            {"data.txt": "\n".join(_lines(rng, n)) + "\n"}))
        else:
            rows = _lines(rng, 5)
            out.append(Task(tid, kind, "Write the first line of log.txt into first.txt.",
                            {"file": "first.txt", "equals": rows[0]}, {"log.txt": "\n".join(rows) + "\n"}))
    return out


_FENCE = re.compile(r"```(\w+)[^\n]*\n(.*?)```", re.S)


def _fences(reply: str, lang: str) -> list[str]:
    return [body for kind, body in _FENCE.findall(reply or "") if kind.lower() == lang]


def check(task: Task, reply: str, folder: Path) -> bool:
    """Did the task get done? Mechanical: the reply's own fences, or the
    folder afterwards. Never the model's words about what it did."""
    e = task.expect
    if task.kind == "email":
        for body in _fences(reply, "email"):
            first = body.strip().splitlines()[0] if body.strip() else ""
            if first.lower().startswith("subject:") and e["name"] in body:
                return True
        return False
    if task.kind == "chart":
        for body in _fences(reply, "chart"):
            try:
                data = json.loads(body)
                series = data.get("series") or []
                values = [float(v) for v in (series[0].get("values") or [])] if series else []
            except Exception:  # noqa: BLE001 — not the JSON the dashboard draws
                continue
            if (data.get("type") in ("bar", "line", "pie") and list(data.get("labels") or []) == e["labels"]
                    and values == [float(v) for v in e["values"]]):
                return True
        return False
    path = folder / e["file"]
    return path.is_file() and path.read_text(encoding="utf-8", errors="replace").strip() == e["equals"]


def prepare(task: Task, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in task.files.items():
        (folder / name).write_text(text, encoding="utf-8")


def summarize(rows: list[dict]) -> dict[str, Any]:
    finished = [r for r in rows if r.get("finished")]
    by_kind: dict[str, list[int]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], [0, 0])
        by_kind[r["kind"]][1] += 1
        by_kind[r["kind"]][0] += 1 if r.get("finished") else 0
    return {
        "tasks": len(rows),
        "finished": len(finished),
        "by_kind": {k: f"{a}/{b}" for k, (a, b) in sorted(by_kind.items())},
        "unfinished": [r["id"] for r in rows if not r.get("finished")],
    }


def refuse_live(daemon: str) -> str:
    """'' when ``daemon`` is a scratch daemon on this PC; else why not."""
    parts = urlsplit(daemon)
    if parts.hostname not in ("127.0.0.1", "localhost"):
        return "the scratch daemon must run on this PC"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port in LIVE_PORTS:
        return f"port {port} is the owner's live app; start a scratch daemon on its own port"
    return ""


def variant_of(envelope: dict) -> str:
    """"short" when the daemon will send the short variant to this model."""
    from iron_jarvis.daemon.chat_prompt import holds_little_profile
    from iron_jarvis.envelope.profile import CapabilityProfile

    if envelope.get("trusted"):
        return "full"
    profile = CapabilityProfile.from_dict(dict(envelope.get("profile") or {}))
    return "short" if holds_little_profile(profile) else "full"


def _http(method: str, url: str, token: str, body: Any = None, timeout: float = 900.0) -> Any:
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — this PC only
        return json.loads(resp.read() or b"null")


def run(args: argparse.Namespace) -> int:
    why = refuse_live(args.daemon)
    if why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    if not args.owner_said_yes:
        print("refused: this uses the owner's own model server; pass --owner-said-yes only after they said yes",
              file=sys.stderr)
        return 2
    token = Path(args.token_file).read_text(encoding="utf-8").strip()
    env = _http("GET", f"{args.daemon}/envelope/{quote(args.provider)}/{quote(args.model)}", token)
    have = variant_of(env or {})
    if have != args.variant:
        print(f"refused: this daemon sends the {have} instructions to {args.provider}/{args.model}, "
              f"not the {args.variant} ones (see the module notes)", file=sys.stderr)
        return 2
    tasks = [Task(**t) for t in json.loads(Path(args.tasks).read_text(encoding="utf-8"))]
    work = Path(args.work)
    rows: list[dict] = []
    for task in tasks:
        folder = work / task.id
        prepare(task, folder)
        body: dict[str, Any] = {
            "messages": [{"role": "user", "content": task.prompt}],
            "provider": args.provider, "model": args.model, "auto_tools": True,
            "thread_id": f"measure-r12-{task.id}",
        }
        if task.files:
            body["workspace_dir"] = str(folder)
        started = time.monotonic()
        try:
            out = _http("POST", f"{args.daemon}/chat", token, body)
            reply, error = str((out or {}).get("reply") or ""), ""
        except Exception as exc:  # noqa: BLE001 — a failed turn is an unfinished task
            reply, error = "", type(exc).__name__
        rows.append({
            "id": task.id, "kind": task.kind, "finished": check(task, reply, folder),
            "seconds": round(time.monotonic() - started, 1), "error": error,
        })
        print(json.dumps(rows[-1]))
    result = {"variant": args.variant, "model": f"{args.provider}/{args.model}", "rows": rows,
              "summary": summarize(rows)}
    Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result["summary"], indent=1))
    return 0


def compare(full: dict, short: dict) -> str:
    if full.get("variant") != "full" or short.get("variant") != "short":
        return "give the full run first and the short run second"
    a, b = summarize(full["rows"]), summarize(short["rows"])
    verdict = "yes" if b["finished"] >= a["finished"] else "NO"
    return (
        f"full:  {a['finished']}/{a['tasks']} finished {a['by_kind']}\n"
        f"short: {b['finished']}/{b['tasks']} finished {b['by_kind']}\n"
        f"the short variant finished at least as many: {verdict}"
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tasks")
    t.add_argument("--seed", type=int, required=True)
    t.add_argument("--out", required=True)
    r = sub.add_parser("run")
    for name in ("--daemon", "--token-file", "--provider", "--model", "--tasks", "--work", "--out"):
        r.add_argument(name, required=True)
    r.add_argument("--variant", choices=("full", "short"), required=True)
    r.add_argument("--owner-said-yes", action="store_true")
    c = sub.add_parser("compare")
    c.add_argument("full")
    c.add_argument("short")
    args = p.parse_args(argv)
    if args.cmd == "tasks":
        Path(args.out).write_text(json.dumps([asdict(x) for x in make_tasks(args.seed)], indent=1), encoding="utf-8")
        return 0
    if args.cmd == "run":
        return run(args)
    print(compare(*(json.loads(Path(x).read_text(encoding="utf-8")) for x in (args.full, args.short))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
