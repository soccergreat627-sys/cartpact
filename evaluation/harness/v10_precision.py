"""Post-experiment only. Check terminal hashes on exact-action cents failures.

For an observed ledger, keep the customer, tool arguments and ordering fixed.
This answers a database-reproducibility question and cannot award partial credit
or predict the outcome of another dialogue.
"""

import argparse
from pathlib import Path
import json
from hashlib import sha256
from evaluation.harness.state_compare import replay_amounts
from evaluation.harness.v10_currency import DEFAULT_SEED
from evaluation.harness.v10_report import REPORTS, read


def review(pairs, runs, seed):
    text = seed.read_text("utf-8-sig")
    result = {}
    for pair in pairs:
        for arm in pair["arms"]:
            if arm not in {"full94", "full100", "full102"}:
                raise ValueError("Unexpected cents batch")
            info = pair["builds"][arm]
            if info["amount_format"] != "cents":
                raise ValueError("Expected a cents batch")
            if arm in result:
                continue
            rows = []
            for row in pair["cases"]:
                c = row[arm]
                if not (
                    row["refs"] and c["matched"] == c["written"] == row["refs"] and c["db"] == "fail"
                ):
                    continue
                task = row["task"]
                if type(task) is not int or not 0 <= task < 114:
                    raise ValueError("Invalid task ID")
                path = runs / arm / str(task) / "trial-1"
                status = replay_amounts(path, text)
                if status not in {"only_subcent", "other_difference", "both_mismatch"}:
                    raise ValueError("Could not reproduce stored terminal mismatch")
                rows.append(dict(task=task, group=row["group"], status=status))
            expected = pair["summary"][arm]["db_mismatch_despite_exact_actions"]
            if sorted(r["task"] for r in rows) != sorted(expected):
                raise ValueError("Missing or inconsistent exact-action cases")
            result[arm] = sorted(rows, key=lambda c: c["task"])
    return dict(
        scope="Cents runs only, all reference writes exactly matched, no extra writes, stored database comparison failed.",
        interpretation="only_subcent means that the original ledger replay reproduces the recorded database hash, "
        "changing only subcent arithmetic gives the expected terminal hash, and the replay states differ "
        "only by amounts under one cent. No score changes and no additional model calls.",
        seed_sha256=sha256(seed.read_bytes()).hexdigest(),
        arms=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    args = parser.parse_args()
    pairs = [read(REPORTS / f"plan-v10-{name}.json") for name in ("cents", "first")]
    output = review(pairs, args.runs, DEFAULT_SEED)
    (REPORTS / "plan-v10-precision.json").write_text(
        json.dumps(output, indent=2) + "\n", encoding="utf8", newline="\n"
    )
