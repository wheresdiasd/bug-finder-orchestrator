# Start Site (`./bf start`)

## Sub-features

- Resolves `<branch>` in `$BF_SITE_REPO` via `git rev-parse` and exports an immutable snapshot with `git archive`.
- Builds the website image using `docker/website/Dockerfile` (`npm ci --ignore-scripts` and Node `scripts/dev-local.mjs`).
- Starts `runner` and `website` services with `docker compose up -d --wait` until `/__local/ready` returns HTTP 200.
- Removes `var/current-site.json` first, and writes it again (application, commit and site tag) only once the website is up, for later `./bf run` calls.

## How to get to it (user POV)

```bash
./bf build
./bf start <website-branch>
./bf status
```

Wait for `./bf start` to exit `0`, which confirms both `runner` and `website` are healthy.

## Driving it with verify.py

- In `verify.py run` (free mode), `make_fixture_repo()` creates a temporary git repository on branch `main` from `fixtures/mini-site/`, sets `BF_SITE_REPO` and `BF_COPIES=1`, and runs `./bf build` then `./bf start main`.
- In `verify.py paid --mode full`, `find_site_repo()` locates `targets/oneup-landing` (or `--site-repo` / `$BF_SITE_REPO`) and runs `./bf start test/waitlist-header-click`.
- Output from `./bf build` and `./bf start` is saved in `var/verify/<ts>/*-bf.log`.

## Gotchas

- `./bf start` reads only committed git objects via `git archive`; uncommitted working-tree edits in a website repo are ignored.
- The website container runs with `network_mode: none`, so `package-lock.json` in `fixtures/mini-site/` must have zero external npm dependencies to build cleanly and fast.
- If a legacy compose project named `bug-finder` is still running, `verify.py doctor` flags it before any containers start.
