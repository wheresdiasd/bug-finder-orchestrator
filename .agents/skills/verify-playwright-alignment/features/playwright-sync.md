# Playwright version sync

Playwright version sync keeps the Python package in `uv.lock` aligned with the MCR base image and `pip install` step in `docker/playwright-sandbox/Dockerfile`, so sandboxed browser runs match the locked Playwright API and launch Chromium cleanly under strict container isolation.

## Sub-features

- `pw-lockfile-arg` declares `ARG PLAYWRIGHT_VERSION=<uv.lock version>` before `FROM` and redeclares `ARG PLAYWRIGHT_VERSION` after `FROM`.
- `pw-drift-guard` fails pytest if `uv.lock` and `docker/playwright-sandbox/Dockerfile` diverge or hardcode a mismatched `playwright==` pin.
- `pw-container-launch` builds the sandbox image and launches headless Chromium as `pwuser` with a read-only rootfs and no network.
- `pw-negative-probe` confirms the drift-guard assertions reject a mutated `Dockerfile` copy in `/tmp/` without touching the repo.

## How to get to it (user POV)

- Run `uv run --no-sync pytest tests/test_protections.py -k playwright -v` from the repo root.
- Build the sandbox image with `docker build -t bug-finder-sandbox:verify-one12 -f docker/playwright-sandbox/Dockerfile .` (or via `docker compose build sandbox`).
- Run a Playwright script inside the built image using the hardened flags from `src/sandbox/launch.py`.

## Driving it with uv and docker

Preconditions:

- `uv.lock`, `docker/playwright-sandbox/Dockerfile`, `.venv/bin/pytest`, and a running Docker daemon are present.
- `EVIDENCE_DIR=/home/dev/.local/share/bug-finder-verification-evidence/ONE-12` exists.
- The working tree has no unrequested edits to `uv.lock` or `docker/playwright-sandbox/Dockerfile`.

- **Verify alignment test.** Run `uv run --no-sync pytest tests/test_protections.py -k playwright -v | tee "$EVIDENCE_DIR/pytest_output.txt"`. Exit code `0` and `test_playwright_version_matches_lockfile PASSED` appear.
- **Build sandbox image.** Run `docker build -t bug-finder-sandbox:verify-one12 -f docker/playwright-sandbox/Dockerfile .`. Exit code `0` and image `bug-finder-sandbox:verify-one12` exists locally.
- **Launch Chromium in hardened container.** Run `docker run --rm --read-only --cap-drop=ALL --security-opt=no-new-privileges --network=none --tmpfs /tmp:rw,nosuid,size=128m --user pwuser -e HOME=/tmp --entrypoint python3 bug-finder-sandbox:verify-one12 -c "import importlib.metadata as m; from playwright.sync_api import sync_playwright; pw = m.version('playwright'); p = sync_playwright().start(); b = p.chromium.launch(headless=True); v = b.version; b.close(); p.stop(); print(f'pw: {pw}'); print(f'chromium: {v}')" | tee "$EVIDENCE_DIR/container_check.txt"`. Exit code `0` and output shows `pw: <uv.lock version>` plus `chromium: <version>`.
- **Confirm negative drift detection.** Run the `/tmp/one12-drift-probe-*` snippet from [SKILL.md](../SKILL.md) piping to `tee "$EVIDENCE_DIR/negative_probe.txt"`. Exit code `0` and output reports `negative probe caught drift as expected`.
- **Clean up and confirm evidence.** Run `docker rmi bug-finder-sandbox:verify-one12 && rm -rf /tmp/one12-drift-probe-* && ls -la "$EVIDENCE_DIR"`. The temporary image and `/tmp` directory are gone while all proof files survive in `$EVIDENCE_DIR`.

## Gotchas

- `ARG` scope resets after `FROM` in Dockerfiles; removing the second bare `ARG PLAYWRIGHT_VERSION` leaves `pip install playwright==` empty.
- Because the sandbox runs with `--read-only`, omit `-e HOME=/tmp` and Chromium or Playwright cache writes can fail on read-only paths.
- Use `uv run --no-sync pytest` rather than bare `uv run pytest` so verification does not re-resolve or modify the worktree environment.
- First `docker build` pulls the large `mcr.microsoft.com/playwright/python` base image; subsequent builds reuse cached MCR layers cleanly.
- Never delete `bug-finder-playwright-sandbox:latest` or other existing tags during cleanup; remove only `bug-finder-sandbox:verify-one12`.
