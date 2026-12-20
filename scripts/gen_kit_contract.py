"""Write the plug-in contract's published files from the one place it is defined.

``src/iron_jarvis/kits/contract.py`` holds every limit, pattern, kind and
refusal code of the plug-in contract. This script writes them out as plain JSON
under ``contracts/kit/v<N>/`` so a program in any language can read the same
contract, never a second hand-typed copy:

    manifest.schema.json   plugin.json as JSON Schema
    unit.schema.json       one installed thing, as the one read lists it
    rules.json             what a schema cannot say: codes, limits, key lists

    uv run python scripts/gen_kit_contract.py          # rewrite the files
    uv run python scripts/gen_kit_contract.py --check  # exit 1 when stale

``fixtures.json`` in the same folder is WRITTEN BY HAND and never touched
here: it is the contract's test, so it must not come from the code it tests.
``tests/test_kits_contract_p0.py`` runs ``--check``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from iron_jarvis.kits import contract as C  # noqa: E402

OUT = ROOT / "contracts" / "kit" / f"v{C.CONTRACT}"


def files() -> dict[str, str]:
    """File name → the exact text it must hold (LF line ends)."""
    docs = {
        "manifest.schema.json": C.manifest_schema(),
        "unit.schema.json": C.unit_schema(),
        "rules.json": C.rules_document(),
    }
    return {
        name: json.dumps(doc, indent=2, ensure_ascii=True) + "\n" for name, doc in docs.items()
    }


def stale() -> list[str]:
    """The files that are missing or differ from the code (line ends aside:
    a Windows checkout may hold CRLF)."""
    out = []
    for name, text in files().items():
        path = OUT / name
        try:
            have = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        except OSError:
            out.append(name)
            continue
        if have != text:
            out.append(name)
    return out


def main(argv: list[str]) -> int:
    if "--check" in argv:
        bad = stale()
        for name in bad:
            print(f"stale: contracts/kit/v{C.CONTRACT}/{name} (run scripts/gen_kit_contract.py)")
        return 1 if bad else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in files().items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote contracts/kit/v{C.CONTRACT}/{name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
