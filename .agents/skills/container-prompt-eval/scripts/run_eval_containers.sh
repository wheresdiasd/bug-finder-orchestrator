#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  run_eval_containers.sh --prompt <id|all> --out-dir <path> [options]

Options:
  --prompt <id|all>          Prompt ID to evaluate, or "all" (required)
  --out-dir <path>           Directory to store logs and stats (required; never deleted)
  --compare <from_v> <to_v>  Compare two immutable prompt versions side by side
  --runs <N>                 Number of parallel containers to launch (default: 1)
  --model <provider:model>   Optional model override passed to prompt_checks.run_checks
  --limit <N>                Optional cap on dataset cases per prompt
  --dry-run                  Validate inputs and print planned command without running Docker
  -h, --help                 Show this help text
EOF
}

PROMPT=""
OUT_DIR=""
RUNS=1
COMPARE_FROM=""
COMPARE_TO=""
MODEL=""
LIMIT=""
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prompt)
      [[ $# -ge 2 ]] || { echo "Missing value for --prompt" >&2; exit 2; }
      PROMPT="$2"; shift 2 ;;
    --out-dir)
      [[ $# -ge 2 ]] || { echo "Missing value for --out-dir" >&2; exit 2; }
      OUT_DIR="$2"; shift 2 ;;
    --compare)
      [[ $# -ge 3 ]] || { echo "Missing values for --compare <from_v> <to_v>" >&2; exit 2; }
      COMPARE_FROM="$2"; COMPARE_TO="$3"; shift 3 ;;
    --runs)
      [[ $# -ge 2 ]] || { echo "Missing value for --runs" >&2; exit 2; }
      RUNS="$2"; shift 2 ;;
    --model)
      [[ $# -ge 2 ]] || { echo "Missing value for --model" >&2; exit 2; }
      MODEL="$2"; shift 2 ;;
    --limit)
      [[ $# -ge 2 ]] || { echo "Missing value for --limit" >&2; exit 2; }
      LIMIT="$2"; shift 2 ;;
    --dry-run)
      DRY_RUN=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

[[ -n "$PROMPT" ]] || { echo "--prompt is required" >&2; exit 2; }
[[ -n "$OUT_DIR" ]] || { echo "--out-dir is required" >&2; exit 2; }
[[ "$RUNS" =~ ^[1-9][0-9]*$ ]] || { echo "--runs must be a positive integer" >&2; exit 2; }
if [[ -n "$LIMIT" && ! "$LIMIT" =~ ^[1-9][0-9]*$ ]]; then
  echo "--limit must be a positive integer" >&2; exit 2
fi
if [[ -n "$COMPARE_FROM" && "$PROMPT" == "all" ]]; then
  echo "--compare cannot be combined with --prompt all" >&2; exit 2
fi

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd -P)"
cd "$REPO_ROOT"

if GIT_COMMIT="$(git rev-parse --short=12 HEAD 2>/dev/null)"; then
  if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
    GIT_DIRTY="dirty"
  else
    GIT_DIRTY="clean"
  fi
else
  GIT_COMMIT="unknown"
  GIT_DIRTY="unknown"
fi
CHECKOUT_INFO="CHECKOUT: commit=${GIT_COMMIT} tree=${GIT_DIRTY}"
echo "$CHECKOUT_INFO"

CHECK_ARGS=(-m prompt_checks.run_checks --prompt "$PROMPT" --local)
if [[ -n "$COMPARE_FROM" ]]; then
  CHECK_ARGS+=(--compare "$COMPARE_FROM" "$COMPARE_TO")
fi
if [[ -n "$MODEL" ]]; then
  CHECK_ARGS+=(--model "$MODEL")
fi
if [[ -n "$LIMIT" ]]; then
  CHECK_ARGS+=(--limit "$LIMIT")
fi

COMPOSE_CMD=(
  docker compose --profile run run --rm -T --no-deps
  -e PYTHONPATH=/app
  -v "$REPO_ROOT/src:/app/src:ro"
  -v "$REPO_ROOT/prompt_checks:/app/prompt_checks:ro"
  -v "$REPO_ROOT/demo_app:/app/demo_app:ro"
  --entrypoint python bug-finder
  "${CHECK_ARGS[@]}"
)

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY_RUN: repo_root=$REPO_ROOT"
  echo "DRY_RUN: runs=$RUNS out_dir=$OUT_DIR"
  if [[ "$RUNS" -gt 1 ]]; then
    echo "DRY_RUN: pre_init=docker compose --profile run run --rm -T --no-deps --entrypoint true bug-finder"
  fi
  printf 'DRY_RUN: cmd='
  printf '%q ' "${COMPOSE_CMD[@]}"
  printf '\n'
  exit 0
fi

docker info --format '{{.ServerVersion}}' >/dev/null || { echo "Docker daemon is not reachable" >&2; exit 1; }

export BF_UID="$(id -u)"
export BF_GID="$(id -g)"
export BF_FOLDER="$(sha256sum <<< "$REPO_ROOT" | cut -c1-8)"
export BF_VERSION="$BF_FOLDER"

IMAGE="bug-finder:${BF_VERSION}"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "Missing Docker image ${IMAGE}. Run ./bf build first." >&2
  exit 1
fi

for dep_file in pyproject.toml uv.lock; do
  if ! docker run --rm --network none --read-only --cap-drop ALL \
      --security-opt no-new-privileges:true --entrypoint cat "$IMAGE" "/app/${dep_file}" \
      2>/dev/null | cmp -s - "$REPO_ROOT/${dep_file}"; then
    echo "Docker image ${IMAGE} is missing or out of date for ${dep_file}. Run ./bf build first." >&2
    exit 1
  fi
done

export BF_IDENTITY_DIR="${BF_IDENTITY_DIR:-$HOME/.config/bug-finder-identity}"
[[ -d "$BF_IDENTITY_DIR" ]] || { echo "Missing BF_IDENTITY_DIR: $BF_IDENTITY_DIR" >&2; exit 1; }

mkdir -p "$OUT_DIR" var/runs var/sites/none
OUT_DIR="$(cd "$OUT_DIR" && pwd -P)"
printf '%s\n' "$CHECKOUT_INFO" > "$OUT_DIR/checkout.txt"

export BF_RUNS_DIR="$(cd var/runs && pwd -P)"
export BF_DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
export BF_SITE="none"
export BF_SITE_DIR="$(cd var/sites/none && pwd -P)"
export BF_KEY_SOURCE=google

cleanup() {
  ./bf stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [[ "$RUNS" -gt 1 ]]; then
  echo "=== FREE BEFORE ===" > "$OUT_DIR/stats.txt"
  free -h >> "$OUT_DIR/stats.txt"
  docker compose --profile run run --rm -T --no-deps --entrypoint true bug-finder >/dev/null 2>&1
fi

T0=$(date +%s)
PIDS=()
for i in $(seq 1 "$RUNS"); do
  (
    s=$(date +%s)
    "${COMPOSE_CMD[@]}" > "$OUT_DIR/run_${i}.txt" 2>&1
    rc=$?
    e=$(date +%s)
    echo "RUN=$i EXIT=$rc DURATION=$((e - s))s" > "$OUT_DIR/run_${i}.meta"
    exit "$rc"
  ) &
  PIDS+=($!)
done

if [[ "$RUNS" -gt 1 ]]; then
  sleep 15
  echo "=== DOCKER STATS t+15s ===" >> "$OUT_DIR/stats.txt"
  docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.PIDs}}" >> "$OUT_DIR/stats.txt" 2>&1 || true
  echo "=== FREE t+15s ===" >> "$OUT_DIR/stats.txt"
  free -h >> "$OUT_DIR/stats.txt" || true
fi

for pid in "${PIDS[@]}"; do
  wait "$pid" || true
done

T1=$(date +%s)
echo "TOTAL_WALL=$((T1 - T0))s" > "$OUT_DIR/summary.meta"

python3 - "$OUT_DIR" "$RUNS" <<'PY'
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

base = Path(sys.argv[1])
runs = int(sys.argv[2])

wall = (base / "summary.meta").read_text(encoding="utf-8").strip()
print(f"=== {wall} (runs={runs}) ===")

exit_counts = Counter()
durations = []
prompt_pass = defaultdict(int)
prompt_total = defaultdict(int)
fail_counter = Counter()
signal_lines = []
sig_re = re.compile(
    r"(\bHTTP\s+429\b|\bstatus_code['\"]?\s*[:=]\s*429\b|\bRateLimit\w*\b|\brate_limit\b|\bOOM\b|\bOOMKilled\b|\bTimeout\w*\b|\bAPIConnectionError\b|\bConnectionError\b)",
    re.I,
)

for i in range(1, runs + 1):
    meta = (base / f"run_{i}.meta").read_text(encoding="utf-8").strip()
    rc_m = re.search(r"EXIT=(\d+)", meta)
    dur_m = re.search(r"DURATION=(\d+)s", meta)
    rc = int(rc_m.group(1)) if rc_m else -1
    dur = int(dur_m.group(1)) if dur_m else -1
    exit_counts[rc] += 1
    durations.append(dur)

    txt = (base / f"run_{i}.txt").read_text(encoding="utf-8", errors="replace")
    sections = re.findall(
        r"=== Prompt Contract Check Report: (\S+) ===.*?Pass Rate:\s+[\d.]+% \((\d+)/(\d+)\)(.*?)(?=\n=== Prompt Contract Check Report:|\Z)",
        txt,
        re.S,
    )
    if sections:
        for name, p, t, body in sections:
            pid = name.split("@")[0]
            prompt_pass[pid] += int(p)
            prompt_total[pid] += int(t)
            for line in body.splitlines():
                if line.strip().startswith("- ") and "Failed checks:" in line:
                    case = line.strip().split(":", 1)[0].lstrip("- ").strip()
                    fail_counter[(pid, case)] += 1
    elif runs == 1:
        print("\n=== RAW OUTPUT (run_1.txt) ===")
        print(txt)

    for ln in txt.splitlines():
        if "Failed checks:" in ln:
            continue
        if sig_re.search(ln):
            signal_lines.append((i, ln.strip()[:160]))

print("EXIT_COUNTS:", dict(exit_counts))
if durations:
    s_d = sorted(durations)
    print(f"DURATION_RANGE: min={s_d[0]}s median={s_d[len(s_d)//2]}s max={s_d[-1]}s")

if prompt_total:
    print("\n=== PER-PROMPT TOTALS ===")
    tot_p = 0
    tot_t = 0
    for pid, t in prompt_total.items():
        p = prompt_pass[pid]
        tot_p += p
        tot_t += t
        print(f"  {pid}: {p}/{t} ({100.0 * p / t:.2f}%)")
    print(f"  TOTAL: {tot_p}/{tot_t} ({100.0 * tot_p / tot_t:.2f}%)")

    print("\n=== FAILURE FREQUENCY ===")
    if not fail_counter:
        print("  None")
    else:
        for (pid, case), cnt in fail_counter.most_common():
            print(f"  {cnt:2d}/{runs}  {pid}: {case}")

print("\n=== RATE LIMIT / INFRA SIGNALS (raw matches) ===")
if not signal_lines:
    print("  None")
else:
    for r, ln in signal_lines[:25]:
        print(f"  run_{r}: {ln}")
    if len(signal_lines) > 25:
        print(f"  ... ({len(signal_lines) - 25} more lines in {base})")

sys.exit(0 if exit_counts.get(0, 0) == runs else 1)
PY
