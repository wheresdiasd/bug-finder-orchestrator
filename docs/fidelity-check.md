# Fidelity & Boundary Check

[The product definition](product.md#5-agent-pre-flight-protocol) requires this check before any container design, plan or code change. Show it to the user first, then put it in the pull request.

## The check

Copy this and fill it in. Look the answers up in the website's code. Do not answer from memory.

```markdown
## Fidelity & Boundary Check

**Runtime dependencies**
| Dependency | Needed when | Used by | In this plan: real, test account or replaced |
|---|---|---|---|

**Loyalty verification**
- Does the copy run the same build and the same server code as production?
- What behaves differently from production, and what does a user see because of it?
- Trade-offs that need approval: <none, or each one with its reason>

**Modularity check**
- What does this add to the core runner, and why does Phase 1 need it?
- Can the branch comparison and customer knowledge bases still plug in without changing the runner?
```

If a change cannot affect the copy, such as a fix to a document, one line for each part is enough.

A dependency counts as **replaced** when anything other than the real service answers. A stand-in is a trade-off, so the user must approve it.

## The landing page, checked on 30 December 2026

This is the Phase 1 website. We read its code and compared the live site with the copy that `docker/website/Dockerfile` runs.

| Dependency | Needed when | Used by | In the copy today |
|---|---|---|---|
| npm registry | Build | Installing packages | Real |
| Cloudflare Workers | Run | Routes, response headers, video and the signup server | Partly: only the signup server runs, in a local Worker |
| Cloudflare Turnstile | Run | The page loads its script, and the server checks its answer | Replaced: always passes |
| Supabase | Run | The server saves signups and limits how many are sent | Replaced: a temporary local database |
| Resend | Run | The server sends the confirmation email | Replaced: a local inbox |
| Settings and keys | Build and run | Bot check, database, email and signup limits | Replaced: local test values |

Fonts, images and scripts come from the website itself, so the page needs no other outside address to load. The blog is a separate website.

## Known gaps

The copy does not meet [the core invariant](product.md#2-core-invariant-production-fidelity-first) yet. Remove a row in the pull request that closes it.

| Gap | What it hides |
|---|---|
| The copy runs the development server, not the release build | The live page arrives as finished HTML and the copy's does not. A bug in the release build, or in how the page takes over that HTML, cannot appear. |
| The production Worker's routes are missing | On the live site `/` redirects to `/join/`. In the copy, `/robots.txt` and `/blog/` answer with the home page. |
| The live site's security and cache headers are missing | A bug caused by a header cannot appear. |
| The website and its browser have no internet (`compose.yaml`) | The copy cannot reach any outside service, not even a test account. |
| The bot check, database and email are replaced | A wrong key, a failing service or an email that never arrives cannot appear. |

The report has gaps too, compared with [the five parts it must contain](product.md#4-modular-capabilities):

| Part | Today |
|---|---|
| Symptom / impact | Partly: the failed step, not the effect on the user |
| Root cause | Yes: the files, the quoted lines and why |
| Introduced at | Missing |
| Resolution / fix | Missing |
| Systemic learning | Missing |

Comparing branches is not built. `./bf start` runs one branch at a time.
