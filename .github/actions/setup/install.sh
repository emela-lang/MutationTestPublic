#!/usr/bin/env bash
set -euo pipefail

tools="$RUNNER_TEMP/emela-tools"
mkdir -p "$tools"
install_test_tool() {
  local name=$1 url=$2 digest=$3
  local archive="$tools/$name.tar.gz"
  curl --fail --silent --show-error --location --retry 3 --max-time 150 \
    --proto '=https' "$url" --output "$archive"
  echo "$digest  $archive" | sha256sum --check
  tar -xzf "$archive" -C "$tools" "$name"
}
install_test_tool cargo-mutants \
  https://github.com/sourcefrog/cargo-mutants/releases/download/v27.1.0/cargo-mutants-x86_64-unknown-linux-gnu.tar.gz \
  dfe6dc37d0342c891d2829b5a695aa57c2d0edecef7e7d0399a30cc6e206411e
install_test_tool cargo-nextest \
  https://github.com/nextest-rs/nextest/releases/download/cargo-nextest-0.9.154/cargo-nextest-0.9.154-x86_64-unknown-linux-gnu.tar.gz \
  4168dffaa1d41dd9490c7027e4f59fe654d0a139cebcc96bf418d42c7c4b0e31
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update
echo "$tools" >> "$GITHUB_PATH"
export PATH="$tools:$PATH"
rustc --version
cargo mutants --version
cargo nextest --version
