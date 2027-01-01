# Bug finder

[![Tests on main](https://github.com/wheresdiasd/bug-finder-orchestrator/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/wheresdiasd/bug-finder-orchestrator/actions/workflows/tests.yml?query=branch%3Amain)
[![Python 3.11 to 3.14](https://img.shields.io/badge/Python-3.11_to_3.14-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Runs on Linux with Docker](https://img.shields.io/badge/Runs_on-Linux_with_Docker-1D63ED?logo=docker&logoColor=white)](compose.yaml)
[![Docs: wiki](https://img.shields.io/badge/Docs-wiki-24292F?logo=github&logoColor=white)](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki)

Give it a bug report in plain words and a website's code. It starts a test site from that code and tries the reported feature in a real browser. If a step fails and that step is the reported bug, it names the files and lines it suspects.

> [!NOTE]
> **Two limits today.** It does not fix the bug. Its website container is built for one website, so [another website needs its own](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries#container-settings).

[![Six steps in a row: read the bug report, plan the page steps, try them on the test site, give an opinion on the failed step, find the suspected code, and save the record. The run plans again once if the failure is not the reported bug. It stops early if the report is not a bug, if no step fails, or if a person must take over, and saves the record either way.](docs/assets/one-run.svg)](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works)

| The AI | Plain code |
|---|---|
| Plans the steps, gives opinions on failed ones, and searches the code | Does the steps and decides whether a run continues |
| Never clicks anything | Checks that every line the AI quotes exists |
| Can answer the same report differently in another run | Is deterministic |

## Quick start

You need:

- A Linux computer with Docker, at least 10 GB of free disk space, and a normal user with the ID 1000
- A clone of the website's repository in `targets/oneup-landing`, with a [feature map](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Feature-maps)
- The certificate described in [Keys](#keys)
- A customer name file at `~/.config/bug-finder-customer/customer`, or in the folder named by `BF_CUSTOMER_DIR`, holding one lowercase name made of letters, digits, `-` and `_`, such as `acme`. User ID 1000 must be able to read it

```bash
./bf build
./bf start <website-branch>
./bf run "The join button in the header does nothing"
./bf stop
```

> [!CAUTION]
> **`./bf run` costs money**, because it calls paid AI models. One measured run cost about $0.06. The other three commands are free.

On a computer with less than 16 GB of memory, [start fewer test sites](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#settings).

### What you get

`./bf run` prints a JSON answer. Read `stop_reason` first:

| `stop_reason` | What it means |
|---|---|
| `null` | The problem was seen and suspected code was found. A checked quote is not proof of the cause |
| Any other value | [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) explains it |
| Not there | The report is not a bug, so the run stopped after step 1 |

`./bf run` also saves one JSON record of the run in `var/records` and prints its path on stderr.

<details>
<summary><b>See a real answer</b></summary>

Shortened and shown with today's names. The bug report said only that joining the waitlist does not work.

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

</details>

[Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app) explains the settings, the logs and the common errors.

## Keys

`./bf run` reads its keys from Google Secret Manager each time it starts, so no key is stored on the server. It never falls back to `.env`. To sign in to Google, it needs a certificate:

- Put the certificate files in `~/.config/bug-finder-identity`, or set `BF_IDENTITY_DIR` to another folder. User ID 1000 must be able to read them. `./bf run` stops and names a file that is missing.
- The two JSON files there must point to `/run/identity`, because the container sees the folder under that path.

> [!CAUTION]
> Never put the private key of the authority that signed the certificate in this folder.

**To replace the certificate:** `./bf run` warns you during the last 30 days before it expires. Test a new certificate from a new folder before you remove the old one.

**To replace a key:** add a new version in Google, change the version number in `src/orchestrator/keys.py`, and run `./bf build`.

## Tech stack

Each badge opens the file where we use or set it up.

| Part | Built with |
|---|---|
| AI models | [![Claude](https://img.shields.io/badge/Claude-334155?logo=claude&logoColor=white)](config/models.env) [![Gemini](https://img.shields.io/badge/Gemini-334155?logo=googlegemini&logoColor=white)](config/models.env) |
| AI steps | [![LangChain](https://img.shields.io/badge/LangChain-334155?logo=langchain&logoColor=white)](src/orchestrator/models.py) [![LangGraph](https://img.shields.io/badge/LangGraph-334155?logo=langgraph&logoColor=white)](src/orchestrator/investigate.py) [![Deep Agents](https://img.shields.io/badge/Deep_Agents-334155)](src/orchestrator/repo_agent.py) [![Pydantic](https://img.shields.io/badge/Pydantic-334155?logo=pydantic&logoColor=white)](src/orchestrator/schemas.py) |
| Browser and containers | [![Playwright](https://img.shields.io/badge/Playwright-334155)](docker/playwright-sandbox/Dockerfile) [![Docker Compose](https://img.shields.io/badge/Docker_Compose-334155?logo=docker&logoColor=white)](compose.yaml) |
| Keys and traces | [![Google Secret Manager](https://img.shields.io/badge/Google_Secret_Manager-334155?logo=googlecloud&logoColor=white)](src/orchestrator/keys.py) [![LangSmith](https://img.shields.io/badge/LangSmith-334155)](src/orchestrator/tracing.py) |
| Language and checks | [![Python](https://img.shields.io/badge/Python-334155?logo=python&logoColor=white)](pyproject.toml) [![uv](https://img.shields.io/badge/uv-334155?logo=uv&logoColor=white)](pyproject.toml) [![pytest](https://img.shields.io/badge/pytest-334155?logo=pytest&logoColor=white)](docs/testing.md) [![Ruff](https://img.shields.io/badge/Ruff-334155?logo=ruff&logoColor=white)](pyproject.toml) [![mypy strict](https://img.shields.io/badge/mypy_strict-334155)](pyproject.toml) [![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-334155?logo=githubactions&logoColor=white)](.github/workflows/tests.yml) |

[The tech stack page](docs/tech-stack.md) says how each one is used, and which other AI providers the code supports.

### What runs where

No container has both the keys and control of Docker, and the container that writes run records has no keys, no network, and no Docker:

```mermaid
flowchart LR
    finder["<b>Bug finder</b><br>Has the keys and internet<br>Can't control Docker"]
    runner["<b>Runner</b><br>Controls Docker<br>No keys, no network"]
    browser["<b>Browser</b><br>A new one for each test<br>Reaches one test site only"]
    site["<b>Test site</b><br>Five copies by default<br>No internet"]
    recorder["<b>Recorder</b><br>No keys, no network, no Docker<br>Writes var/records/"]
    finder -->|sends the check| runner
    runner -->|starts| browser
    browser -->|does the steps| site
    finder -->|prints one line for| recorder

    classDef code fill:#475569,stroke:#334155,color:#ffffff
    classDef box fill:#0f766e,stroke:#115e59,color:#ffffff
    class finder,runner,recorder code
    class browser,site box
```

This repository never talks to a database. Neon persistence belongs to the separate private repository `wheresdiasd/bug-finder-database` (whose `main` branch holds the schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` sender), which reads `var/records/` read-only.

## Development

You need Python 3.11 to 3.14 and [uv](https://docs.astral.sh/uv/). The tests use fake AI models, so they are free.

```bash
uv sync
uv run playwright install chromium
./check
```

`./check` runs the tests and checks the style, the types and the dependencies. GitHub runs the same command on every pull request, so run it before you push.

[How we test the bug finder](docs/testing.md) explains every kind of test. You can also [run the bug finder without containers](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#run-without-containers). It then takes the keys from your shell or `.env`.

## Read more

| To learn | Read |
|---|---|
| How it works, how to run it, and how we measure its answers | The [wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki), or [one picture](https://raw.githubusercontent.com/wiki/wheresdiasd/bug-finder-orchestrator/images/one-report-step-by-step.png) |
| The words we use, and what each part hands to the next | The [domain design](docs/contracts.md#words-we-use) |
| Which file does what | The [technical notes](docs/README.md) |
| Which container does each step of a browser test, and where the test script is checked | [How a browser test runs](docs/execution-topology.md) |
| How containers are locked down, their user IDs, and the Docker socket boundary | [Container sandbox design](docs/vps-sandbox-design.md) |
| What each saved record holds, and how the separate database repository reads `var/records/` | [Saved run records and database boundary](docs/customer-data.md) |
