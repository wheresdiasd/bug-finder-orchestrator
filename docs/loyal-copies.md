# Loyal copies

A copy must behave as the live website does. [What we are building](product.md#what-matters-most) explains why. This page has the steps, the facts about the landing page, and the gaps we still have.

## Plan a copy

1. **Read what production runs.** Find the build command, the server code and the settings that the deployment uses. The development command is usually different. Note the web address too, because redirects and links in emails can depend on it.
2. **List the outside services.** Search the website's code for every address that the page or its server calls. Note whether each one is needed to build or to run.
3. **Decide how each service stays real.** Use the real service with a test account. Allow only its address, for only the container that calls it. Check which database a staging setup uses before you reuse it.
4. **Split the parts.** Give each container only the access, keys and files that it needs.
5. **Compare the copy with the live site.** Check the page's HTML, its redirects, its headers, and one full visit through the feature.
6. **Write down every difference.** Say what each one hides. Ask the user before you accept it.

Some services cannot be fully real in an automated test. The real Turnstile check exists to stop automated browsers, so a test uses Cloudflare's test keys, which always pass. That is a difference to write down in step 6.

An outside service that we cannot reach is a setup problem. Never report it as a bug in the website.

## What the landing page needs

Checked against its code and the live site on 30 December 2026.

| What | Needed to | Why | In today's copy |
|---|---|---|---|
| npm registry | Build | Installs packages | Real |
| Release build | Run | Visitors get finished HTML and bundled scripts | Missing. The copy runs the development server |
| Cloudflare Worker | Run | Redirects, headers, video and signup | Only signup runs |
| Cloudflare Turnstile | Run | Checks that a visitor is human, in the page and on the server | Replaced. It always passes |
| Supabase | Run | Stores signups | Replaced by a temporary database |
| Resend | Run | Sends the confirmation email | Replaced by a local inbox |

Fonts, images and scripts come from the website itself. The blog is a separate website.

## Where today's copy is not loyal

Remove a row in the pull request that fixes it.

| Gap | What it hides |
|---|---|
| `compose.yaml` gives the website and its browser no internet | Any problem with an outside service |
| `docker/website/Dockerfile` starts the development server | Any problem in the release build, or in how the page takes over the finished HTML |
| The Worker's own routes and headers are missing | A wrong redirect or header. The copy also answers `/robots.txt` and `/blog/` with the home page |
| Turnstile, Supabase and Resend are replaced | A wrong key, a refused visitor, or an email that never arrives |

Until these are fixed, a passing test shows that the website's own code works. It does not show that signup works for a visitor.

## Limits that stay

A loyal copy still needs protection, because it runs next to a browser script that an AI helped to write.

- Allow named addresses only. Refuse and record everything else, including the server that runs the containers and its private network.
- Use test accounts, never production keys or the production database.
- Give the browser its own access. Today it shares the website's network, so once the website has internet, a browser script could call the same services.
- Send test emails only to addresses that belong to the test account. A bug report must never make us email a stranger.
- The bug report and the AI can never change the list of allowed addresses.
- The `runner` container controls Docker, so it needs no internet and no keys. This does not affect loyalty, because it is not part of the website.
