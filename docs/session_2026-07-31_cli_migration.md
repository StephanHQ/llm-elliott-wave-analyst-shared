# Session notes — CLI-only migration + schema validation + period caching (2026-07-31)

Context for continuing this work in a new chat. Everything below reflects
uncommitted changes in the working tree as of this session.

## What changed and why

**Goal 1 — never call the Anthropic API/SDK, only the `claude` CLI subscription.**
Confirmed via testing that `CLAUDE_CODE_OAUTH_TOKEN` + `claude setup-token` is the
supported headless-auth path for Docker (see `docs/claude_cli_auth.md`), but
subscription plans have a shared, rolling usage cap (not pay-per-token) — at this
project's cadence (`WATCH_INTERVAL_SECONDS=300`, 9 symbols) the math can exceed
even a Max-plan cap. **User explicitly chose to proceed CLI-only anyway, accepting
the rate-limit risk**, rather than use an API key for the automated loop.

**Goal 2 — deterministic JSON Schema validation + bounded correction loop**, so
malformed/mistyped LLM output gets caught and auto-corrected (up to
`MAX_SCHEMA_CORRECTIONS`, currently 2) instead of silently shipping bad data.

**Goal 3 — calendar-period-based caching** so e.g. a monthly timeframe isn't
re-analyzed until a new month actually starts (the old data-hash cache doesn't
achieve this — the forming candle's OHLC changes almost every fetch).

## Files changed

- `src/engine/cli_client.py` (**new**) — the only place that shells out to
  `claude -p`. Retry/backoff, rate-limit-aware backoff (8x multiplier), defensive
  detection of a real truncated-capture bug (see below), `cli_resume()` for
  correction rounds via `--resume <session_id>`.
- `src/engine/schema.py` (**new**) — `FULL_OUTPUT_SCHEMA` / `DELTA_OUTPUT_SCHEMA`,
  built from `prompts/system_prompt.md`'s actual OUTPUT FORMAT section (the real
  contract) + `payload.py`'s EW `entry_trigger` override — not guessed.
- `src/engine/period_cache.py` (**new**) — `period_key()` / `live_period_key()` /
  `snapshot_period_key()`. Unit-tested directly.
- `src/engine/claude.py` — rewritten `call_claude()`: CLI-based, schema-validates
  after every call, corrects via `--resume` up to 2x, aggregates cost across rounds.
- `src/engine/payload.py` — `build_payload()` now gates cacheable timeframes on
  `period_key` (not `data_hash`); returns an extra `tf_period_keys` dict (6-tuple
  now, was 5).
- `src/engine/store.py` — `save_run()` persists `period_key` per timeframe.
- `src/confirm.py`, `historical_analysis.py`, `test_signals.py` — all migrated
  off the SDK to `cli_complete()`.
- `historical_analysis.py` — also got a **sweep-scoped** period cache (plain
  dict, created per `run_date_range()` call, never touches live `_store/`) so
  dense backtest sweeps don't redundantly re-derive unchanged periods. Verified
  this file never called the shared `build_payload()` at all — it has its own
  payload-building code, so it was already isolated from the live cache by
  construction; no bypass flag was needed.
- `main.py`, `scheduler.py` — updated for the new `build_payload()`/`save_run()`
  signatures (scheduler.py was a second call site, easy to miss).
- `src/config.py` — `MODEL = None`, `SONNET_CONFIRM_MODEL = None` (don't pass
  `--model` at all, let the CLI use its own default — currently Sonnet 5).
  `HAIKU_MODEL = "haiku"` (alias, since Haiku is a deliberately distinct cheap
  tier and DOES need to be requested explicitly). Also added `CLAUDE_CLI_EFFORT`,
  `CLI_*` retry/timeout constants, `PRICE_CACHE_WRITE`/`PRICE_CACHE_READ`.
- `src/validate_env.py` — no longer requires `ANTHROPIC_API_KEY` (was a leftover
  that would have hard-failed every run in this new architecture). Now checks
  `claude` is on PATH instead.
- `requirements.txt` — removed `anthropic` entirely (zero SDK references remain
  anywhere in the codebase — verified by grep).
- `docs/claude_cli_auth.md` (**new**) — `claude setup-token` setup + the three
  accepted tradeoffs (rate limits, no `--max-tokens` control, hardcoded low effort).

## Real bugs found and fixed this session (not hypothetical)

