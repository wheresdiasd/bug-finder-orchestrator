# Feature Map

Copy this template into your repository at one of the auto-discovered locations (in priority order):

1. `feature_map.md` (repository root)
2. `docs/feature_map.md`
3. `.bug-finder/feature_map.md`
4. `<subdir>/feature_map.md` (shallow search up to depth 3 relative to repository root; skips `.git`, `node_modules`, `dist`, `build`, `.venv`, `__pycache__`)

> Keep this map grounded in actual source files, selectors, routes, and boundaries. Do not include secrets, real API keys, or private credentials.

---

## Feature: `<Feature Name>`

### Purpose
`<One or two sentences describing what the user accomplishes with this feature and its expected success state.>`

### Routes & Entry URLs
- `<e.g., / — main page>`
- `<e.g., /#section — opens or scrolls to the feature section/dialog>`
- `<e.g., /path — dedicated page or callback route>`

### UI Entry Points & Stable Selectors
Prefer accessible locators (`role`, `label`, `test_id`), with a unique CSS selector as fallback.

| Entry Point | Action / Behavior | Preferred Locator (`role` / `label` / `test_id`) | CSS Fallback | Source File |
| --- | --- | --- | --- | --- |
| `<Primary CTA button>` | `<Opens dialog / navigates>` | `get_by_role("button", name="<Label>")` | `<.unique-cta>` | `<src/components/Header.tsx>` |
| `<Secondary trigger>` | `<Opens dialog / section>` | `get_by_role("button", name="<Label>")` | `<#trigger-id>` | `<src/App.tsx>` |
| `<Dialog / container>` | `<Modal or section landmark>` | `get_by_role("dialog", name="<Title>")` | `<dialog.feature-dialog>` | `<src/components/FeatureDialog.tsx>` |

### Form Fields & Interactive Controls
Include disabled / `aria-disabled` controls, hint elements, live status regions, alerts, and recovery controls.

| Control / Region | Type / State Behavior | Preferred Locator (`role` / `label` / `test_id`) | CSS Fallback | Notes |
| --- | --- | --- | --- | --- |
| `<Field label>` | `<email / text / required / readOnly while busy>` | `get_by_label("<Label>")` | `<#field-id>` | `<Validation / maxLength / aria-invalid>` |
| `<Optional toggle>` | `<checkbox / switch>` | `get_by_role("checkbox", name="<Label>")` | `<.feature-toggle input>` | `<Optional vs required>` |
| `<Submit button>` | `<button, uses disabled or aria-disabled>` | `get_by_role("button", name="<Submit>")` | `<.feature-submit>` | `<When unavailable and aria-describedby target>` |
| `<Hint region>` | `<aria-live="polite">` | `locator("#feature-hint")` | `<#feature-hint>` | `<Guidance shown while pending or retrying>` |
| `<Error / alert region>` | `<role="alert">` | `get_by_role("alert")` | `<.feature-errors>` | `<Inline validation or provider errors>` |
| `<Status region>` | `<role="status", aria-live="polite">` | `get_by_role("status")` | `<#feature-status>` | `<Success or state-change announcement>` |
| `<Retry / recovery control>` | `<Shown on failure/timeout>` | `get_by_role("button", name="<Retry>")` | `<.feature-retry>` | `<Resets failed client check>` |

### Backing Source Files
List executable source files only (do NOT list READMEs or general prose docs as backing code).

- **Entry triggers:** `<src/components/Header.tsx>`, `<src/App.tsx>`
- **Feature state & UI:** `<src/components/FeatureDialog.tsx>`, `<src/components/FeatureForm.tsx>`
- **Client helpers & feedback mapping:** `<src/lib/featureFeedback.ts>`
- **Backend / API handlers:** `<api/feature/handler.ts>` (or `<server/routes/feature.py>`)
- **Database / schema / migrations:** `<db/migrations/0001_feature.sql>`

### Application Boundaries Crossed
Document all four boundary types so investigation and reproduction scripts know where execution can stop and how each boundary behaves in test mode.

| Boundary Type | Component / Endpoint | Observable Blocking Signal | How to Run in Test Mode |
| --- | --- | --- | --- |
| `ui_to_client` | `<Dialog open, form state transitions, feedback mapper>` | `<Trigger click does nothing, wrong state transition, uncaught console error>` | `<Runs directly in browser; verify via Playwright interactions>` |
| `client_to_backend` | `<POST /api/feature/submit, GET /api/feature/status>` | `<HTTP 4xx/5xx, CORS/origin rejection, network error, missing local proxy>` | `<Start local API/worker server or test harness with seeded state>` |
| `app_to_third_party` | `<External verification widget, payment SDK, email API, hosted DB>` | `<Script blocked/timeout, widget error state, submit remains aria-disabled, 503 provider error>` | `<Use official provider sandbox/test keys or explicit app-supported local simulation; never bypass real security checks>` |
| `app_to_environment` | `<Required env vars, feature flags, loopback ports, outbound network policy>` | `<Config error banner, "not configured" message, HTTP 503 missing config, connection refused>` | `<Set documented test env vars (no real secrets); document whether internet access or loopback-only is required>` |

### Verification / Test-Mode Runbook
Document how to start the app, what test environment variables or flags exist, and whether external network access is needed. Never put real secrets here.

- **Local interactive dev:**
  - Command: `<npm run dev>`
  - URL: `<http://127.0.0.1:5173>`
  - Env vars / flags: `<PUBLIC_TEST_FLAG=true>` (use placeholders/public test keys only)
  - Sandbox / network notes: `<State whether loopback-only or requires outbound internet>`
- **Automated / offline test mode:**
  - Command: `<npm run test:e2e>`
  - Local inspection endpoints (if any): `<GET /__local/state>`
  - Reset / fixture notes: `<How state resets between runs>`
- **Security & sandbox constraints:**
  - `<Note any external bot-protection, auth, or payment boundaries that must use official test keys or documented simulation flags rather than being bypassed.>`
