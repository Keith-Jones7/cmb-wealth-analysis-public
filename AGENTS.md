# CMB Wealth Analysis (public toolkit) Agent Instructions

- This is a public, code-only repository. Never commit a local SQLite database,
  raw API responses, full reports, tokens, Hermes auth, personal runtime
  configuration, real holdings or absolute paths from one machine.
- [README.md](README.md) is the command entry; `src/cmb_wealth/` holds the
  source and `tests/` the tests. `launchagents/`, `hermes/` and
  `.agent-ops/manifest.yaml` are templates for a user's own machine. Do not
  install or load them unless the user asks for deployment.
- `public_buyable_estimate` is an estimate from public fields, not proof that a
  product can be bought; keep that distinction in code and docs.
- Keep the optimizer's constraints explicit and tested; do not silently relax
  liquidity, risk, product-count or per-product limits.

## Verification

```bash
uv venv --python python3.11 .venv
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m pytest
```

Run a live fetch only when the change needs it, and keep its output untracked.
