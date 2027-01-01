#!/usr/bin/env bash
# Run the bug finder in containers.
#   ./bf build                      build the images
#   ./bf start <website-branch>     start the runner and a copy of the website
#   ./bf run "<bug report>" [...]   analyse one report against that website, and save its record
#   ./bf status | ./bf stop
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" -eq 1000 ] || { echo "Run this as the normal server user (ID 1000), not root." >&2; exit 1; }

site_repo="${BF_SITE_REPO:-$PWD/targets/oneup-landing}"
data="${BF_DATA_DIR:-$PWD/var}"
mkdir -p "$data/runs" "$data/logs" "$data/sites"
data="$(cd "$data" && pwd -P)"
export BF_RUNS_DIR="$data/runs"
# Not made here: ./bf run checks that it can write there before the run costs anything.
export BF_RECORDS_DIR="$data/records"
export BF_IDENTITY_DIR="${BF_IDENTITY_DIR:-$HOME/.config/bug-finder-identity}"
export BF_CUSTOMER_DIR="${BF_CUSTOMER_DIR:-$HOME/.config/bug-finder-customer}"
BF_UID="$(id -u)"; BF_GID="$(id -g)"; BF_DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
export BF_UID BF_GID BF_DOCKER_GID
# Part of the Docker project name and the image names, so two folders never touch each other's containers or code.
BF_FOLDER="$(sha256sum <<< "$PWD" | cut -c1-8)"; export BF_FOLDER
export BF_VERSION="${BF_VERSION:-$BF_FOLDER}"
# Written by ./bf start only once the website is up, so a failed start leaves no website to test.
site_file="$data/current-site.json"
slug='^[a-z0-9][a-z0-9_-]{0,62}$'
site_value() { sed -n "s/.*\"$1\": \"\\([^\"]*\\)\".*/\\1/p" "$site_file" 2>/dev/null || true; }
BF_SITE="$(site_value site_tag)"; BF_SITE="${BF_SITE:-none}"
export BF_SITE BF_SITE_DIR="$data/sites/$BF_SITE"

