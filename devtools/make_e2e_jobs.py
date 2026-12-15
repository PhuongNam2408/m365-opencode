"""testplans/opencode_e2e.json -> daemon job files (kind "opencode") in an output folder.
    python devtools/make_e2e_jobs.py --tag r1 --out jobs/ [--cases e01_fix_bug,e04_bigfile]"""
import argparse
import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WS_ROOT = r"C:\Users\Admin\NamNP33\M365_Github_Copilot_CLI_DIY_OpenCode\testdata"

ap = argparse.ArgumentParser()
ap.add_argument("--tag", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--cases", default="")
a = ap.parse_args()
plan = json.loads((REPO / "testplans" / "opencode_e2e.json").read_text(encoding="utf-8"))
want = set(filter(None, a.cases.split(",")))
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
for i, c in enumerate(plan["cases"], 1):
    if want and c["id"] not in want:
        continue
    job = {k: v for k, v in c.items() if k != "checks"}
    job["id"] = f"{c['id']}_{a.tag}"
    job["kind"] = "opencode"
    job["workspace"] = WS_ROOT + "\\" + c["workspace"]
    for k in ("prompt",):
        if k in job:
            job[k] = job[k].replace("{python}", plan["python"])
    if "prompts" in job:
        job["prompts"] = [p.replace("{python}", plan["python"]) for p in job["prompts"]]
    # a hang must not cost 25 minutes: 5 minutes per turn, then the daemon kills the job (verify fails it)
    job.setdefault("timeout_min", 5 * len(job.get("prompts") or [1]))
    (out / f"q{i:02d}_{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    print(job["id"])
