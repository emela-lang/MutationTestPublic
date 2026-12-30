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
OTHER_CRATES = (
    "emela-driver", "emela-codegen-c", "emela-cli", "emela-codegen-wasm",
    "emela-codegen-js", "emela-core", "emela-types", "emela-lir", "emela-lsp", "emela-pome",
)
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
    changed = subprocess.check_output(["git", "diff", "--name-only", "-z", "HEAD", "--"], cwd=SOURCE)
    if changed:
        # Keep the source integrity check strict and avoid printing individual mutant locations.
        paths = changed.rstrip(b"\0").split(b"\0")
        seeds = sum(b"/proptest-regressions/" in p or p.endswith(b".proptest-regressions") for p in paths)
        rust = sum(p.endswith(b".rs") for p in paths)
        raise ValueError(f"Tracked files changed: {seeds} regression seeds, {rust} Rust, {len(paths)-seeds-rust} other")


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
    elif suite == "other-crates":
        # Pick one interleaved shard, starting half an interval into the inventory.
        n = (len(names) + 15) // 16
        indexes = [n // 2]
    else:
        raise ValueError("Unknown test suite")
    for k in indexes:
        selected = names[k::n]
        yield dict(crate=crate, k=k, n=n, size=len(selected), digest=fingerprint(selected))


def shard_key(shard):
    return shard["crate"], shard["k"]


def plan():
    check_source()
    jobs = []
    suite = os.environ["SUITE"]
    crates = OTHER_CRATES if suite == "other-crates" else PARTS
    for crate in crates:
        output = subprocess.check_output(
            ["cargo", "mutants", "--list", "--json", "--no-shuffle", "-p", crate],
            cwd=SOURCE,
        )
        names = [mutant["name"] for mutant in json.loads(output)]
        shards = list(split(crate, names, suite))
        print(f"{crate}: {sum(s['size'] for s in shards)}/{len(names)} mutants in {len(shards)} job(s)")
        jobs.extend(shards)
    if suite != "smoke":
        original = json.loads(Path("results/86a7c17e2528.json").read_text())
        expected = [r["shard"] for r in original if r["shard"]["crate"] in crates]
        if sorted(jobs, key=shard_key) != sorted(expected, key=shard_key):
            raise ValueError("Inventory changed from the original 4,000 mutants")
    if suite == "frontend":
        jobs.sort(key=lambda job: (job["crate"] == "emela-syntax", job["k"] / job["n"]))
    pending = jobs
    if os.environ.get("PREVIOUS"):
        verified = read_reports(Path("previous"))
        pending = remaining(jobs, verified, os.environ["EMELA_SHA"])
        for index, row in enumerate(verified):
            directory = Path("carried") / str(index)
            directory.mkdir(parents=True)
            (directory / "result.json").write_text(json.dumps(row) + "\n")
        print(f"Reusing {len(verified)} verified shards, {len(pending)} left to run")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for key, matrix in (("matrix", jobs), ("pending", pending)):
            print(key + "=" + json.dumps({"include": matrix}, separators=(",", ":")), file=stream)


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


def execute(cmd, outcomes, size):
    # The tool prints source locations to stdout. Only report counts to the public log.
    with subprocess.Popen(cmd, cwd=SOURCE, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT) as child:
        while True:
            try:
                code = child.wait(timeout=60)
                break
            except subprocess.TimeoutExpired:
                try:
                    rows = json.loads(outcomes.read_text())["outcomes"]
                except (FileNotFoundError, json.JSONDecodeError):
                    print("Waiting for a complete outcome snapshot", flush=True)
                else:
                    print(f"Completed {max(0, len(rows) - 1)}/{size} mutants", flush=True)
    if code not in (0, 2, 3):
        raise RuntimeError(f"Baseline or tool error (exit {code})")
    return json.loads(outcomes.read_text())


def seal_outcomes(shard, data):
    # Save only the outcome codes, in canonical order, for local comparison.
    rows = sorted(data["outcomes"][1:], key=lambda row: row["scenario"]["Mutant"]["name"])
    codes = "".join(CATEGORIES[row["summary"]][0] for row in rows)
    subprocess.run([
        "openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", "verification.pub",
        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256", "-out", "outcomes.bin",
    ], input=(shard["digest"] + codes).encode(), check=True)


def test():
    check_source()
    job = json.loads(os.environ["SHARD"])
    crate = job["crate"]
    if (crate not in PARTS and crate not in OTHER_CRATES) or not 0 <= job["k"] < job["n"]:
        raise ValueError("Invalid shard")
    # Backend tests invoke external programs and can legitimately run for several minutes.
    timeout = ["--timeout=90"]
    if crate in OTHER_CRATES:
        timeout = ["--timeout-multiplier=4", "--minimum-test-timeout=90"]
    with tempfile.TemporaryDirectory() as directory:
        cmd = [
            "cargo", "mutants", "-p", crate, "--in-place", "--baseline=run",
            "--test-tool=nextest", "--cargo-arg=--locked", "--no-shuffle",
            "--sharding=round-robin", f"--shard={job['k']}/{job['n']}",
            "--build-timeout=600", *timeout, "--annotations=none",
            "--colors=never", "-o", directory,
        ]
        started = time.time()
        timer = time.monotonic()
        print(f"Checking baseline and {job['size']} mutants", flush=True)
        data = execute(cmd, Path(directory) / "mutants.out/outcomes.json", job["size"])
        elapsed = time.monotonic() - timer
        metrics = score(job, data)
        seal_outcomes(job, data)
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


def read_reports(directory):
    return [json.loads(p.read_text()) for p in directory.rglob("result.json")]


def remaining(jobs, rows, sha):
    if not rows:
        raise ValueError("No completed shards in the requested run")
    completed = [row["shard"] for row in rows]
    reconcile([j for j in jobs if j in completed], rows, sha)
    pending = [j for j in jobs if j not in completed]
    if not pending:
        raise ValueError("All shards are already complete")
    return pending


def report():
    jobs = json.loads(os.environ["MATRIX"])["include"]
    rows = read_reports(Path("reports"))
    sha = os.environ["EMELA_SHA"]
    totals = reconcile(jobs, rows, sha)
    lines = [
        "## Emela mutation results",
        f"[Source {sha[:12]}](https://github.com/emela-lang/emela/commit/{sha})",
        "",
        "Only the selected mutants count towards these results.",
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
        f"Accepted worker commands took {seconds / 60:.1f} runner-minutes across a span of {span / 60:.1f} minutes.",
        "Command times include baselines. The span includes any gaps between resumed runs.",
    ])
    summary = "\n".join(lines)
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        print(summary, file=stream)


if __name__ == "__main__":
    {"plan": plan, "test": test, "report": report}[sys.argv[1]]()
