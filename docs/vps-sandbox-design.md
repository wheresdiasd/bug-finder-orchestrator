# Container Sandbox Design

<!-- Not in our code: NetworkMode, HostConfig, SO_PEERCRED, userns_mode, run_sandbox, BF_REQUIRE_USERNS, PostgreSQL -->

This document describes how the Bug Finder Orchestrator runs untrusted browser checks inside disposable Playwright Docker containers, what each container can reach today, and where the remaining host isolation gaps sit. For the step-by-step flow from a bug report to a `BrowserRecord`, see [execution-topology.md](execution-topology.md).

## 1. Trust Boundaries

The orchestrator never runs Playwright scripts directly on the host or in its own container. Model API calls are outbound HTTPS requests made only by the `bug-finder` container.

| Container | Effective UID:GID today | Extra groups | Network | Key mounts and access |
| --- | --- | --- | --- | --- |
| `bug-finder` | `1000:1000` (`${BF_UID}:${BF_GID}`) | None | Outbound internet | `/run/identity:ro`, `BF_RUNS_DIR:ro`, `/repo:ro`, `runner-socket:ro`; no Docker access |
| `recorder` | `1000:1000` (`${BF_UID}:${BF_GID}`) | None | `none` | `BF_RECORDS_DIR:rw`, `BF_RUNS_DIR:ro`; read-only root, `512m` memory, `128` PIDs, no keys, no Docker access |
| `runner` | `1000:1000` (`${BF_UID}:${BF_GID}`) | `${BF_DOCKER_GID}` | `none` | `/var/run/docker.sock`, `BF_RUNS_DIR:rw`, `runner-socket:rw`; no keys |
| `website` (5 copies by default) | `1000:1000` (`USER node` from `node:22-slim`) | None | `none` | No host mounts; serves `127.0.0.1:5173` inside its own network namespace |
| Browser `sandbox` (per attempt) | `1000:1000` (`launch.py` default, overriding `USER pwuser`) | None | `container:<website>` (or `none`) | `<attempt_dir>:/work:rw`; no keys, no internet, no Docker |

- **`bug-finder` container ([compose.yaml](../compose.yaml)):** Holds the Google identity certificate read-only at `/run/identity`, loads keys into memory via [keys.py](../src/orchestrator/keys.py), and calls model APIs and LangSmith. It has no Docker access and mounts every folder read-only.
- **`recorder` container ([compose.yaml](../compose.yaml), [save.py](../src/records/save.py)):** Reuses the `bug-finder` image under profile `record` (`python -m src.records.save`). Runs read-only, non-root (`${BF_UID}:${BF_GID}`), `network_mode: none`, `cap_drop: [ALL]`, `no-new-privileges:true`, `512m` RAM, `128` PIDs, `64m` `/tmp` `tmpfs`, no keys, no environment variables in `compose.yaml` (the shared image still sets `BF_COMMIT`, `HOME`, and Python defaults), and no Docker socket. Mounts only `BF_RECORDS_DIR:rw` and `BF_RUNS_DIR:ro`, validates the piped `FinishedRun` line, hashes plain evidence files without following links, and writes `var/records/<run_id>.json` atomically.
- **`runner` container ([runner_service.py](../src/sandbox/runner_service.py)):** The only container with `/var/run/docker.sock` and the `docker:29-cli` binary ([docker/runner/Dockerfile](../docker/runner/Dockerfile)). It has no keys and `network_mode: none`. It validates requests on a private Unix socket (`BF_RUNNER_SOCKET`), derives attempt paths from validated `run_id` and `attempt` numbers, enforces disk and output caps (`500 MiB`, `2000` files, `10 GiB` minimum free space), restarts one website copy per attempt, and cleans up leftover containers labeled `oneup.bug-finder=<website>`.
- **`website` container ([docker/website/Dockerfile](../docker/website/Dockerfile)):** Runs the tested site with `network_mode: none`, `cap_drop: [ALL]`, and `no-new-privileges:true`, with no host volume mounts.
- **Browser `sandbox` container ([docker/playwright-sandbox/Dockerfile](../docker/playwright-sandbox/Dockerfile)):** Runs one attempt against a single isolated test site (`--network container:<website>`) or an explicit `PLAYWRIGHT_DOCKER_NETWORK`, never `--network=host`. Without a chosen network, [launch.py](../src/sandbox/launch.py) passes `--network none`.