case "${1:-}" in
  build)
    BF_COMMIT="$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"; export BF_COMMIT
    docker compose --profile run --profile build-only build bug-finder runner sandbox ;;
  start)
    branch="${2:?Usage: ./bf start <website-branch>}"
    rm -f "$site_file"
    commit="$(git -C "$site_repo" rev-parse --verify --short=12 "$branch^{commit}")"
    application="$(basename "$site_repo" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\n_-' '-' | sed 's/^[^a-z0-9]*//' | cut -c1-63)"
    [[ "$application" =~ $slug ]] || { echo "Can't make an application name from $site_repo." >&2; exit 1; }
    BF_SITE="${branch//[^A-Za-z0-9_.-]/-}-$commit"
    BF_SITE_DIR="$data/sites/$BF_SITE"
    if [ ! -d "$BF_SITE_DIR" ]; then
      tmp="$(mktemp -d "$data/sites/.new-XXXXXX")"
      git -C "$site_repo" archive "$commit" | tar -x -C "$tmp"
      chmod 755 "$tmp"
      mv "$tmp" "$BF_SITE_DIR"
    fi
    docker build -q -t "bug-finder-website:$BF_SITE" -f docker/website/Dockerfile "$BF_SITE_DIR"
    docker compose up -d --wait runner website
    tmp="$(mktemp "$data/.current-site-XXXXXX")"
    printf '{"application": "%s", "app_commit": "%s", "site_tag": "%s"}\n' "$application" "$commit" "$BF_SITE" > "$tmp"
    mv "$tmp" "$site_file" ;;
  run)
    [ "$BF_SITE" != none ] || { echo "Start a website first: ./bf start <branch>" >&2; exit 1; }
    text="${2:?Usage: ./bf run \"<bug report>\"}"; shift 2
    application="$(site_value application)"; app_commit="$(site_value app_commit)"
    [[ "$application" =~ $slug && "$app_commit" =~ ^[0-9a-f]{7,64}$ ]] ||
      { echo "$site_file is broken. Start the website again: ./bf start <branch>" >&2; exit 1; }
    customer_file="$BF_CUSTOMER_DIR/customer"
    [ -f "$customer_file" ] && [ -r "$customer_file" ] ||
      { echo "Missing $customer_file. Write the customer's name in it, such as: acme" >&2; exit 1; }
    customer="$(head -c 200 "$customer_file")"
    [[ "$customer" =~ $slug ]] ||
      { echo "$customer_file must hold one name: lowercase letters, digits, - and _." >&2; exit 1; }
    # A run that can't be saved must stop before it costs anything.
    mkdir -p "$BF_RECORDS_DIR" 2>/dev/null || true
    if ! probe="$(mktemp "$BF_RECORDS_DIR/.write-test-XXXXXX" 2>/dev/null)"; then
      echo "Can't write run records in $BF_RECORDS_DIR." >&2; exit 1
    fi
    rm -f "$probe"
    for file in credential-config.json certificate-config.json certificate.pem private-key.pem; do
      [ -r "$BF_IDENTITY_DIR/$file" ] || { echo "Missing $BF_IDENTITY_DIR/$file. See \"Keys\" in README.md." >&2; exit 1; }
    done
    openssl x509 -checkend 2592000 -noout -in "$BF_IDENTITY_DIR/certificate.pem" >/dev/null ||
      echo "Warning: the Google certificate stops working within 30 days. See \"Keys\" in README.md." >&2
    run_id="$(openssl rand -hex 6)"
    started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    # Events go to stderr and are saved here, so the bug finder has nowhere on the server to write.
    log="$data/logs/$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
    # The one line the bug finder prints. Past 4 MiB it is cut, and the recorder saves that it was too large.
    out="$(mktemp)"
    trap 'rm -f "$out"' EXIT
    status=0
    docker compose --profile run run --rm -T --no-deps bug-finder --text="$text" \
      --repo-path /repo --target-url http://127.0.0.1:5173/ --log-file /dev/stderr \
      --run-id "$run_id" --emit-finished-run "$@" \
      2> >(head -c 20000000 > "$log"; cat > /dev/null) \
      | { head -c 4194305 > "$out"; cat > /dev/null; } || status=$?
    [ "$status" -eq 0 ] || tail -n 3 "$log" >&2
    echo "Log: $log" >&2
    # The recorder exits 0 when it saved the record and printed the answer, 3 when it saved a record
    # without an answer, and 2 when it saved nothing. Any other code, such as Python's 1 for an
    # uncaught error, also means that nothing may have been saved.
    saved=0
    docker compose --profile record run --rm -T --no-deps recorder --run-id "$run_id" \
      --customer "$customer" --application "$application" --app-commit "$app_commit" --report="$text" \
      --started-at "$started_at" --exit-code "$status" --runs-dir "$BF_RUNS_DIR" --records-dir "$BF_RECORDS_DIR" \
      < "$out" || saved=$?
    record_saved=0
    if { [ "$saved" -eq 0 ] || [ "$saved" -eq 3 ]; } && [ -f "$BF_RECORDS_DIR/$run_id.json" ]; then
      record_saved=1
      echo "Record: $BF_RECORDS_DIR/$run_id.json" >&2
    else
      echo "The run record was not saved. What the bug finder printed:" >&2
      head -c 1048576 "$out"; echo
    fi
    [ "$status" -ne 0 ] || { [ "$saved" -eq 0 ] && [ "$record_saved" -eq 1 ]; } || status=1
    exit "$status" ;;
  status) docker compose ps ;;
  # A running analysis counts as an orphan. Without this option it would go on, and go on costing money.
  stop) docker compose --profile run --profile record down -v --remove-orphans ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
