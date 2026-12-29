# Feature Map: oneup-landing

> **Old document. Do not copy this map.** It names elements by role, label and CSS class, which the code rejects, and it puts many other single words in backticks, which the code wrongly accepts as element names. Use the [template](../feature_map.template.md) and the [demo shop's map](../../demo_app/feature_map.md) instead.

Example feature map for `targets/oneup-landing`, grounded in the target repository's source files (`src/`, `dev/`, `services/waitlist/src/`, `scripts/dev-local.mjs`, `playwright.config.mjs`, and `LOCAL-DEVELOPMENT.md`).

> Never commit real credentials or production secrets to a feature map. All keys referenced below are Cloudflare's documented public test keys or local-only placeholders from `scripts/dev-local.mjs`.

---

## Feature: Waitlist Signup & Email Confirmation

### Purpose
Allow visitors on the OneUp Tech landing page to open the waitlist signup dialog, complete bot-protection verification, submit an email address (with an optional marketing-consent checkbox), receive a single-use confirmation link, and confirm their waitlist registration.

### Routes & Entry URLs
- `/` — Landing page hosting the hero, journey sections, navigation header, footer, and waitlist `<dialog>`.
- `/#waitlist` — Opens the waitlist dialog (`ImmersiveDirection.tsx` listens for `hashchange` and checks `location.hash === '#waitlist'`), scrolls `#waitlist` into view, and begins loading Turnstile when `VITE_TURNSTILE_SITE_KEY` is set.
- `/#confirm=<token>` — Confirmation link target; opens the waitlist dialog in confirmation mode, focuses `#waitlist-title`, and clears the URL hash fragment via `takeConfirmationToken()` in `src/waitlistFeedback.ts`.
- Local dev inspection routes (loopback only, via `dev/local-services.mjs` proxied by Vite):
  - `/__local/ready` — Readiness probe returning `200 { "ready": true }` once the local Worker responds.
  - `/__local/mail` — Local HTML inbox displaying captured confirmation messages and links.
  - `/__local/mail-count` — JSON count of captured local messages.
  - `/__local/entries` — JSON list of rows in `public.waitlist_entries`.
  - `POST /__local/reset` and `POST /__local/expire` — Test fixture endpoints enabled only when `--test-verification` is passed and header `x-oneup-local-test: fixture` is sent.

### UI Entry Points & Stable Selectors

| Entry Point | Action / Behavior | Preferred Locator (`role` / `label` / `test_id`) | CSS Fallback | Source File |
| --- | --- | --- | --- | --- |
| Header navigation button | Closes mobile nav menu and should open the waitlist dialog | `header.journey-navigation` → `get_by_role("button", name="Join the waitlist")` | `button.journey-navigation__join` | `src/JourneyNavigation.tsx` |
| Hero CTA button | Calls `openSignup()` to open `signupDialog.current?.showModal()` | `section#home` → `get_by_role("button", name="Join the waitlist")` | `button.oneup-waitlist` | `src/App.tsx` (lines 22–24, 96) |
| Closing section CTA button | Calls `openSignup()` | `section#join` → `get_by_role("button", name="Join the waitlist")` | `button.journey-cta` | `src/ImmersiveDirection.tsx` (line 212) |
| Footer privacy notice button | Calls `openPrivacyNotice()`, opening the dialog and expanding `#privacy-notice` | `get_by_role("button", name="Waitlist privacy notice")` | `footer.journey-footer button` | `src/ImmersiveDirection.tsx` (lines 49–52, 236) |
| Waitlist modal dialog | Houses `WaitlistForm` once hydrated | `get_by_role("dialog", name="Join the waitlist")` (or `"Confirm your email"` / `"Email confirmed"` / `"Check your inbox"`) | `dialog.journey-waitlist-dialog` | `src/ImmersiveDirection.tsx` (lines 241–246) |
| Dialog close button | Closes `signupDialog` and increments `dialogReset` | `get_by_role("button", name="Close waitlist")` | `dialog.journey-waitlist-dialog button.journey-waitlist-close` | `src/ImmersiveDirection.tsx` (lines 241–244) |

### Form Fields & Interactive Controls

| Control / Region | Type / State Behavior | Preferred Locator (`role` / `label` / `test_id`) | CSS Fallback | Notes |
| --- | --- | --- | --- | --- |
| Waitlist section / heading | `<section>` landmark + focusable `<h2 tabIndex={-1}>` | `get_by_role("heading", name=/Join the waitlist\|Check your inbox\|Confirm your email\|Email confirmed/)` | `#waitlist`, `#waitlist-title` | Receives programmatic focus on state transitions |
| Email input | `type="email"`, `required`, `maxLength={254}`, `readOnly={busy}` (not `disabled` so focus is retained) | `get_by_label("Email address")` | `#waitlist-email` | Sets `aria-invalid="true"` and `aria-describedby="waitlist-feedback"` on `invalid_email` |
| Marketing opt-in checkbox | Optional `<input type="checkbox">` inside `label.waitlist-marketing` | `get_by_role("checkbox", name=/Email me about OneUp programmes/)` | `.waitlist-marketing input[type="checkbox"]` | Ignored while `busy`; defaults to unchecked |
| Turnstile widget container | `role="group"`, `aria-label="Bot protection verification"` | `get_by_role("group", name="Bot protection verification")` | `.waitlist-turnstile` (gains `.waitlist-turnstile--enabled` when `VITE_TURNSTILE_SITE_KEY` is set) | Rendered lazily when visible via `IntersectionObserver` (`rootMargin: '160px'`) |
| Submit button | `type="submit"`; uses `aria-disabled` (not `disabled`) when `busy \|\| !widgetReady \|\| !token` | `get_by_role("button", name=/Join the waitlist\|Submitting\.\.\./)` | `button.waitlist-submit` | `aria-describedby="waitlist-submit-hint"` while verification is pending and not busy |
| Verification / submit hint | `<p aria-live="polite" tabIndex={-1}>` | `locator("#waitlist-submit-hint")` | `#waitlist-submit-hint` | Shows `"Waiting for the verification check to finish."`, `"Retrying the verification check."`, or `"Verification complete."` |
| Always-mounted error alert region | `<div role="alert">` | `get_by_role("alert")` | `.waitlist-errors` | Shows unconfigured message, Turnstile load failure copy, and `#waitlist-feedback` |
| API / validation feedback text | `<p className="waitlist-error">` inside `.waitlist-errors` | `locator("#waitlist-feedback")` | `#waitlist-feedback` | Mapped by `feedbackText()` in `src/waitlistFeedback.ts` |
| Live status announcement | `<div role="status" aria-live="polite" aria-atomic="true">` | `get_by_role("status")` | `.waitlist-status` | Always mounted; announces confirmation prompt, `check_email`, and `confirmed` text |
| Verification retry button | Shown only when `siteKey && widgetError` | `get_by_role("button", name="Try verification again")` | `.waitlist-retry-button` | Clears Turnstile script state, increments `retryCount`, moves focus to `#waitlist-submit-hint` |
| Confirmation button | Shown in confirmation mode when `!feedback \|\| feedback === 'unavailable'`; uses `aria-disabled={busy \|\| undefined}` | `get_by_role("button", name=/Confirm my email\|Checking\.\.\./)` | `.waitlist-result button.ou-btn--primary` | Calls `POST /api/waitlist/confirm` |
| Return / alternate-address actions | Text buttons in `.waitlist-result` | `get_by_role("button", name=/Return to the waitlist form\|Use a different address/)` | `.waitlist-text-button` | Shown after terminal confirmation errors or `check_email` |
| Privacy notice disclosure | `<details>` kept mounted across all form states | `get_by_text("Privacy notice")` | `#privacy-notice`, `.waitlist-privacy summary` | Opened by footer button; collapsed on dialog `close` |

### Backing Source Files
- **Entry triggers:**
  - `src/App.tsx` (hero CTA and `signupDialog` ref / `openSignup`)
  - `src/JourneyNavigation.tsx` (header navigation button)
  - `src/ImmersiveDirection.tsx` (dialog mount, `#waitlist` / `#confirm=` hash listeners, closing CTA, footer privacy trigger)
- **Form state & UI:**
  - `src/WaitlistForm.tsx` (form state, Turnstile loader & timeout, retry recovery, submit/confirm fetches, live regions)
- **Client helpers & feedback mapping:**
  - `src/waitlistFeedback.ts` (`takeConfirmationToken`, `joinFeedback`, `confirmationFeedback`, `feedbackText`)
- **Backend / API handlers:**
  - `services/waitlist/src/handlers.mjs` (`handleWaitlistRequest`, `POST /api/waitlist/join`, `POST /api/waitlist/confirm`, rate limiting, same-origin check)
  - `services/waitlist/src/config.mjs` (`readConfig`, required env validation, loopback hostname/action relaxation)
  - `services/waitlist/src/turnstile.mjs` (`verifyTurnstile` against `https://challenges.cloudflare.com/turnstile/v0/siteverify`)
  - `services/waitlist/src/supabase.mjs` (`createStore` calling PostgREST RPCs `waitlist_rate_check`, `waitlist_join`, `waitlist_confirm`, `waitlist_release`)
  - `services/waitlist/src/email.mjs` (`sendConfirmationEmail` via `https://api.resend.com/emails`)
- **Local dev & test harness:**
  - `dev/waitlist-worker.mjs` (`createLocalFetch` loopback guard, Resend redirect, `LOCAL_E2E` siteverify simulation)
  - `dev/local-services.mjs` (in-memory PGlite DB with migrations `0001_waitlist.sql` and `0002_marketing_choice_and_retention.sql`, local mail inbox, optional test fixtures)
  - `scripts/dev-local.mjs` (starts Vite, PGlite local services, and local Wrangler Worker)

### Application Boundaries Crossed

| Boundary Type | Component / Endpoint | Observable Blocking Signal | How to Run in Test Mode |
| --- | --- | --- | --- |
| `ui_to_client` | Dialog open (`App.tsx`, `JourneyNavigation.tsx`, `ImmersiveDirection.tsx`), form state (`WaitlistForm.tsx`), feedback mapping (`waitlistFeedback.ts`) | Clicking a CTA does not open `dialog.journey-waitlist-dialog`; wrong state transition or focus target; missing/incorrect `#waitlist-feedback` or `[role="status"]` text; console errors | Exercises directly in Chromium via Playwright or `npm run dev` |
| `client_to_backend` | `POST /api/waitlist/join` (`{ email, marketing, turnstileToken }` → `202 { ok: true, status: "check_email" }`, `400`, `429`, `503`) and `POST /api/waitlist/confirm` (`{ token }` → `200`, `400`, `410`, `429`, `503`); same-origin `Origin` header enforced | HTTP `403 forbidden_origin`, `405`, `429 rate_limited`, `503 unavailable`, proxy connection refused, or `#waitlist-feedback` showing `"The waitlist isn't available right now. Please try again later."` | Start `npm run dev` (Vite proxies `/api/waitlist` to the local Wrangler Worker on `127.0.0.1`) or `npm run test:e2e` (port `4178`) |
| `app_to_third_party` | **Cloudflare Turnstile:** client script `https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit` (10s timeout `TURNSTILE_LOAD_TIMEOUT_MS`) and server `POST https://challenges.cloudflare.com/turnstile/v0/siteverify`; **Supabase:** PostgREST `/rest/v1/rpc/*`; **Resend:** `POST https://api.resend.com/emails` | Turnstile blocked/timeout renders error inside `.waitlist-errors` (`"Verification could not load from challenges.cloudflare.com..."`), displays `.waitlist-retry-button`, leaves submit button `aria-disabled="true"` with `#waitlist-submit-hint` pending; failed `siteverify` returns `400 { error: "verification_failed" }`; Supabase/Resend errors log `request_failed` / `email_failed` and return `503` or undo cooldown | **Supabase & Resend** are replaced locally by `dev/local-services.mjs` (in-memory PGlite + local `/emails` capture redirected by `dev/waitlist-worker.mjs`). **Turnstile:** in normal `npm run dev`, Cloudflare's public test keys still contact `challenges.cloudflare.com` (requires internet). In `npm run test:e2e` / `--test-verification`, `LOCAL_E2E=true` simulates `siteverify` in `dev/waitlist-worker.mjs` for the exact dummy token `XXXX.DUMMY.TOKEN.XXXX` and Playwright stubs the widget. Never bypass real production Turnstile. |
| `app_to_environment` | Frontend env `VITE_TURNSTILE_SITE_KEY`; Worker env `SITE_URL`, `SUPABASE_URL`, `LOCAL_SERVICES_ORIGIN`, `SUPABASE_SECRET_KEY`, `TURNSTILE_SECRET_KEY`, `RESEND_API_KEY`, `EMAIL_FROM`, `RATE_LIMIT_SALT`, `CONSENT_VERSION`, `LOCAL_E2E`; loopback binding `127.0.0.1` and outbound network access | Missing `VITE_TURNSTILE_SITE_KEY` renders `"Waitlist verification is not configured yet."` in `.waitlist-errors` and keeps submit `aria-disabled="true"`; missing Worker vars return `503 { error: "unavailable" }` (logs `config_invalid` with missing names); non-`127.0.0.1` hostname in `dev/waitlist-worker.mjs` returns `403 Local development only`; offline sandbox blocks `npm run dev`'s Turnstile requests | `scripts/dev-local.mjs` sets `VITE_TURNSTILE_SITE_KEY=1x00000000000000000000AA` and `TURNSTILE_SECRET_KEY=1x0000000000000000000000000000000AA` (Cloudflare public test keys), placeholder local DB/email keys, random `RATE_LIMIT_SALT`, and disables loading `.env`/`.dev.vars`. Use `--test-verification` (`LOCAL_E2E=true`) for offline runs. |

### Verification / Test-Mode Runbook
Verified against `LOCAL-DEVELOPMENT.md`, `package.json`, `scripts/dev-local.mjs`, `dev/waitlist-worker.mjs`, and `playwright.config.mjs`.

- **Interactive local stack (contacts Cloudflare test Turnstile; needs internet):**
  - Install: `npm ci`
  - Run: `npm run dev` (optional: `npm run dev -- --port 5175`)
  - Starts Vite (`127.0.0.1:5173`), local Wrangler Worker (`--local`, `CLOUDFLARE_LOAD_DEV_VARS_FROM_DOT_ENV=false`), and in-memory PGlite + local inbox (`127.0.0.1`).
  - Flow: submit at `/#waitlist` → inspect `/__local/mail` → follow confirmation link (`/#confirm=...`) → click **Confirm my email** → check `/__local/entries`.
  - Network note: `dev/waitlist-worker.mjs` blocks all outbound calls except `LOCAL_SERVICES_ORIGIN` (loopback) and `https://challenges.cloudflare.com/turnstile/v0/siteverify`.
  - Production note: when `SITE_URL` is non-loopback (`https://`), `services/waitlist/src/config.mjs` enforces both `enforceTurnstileHostname` and `enforceTurnstileAction` (`"signup"`).

- **Offline automated E2E suite (no external network or provider credentials needed):**
  - One-time browser install: `npx --no-install playwright install chromium`
  - Run: `npm run test:e2e`
  - `playwright.config.mjs` starts `npm run dev -- --port 4178 --strict-port --test-verification` (which sets `LOCAL_E2E=true` in the local Worker and enables `POST /__local/reset` and `POST /__local/expire` with header `x-oneup-local-test: fixture`).
  - `LOCAL_E2E=true` in `dev/waitlist-worker.mjs` intercepts only `https://challenges.cloudflare.com/turnstile/v0/siteverify` and approves only secret `1x0000000000000000000000000000000AA` with token `XXXX.DUMMY.TOKEN.XXXX`.
  - Runs serially (`workers: 1`) across `desktop` (`1440x1000`), `tablet` (`768x1024`), and `mobile` (`390x844`).

- **Frontend-only preview (no `/api/waitlist` backend):**
  - Command: `npm run dev:ui`
  - Note: without `VITE_TURNSTILE_SITE_KEY` or the Worker proxy, verification shows `"Waitlist verification is not configured yet."` and backend requests fail.

- **Security / anti-bypass rule:**
  - Never disable, stub out, or bypass real Cloudflare Turnstile verification in production or against live endpoints. Use Cloudflare's public test keys (`npm run dev` with internet) or the repo's explicit `--test-verification` / `LOCAL_E2E=true` local-only harness (`npm run test:e2e`).
