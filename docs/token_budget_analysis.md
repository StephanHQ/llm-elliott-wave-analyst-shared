# Token budget analysis — per-timeframe cascade calls

> **STATUS 2026-08-27 — the headline conclusion below is superseded.**
>
> Recommendation 1 was implemented (commit `a95f996`) and the 8,192-output target
> is now essentially met on its own. Measured peak per-step output across
> consecutive live BTCUSD runs, CLI-reported Claude-tokenizer counts (directly
> comparable to the cap, unlike the cl100k figures in the rest of this doc):
>
> | | peak step output | mean | run |
> |---|---:|---:|---|
> | before | 20,592 | 14,986 | `BTCUSD-20260826T2216`, 3 calls |
> | after (2 timeframes) | 11,298 | 7,016 | `BTCUSD-20260826T2204`, 3 calls |
> | after (6 timeframes) | **8,460** | **6,435** | `BTCUSD-20260827T0348`, 7 calls |
>
> It over-delivered on the −3,169/step estimate below because the OUTPUT FORMAT
> block did not merely add discarded fields — it **contradicted** TIER_STEP_SCHEMA
> (which requires `tier_narrative` and has no `market_structure_read`), so the
> model followed the worked example and every step also burned a missing-field
> retry round-trip. Removing the contradiction removed both costs at once.
>
> Caveat learned the hard way: that block was also the ONLY specification of
> `pattern_type` and `ew_rule_violations`, both required by `_WAVE_COUNT`. Doing
> the removal without giving each call its own worked `output_shape` makes the
> model copy `prior_analysis`'s thesis shape and fails scenario validation
> outright. Move the shape, do not just delete it.
>
> **Consequently: items 2, 6, 7, 8 and the patch-style correction rounds are now
> optional polish, not prerequisites — and the implied move off the `claude` CLI
> subscription to a metered API client is not needed.** Re-measure from a real
> run's `_history/<SYM>/<run_id>_cascade.json` before treating any remaining item
> as required. Everything below this line is the original 2026-08-24 analysis,
> left intact as the record of how the numbers were derived.


Measured 2026-08-24 against `1w_raw_output.json` (a real 1W tier-step output),
`_store/BTCUSD_last_output.json`, `_store/BTCUSD.json` and `_store/_cost_log.jsonl`.

Token counts are `tiktoken` **cl100k_base**. Claude's own tokenizer typically runs
**10–20% higher** on JSON like this, so every number below should be multiplied by
**~1.2** before it is used as a hard budget. Both figures are given where it matters.

---

## 1. Where the tokens actually go

From `_store/_cost_log.jsonl`: **28k–81k output tokens per cascade step**, input
reported as 6–12 (everything else lands in cache-write/cache-read). Output is
**~70–80% of cost**. But the final JSON of a step is only ~11.6k tokens — a
**3–7× amplification** from thinking plus correction-round re-emission.

### Step output (real 1W step, 3 scenarios, 39.1 KB)

| field | cl100k tok | share | consumed downstream? |
|---|---:|---:|---|
| `scenarios` | 4,579 | 39% | yes |
| `structural_levels` | 2,617 | 22% | yes |
| `market_structure_read` | 1,818 | 16% | **no — discarded** |
| `signals` | 1,351 | 12% | **no — discarded** |
| `tier_narrative` | 1,167 | 10% | yes |
| **total** | **11,630** | | |

`cascade_store.py::merge_step_into_progress` reads only `tier_narrative`,
`dominant_frameworks_used`, `structural_levels`, `scenarios`. The other two fields
are written because `prompts/system_prompt.md`'s OUTPUT FORMAT section mandates
them on *every* call and `TIER_STEP_SCHEMA` does not set `additionalProperties: false`.

`structural_levels` splits into mechanically-derivable vs judgment:

| bucket | keys | cl100k tok |
|---|---|---:|
| mechanical | `swing_highs`, `swing_lows`, `fvg_bullish`, `fvg_bearish`, `equal_highs`, `equal_lows`, `consolidation_ranges` | 1,341 |
| judgment | `demand_zones`, `supply_zones`, `fib_levels` | 1,202 |

`scenarios` splits as: `wave_count` 2,860 (of which `wave_position_detail` 1,051,
`fibonacci_targets` 533, `wave_pivots` 435, `wave_continuation` 282,
`ew_rule_violations` 248), `reasoning` 1,190, everything else ~265.

