---
name: verify-playwright-alignment
description: "Verify Playwright version alignment between uv.lock and docker/playwright-sandbox/Dockerfile, its pytest drift guard, and hardened sandbox Chromium startup in Bug Finder Orchestrator. Use after bumping playwright, editing the sandbox Dockerfile, or auditing ONE-12."
---

# Verify Playwright Alignment

This skill verifies the Playwright sandbox alignment surface in Bug Finder Orchestrator: the lockfile version in `uv.lock`, the build-arg contract in `docker/playwright-sandbox/Dockerfile`, the drift-guard test in `tests/test_protections.py`, and headless Chromium launch inside a hardened container.

## Launch

This check has no long-running server. Launch builds the disposable verification image once from the repo root:

```bash
IMAGE=bug-finder-sandbox:verify-one12
docker build -t "$IMAGE" -f docker/playwright-sandbox/Dockerfile .
```

Ready means `docker build` exits `0` and `docker image inspect "$IMAGE"` succeeds. Subsequent builds reuse cached `mcr.microsoft.com/playwright/python` layers cleanly after the first pull.

Use these hardened flags when running the container check (matching the sandbox isolation model, with no host network, no capabilities, and non-root execution):

```bash
--rm --read-only --cap-drop=ALL --security-opt=no-new-privileges \
  --network=none --tmpfs /tmp:rw,nosuid,size=128m --user pwuser
```

## Doctor

Run this read-only check before driving anything:

```bash
test -f uv.lock && echo "uv.lock: ok"
test -f docker/playwright-sandbox/Dockerfile && echo "Dockerfile: ok"
test -x .venv/bin/pytest && echo ".venv: ok"
docker info --format 'docker: {{.ServerVersion}}'
python3 - <<'PY'
import tomllib
from pathlib import Path
lock = tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))
versions = [p["version"] for p in lock["package"] if p["name"] == "playwright"]
print("uv.lock playwright:", versions)
assert len(versions) == 1
PY
```

Do not continue if any file is missing, `.venv/bin/pytest` is absent, Docker is unreachable, or `uv.lock` does not list exactly one `playwright` package.

## Drive

Run every step from the repo root. Evidence goes to `EVIDENCE_DIR=/home/dev/.local/share/bug-finder-verification-evidence/ONE-12`.

```bash
EVIDENCE_DIR=/home/dev/.local/share/bug-finder-verification-evidence/ONE-12
IMAGE=bug-finder-sandbox:verify-one12
mkdir -p "$EVIDENCE_DIR"
```

1. **Drift-guard unit test:**

```bash
uv run --no-sync pytest tests/test_protections.py -k playwright -v \
  | tee "$EVIDENCE_DIR/pytest_output.txt"
```

Expected: `test_playwright_version_matches_lockfile PASSED`, exit `0`.

2. **Hardened container Chromium check:**

```bash
docker run --rm \
  --read-only \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --network=none \
  --tmpfs /tmp:rw,nosuid,size=128m \
  --user pwuser \
  -e HOME=/tmp \
  --entrypoint python3 \
  "$IMAGE" \
  -c "import playwright, importlib.metadata as m; from playwright.sync_api import sync_playwright; pw = m.version('playwright'); p = sync_playwright().start(); b = p.chromium.launch(headless=True); v = b.version; b.close(); p.stop(); print(f'pw: {pw}'); print(f'chromium: {v}')" \
  | tee "$EVIDENCE_DIR/container_check.txt"
```

Expected: `pw: <uv.lock version>` (currently `pw: 1.66.1`) and `chromium: <version>`, exit `0`.

3. **Negative drift probe (does not modify repo files):**

```bash
python3 - <<'PY' | tee "$EVIDENCE_DIR/negative_probe.txt"
import shutil, tempfile, tomllib
from pathlib import Path

root = Path(".")
lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
expected = [p["version"] for p in lock["package"] if p["name"] == "playwright"]
assert len(expected) == 1

def check_alignment(dockerfile_path: Path, version: str) -> None:
    lines = dockerfile_path.read_text(encoding="utf-8").splitlines()
    arg_default = f"ARG PLAYWRIGHT_VERSION={version}"
    from_line = "FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble"
    assert arg_default in lines, f"missing {arg_default!r}"
    assert from_line in lines, f"missing {from_line!r}"
    assert lines.index(arg_default) < lines.index(from_line) < lines.index("ARG PLAYWRIGHT_VERSION")
    install_lines = [line for line in lines if "playwright==" in line]
    assert install_lines == ["RUN pip install --no-cache-dir playwright==${PLAYWRIGHT_VERSION}"]

tmpdir = Path(tempfile.mkdtemp(prefix="one12-drift-probe-"))
try:
    bad_df = tmpdir / "Dockerfile"
    orig = (root / "docker/playwright-sandbox/Dockerfile").read_text(encoding="utf-8")
    mutated = orig.replace(f"ARG PLAYWRIGHT_VERSION={expected[0]}", "ARG PLAYWRIGHT_VERSION=0.0.0")
    assert mutated != orig
    bad_df.write_text(mutated, encoding="utf-8")
    try:
        check_alignment(bad_df, expected[0])
    except AssertionError as exc:
        print(f"negative probe caught drift as expected: {exc}")
    else:
        raise SystemExit("negative probe unexpectedly passed")
finally:
    shutil.rmtree(tmpdir, ignore_errors=True)
PY
```

Expected: prints `negative probe caught drift as expected: missing 'ARG PLAYWRIGHT_VERSION=...'`, exit `0`, and leaves the working tree clean.

See [features/playwright-sync.md](./features/playwright-sync.md) for the full feature map entry.

## Evidence

Store proof artifacts outside the repo at `/home/dev/.local/share/bug-finder-verification-evidence/ONE-12/`:

- `pytest_output.txt`: full stdout of `uv run --no-sync pytest tests/test_protections.py -k playwright -v`.
- `container_check.txt`: `pw:` and `chromium:` versions printed inside the hardened container.
- `negative_probe.txt`: proof that mutating `ARG PLAYWRIGHT_VERSION` in a disposable `/tmp/` copy fails the drift-guard assertions without touching repo files.
- `summary.txt`: pass/fail status, git SHA, lockfile version, container versions, and exit codes.

Proof standards:

- Exercise the real `docker/playwright-sandbox/Dockerfile` build and real headless Chromium launch, not just regex checks on text.
- Record both the action result and the negative probe showing the guard actually rejects drift.
- Never write proof artifacts inside `/tmp/` only; verify they remain under `/home/dev/.local/share/bug-finder-verification-evidence/ONE-12/` after cleanup.

## Cleanup

Remove only the verification image tag and any disposable `/tmp/one12-drift-probe-*` scratch directories. Never remove `/home/dev/.local/share/bug-finder-verification-evidence/ONE-12/`.

```bash
docker rmi bug-finder-sandbox:verify-one12
rm -rf /tmp/one12-drift-probe-*
ls -la /home/dev/.local/share/bug-finder-verification-evidence/ONE-12/
```

## Helpers

This skill ships no separate helper scripts. It drives the repo's existing test directly:

- `tests/test_protections.py::test_playwright_version_matches_lockfile` via `uv run --no-sync pytest tests/test_protections.py -k playwright -v`.
