# Stop Site and Clean Up (`./bf stop`)

## Sub-features

- Stops and removes `runner`, `website`, and any one-off `bug-finder` analysis containers (`--remove-orphans`).
- Removes Compose networks and named volumes (`-v`, including `runner-socket`).
- Leaves evidence in `var/verify/<ts>/` intact while ensuring zero Docker resources remain for the verification project.

## How to get to it (user POV)

```bash
./bf stop
./bf status
```

`./bf status` shows no running containers for the checkout after `./bf stop`.

## Driving it with verify.py

- `verify.py` executes `copy.cleanup()` in a `finally` block for every `run` and `paid` invocation, even if an exception or 600s timeout occurred.
- Before cleanup, it copies `var/logs`, `var/runs` and `var/records` into `var/verify/<ts>/` and counts any files under `var/records` (`records_found` in `report.json`).
- After cleanup, it checks `copy.left_behind()` across containers, browser sandbox containers (`oneup.bug-finder`), networks, and volumes, recording `PASS` or `FAIL` for `nothing is left after the clean-up`.

## Gotchas

- Stopping a checkout relies on the unique `BF_FOLDER` project hash so sibling checkouts on the same host are never disturbed.
- Temporary image tags created during a `verify.py` run are removed during cleanup, while pre-existing images on the host are left untouched.
- If a container leaks despite `./bf stop`, `copy.cleanup()` force-removes project-labeled containers, networks, and volumes so the host stays clean.
