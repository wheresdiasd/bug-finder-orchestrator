#!/usr/bin/env bash
# Run the bug finder in containers.
#   ./bf build                      build the images
#   ./bf start <website-branch>     start the runner and a copy of the website
#   ./bf run "<bug report>" [...]   analyse one report against that website
#   ./bf status | ./bf stop
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" -eq 1000 ] || { echo "Run this as the normal server user (ID 1000), not root." >&2; exit 1; }

site_repo="${BF_SITE_REPO:-$PWD/targets/oneup-landing}"
data="${BF_DATA_DIR:-$PWD/var}"
mkdir -p "$data/runs" "$data/logs" "$data/sites"
data="$(cd "$data" && pwd -P)"
export BF_RUNS_DIR="$data/runs"
export BF_IDENTITY_DIR="${BF_IDENTITY_DIR:-$HOME/.config/bug-finder-identity}"
BF_UID="$(id -u)"; BF_GID="$(id -g)"; BF_DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
export BF_UID BF_GID BF_DOCKER_GID
# Part of the Docker project name and the image names, so two folders never touch each other's containers or code.
BF_FOLDER="$(sha256sum <<< "$PWD" | cut -c1-8)"; export BF_FOLDER
export BF_VERSION="${BF_VERSION:-$BF_FOLDER}"
BF_SITE="$(cat "$data/current-site" 2>/dev/null || echo none)"
export BF_SITE BF_SITE_DIR="$data/sites/$BF_SITE"

case "${1:-}" in
  build)
    docker compose --profile run --profile build-only build bug-finder runner sandbox ;;
  start)
    branch="${2:?Usage: ./bf start <website-branch>}"
    commit="$(git -C "$site_repo" rev-parse --verify --short=12 "$branch^{commit}")"
    BF_SITE="${branch//[^A-Za-z0-9_.-]/-}-$commit"
    BF_SITE_DIR="$data/sites/$BF_SITE"
    if [ ! -d "$BF_SITE_DIR" ]; then
      tmp="$(mktemp -d "$data/sites/.new-XXXXXX")"
      git -C "$site_repo" archive "$commit" | tar -x -C "$tmp"
      chmod 755 "$tmp"
      mv "$tmp" "$BF_SITE_DIR"
    fi
    docker build -q -t "bug-finder-website:$BF_SITE" -f docker/website/Dockerfile "$BF_SITE_DIR"
    echo "$BF_SITE" > "$data/current-site"
    docker compose up -d --wait runner website ;;
  run)
    [ "$BF_SITE" != none ] || { echo "Start a website first: ./bf start <branch>" >&2; exit 1; }
    text="${2:?Usage: ./bf run \"<bug report>\"}"; shift 2
    for file in credential-config.json certificate-config.json certificate.pem private-key.pem; do
      [ -r "$BF_IDENTITY_DIR/$file" ] || { echo "Missing $BF_IDENTITY_DIR/$file. See \"Keys\" in README.md." >&2; exit 1; }
    done
    openssl x509 -checkend 2592000 -noout -in "$BF_IDENTITY_DIR/certificate.pem" >/dev/null ||
      echo "Warning: the Google certificate stops working within 30 days. See \"Keys\" in README.md." >&2
    # Events go to stderr and are saved here, so the bug finder has nowhere on the server to write.
    log="$data/logs/$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
    status=0
    docker compose --profile run run --rm -T --no-deps bug-finder --text "$text" \
      --repo-path /repo --target-url http://127.0.0.1:5173/ --log-file /dev/stderr "$@" \
      2> >(head -c 20000000 > "$log"; cat > /dev/null) || status=$?
    [ "$status" -eq 0 ] || tail -n 3 "$log" >&2
    echo "Log: $log" >&2
    exit "$status" ;;
  status) docker compose ps ;;
  # A running analysis counts as an orphan. Without this option it would go on, and go on costing money.
  stop) docker compose --profile run down -v --remove-orphans ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
