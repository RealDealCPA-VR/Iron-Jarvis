"""H-32: every dashboard type check in a workflow gets a 4 GB heap.

Linux release run 49185882016 (tag v1.736.0), attempt 1, went red in its
``dashboard`` job only: vitest passed (1083 files, 13256 tests), then
``npx tsc --noEmit`` died with "JavaScript heap out of memory" at 2041.7 MB
after 69 s (exit 134). Attempt 2 of the same code passed. The check keeps about
2,040 MB live (measured for H-32), which is Node 20's own heap cap on GitHub's
Linux runner, so whether it passed was down to collection timing. v1.714.1 gave
``next build`` (whose type check builds the same program)
``NODE_OPTIONS=--max-old-space-size=4096``; the
plain type check in ``tests.yml``, ``release.yml`` and ``linux-release.yml`` had
nothing. Each now sets it on the step.

The reader normalises line endings (GitHub's Windows runners check out CRLF)
and reads ``env`` the way GitHub does: the step's own, else the job's, else the
workflow's.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
#: The three workflows that run the dashboard's type check today.
TYPE_CHECKING = ("tests.yml", "release.yml", "linux-release.yml")
HEAP_MB = 4096

_TSC = re.compile(r"\btsc\b[^\n]*--noEmit")
_HEAP = re.compile(r"--max-old-space-size=(\d+)")


def _doc(path: Path) -> dict:
    return yaml.safe_load(path.read_bytes().decode("utf-8").replace("\r\n", "\n"))


def _node_options(doc: dict, job: dict, step: dict) -> str:
    """NODE_OPTIONS as the step sees it: the nearest ``env`` that sets it wins."""
    for env in (step.get("env"), job.get("env"), doc.get("env")):
        if env and "NODE_OPTIONS" in env:
            return str(env["NODE_OPTIONS"])
    return ""


def _type_checks(doc: dict) -> list[tuple[str, str, int | None]]:
    """(job, step name, heap in MB or None) for every step that runs ``tsc --noEmit``.

    Node takes the LAST ``--max-old-space-size`` it is given. A command that sets
    NODE_OPTIONS itself would override the ``env`` this reads, so it counts as no
    setting: the setting lives in ``env``, where this test can read it."""
    found = []
    for job_id, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            run = str(step.get("run", ""))
            if not _TSC.search(run):
                continue
            sizes = _HEAP.findall(_node_options(doc, job, step))
            heap = int(sizes[-1]) if sizes and "NODE_OPTIONS" not in run else None
            found.append((job_id, str(step.get("name", "")), heap))
    return found


def test_every_type_check_in_a_workflow_gets_a_4_gb_heap():
    short = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for job, name, heap in _type_checks(_doc(path)):
            if heap is None or heap < HEAP_MB:
                short.append(f"{path.name} / {job} / {name!r}: heap {heap or 'Node default (about 2 GB)'}")
    assert not short, (
        "a `tsc --noEmit` step runs on Node's own ~2 GB heap, which the dashboard's "
        "type check outgrew (Linux release 49185882016): give the step "
        f"`env: NODE_OPTIONS: --max-old-space-size={HEAP_MB}`\n" + "\n".join(short)
    )


def test_each_workflow_that_type_checks_the_dashboard_still_does():
    """The scan above passes on nothing: each of the three still holds its check,
    in the dashboard folder, so a renamed command cannot leave the heap test empty."""
    for name in TYPE_CHECKING:
        doc = _doc(WORKFLOWS / name)
        checks = _type_checks(doc)
        assert checks, f"{name} no longer runs `tsc --noEmit`"
        for job_id, job in doc["jobs"].items():
            for step in job.get("steps") or []:
                if _TSC.search(str(step.get("run", ""))):
                    assert step.get("working-directory") == "dashboard", (name, job_id, step.get("name"))


def test_the_reader_finds_a_type_check_with_no_setting_and_reads_env_as_github_does():
    """The reader itself, on workflows written here: the nearest env wins."""
    bare = yaml.safe_load(
        "jobs:\n"
        "  d:\n"
        "    steps:\n"
        "      - name: Typecheck\n"
        "        run: npx tsc --noEmit\n"
    )
    assert _type_checks(bare) == [("d", "Typecheck", None)]
    layered = yaml.safe_load(
        "env:\n"
        "  NODE_OPTIONS: --max-old-space-size=8192\n"
        "jobs:\n"
        "  d:\n"
        "    env:\n"
        "      NODE_OPTIONS: --max-old-space-size=1024\n"
        "    steps:\n"
        "      - name: job wins over the workflow\n"
        "        run: |\n"
        "          echo first\n"
        "          npx tsc --noEmit\n"
        "      - name: step wins over the job\n"
        "        env:\n"
        "          NODE_OPTIONS: --max-old-space-size=4096\n"
        "        run: npx tsc -p . --noEmit\n"
        "      - name: not a type check\n"
        "        run: pnpm test\n"
        "      - name: the last size wins, as in Node\n"
        "        env:\n"
        "          NODE_OPTIONS: --max-old-space-size=4096 --max-old-space-size=1024\n"
        "        run: npx tsc --noEmit\n"
        "      - name: a command that sets its own options is not read\n"
        "        env:\n"
        "          NODE_OPTIONS: --max-old-space-size=4096\n"
        "        run: NODE_OPTIONS=--max-old-space-size=1024 npx tsc --noEmit\n"
    )
    assert _type_checks(layered) == [
        ("d", "job wins over the workflow", 1024),
        ("d", "step wins over the job", 4096),
        ("d", "the last size wins, as in Node", 1024),
        ("d", "a command that sets its own options is not read", None),
    ]