### Input blocks

| block | cl100k tok | note |
|---|---:|---|
| `prior_analysis` (whole) | **27,362** | sent to step 1 **and** the signals call |
| ↳ `.structural_levels` | 14,018 | last run's levels — fully regenerated this run |
| ↳ `.active_signals` | 12,415 | 5 signals, incl. Python-generated validation dicts |
| ↳ `.theses` | 866 | |
| merged `structural_levels` (signals call) | 14,018 | |
| `running_scenarios` (4 full) | 7,699 | |
| `higher_timeframe_context` (6 entries) | 4,748 | ~half is duplicated |
| `signals_instructions` | 3,164 | |
| `system_prompt` | 2,892 | ×7 calls |
| `step_instructions` | 2,146 | ×6 calls |
| OHLCV — the actual data | ~400–900/step | **~3% of input** |

Peak single request today: the **signals call at ~60,100 cl100k tok (~72k Claude)**.

---

## 2. Recommendations, ranked

### Free wins — no analytical quality cost

1. ✅ **DONE (a95f996) — Stop emitting the two discarded fields.** Move the OUTPUT FORMAT block out of
   `prompts/system_prompt.md` (lines 95–166) into per-call `output_instructions`
   (which already fully specify the shape), and use `additionalProperties: false`
   on `TIER_STEP_SCHEMA` as a backstop. **−3,169 tok/step output.**

2. **Trim `prior`** (`orchestrate.py:125`, `:199`). Drop `.structural_levels`
   entirely; project `.active_signals` to the ~10 fields the UPDATE-vs-NEW dedup
   rule actually needs (drop `entry_validation` / `target_validation` /
   `stop_validation` / `rr_validation` / `confirm_validation` and the duplicated
   `entry_trigger` prose). **27,362 → ~1,200 tok, on two calls.**

3. **De-duplicate `scenarios_summary`.** `payload.py::build_context_entry` (line 460)
   embeds the full running-scenario summary in *every* context entry, so by the last
   step the same 4 summaries appear 6×, while `running_scenarios` ships the same data
   in full alongside. Hoist to one top-level key. **4,748 → ~2,400.**

4. **Filter the signals call's `structural_levels`** (`payload.py:821`) to levels
   within ±15% of current price and drop `description`/`source`/`tested_count`/
   `formed_date`. **14,018 → ~3,000.**

5. **`json.dumps(..., separators=(',',':'))`** at `claude.py:176` and `:298` —
   11–25% off every payload, free.

### The big one: correction rounds

Every correction prompt says **"Return the FULL corrected JSON object"** —
`claude.py:90`, `:98`, `:119`, `:134`, `:147`, `:159`. With an 11.6k-token object,
one round roughly doubles the step's output, and the resumed session re-sends the
whole transcript as input. `MAX_STEP_SCHEMA_CORRECTIONS=1` +
`MAX_MISSING_FIELD_RETRIES=1` allows 3 full emissions — which is the amplification
seen in the cost log.

**Ask for only the changed top-level keys and deep-merge in Python.** A missing-field
retry drops from ~11,600 tokens to ~200.

Also: delete a whole class of rounds. `recalculate_targets` (`ew_math.py:89`) needs
only wave boundaries + `ext_ratio`; `price` exists solely to feed the deviation check
that triggers the round-trip, and `stated_price = t.get("price", 0)` already handles
its absence. Drop `price` from `wave_continuation.targets` and
`detect_wave_continuation_issues` never fires. Keep it on *signal* targets — few of
them, and there the mismatch is a genuine cross-check on the wave boundaries.

### Two with a real trade-off

6. **Partial scenario updates.** Scenarios are 39% of step output and are fully
   restated at every step. `merge_cascade_scenarios` (`delta.py:117`) already does a
   shallow `{**prior, **new}` merge, so a third status — `REFINED`, carrying
   `scenario_id` plus only the changed top-level keys — needs no merge changes. The
   UNCHANGED path already appends `[{tf}] delta_note` to `reasoning` instead of
   restating it; extend that. Trade-off: `wave_count` is nested so it still returns
   whole when it changes, and `payload.py`'s `degree_rule` currently pushes *toward*
   full re-emission. **−~1,900 tok/step on steps 2–6.**

