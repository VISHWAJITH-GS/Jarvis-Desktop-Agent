"""Run pytest one file per subprocess to avoid cross-file COM/Qt teardown crashes."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|skipped|xfailed|xpassed|error|errors)\b")


def parse_counts(output: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "error": 0}
    for line in reversed(output.splitlines()):
        matches = _COUNT_RE.findall(line)
        if matches:
            for num, label in matches:
                key = "error" if label == "errors" else label
                counts[key] = int(num)
            break
    return counts


def run_isolated(test_dir: Path, out_json: Path) -> dict:
    files = sorted(test_dir.glob("test_*.py"))
    totals = {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "error": 0, "crashed": 0}
    rows = []
    t_start = time.perf_counter()

    import concurrent.futures

    def _run_one(f: Path) -> dict:
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", str(f), "-q", "--tb=line", "-p", "no:cacheprovider"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            dur = round(time.perf_counter() - t0, 2)
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            crashed = ("fatal exception" in out.lower()) or (proc.returncode not in (0, 1, 5))
            c = parse_counts(out)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            dur = round(time.perf_counter() - t0, 2)
            crashed = True
            c = {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "error": 1}
            rc = -1
        return {"file": str(f).replace("\\", "/"), "rc": rc, "crashed": crashed, "duration_s": dur, **c}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for row in pool.map(_run_one, files):
            for k in ("passed", "failed", "skipped", "xfailed", "xpassed", "error"):
                totals[k] += row[k]
            if row["crashed"]:
                totals["crashed"] += 1
            rows.append(row)

    result = {"duration_s": round(time.perf_counter() - t_start, 2), "totals": totals, "files": rows}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-dir", default="tests")
    ap.add_argument("--out", default="docs/baseline/evidence/isolated_current.json")
    args = ap.parse_args()
    res = run_isolated(Path(args.test_dir), Path(args.out))
    print(json.dumps(res["totals"], indent=2))
