"""python -m docflow.datagen -> writes reference data, the 200-workflow dev set and the 200-workflow held-out set.

The dev set (seed 11, ids WF-xxx) is the set failures are analysed on. The held-out set (seed 2027, ids HO-xxx)
uses the same scenarios and policy but different vendors, people, amounts, currencies, layouts and wording. It is
used only to confirm that a change made after looking at dev failures generalises, never to choose the change.
"""

from __future__ import annotations

import json
from collections import Counter

from docflow.config import DATA_DIR, PROJECT_ROOT
from docflow.datagen.reference import build_reference
from docflow.datagen.workflows import build_workflows

DATASET_PATH = PROJECT_ROOT / "datasets" / "workflows_v1.jsonl"
HOLDOUT_PATH = PROJECT_ROOT / "datasets" / "workflows_holdout_v1.jsonl"


def main() -> None:
    ref = build_reference(seed=7)
    ref_path = DATA_DIR / "reference.json"
    ref_path.write_text(json.dumps(ref, indent=1), encoding="utf-8", newline="\n")
    print(f"reference -> {ref_path}")

    for path, seed, prefix in [(DATASET_PATH, 11, "WF"), (HOLDOUT_PATH, 2027, "HO")]:
        wfs = build_workflows(ref, seed=seed, id_prefix=prefix)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as f:  # LF on every OS -> same sha256 everywhere
            for wf in wfs:
                f.write(json.dumps(wf, ensure_ascii=False) + "\n")
        print(f"dataset   -> {path} ({len(wfs)} workflows)")
        print("  by type:  ", dict(Counter(w["doc_type"] for w in wfs)))
        print("  by action:", dict(Counter(w["gold"]["action"] for w in wfs)))


if __name__ == "__main__":
    main()
