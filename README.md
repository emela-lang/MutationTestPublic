This temporary verification branch compares two runs of the same 4,000 mutations.
In addition to aggregate results, each worker seals a short sequence of outcome codes
for local review with the public key in this branch. No source, test log or mutation
name is included in this file. Artifacts expire in one day.

# Emela compiler mutation tests

This repository measures which changes the tests of the
[Emela compiler](https://github.com/emela-lang/emela) can detect.
Each mutant runs against its own crate's tests. No other repository needs to install
a runner or send a credential.

The [4,000-mutant run on Emela 86a7c17e2528](results/86a7c17e2528.md) covers three complete
crate inventories and samples ten more. It includes [per-shard timings and counts](results/86a7c17e2528.json)
and a comparison of full and changed-line inventories.

## Run a test

Open [Actions](../../actions/workflows/mutation.yml), select **Run workflow** on `main` and choose a suite.

| Suite | Scope | Matrix jobs |
| --- | --- | ---: |
| `smoke` | Two mutants per crate on the pinned revision | 3 |
| `frontend` | Every selected mutant in `emela-syntax`, `emela-resolve` and `emela-fmt` | 18 + 12 + 6 |
| `other-crates` | Up to 16 mutants each from types, core, LIR, JS, C, Wasm, CLI, driver, LSP and Pome | 10 |

The workflow runs only on manual dispatch. Set `parallel` to 2, 4 (default), 8 or 12.
The limit applies across all crates. Use 2 when other CI runs are queued.
All jobs use standard GitHub-hosted Ubuntu 24.04 x64 machines. A new run waits for the active run.
All checkouts disable credential persistence. The workflow asks for read-only repository contents,
uses no custom secrets and accepts no source URL, branch or command as input.

To resume a cancelled or interrupted run, select the same suite and enter its numeric run ID
in `previous_run` before the one-day artifacts expire. Leave the field empty for a fresh run.
Only a completed manual run of this workflow from this repository's main branch can supply results.
Each saved shard must match the pinned source, the selected mutants and their count.
Resume with unchanged test settings for any crates that already produced results.

The [workflow](.github/workflows/mutation.yml) pins the public Emela commit in `EMELA_SHA`.
To update the source, review and commit another full SHA from Emela's main branch.
Rust 1.101.0, cargo-mutants 27.1.0 and cargo-nextest 0.9.154 are pinned.
Emela's own `.cargo/mutants.toml` exclusions apply. Each worker uses the existing lockfile,
checks the unmodified crate first and tests one mutation at a time in its disposable checkout.
The syntax and formatter regression seeds stay readable and read-only during testing.
New failures cannot add cases to subsequent mutants in the same shard.
Each mutant build is limited to 600 seconds. Smoke and frontend tests use a 90-second timeout.
For syntax and resolution, each test process has a 2 GiB virtual address space limit.
With four test threads this leaves room for the compiler and OS on the 16 GB runner.
The unmodified tests run under the same limits as the mutants.
For the longer `other-crates` suites, the mutant test timeout is four times the unmodified
test duration with a 90-second minimum. Each worker has a 150-minute job limit.

The `other-crates` sample divides each inventory of N mutants into ceil(N/16) interleaved
shards and takes the middle shard (zero-based index floor(shards/2)). It is a reproducible
check of runner capacity. Its detection rates apply only to those sampled changes.
Where required, these jobs use Node 26.15.1, Wasmtime 49.0.3 and the system C compiler
with `EMELA_CC_ARGS=-O0` as in Emela pull request CI.

## Read the result

The **report** job shows aggregate outcomes. The inventory is split round-robin by crate.
Each worker checks a fingerprint of the mutant names against its assigned set.
An invalid baseline, missing or duplicate result, unexpected source revision or tool error
fails the workflow. Missed mutants are a measurement and do not fail it.

- **Caught** means a test failed after a change. **Missed** means the tests still passed.
- **Timeout** is reported separately. **Unviable** means the mutation did not compile.
- **Noticed** is (caught + timeout) / (caught + missed + timeout).

The public logs and one-day artifacts contain counts, timings and shard metadata.
Detailed diffs and individual outcomes stay on the disposable worker.
For local verification, run `python3 -m unittest discover -s tests -v` with Python 3.9 or later.
