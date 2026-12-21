# Claude CLI auth for production (no API key)

This project calls Claude exclusively through the `claude` CLI on a Pro/Max
subscription — never `ANTHROPIC_API_KEY` / the pay-per-token API. See
`src/engine/cli_client.py` for the invocation layer.

## Setup (once, on a machine with a browser)

```bash
claude setup-token
```

This prints a long-lived (~1 year) OAuth token tied to your subscription.
Copy it into the production environment (e.g. Docker secret / env var):

```bash
export CLAUDE_CODE_OAUTH_TOKEN="<token>"
```

The Docker image needs the `claude` binary installed and this env var set —
no interactive login happens at container start or runtime.

## Known limitations of this approach

- **Token expiry**: the token expires after ~1 year with no auto-refresh.
  Re-run `claude setup-token` and rotate the deployed value before then.
- **Shared, capped usage** — Pro/Max plans have a rolling 5-hour message cap
  (shared across claude.ai, Desktop, and this CLI), not pay-per-token billing.
  At this project's default cadence (`WATCH_INTERVAL_SECONDS`, all configured
  `SYMBOLS`), total calls can exceed the cap — this was a known, accepted
  tradeoff when choosing CLI-only over the API (see `cli_client.py`'s
  rate-limit-aware backoff, `CLI_RATE_LIMIT_BACKOFF_MULTIPLIER` in `config.py`).
  If runs start silently failing/backing off often, either reduce
  `WATCH_INTERVAL_SECONDS` / symbol count, or reconsider an API key for the
  automated loop specifically.
- **No `--max-tokens` control** — the CLI has no equivalent flag, so
  `MAX_TOKENS` / `DELTA_MAX_TOKENS` in `config.py` are not enforceable here.
- **`--effort low` is hardcoded** in `cli_client.py` (`CLAUDE_CLI_EFFORT`) —
  do not rely on the ambient `CLAUDE_EFFORT` env var in the deploy environment;
  higher effort levels measured ~3x more tokens and ~2.5x longer wall time
  for equivalent output in testing.
