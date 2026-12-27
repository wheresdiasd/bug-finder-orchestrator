---
name: verify-model-presets
description: Verify model preset hygiene, provider table consistency, config/models.env alignment, and .env.example sync.
---

# Verify Model Presets

Run the stdlib-only verification script from the repo root (or pass `--repo-root`):

```bash
python3 .agents/skills/verify-model-presets/scripts/verify_model_presets.py --repo-root .
```

Pass `--json` for machine-readable output:

```bash
python3 .agents/skills/verify-model-presets/scripts/verify_model_presets.py --repo-root . --json
```

## Checks

1. `retired_presets`: Fails if `src/orchestrator/models.py` contains any retired ID (`moonshot-v1-8k`, `moonshot-v1-32k`, `llama-3.3-70b-versatile`, `gpt-4.1`, `claude-haiku-4-5`, `claude-sonnet-4-6`). Reports line numbers and matched IDs.
2. `docstring_table_consistency`: Fails if the provider table in `src/orchestrator/models.py`'s module docstring marks `Default dep?` as `yes` on a row whose `Install command` contains `uv sync --extra`, or if the table cannot be parsed.
3. `config_models_env_alignment`: Fails if any non-comment, non-disabled (`none`, `off`, `false`, `disabled`, `0`) `KEY=provider:model` entry in `config/models.env` uses a retired ID or is missing as an exact `provider:model` preset in `src/orchestrator/models.py`.
4. `env_example_sync`: Fails if `.env.example` references `MODAL_TOKEN_`, omits `PLAYWRIGHT_SANDBOX_IMAGE` or `PLAYWRIGHT_DOCKER_NETWORK` (commented or uncommented), or omits `config/models.env`.

## Interpreting results

- Exit `0`: Every check passed (`[PASS]`, JSON `"ok": true`).
- Exit `1`: One or more checks failed (`[FAIL]`, JSON `"ok": false`). Fix every listed finding and rerun until exit `0`.
