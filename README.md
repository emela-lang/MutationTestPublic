# Emela compiler mutation tests

This repository measures how well the tests of the [Emela compiler](https://github.com/emela-lang/emela)
detect changes to the lexer and parser, name resolution and formatter. Each mutant runs against
its own crate's tests. No other repository needs to install a runner or send a credential.

## Run a test

Open [Actions](../../actions/workflows/mutation.yml), select **Run workflow** on `main` and choose a suite.

| Suite | Scope | Matrix jobs |
| --- | --- | ---: |
| `smoke` | Two mutants per crate on the pinned revision | 3 |
| `frontend` | Every selected mutant in `emela-syntax`, `emela-resolve` and `emela-fmt` | 18 + 12 + 6 |

The workflow runs only on manual dispatch. Set `parallel` to 4 (default), 8 or 12.
The limit applies across all crates. Use 4 when other CI runs are queued.
All jobs use standard GitHub-hosted Ubuntu 24.04 x64 machines. A new run waits for the active run.
All checkouts disable credential persistence. The workflow asks for read-only repository contents,
uses no custom secrets and accepts no source URL, branch or command as input.

The [workflow](.github/workflows/mutation.yml) pins the public Emela commit in `EMELA_SHA`.
To update the source, review and commit another full SHA from Emela's main branch.
Rust 1.101.0, cargo-mutants 27.1.0 and cargo-nextest 0.9.154 are pinned.
Emela's own `.cargo/mutants.toml` exclusions apply. Each worker uses the existing lockfile,
checks the unmodified crate first and tests one mutation at a time in its disposable checkout.
A build is limited to 600 seconds and a test run to 90 seconds.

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
