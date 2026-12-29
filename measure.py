"""Plan, run and reconcile independent mutation tests of the Emela compiler."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

PARTS = {"emela-syntax": 18, "emela-resolve": 12, "emela-fmt": 6}
CATEGORIES = {
    "CaughtMutant": "caught",
    "MissedMutant": "missed",
    "Timeout": "timeout",
    "Unviable": "unviable",
}
SOURCE = Path("source")


def check_source():
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE, text=True)
    if head.strip() != os.environ["EMELA_SHA"]:
        raise ValueError("Unexpected Emela revision")
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=SOURCE, check=True)


def fingerprint(names):
    # Compare the actual identities with the original inventory, irrespective of test order.
    return hashlib.sha256(json.dumps(sorted(names)).encode()).hexdigest()


def split(crate, names, suite):
    if not names or len(set(names)) != len(names):
        raise ValueError(f"Empty or duplicate mutant list for {crate}")
    if suite == "frontend":
        n = min(len(names), PARTS[crate])
        indexes = range(n)
    elif suite == "smoke":
        n = (len(names) + 1) // 2
        indexes = [0]
    else:
        raise ValueError("Unknown test suite")
    for k in indexes:
        selected = names[k::n]
        yield dict(crate=crate, k=k, n=n, size=len(selected), digest=fingerprint(selected))


def plan():
    check_source()
    jobs = []
    for crate in PARTS:
        output = subprocess.check_output(
            ["cargo", "mutants", "--list", "--json", "--no-shuffle", "-p", crate],
            cwd=SOURCE,
        )
        names = [mutant["name"] for mutant in json.loads(output)]
        shards = list(split(crate, names, os.environ["SUITE"]))
        print(f"{crate}: {sum(s['size'] for s in shards)}/{len(names)} mutants, {len(shards)} jobs")
        jobs.extend(shards)
    # Interleave the crates so that the last wave is not dominated by one test suite.
    jobs.sort(key=lambda job: job["k"] / job["n"])
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print("matrix=" + json.dumps({"include": jobs}, separators=(",", ":")), file=stream)


def score(shard, data):
    outcomes = data["outcomes"]
    if not outcomes or outcomes[0]["scenario"] != "Baseline" or outcomes[0]["summary"] != "Success":
        raise ValueError("Unmodified tests failed or their result is missing")
    names = []
    counts = Counter()
    seconds = Counter()
    for row in outcomes[1:]:
        names.append(row["scenario"]["Mutant"]["name"])
        counts[CATEGORIES[row["summary"]]] += 1
        for phase in row["phase_results"]:
            seconds[phase["phase"]] += phase["duration"]
    if len(names) != shard["size"] or fingerprint(names) != shard["digest"]:
        raise ValueError("Tested mutants differ from the planned shard")
    baseline = sum(phase["duration"] for phase in outcomes[0]["phase_results"])
    return {
        "counts": {key: counts[key] for key in CATEGORIES.values()},
        "baseline_s": round(baseline, 3),
        "build_s": round(seconds["Build"], 3),
        "test_s": round(seconds["Test"], 3),
    }


def test():
    check_source()
    job = json.loads(os.environ["SHARD"])
    if job["crate"] not in PARTS or not 0 <= job["k"] < job["n"]:
        raise ValueError("Invalid shard")
    with tempfile.TemporaryDirectory() as directory:
        cmd = [
            "cargo", "mutants", "-p", job["crate"], "--in-place", "--baseline=run",
            "--test-tool=nextest", "--cargo-arg=--locked", "--no-shuffle",
            "--sharding=round-robin", f"--shard={job['k']}/{job['n']}",
            "--build-timeout=600", "--timeout=90", "--annotations=none",
            "--colors=never", "-o", directory,
        ]
        started = time.time()
        print(f"Checking baseline and {job['size']} mutants", flush=True)
        # cargo-mutants prints the precise location of every survivor. Keep that local.
        result = subprocess.run(cmd, cwd=SOURCE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        elapsed = time.time() - started
        if result.returncode not in (0, 2, 3):
            raise RuntimeError(f"Baseline or tool error ({result.returncode}) in {job['crate']}")
        data = json.loads((Path(directory) / "mutants.out/outcomes.json").read_text())
        metrics = score(job, data)
    check_source()
    report = {
        "sha": os.environ["EMELA_SHA"], "shard": job,
        "cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
        "started": round(started, 3), "elapsed_s": round(elapsed, 3), **metrics,
    }
    print(json.dumps(report, sort_keys=True))
    Path("result.json").write_text(json.dumps(report) + "\n")


def reconcile(jobs, reports, sha):
    expected = {(j["crate"], j["k"]): j for j in jobs}
    if not jobs or len(expected) != len(jobs):
        raise ValueError("Invalid or duplicate jobs")
    totals = {name: Counter() for name, _ in expected}
    for row in reports:
        j = row["shard"]
        if row["sha"] != sha or expected.pop((j["crate"], j["k"]), None) != j:
            raise ValueError("Unexpected revision, duplicate result or unmatched shard")
        counts = row["counts"]
        if set(counts) != set(CATEGORIES.values()) or any(
            type(n) is not int or n < 0 for n in counts.values()
        ) or sum(counts.values()) != j["size"]:
            raise ValueError("Invalid outcome counts")
        totals[j["crate"]].update(counts)
    if expected:
        raise ValueError(f"Missing {len(expected)} shards: {list(expected)}")
    return totals


def report():
    jobs = json.loads(os.environ["MATRIX"])["include"]
    rows = [json.loads(p.read_text()) for p in Path("reports").glob("*/result.json")]
    sha = os.environ["EMELA_SHA"]
    totals = reconcile(jobs, rows, sha)
    lines = [
        "## Emela mutation results",
        f"[Source {sha[:12]}](https://github.com/emela-lang/emela/commit/{sha})",
        "",
        "| Crate | Total | Caught | Missed | Timeout | Unviable | Noticed |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    totals["Total"] = sum(totals.values(), Counter())
    for name, counts in totals.items():
        total = sum(counts.values())
        viable = total - counts["unviable"]
        rate = f"{1 - counts['missed'] / viable:.1%}" if viable else "n/a"
        values = [name, total, *(counts[k] for k in CATEGORIES.values()), rate]
        lines.append("| " + " | ".join(map(str, values)) + " |")
    seconds = sum(row["elapsed_s"] for row in rows)
    span = max(r["started"] + r["elapsed_s"] for r in rows) - min(r["started"] for r in rows)
    lines.extend([
        "", "Noticed includes timeouts and excludes unviable mutants.",
        f"All {len(rows)} baselines passed. Every planned mutant was accounted for once.",
        f"Worker commands took {seconds / 60:.1f} runner-minutes over {span / 60:.1f} wall minutes.",
        "These timings include baselines and exclude job setup and final reporting.",
    ])
    summary = "\n".join(lines)
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        print(summary, file=stream)


if __name__ == "__main__":
    {"plan": plan, "test": test, "report": report}[sys.argv[1]]()
