# Product definition

This page says what we are building and why. The product owner wrote it on 30 December 2026. It wins over every other page in this repository. Where the code does something else, the code is what has to change. See [known gaps](fidelity-check.md#known-gaps).

## 1. Product purpose and customer

We are building an automated **environment reproduction, validation, and root-cause analysis harness** for engineering teams.

- **Primary user:** Software engineers and technical leads validating changes, debugging regressions, and reviewing live product behavior across isolated environments.
- **Core job-to-be-done:** Spin up faithful, containerized reproductions of a codebase on demand, optionally compare behavior across Git branches, and produce actionable root-cause reports when issues occur.

## 2. Core invariant: production fidelity first

Containerized reproductions **must represent the end product exactly as it behaves in production**.

- **Allowed:** Structurally decomposing containers, services, or networking layers for scaling, reliability, and security.
- **Forbidden:** Stripping away runtime capabilities, external dependencies, or behaviors that alter how the end product renders or functions.
- **Trade-off resolution rule (fidelity over generic sandboxing):** Never apply blanket restrictions (such as disabling container internet access, blocking CDNs/APIs, or stubbing live integrations) merely to satisfy generic evaluation-sandbox defaults. If the target application requires external network access to build, fetch assets, or run faithfully, preserve controlled connectivity (e.g., explicit network profiles, proxy, or egress allowlisting) and document the security boundary rather than breaking product behavior.

## 3. Scope and architectural phasing

Design clean interfaces for Phase 2, but **implement only Phase 1**. Do not over-engineer speculative infrastructure.

- **Phase 1, current MVP (build now):**
  - Target: A single landing page codebase.
  - Goal: Reliable, one-command containerized reproduction that mirrors the live site as-is, plus structured issue reporting.
- **Phase 2, future expansion (design seams only):**
  - Multi-codebase support across heterogeneous stacks.
  - On-demand, plug-and-play per-customer knowledge bases (injected as external context/config modules, never hardcoded into the core harness runner).

## 4. Modular capabilities

Keep the core reproduction runner decoupled from optional capabilities:

1. **Core runner (required):** Builds and runs the target codebase inside Docker with full runtime loyalty.
2. **Multi-branch comparator (optional plug-in module):**
   - Must attach seamlessly without modifying core runner logic.
   - Spins up 2 or more Git branches concurrently (or in isolated ports/namespaces) to validate visual, functional, or behavioral diffs between changes.
3. **Diagnostic and regression reporter (required):** Whenever a failure, regression, or validation discrepancy is detected, emit a structured report containing:
   - **Symptom / impact:** What broke from the end-user perspective.
   - **Root cause (RCA):** The underlying technical reason the failure occurred.
   - **Introduced at:** The commit SHA, branch, or PR where the issue originated (e.g., via git history/bisect) and timestamp.
   - **Resolution / fix:** Exact code or configuration change that resolved it.
   - **Systemic learning:** How to prevent recurrence or feed back into the customer knowledge base.

## 5. Agent pre-flight protocol

This is mandatory before planning or coding. Before proposing a Docker architecture, containerization plan, or code change, you MUST output a brief [Fidelity & Boundary Check](fidelity-check.md):

1. **Runtime dependencies:** List every external dependency the target app needs (internet access, CDNs, third-party APIs, env vars, build-time vs. run-time network needs).
2. **Loyalty verification:** Confirm that your container plan preserves 100% of end-product behavior, and explicitly flag any security or isolation constraint that could degrade fidelity so the user can approve the trade-off.
3. **Modularity check:** Confirm that Phase 1 remains minimal while leaving clean configuration seams for Phase 2 (customer KBs) and the optional branch-comparison module.