[test_protections.py](../tests/test_protections.py) pins the split so no service has both `BF_IDENTITY_DIR` and `/var/run/docker.sock`, every service drops all capabilities with `no-new-privileges:true`, `bug-finder` mounts only `:ro` volumes, `recorder` has no keys, no network, no Docker socket, `512m` / `128` PIDs, and mounts only `BF_RECORDS_DIR:rw` and `BF_RUNS_DIR:ro`, and `runner`, `website`, `sandbox`, and `recorder` use `network_mode: none`.

### Separate database boundary (`wheresdiasd/bug-finder-database`)

`bug-finder-orchestrator` holds no database driver (`psycopg`), migrations, or database credentials, and stops at writing `RunRecord` v1 files in `var/records/<run_id>.json`. Neon PostgreSQL persistence lives in the separate private repository `wheresdiasd/bug-finder-database` (whose `main` branch holds the schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` sender), which reads `var/records/` read-only (no `var/runs/` mount) with its own `bug-finder-database` Google Secret Manager identity (merged in `wheresdiasd/oneup-platform` PR #1, pending secret entry in Cloud Shell). See [customer-data.md](customer-data.md).

## 2. Core Modules

- [check_spec.py](../src/sandbox/check_spec.py): Standard-library-only `CheckSpec` schema, `StepAction` enum, and `parse_check_spec()` validator copied into both the `runner` and `sandbox` images. Enforces exact keys, same-origin route, boolean `phone_screen`, 1..50 steps ending in a check action, ASCII element names, and a 64 KiB canonical JSON cap.
- [launch.py](../src/sandbox/launch.py): Standard-library-only launcher that builds hardened `docker run` flags, strips the environment via `docker_environment()`, and monitors `.heartbeat` updates.
- [docker_runner.py](../src/sandbox/docker_runner.py): Host wrapper (`run_in_docker`). Accepts only `CheckSpec`, routes through [runner_client.py](../src/sandbox/runner_client.py) when `BF_RUNNER_SOCKET` is set or writes `check.json` and invokes `launch.py` directly otherwise, and parses results into a typed `BrowserRecord`.
- [container_entry.py](../src/sandbox/container_entry.py): Runs inside `docker/playwright-sandbox/Dockerfile` (`python3 -m src.sandbox.container_entry`, base image `mcr.microsoft.com/playwright/python`, kept aligned with `uv.lock`). Re-validates `/work/check.json` via `parse_check_spec()`, interprets the closed 9-action `StepAction` set directly in Playwright, captures browser telemetry, writes artifacts, and maps outcomes to strict exit codes.
- [safe_results.py](../src/sandbox/safe_results.py): Reads artifact files using `O_NOFOLLOW`, rejecting symlinks, non-regular files, and text files over `2 MiB`.

## 3. Container Isolation Settings

| Setting | Value / Flag | Purpose |
| --- | --- | --- |
| Lifecycle | `--rm --pull=never --log-driver=none` | Destroys container on exit without pulling or retaining Docker logs |
| Root filesystem | `--read-only --tmpfs /tmp:rw,noexec,nosuid,size=512m` | Blocks persistent writes and execution in `/tmp` |
| Privileges | `--cap-drop=ALL --security-opt no-new-privileges --user <uid:gid>` | Drops capabilities and refuses root (`0` or `root` raises `ValueError`); defaults to caller UID:GID (`1000:1000` inside `runner`) |
| Resource limits | `--memory=2g --cpus=1 --pids-limit=512 --ulimit fsize=209715200` | Caps RAM, CPU, PIDs, and individual file size (`200 MiB`) |
| Timeouts | `30s` idle (`.heartbeat`), `300s` max, `330s` in-container `timeout -s KILL` | Stops hung or orphaned browser containers and maps them to `env_error` |
| Network | `--network container:<website>`, explicit bridge, or `none` | Never allows `--network=host`; blocks outbound internet by default |
| Mount | `<attempt_dir>:/work:rw` only | Exposes `check.json` and writable `artifacts/` inside `/work` |
| Browser timeouts | `10s` action, `15s` navigation | Set in `container_entry.py` |

In `compose.yaml`, `runner` limits concurrency to the pool of test sites (`BF_COPIES`, default `5`) and restarts one before each check so state never leaks across attempts. Each attempt writes to its own `<run_id>/attempt_N/` directory containing `check.json` and `artifacts/` (`console.json`, `network_errors.json`, `result.json`, `trace.zip`, plus `failure.png`, `error.txt`, and `page_evidence.json` when a step fails). A check that never starts a browser leaves fewer files.

## 4. Exit Code and Outcome Contract

This section lists the exit codes and the outcomes. For the request and the reply between the bug finder and the runner, and for how each result file is read, see [The trip to the sandbox](contracts.md#the-trip-to-the-sandbox).

`container_entry.py` writes `result.json` with the matching exit code. `docker_runner.py` accepts the outcome only when `result.json` matches the process exit code; any mismatch, crash, or timeout becomes `env_error`. Trace stop and browser close calls are wrapped in `try/except` so cleanup errors cannot mask the primary result.

| Exit Code | `AttemptOutcome` | Meaning |
| --- | --- | --- |
| `0` | `passed` | Every step and check passed |
| `1` | `assertion_failed` | A check on the page failed |
| `2` | `script_error` | Invalid `check.json`, or another browser error such as a click that timed out or two elements with one name |
| `3` | `env_error` | Launch failure, timeout, runner refusal, or missing/mismatched `result.json` |
| `4` | `setup_blocked` | Reserved. `container_entry.py` never returns it today |

The exit code is not the final outcome. After the check, `src/orchestrator/reproduce.py` and `failure_sorting.py` correct it:

- A failure before the first planned step, such as a page that never opens, becomes `env_error`.
- A planned step that ended with exit code `2` becomes `assertion_failed`, because a click that cannot happen is a failed step too. Two elements with one name stay `script_error`, because the plan is wrong.
- A failure that the page blames on a missing setting or an outside service becomes `setup_blocked`.

## 5. Known Boundary Gaps and Hardening Direction

The current split keeps keys away from Docker and blocks external network egress from `runner`, `website`, and `sandbox`. Two host-level gaps still widen the blast radius if `runner`, `website`, or `sandbox` is compromised. (For how structured JSON `CheckSpec` closes the cross-container check validation gap, see [How check validation stays closed across containers](execution-topology.md#how-check-validation-stays-closed-across-containers).)

### Gap 1: `runner` combines untrusted I/O with raw `/var/run/docker.sock`

Today `runner` violates privilege separation: the same container that parses requests from `bug-finder` over `runner.sock` and writes into `BF_RUNS_DIR` also mounts the host `/var/run/docker.sock` via `BF_DOCKER_GID`. Nothing between `runner` and `dockerd` enforces admission control over container images, flags, or mounts. If `runner` is compromised, it can ask `dockerd` to start a privileged container, bind-mount the host filesystem (including `~/.config/bug-finder-identity`), or override the sandbox image.

Even if an external filter checked Docker API requests, a second confused-deputy path stays open as long as `runner` mounts `BF_RUNS_DIR` read-write and `dockerd` bind-mounts `<attempt_dir>:/work:rw` from the host filesystem: a compromised `runner` could replace `<attempt_dir>` with a symlink to a host directory and let `dockerd` follow it into the sandbox.

#### Why a raw Docker Engine HTTP proxy is the wrong fix

Putting a generic URL-level Docker socket proxy in front of `runner` does not close this boundary:

- Proxies that permit `POST /containers/create` still allow `Privileged: true`, `NetworkMode: "host"`, arbitrary `Binds`, and arbitrary `Image`.
- `runner_service.py` does not use only `create`/`start`/`stop`/`rm`/`inspect`/`wait`. It also uses `docker ps --filter label=...` (`remove_leftovers()`), `docker restart` (`reset_website()`), and container attach with HTTP `101` stream hijacking (required by `docker run` because `launch.py` sets `--log-driver=none`).
- Building a custom JSON-validating HTTP + `101` proxy duplicates every flag already owned by `launch.py`, widens the parser attack surface across dozens of `HostConfig` fields, and still leaves the host bind-mount symlink race open unless mounts switch away from host bind paths.

#### Target direction: narrow broker (`docker-gate`) and `volume-subpath`

Move `/var/run/docker.sock` and `docker:29-cli` out of `runner` into a minimal broker container (`docker-gate`) with no network, no keys, no `BF_RUNS_DIR` mount, and no `runner.sock` mount:

```mermaid
flowchart LR
  BF["bug-finder: keys and internet, no Docker"]
  R["runner: runner.sock and runs volume, no Docker CLI or socket"]
  G["docker-gate broker: sole docker.sock holder, no network or runs mount"]
  D["Host dockerd (userns-remap on VPS)"]
  W["website (UID 10100): no network, no mounts"]
  S["sandbox (UID 10101): volume-subpath /work only"]

  BF -->|"runner.sock"| R
  R -->|"gate.sock (3 typed ops, close = kill)"| G
  G -->|"/var/run/docker.sock"| D
  D -.->|"restart and inspect"| W
  D -.->|"run pinned image digest"| S
  S <-->|"127.0.0.1:5173"| W
```

Key properties of the broker design:

- **Three fixed operations only:** `remove_leftovers`, `reset_website` (copy index `1..BF_COPIES`), and `run_sandbox` (`run_id`, `attempt`, copy index). Closing the `gate.sock` connection triggers an immediate kill of the running sandbox, matching how `runner` already reacts when `bug-finder` disconnects.
- **Single policy owner and image digest pinning:** `docker-gate` calls `build_docker_command()` in `launch.py` directly, resolves `BF_SANDBOX_IMAGE` to an immutable `sha256:...` image ID at startup, and rejects any caller-supplied image, network, user, or mount field. Socket peers can also be checked with kernel `SO_PEERCRED`.
- **In-root path confinement (`volume-subpath`):** Backing `BF_RUNS_DIR` with a named Docker volume and mounting `<run_id>/attempt_<N>` via `--mount type=volume,...,volume-subpath=...` makes `dockerd` resolve the subpath strictly inside the volume root, closing host symlink bind-mount escapes.

### Gap 2: Host UID 1000 ambient authority in `website` and `sandbox`

[bf](../bf) requires the host operator to be Linux UID `1000`, the account that owns the repository, `~/.config/bug-finder-identity`, and membership in the `docker` group. Today every container runs with that same UID `1000`:

- `website` inherits `USER node` (`1000:1000`) from `node:22-slim` in [docker/website/Dockerfile](../docker/website/Dockerfile), even though it mounts zero host files.
- `sandbox` defines `USER pwuser` in [docker/playwright-sandbox/Dockerfile](../docker/playwright-sandbox/Dockerfile), but `runner_service.py` calls `build_docker_command()` without `user=`, so `_default_docker_user()` in `launch.py` passes `--user 1000:1000` (matching `runner`'s own UID/GID).

That UID alignment creates two concrete problems today:

1. **Host breakout lands as the operator:** Without user-namespace remapping, a process that escapes `website` or `sandbox` executes on the host kernel as UID `1000` with ambient authority over `~/.config/bug-finder-identity`, `./bf`, and host user files.
2. **Writable `/work/check.json` inside the sandbox:** Because `sandbox` and `runner` share UID `1000`, the browser process owns `/work` and `/work/check.json`, so untrusted code in the sandbox can overwrite `/work/check.json` or create files outside `/work/artifacts/`.

#### Why Rootless Docker does not fit cleanly here

Running Rootless Docker under host UID `1000` maps container UID `0` (root) directly to host UID `1000`, while non-root container UIDs map into subordinate ranges (`100000+`). That fights this repository's invariants:

- Talking to the rootless `docker.sock` (`0600`, owned by host UID `1000`) or reading `~/.config/bug-finder-identity/private-key.pem` (`0600`, owned by host UID `1000`) from a container pushes services toward running as container UID `0`, which violates our no-root rules.
- Chromium's own sandbox and cgroup limits add extra operational friction under rootless user namespaces.

#### Target direction: dedicated non-1000 UIDs plus VPS `userns-remap`

1. **Move untrusted and broker containers off UID `1000` everywhere (dev, CI, and VPS):** Assign dedicated UIDs/GIDs such as `website` (`10100`), `sandbox` (`10101`), and `docker-gate` (`10102`), and have `launch.py` forbid host UID `1000` alongside `0`/`root` when invoked by `docker-gate`. Have `runner` set group ownership (`10101`) and `2775` permissions on `artifacts/` only, so `sandbox` can read `/work/check.json` and write inside `/work/artifacts/` without being able to edit `/work/check.json` or files beside `artifacts/`.
2. **Enable rootful Docker `userns-remap` on the VPS:** Configure `{"userns-remap": "default"}` in `/etc/docker/daemon.json` so every container except the no-network, no-data `docker-gate` broker (`userns_mode: host`) shifts into an unprivileged subordinate host UID range (for example `165536+`). Keep `./bf` usable on laptops and CI by warning when `userns-remap` is off and enforcing it only when an operator sets a strict production flag (such as `BF_REQUIRE_USERNS=1`).

### Explicit boundary: shared host kernel

Neither `docker-gate` nor `userns-remap` protects against a Linux kernel zero-day inside Chromium or Node. Standard Docker containers share the host kernel; isolating hostile code against kernel exploits requires a separate kernel or microVM runtime such as gVisor or Firecracker, which is outside the current single-host Compose design.