1. **`--model claude-sonnet-4-20250514` is rejected by the CLI** ("may not exist
   or you may not have access to it") — that's an API-era dated snapshot string;
   the CLI only recognizes aliases (`sonnet`, `opus`, `haiku`) or its own current
   full names. Fixed by using `None` (omit `--model`) / `"haiku"`.
2. **A real, recurring CLI capture-truncation bug**: a "successful" response
   whose `result` field is missing its beginning (`structural_levels` etc. absent
   entirely) even though `is_error: false`. Confirmed live, twice, including
   during the real BTCUSD monthly-only test run in this session. The schema
   validation + correction loop catches this automatically (it shows up as
   `'structural_levels' is a required property` and triggers a correction round)
   — this is now a proven, working defense, not theoretical.
3. **`ANTHROPIC_API_KEY` was still hard-required** by `validate_env.py`, which
   would have hard-failed every single run given this architecture never sets
   that variable. Found only because we tried to actually run `main.py run
   BTCUSD` for real.

## What's verified vs. not

**Verified live, this session:**
- Full `call_claude()` pipeline end-to-end for BTCUSD monthly-only (1 timeframe):
  17.3 min, $1.24, 2 correction rounds fired and both worked correctly, final
  output passed schema validation and the existing R:R/entry-zone business
  logic (which itself caught and auto-corrected a real stated-vs-actual R:R
  mismatch).
- `build_payload()`'s period-gate skip/no-skip branches (synthetic data, mocked
  `now`, scratch store dir — not live).
- All modified files import/compile cleanly.

**Not yet verified:**
- A real **multi-timeframe** run through `main.py run` end-to-end (in progress
  as of this writing — see below).
- Real Docker deployment / `claude setup-token` auth in a container.
- The sweep-scoped backtest cache against a real multi-month date range (only
  unit/integration tested with synthetic data).
- Real rate-limit behavior under actual sustained load.

## The run in progress / how to continue

Command used for a real, full multi-timeframe BTCUSD run via the actual
production entry point (not a throwaway test script):

```bash
cd /Users/alisa/Documents/GitHub/LLM_Stock_Analyst
python main.py run BTCUSD --profile swing
```

This uses `DEFAULT_PROFILE`-equivalent `"swing"` (6 timeframes: `30m 4H 1D 1W 1M
3M`), goes through `cmd_run` → `run_analysis()` → `build_payload()` →
`call_claude()` (real CLI subscription calls) → `post_process_signals()` →
`save_run()`. Given the monthly-only test alone took 17 min with 2 correction
rounds, expect this to take meaningfully longer — check on it, don't assume it's
stuck.

**In this sandboxed session** it was launched in the background from a scratch
venv at:
`/private/tmp/claude-501/.../scratchpad/venv/bin/python main.py run BTCUSD --profile swing`
with output logged to
`/private/tmp/claude-501/.../scratchpad/btc_full_run.log`
— that venv/log path is session-specific and won't exist in a new chat. **In a
real environment** (or a fresh Claude Code session with normal Python deps
installed), just run the plain command above from the repo root.

To check results afterward:
- `_store/BTCUSD.json` — theses + active signals
- `_store/BTCUSD_last_output.json` — full last output
- `_store/BTCUSD_tf_cache.json` — per-timeframe cache, now including `period_key`
- Console output shows tokens/cost/correction-round messages directly

## Real BTCUSD swing run — completed, and one real bug found + fixed

`python main.py run BTCUSD --profile swing` completed successfully: 798s
(13.3 min), $0.85, **no schema correction rounds needed** (clean on first
attempt — the truncation bug did not recur this time). 3 scenarios (55/30/15%,
sum to 100%), 2 signals.

**Bug found and fixed in `src/engine/validation.py`**: the R:R hard-reject
check (`blended_rr < RR_REJECT_BELOW AND best_rr < RR_REJECT_BELOW` →
`signal_type = "NO_TRADE"`) only ran on the *first* validation pass. The
*second* pass — which re-validates R:R after `post_process_all_ew_signals()`
recalculates entry/stop/target prices from wave boundaries — only logged the
recalculated numbers without re-applying the reject logic. Result: the real
BTCUSD intraday SHORT signal had a target above entry (backwards for a short)
and R:R of 0.24/0.46 after EW math correction, both far below the 1.5 reject
floor, yet still shipped as `"NEW"` (actionable) instead of `NO_TRADE`. Fixed
by mirroring the same hard-reject handling in the post-correction pass.
Verified directly against the real saved output — now correctly downgrades to
`NO_TRADE` with a clear rejection note. **This is a live signal-safety bug,
not hypothetical — worth treating as the most important finding this session.**

## Second bug found (NOT yet fixed): wave-boundary mislabeling corrupts fib entry recalculation

