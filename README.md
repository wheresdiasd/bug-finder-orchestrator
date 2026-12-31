# Bug finder

You give the bug finder a bug report in plain words and a website's code. It starts a test site from that code and tries the reported feature in a real browser. If a step fails and that step is the reported bug, it names the files and lines it suspects.

It does not fix the bug yet. The website container is also built for one website, so [another website needs its own](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries#container-settings).

![Five steps in a row: read the report, plan steps, try them in a browser, give an opinion on a failed step, and find the code. The run plans again once if the failure is not the reported bug. It stops early if the report is not a bug, if no step fails, or if a person must take over.](https://raw.githubusercontent.com/wiki/wheresdiasd/bug-finder-orchestrator/images/one-report-step-by-step.png)

The AI plans steps and gives opinions on failed ones, but it never clicks anything. Plain code does the steps and decides whether a run continues. The code is deterministic, but the AI is not, so the same report can get a different answer in another run.

## Quick start

You need:

- A Linux computer with Docker, at least 10 GB of free disk space, and a normal user with the ID 1000
- A clone of the website's repository in `targets/oneup-landing`, with a [feature map](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Feature-maps)
- The certificate described in [Keys](#keys)

```bash
./bf build
./bf start <website-branch>
./bf run "The join button in the header does nothing"
./bf stop
```

`./bf run` costs money, because it calls paid AI models. One measured run cost about $0.06. The other three commands are free.

On a computer with less than 16 GB of memory, [start fewer test sites](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#settings).

### What you get

`./bf run` prints a JSON answer. This is a real one, shortened and shown with today's names, for a bug report that said only that joining the waitlist does not work:

```json
{
  "run_id": "6f90d8947e2d",
  "stage2": {
    "suspected_code": {
      "causes": [
        {
          "file": "src/JourneyNavigation.tsx",
          "why": "The header button's onClick handler only closes the navigation menu ..."
        }
      ]
    },
    "tried": [
      "hero button: every step worked (...)",
      "header button: FAILED at 'see waitlist-email'. Steps that worked before it: click waitlist-open-header"
    ],
    "suspected_files": ["src/JourneyNavigation.tsx"],
    "problem_seen": true,
    "stop_reason": null
  }
}
```

Read `stop_reason` first. `null` means that the problem was seen and suspected code was found. A checked quote is not proof of the cause. [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) explains every other value.

[Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app) explains the settings, the logs and the common errors.

## Keys

`./bf run` reads its keys from Google Secret Manager each time it starts, so no key is stored on the server. It never falls back to `.env`. To sign in to Google, it needs a certificate:

- Put the certificate files in `~/.config/bug-finder-identity`, or set `BF_IDENTITY_DIR` to another folder. User ID 1000 must be able to read them. `./bf run` names any file that is missing.
- The two JSON files there must point to `/run/identity`, because the container sees the folder under that path.
- Never put the private key of the authority that signed the certificate in this folder.

`./bf run` warns you during the last 30 days before the certificate expires. Test a new certificate from a new folder before you remove the old one.

To replace a key, add a new version in Google, change the version number in `src/orchestrator/keys.py`, and run `./bf build`.

## Development

You need Python 3.11 to 3.14 and [uv](https://docs.astral.sh/uv/). The tests use fake AI models, so they are free.

```bash
uv sync
uv run playwright install chromium
uv run pytest -q
```

GitHub also checks the style, the types and the dependencies of every pull request. Run the first two yourself before you push. [How we test the bug finder](docs/testing.md) explains every kind of test.

```bash
uv run ruff check src tests prompt_checks
uv run mypy
```

You can also [run the bug finder without containers](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#run-without-containers). It then takes the keys from your shell or `.env`.

## Read more

- The [wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki) explains how the bug finder works, how to run it, and how we measure its answers.
- The [technical notes](docs/README.md) show which file does what, and what each part of the code promises the next.
- [How a browser test runs](docs/execution-topology.md) shows which container does each step, and where the test script is checked.
