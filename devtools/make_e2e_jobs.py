"""testplans/opencode_e2e.json -> job files for devtools/e2e_runner.py.
    python devtools/make_e2e_jobs.py --tag r1 [--build] [--cases e01_fix_bug,e04_bigfile] [--out testruns/queue]"""
import argparse
import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

ap = argparse.ArgumentParser()
ap.add_argument("--tag", required=True)
ap.add_argument("--out", default=str(REPO / "testruns" / "queue"))
ap.add_argument("--cases", default="")
ap.add_argument("--build", action="store_true", help="build m365.exe and run the unit tests first")
a = ap.parse_args()
plan = json.loads((REPO / "testplans" / "opencode_e2e.json").read_text(encoding="utf-8"))
want = set(filter(None, a.cases.split(",")))
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
jobs = [("q00a", {"id": f"build_{a.tag}", "kind": "build"}),
        ("q00b", {"id": f"unit_tests_{a.tag}", "kind": "unit_tests"})] if a.build else []
for i, c in enumerate(plan["cases"], 1):
    if want and c["id"] not in want:
        continue
    job = {k: v for k, v in c.items() if k != "checks"}
    jobs.append((f"q{i:02d}", dict(job, id=f"{c['id']}_{a.tag}", kind="opencode")))
for name, job in jobs:
    (out / f"{name}_{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    print(job["id"])