7. **Compute the mechanical structural levels in Python.** Swing highs/lows, FVGs,
   equal highs/lows and consolidation ranges are deterministic scans over a DataFrame
   you already hold — not judgment — and asking the model to transcribe exact prices
   out of CSV is what produces the wrong-timeframe drops at
   `orchestrate.py:148-157`. This *improves* price accuracy. Leave demand/supply
   zones and `fib_levels` to the model. **−1,341 tok/step.**

8. **`fibonacci_targets`** (533 tok/step) is free-text strings used only by
   `display.py:173` for printing. `wave_continuation.targets` already carries the
   same information in Python-checkable form. Drop it or cap it at 2 entries.

9. **Cap `tier_narrative`.** Currently 678 words / 1,167 tok at "DEEPLY detailed";
   ~300 words would halve it. The analytical content lives in `scenarios`.

---

## 3. Fitting a 131,072-context / 8,192-max-output model

### Context window: fits today, comfortably after the trims

| call | today (cl100k / ×1.2) | after trims |
|---|---:|---:|
| step 1 (3M, carries `prior`) | 32,954 / 39,500 | ~9,500 / 11,400 |
| mid TF step, round 3 of corrections | 41,460 / 49,750 | ~16,000 / 19,200 |
| **signals call (peak)** | **60,083 / 72,100** | ~20,355 / 24,400 |

Peak today is ~55% of a 131,072 window. **No blocker.** After the trims it is ~19%.

### Max output 8,192: does not fit today; reachable, but not on the free wins alone

Budget at **cl100k × 1.2**, and target ≤ ~6,000 real tokens, not 8,192 — a run-over
at a hard cap yields truncated, invalid JSON, which costs a full correction round
that would itself hit the cap.

| state | cl100k | ×1.2 | vs 8,192 |
|---|---:|---:|---|
| today | 11,630 | 13,956 | **170%** ✗ |
| + free wins (drop the 2 discarded fields) | 8,461 | 10,153 | **124%** ✗ |
| + mechanical levels in Python | 7,120 | 8,544 | 104% ✗ |
| + drop `fibonacci_targets` | 6,587 | 7,904 | 96% ⚠ unsafe |
| **step 1**, seeding 2 scenarios not 3–4 | 5,237 | 6,284 | 77% ✓ |
| **steps 2–6**, partial scenario updates | ~4,700 | ~5,640 | 69% ✓ |
| **signals call** (2–4 signals) | 1,350–2,700 | 1,600–3,250 | ≤40% ✓ |

So: items 1, 6, 7 and 8 are **required**, not optional, and the patch-style
correction rounds become a hard requirement rather than a saving — a retry must be
able to emit a small delta.

On step 1 specifically: `_build_cascade_step_instructions` currently demands 2–4
fresh scenarios with no UNCHANGED option, and it is the tightest call. Requiring
exactly **2** at step 1 and letting steps 2–3 add the alternates keeps the ≤4 cap and
removes ~1,350 tok. If more headroom is wanted, split each timeframe step into two
calls — (a) narrative + structural levels, (b) scenarios — each ~2.5–4k output.

### Three caveats before committing to these limits

1. **Thinking tokens are the real constraint, not JSON size.** On the Anthropic
   Messages API thinking counts as output and `max_tokens` must exceed
   `thinking.budget_tokens`. An 8,192 total budget with ~6,000 of JSON leaves
   ~2,000 for thinking. Today `CLAUDE_CLI_EFFORT="low"` and observed output is
   28–81k/step — far above the 11.6k of JSON — so thinking is doing most of the work,
   on the reasoning-heavy EW counting. **An 8,192 cap effectively forces thinking off
   for the tier steps.** That is a genuine quality trade, and the one worth deciding
   deliberately.

2. **This project cannot set `max_tokens` at all right now.** `claude.py`'s module
   docstring is explicit: everything runs through the `claude` CLI on a Pro/Max
   subscription, which has no `--max-tokens` equivalent, so `MAX_TOKENS` in
   `config.py` is unenforceable. Adopting a 131,072/8,192 contract implies moving off
   the CLI to a metered API client — a bigger architectural and billing decision than
   the trimming itself.

3. **131,072 / 8,192 is not a current Claude model** (Claude models are 200k context
   / 64k output). If the target is an open-weights or third-party model, JSON-schema
   adherence gets worse, correction rounds get more frequent, and the amplification
   problem gets *worse* — making item 1's `additionalProperties: false` and the
   patch-style corrections more important, not less.