On the real BTCUSD swing LONG signal: Claude's narrative text correctly said
"buying 38.2%-61.8% retrace of Minor W1 (57,747→66,910) at 63,410-61,247" —
manually computing that range's 38.2%/61.8% gives exactly 63,410/61,247. But
the *structured* `active_wave_start_price`/`active_wave_end_price` fields it
filled in (66,910.06 / 63,765.72, labeled "Minor Wave 2 ... in progress") point
at Wave 2 itself (the still-forming retracement) instead of Wave 1 (the
completed impulse actually being retraced). `src/ew_math.py`'s
`recalculate_entry_levels()` (~line 76) blindly recalculates every entry price
from whatever wave-boundary fields it's given via
`recalculate_fib_price(wave_start, wave_end, fib_ratio, direction)` (~line 40)
— there is **no check that the boundaries correspond to the correct wave**,
only a check (`deviation_pct > 0.3`, ~line 160) that logs a "correction" when
Claude's stated price differs from the recalculation. That check assumes the
recalculation is always right and the stated price is what needs fixing — but
here the opposite was true: Claude's stated price (63,410) was right, and the
mislabeled boundaries produced a wrong "corrected" price (64,966.86), silently
overriding the right answer. Deviation was ~2.4%, way past the 0.3% threshold,
with zero warning that the boundaries themselves might be the problem.

**To fix**: either (a) tighten the prompt instructions for `ew_count_fib_retrace`
so `active_wave_start_price`/`active_wave_end_price` unambiguously mean "the
wave being retraced" not "the wave currently active," with an example matching
this exact confusion, and/or (b) add a sanity check in `ew_math.py` — e.g. if
`abs(wave_end - current_price)` is very small (the "wave end" is suspiciously
close to today's live price, suggesting it's actually the in-progress wave,
not a completed one), flag it rather than silently trusting it. Consider
whether this same failure mode could affect `active_wave_label`-adjacent logic
elsewhere in `ew_math.py` (e.g. invalidation-rule direction checks) — not
audited yet.

**Separately worth asking**: the user wants to know if a "wick into a zone,
then confirm with a reversal candle/close back through it" entry style could
be added as a new EW entry model — currently only `ew_count_fib_retrace`
(blind limit orders, no confirmation) and `ew_count_break_confirm` (breakout
confirmation, not rejection-wick confirmation) exist. This is a feature
request, not a bug — no code exists for it yet.

## Third fix candidate (NOT yet fixed): targets are never deterministically recalculated

Confirmed by reading `src/ew_math.py` end to end: entry levels and stop_loss
are both Python-deterministic (`recalculate_fib_price()` for entries,
`calculate_stop_from_invalidation()` for the stop — both override the LLM's
stated price if it deviates beyond a small tolerance). **Targets are not** —
`post_process_ew_signal()`'s step 4 only runs `validate_targets_direction()`,
a directional sanity check (is the target on the correct side of entry?). It
flags bad targets (`❌ EW target error: ...`) but never fixes them. There is
already a `recalculate_extension_price()` function defined (~line 59, mirrors
`recalculate_fib_price()`'s formula but projects extensions past `wave_end`
in the wave's direction) — **but it is dead code, never called anywhere in
the file** (confirmed via grep — only its own `def` line matches).

This is exactly what produced the BTCUSD intraday SHORT bug: the broken
target (63,875, above entry for a short) was caught by the directional check
but never corrected, fed straight into a terrible R:R, and only got stopped
downstream by the separate R:R hard-reject fix. If targets went through the
same deterministic recalculation as entries/stops, this specific failure
mode would likely be prevented at the source instead of caught after the fact.

**To fix**: wire `recalculate_extension_price()` into `post_process_ew_signal()`
similarly to how entry_levels/stop_loss already work — likely needs each
target to carry (or be assigned) an extension ratio (e.g. 1.0×, 1.618×, 2.618×
of the active wave) the same way entry_levels carry a `fib_ratio`, so Python
can recompute the price the same deterministic way. Needs design work: unlike
entry_levels, the payload/schema doesn't currently ask the LLM for an explicit
ratio per target — that'd need to be added to `payload.py`'s entry_trigger
schema/instructions first, or the ratio inferred from the stated target price
retroactively (weaker, since that's exactly the kind of "trust the LLM's
number" approach we're trying to move away from).

## Open items worth raising in the next session

- Confirm the multi-timeframe run above actually completed and look at the
  real output quality (same kind of review done for the monthly-only BTC run
  and the earlier real SPX run).
- Consider whether the recurring CLI truncation bug needs a report to
  Anthropic/upstream, since it's been reproduced multiple times.
- Real Docker `claude setup-token` auth has not been attempted, only researched.
- Rate-limit backoff (`CLI_RATE_LIMIT_BACKOFF_MULTIPLIER`) is untested against a
  real rate-limit event — only designed from documented behavior.
