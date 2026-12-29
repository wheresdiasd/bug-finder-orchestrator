# Bug finder

You give the bug finder a bug report in plain words and a copy of a website. It tries the reported feature in a real browser. If a step fails and that step is the reported bug, it names the files and lines that cause it.

It does not fix the bug yet. The website container is also built for one website, so [another website needs its own](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries#container-settings).

![Five steps in a row: read the report, plan steps, try them in a browser, judge a failed step, and find the code. The run plans again once if the failure is not the reported bug. It stops early if the report is not a bug, if no step fails, or if a person must take over.](https://raw.githubusercontent.com/wiki/wheresdiasd/bug-finder-orchestrator/images/one-report-step-by-step.png)

The AI plans steps and judges results, but it never clicks anything. Plain code does the steps and decides whether a run continues.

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

### What you get

`./bf run` prints a JSON answer. This is a shortened real one, for a report that said only that joining the waitlist does not work:

```json
{
  "run_id": "6f90d8947e2d",
  "stage2": {
    "cause": {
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
    "guilty_files": ["src/JourneyNavigation.tsx"],
    "bug_proven": true,
    "stop_reason": null
  }
}
```

Read `stop_reason` first. `null` means that the bug was proven and its code was found. [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) explains every other value.

[Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app) explains the settings, the logs and the common errors.

## Memory

`./bf start` starts five copies of the website, so five browser tests can run at the same time. Each copy uses about 0.9 GB of memory before any browser opens.

On a computer with less than 16 GB, set a lower number, for example `BF_COPIES=2 ./bf start <website-branch>`. If two folders run at the same time on 16 GB, use `BF_COPIES=2` in each. Run `./bf stop` before you change the number.

## Keys

In containers, the bug finder reads its keys from Google Secret Manager each time it starts. The server holds a certificate, but no file with a key in it. Nobody can see a key by inspecting the container.

The certificate proves to Google which app is asking. Google then gives short-lived access to only these keys:

| Name in the code | Name in Google |
|---|---|
| `ANTHROPIC_API_KEY` | `bug-finder-prod-anthropic-api-key` |
| `GEMINI_API_KEY` | `bug-finder-prod-gemini-api-key` |
| `LANGSMITH_API_KEY` | `bug-finder-prod-langsmith-api-key` |

If a key is missing, empty or refused, the run stops and says which one. It never tries another source. Containers can therefore use only Anthropic and Gemini models.

### Set up the certificate

`./bf run` looks in `~/.config/bug-finder-identity`. To use another folder, set `BF_IDENTITY_DIR` to its full path. User ID 1000 must be able to read these four files:

| File | What it is | Secret |
|---|---|---|
| `private-key.pem` | Proves the certificate is ours | Yes |
| `certificate.pem` | Says which app this is | No |
| `certificate-config.json` | Says where the two files above are | No |
| `credential-config.json` | Says which Google setup to sign in to | No |

Only the `bug-finder` container gets this folder. It sees it read only, at `/run/identity`, so the paths inside both JSON files start with that. Never put the private key of the authority that signed the certificate in this folder.

The certificate script on the server fills in the Google project number in `credential-config.json`. The project id is in `src/orchestrator/keys.py`.

### Replace a key or the certificate

- **A key:** add a new version in Google, then change its version number in `src/orchestrator/keys.py` and run `./bf build`.
- **The certificate:** Google accepts one for at most 390 days. `./bf run` warns you during the last 30. Make a new one in a new folder and add its authority to Google next to the old one. Test it with `BF_IDENTITY_DIR=<new folder> ./bf run "..."`, then switch folders and remove the old authority from Google.

### The `.env` file

Containers do not get keys from `.env`. Docker Compose still reads other settings from it, such as `BF_COPIES` and `LANGSMITH_TRACING`.

## Development

You need Python 3.11 to 3.14 and [uv](https://docs.astral.sh/uv/). The tests use fake AI models, so they are free.

```bash
uv sync
uv run playwright install chromium
uv run pytest -q
```

GitHub also checks the style, the types and the dependencies of every pull request. Run the first two yourself before you push:

```bash
uv run ruff check src tests prompt_checks
uv run mypy
```

[Technical notes](docs/README.md) shows which file does what.

You can also [run the bug finder without containers](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#run-without-containers). It then takes the keys from your shell or `.env`.

## Read more

| Page | You learn |
|---|---|
| [How it works](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works) | What happens to one report, and how a run can end |
| [Architecture and boundaries](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries) | The containers, and what each one can and cannot do |
| [Feature maps](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Feature-maps) | How to write the file that a website needs before it can be tested |
| [Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app) | Every `./bf` command, the settings, the logs, and common errors |
| [Scripts](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts) | Tests, prompt tools, and the other commands |
| [Evaluation](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation) | How we measure whether the answers are right |
| [Technical notes](docs/README.md) | Which file does what, the libraries, and the sandbox design |
