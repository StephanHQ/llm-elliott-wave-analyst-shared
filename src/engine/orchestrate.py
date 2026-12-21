"""
src/engine/orchestrate.py — Cascading top-down timeframe analysis orchestration

Runs one Claude call per timeframe, highest timeframe first (e.g. for "swing":
3M, 1M, 1W, 1D, 4H, 30m), each step receiving a condensed summary of every
higher timeframe already analyzed this run as context (see
payload.py::build_context_entry), followed by one dedicated call that turns
the completed analysis into trade signals (see payload.py::build_signals_payload)
— splitting signal generation out from the lowest-timeframe step keeps any
single call from having to both digest the full accumulated context AND write
detailed signals at once, which was the heaviest, most timeout-prone call in
the cascade. Results are persisted incrementally (see cascade_store.py) after
every step, so a run's progress is queryable mid-flight ("3M and 1M are done,
it's now on 1D") and a partial/failed run leaves usable state instead of
nothing.

The final assembled output is shaped exactly like FULL_OUTPUT_SCHEMA, so every
existing downstream consumer (save_run, telegram, display, confirm, ew_math,
validation) needs zero changes — this module changes HOW the output gets
built, not its final shape.

This is the single implementation main.py's and scheduler.py's run_analysis()
both delegate to (they used to be structurally-identical hand-copies of the
same single-call flow).
"""

import gc
from datetime import datetime, timezone

from ..config import PROFILES, DEFAULT_PROFILE, resolve_symbol, TF_TIER, HISTORY_DIR
from ..data import (
    fetch_all, get_current_price, fetch_sentiment,
    fetch_crypto_derivatives, fetch_index_extras, fetch_commodity_extras,
)
from ..health import update_health
from .store import load_prior, save_run, load_last_output, load_tf_cache
from .period_cache import live_period_key
from .history import save_history
from . import call_records
from .delta import detect_run_mode, merge_delta_output, merge_cascade_scenarios
from .payload import build_cascade_step_payload, build_context_entry, build_signals_payload
from .claude import call_claude, call_claude_tier_step, validate_output_schema
from .validation import post_process_signals
from .schema import SIGNALS_ONLY_SCHEMA
from .display import display
from .telegram import generate_telegram_message
from .cascade_store import (
    init_cascade_progress, merge_step_into_progress, apply_signals_step,
    persist_cascade_progress, mark_cascade_failed, assemble_final_output,
    clear_cascade_progress, record_chart_pivots, load_resumable_progress,
    archive_cascade_progress,
)
from .charts import (
    generate_cascade_charts, generate_per_scenario_charts, generate_per_degree_charts,
    export_wave_count_tree, relabel_scenario_label, load_chart_pivots_from_wave_count_tree,
)
from .interactive import generate_interactive_chart

_TF_FILTER_EXEMPT_KEYS = {"fib_levels"}   # derived cross-wave calculations, not
                                           # "formed on TF X" zones — see payload.py's
                                           # "confirmation-TF impulse" fib_levels guidance


def run_cascade_steps(
    symbol: str, asset_info: dict, steps: list, frames: dict, price: float,
    sentiment: dict, prior: dict | None, run_mode: str, chart_style: str,
    trigger: str, profile_name: str, tf_cache: dict, period_key_fn,
    progress: dict, on_step_complete=None, with_signals: bool = True,
) -> tuple[dict, float, dict, dict]:
    """
    Shared cascade loop, highest TF -> lowest TF: build each step's payload,
    call call_claude_tier_step for EVERY timeframe (narrative + this step's
    own structural levels + scenario refinements — the same schema for every
    step, including the lowest one now; no more special-cased final-step
    schema), filter structural_levels to this step's own timeframe
    (fib_levels exempt), merge scenarios, build the condensed context handed
    to the next step, and merge the step's output into `progress` (mutated
    in place via cascade_store.py's pure merge_step_into_progress() — no
    disk I/O here).

    Once every timeframe is done, makes ONE more dedicated call — given the
    now-complete analysis from every step — to generate signals and
    cross_tf_coherence (see payload.py::build_signals_payload). This is
    split out from the lowest-timeframe step deliberately: a single call
    that both digests the full accumulated cross-timeframe context AND
    writes out detailed signals was the heaviest call in the whole cascade
    and the one most likely to run long enough to hit the CLI's per-call
    timeout; splitting it gives each individual call meaningfully more
    headroom under that ceiling without changing the total work done.

    `progress` is owned by the CALLER (from init_cascade_progress()), not
    created here — so if this raises partway through, the caller's own
    try/except still sees exactly how far the cascade got, same as before
    this loop was factored out of run_analysis_cascade().

    tf_cache/period_key_fn let the per-step cache source be swapped (live:
    load_tf_cache()/live_period_key(); backtest: sweep_cache/
    snapshot_period_key()). on_step_complete(progress), if given, runs after
    every step (including the trailing signals step) — the live cascade
    persists progress to disk here; the backtest cascade passes None and
    accumulates purely in memory (per-date atomicity is enough for a batch
    sweep, matching the original design).

    Returns (progress, total_cost, tf_hashes, tf_period_keys). The caller
    still does its own assemble_final_output(progress) + validate_output_
    schema() + post_process_signals() on the result — this function only
    covers the per-step loop plus the trailing signals call, not final
    assembly/persistence.
    """
    context_so_far: list[dict] = []
    running_scenarios: list[dict] = []
    tf_hashes: dict[str, str] = {}
    tf_period_keys: dict[str, str] = {}
    total_cost = 0.0
    total_phases = len(steps) + 1   # + the trailing signals-only call

    for i, (tf, period, interval, resample_rule, text_rows, cacheable) in enumerate(steps):
        is_first = (i == 0)
        is_final = (i == len(steps) - 1)   # lowest timeframe — no longer schema-special, still labeled
        tier = TF_TIER.get(tf, "mid")

        print(f"\n📡 Step {i + 1}/{total_phases} — {tf} ({tier} tier)"
              f"{'  [lowest]' if is_final else ''}...")

        payload, data_hash, period_key, is_cached = build_cascade_step_payload(
            symbol, asset_info, tf, tier, frames[tf], price, sentiment,
            prior if is_first else None,   # prior only needed on the first step now (thesis
                                            # accountability) — the last TF step no longer
                                            # generates signals, so it no longer needs prior
                                            # for UPDATE-vs-NEW dedup (the signals step does)
            context_so_far, running_scenarios, chart_style, profile_name,
            is_first, is_final, i, len(steps), trigger, run_mode,
            text_rows, cacheable, tf_cache=tf_cache, period_key_fn=period_key_fn,
        )

        step_output, cost = call_claude_tier_step(
            payload, symbol, profile_name, tf, is_first, is_cached, running_scenarios,
        )
        total_cost += cost

        # structural_levels should only be THIS step's own timeframe's
        # contribution — not declaratively enforceable in JSON Schema
        # (a zone's "timeframe" field is a free string), so filter here
        # rather than reject via a correction round (too strict for
        # something this cosmetic). fib_levels are exempt: they're derived
        # calculations between two wave-boundary points, not zones that
        # "formed on" a timeframe — legitimately computed off a different
        # (often lower) timeframe's impulse than this step's own candles,
        # and never asked to carry a timeframe tag in the first place.
        sl = step_output.get("structural_levels", {})
        for k, items in list(sl.items()):
            if k in _TF_FILTER_EXEMPT_KEYS:
                continue
            kept = [it for it in items if it.get("timeframe") == tf]
            if len(kept) != len(items):
                print(f"  ⚠ Dropped {len(items) - len(kept)} {k} level(s) tagged with a "
                      f"different timeframe than this step ({tf})")
            sl[k] = kept

        running_scenarios = merge_cascade_scenarios(
            running_scenarios, step_output.get("scenarios", []), tf)
        context_entry = build_context_entry(tf, step_output, running_scenarios)
        context_so_far.append(context_entry)
        tf_hashes[tf] = data_hash
        tf_period_keys[tf] = period_key

        progress = merge_step_into_progress(
            progress, tf, tier, step_output, data_hash, period_key, is_cached, cost,
            context_entry=context_entry)
        progress = record_chart_pivots(progress, tf, step_output)
        if on_step_complete is not None:
            on_step_complete(progress)

    # ── Dedicated post-loop signals step — every timeframe is now analyzed;
    # translate the completed analysis into signals + cross_tf_coherence. ──
    # with_signals=False skips it entirely: scenario backtesting scores
    # key_levels.confirmation/invalidation, which the timeframe steps already
    # produced, so a signals call would buy nothing it measures. The live
    # pipeline never passes False — a run without signals is not a complete
    # analysis, only a complete set of wave counts.
    if not with_signals:
        progress["status"] = "complete"
        progress["current_timeframe"] = None
        progress["next_timeframe"] = None
        return progress, total_cost, tf_hashes, tf_period_keys

    progress, signals_cost = run_signals_only_step(
        symbol, asset_info, price, sentiment, prior, context_so_far, running_scenarios,
        progress, profile_name, trigger, run_mode, on_step_complete,
    )
    total_cost += signals_cost

    return progress, total_cost, tf_hashes, tf_period_keys


def run_signals_only_step(
    symbol: str, asset_info: dict, price: float, sentiment: dict, prior: dict | None,
    context_so_far: list[dict], running_scenarios: list[dict], progress: dict,
    profile_name: str, trigger: str, run_mode: str, on_step_complete=None,
) -> tuple[dict, float]:
    """The dedicated post-loop call that turns a completed per-timeframe
    cascade into signals + cross_tf_coherence (see payload.py's
    build_signals_payload) — split out from run_cascade_steps() so a
    RESUMED run (every timeframe step already done in a prior, failed
    attempt — see cascade_store.py's load_resumable_progress) can call this
    directly without re-running the whole per-timeframe loop that already
    succeeded. Returns (updated progress, this call's cost) — the caller
    adds that cost into its own running total."""
    total = progress["total_steps"]
    print(f"\n📡 Step {total}/{total} — signals  [FINAL]...")
    signals_payload = build_signals_payload(
        symbol, asset_info, price, sentiment, prior,
        context_so_far, running_scenarios, progress["structural_levels"],
        profile_name, trigger, run_mode,
    )
    signals_output, signals_cost = call_claude(
        signals_payload, symbol, profile_name, cached_tfs=[],
        run_mode=run_mode, schema=SIGNALS_ONLY_SCHEMA,
    )
    progress = apply_signals_step(progress, signals_output, signals_cost)
    if on_step_complete is not None:
        on_step_complete(progress)
    return progress, signals_cost


@call_records.scoped
def run_analysis_cascade(
    symbol: str,
    profile_name: str = DEFAULT_PROFILE,
    chart_style: str = "line",
    trigger: str = "manual",
    send_telegram: bool = True,
) -> float | None:
    """
    Full top-down cascade: highest TF → lowest TF, sequential Claude calls,
    condensed context passed down, incremental persistence after every step,
    then one dedicated post-loop call turns the completed analysis into
    signals. Returns total cost on success, None on failure — same external
    contract the old single-call run_analysis() had (main.py/scheduler.py's
    cmd_run and scheduler loops need no changes).
    """
    from ..confirm import Telegram   # lazy: confirm.py imports src.engine.cli_client,
                                      # which would otherwise partially-initialize this
                                      # package if imported eagerly at module load time.

    asset_info = resolve_symbol(symbol)
    sym = asset_info["symbol"]
    ticker = asset_info["ticker"]
    asset_type = asset_info["type"]
    profile = PROFILES.get(profile_name, PROFILES[DEFAULT_PROFILE])
    steps = list(reversed(profile))   # highest TF first — PROFILES is stored lowest→highest

    tfs = " → ".join(tf for tf, *_ in steps)
    print(f"\n{'═' * 60}")
    print(f"  Trading Signal Bot v4.0 — cascading top-down analysis")
    print(f"  Symbol: {sym} ({ticker})  |  Type: {asset_type}")
    print(f"  Profile: {profile_name}  |  Trigger: {trigger}")
    print(f"  Cascade order: {tfs}")
    print(f"{'═' * 60}")

    prior = load_prior(sym)

    print(f"\n⏳ Fetching market data...")
    try:
        frames = fetch_all(ticker, profile)
    except Exception as e:
        print(f"  ❌ Data fetch failed: {e}")
        return None

    for tf, *_ in profile:
        df = frames[tf]
        start = df.index[0].strftime("%Y-%m-%d")
        end = df.index[-1].strftime("%Y-%m-%d")
        print(f"  ✓ {tf}: {len(df)} bars  ({start} → {end})")

    print(f"\n⏳ Fetching current price...")
    price = get_current_price(ticker)
    print(f"  ✓ ${price:,.2f}")

    print(f"\n⏳ Fetching base sentiment data...")
    sentiment = fetch_sentiment(asset_type)
    for k, v in sentiment.items():
        print(f"  ✓ {k}: {v}")

    if asset_type == "crypto" and asset_info.get("binance_futures"):
        print(f"\n⏳ Fetching crypto derivatives (Binance)...")
        derivatives = fetch_crypto_derivatives(asset_info["binance_futures"])
        for k, v in derivatives.items():
            if isinstance(v, list):
                print(f"  ✓ {k}: {len(v)} data points")
            else:
                print(f"  ✓ {k}: {v}")
        sentiment.update(derivatives)
    elif asset_type == "index":
        print(f"\n⏳ Fetching index extras (VIX, Put/Call ratio, yields)...")
        extras = fetch_index_extras(sym)
        for k, v in extras.items():
            if not isinstance(v, dict):
                print(f"  ✓ {k}: {v}")
        sentiment.update(extras)
    elif asset_type == "commodity":
        print(f"\n⏳ Fetching commodity extras (real yields, GS ratio, COT)...")
        extras = fetch_commodity_extras(sym)
        for k, v in extras.items():
            if isinstance(v, dict):
                print(f"  ✓ {k}: {list(v.keys())}")
            else:
                print(f"  ✓ {k}: {v}")
        sentiment.update(extras)

    n_theses = len(prior.get("theses", []))
    n_signals = len(prior.get("active_signals", []))
    print(f"\n📂 Prior: {n_theses} theses, {n_signals} active signals")
    print(f"   Last run: {prior.get('last_run_at', 'none')}")

    resumed = load_resumable_progress(sym, profile_name, steps)
    if resumed is not None:
        # A previous attempt got through every timeframe step and only
        # failed on the trailing signals-only call (the most timeout/quota-
        # prone one, since it runs last — see docs/claude_cli_auth.md).
        # Re-running that alone, with the already-completed analysis
        # reloaded from disk, avoids re-paying for 6+ Claude calls that
        # already succeeded. price/sentiment are freshly fetched above
        # (not reused from the failed attempt) so the signals this produces
        # are validated against where the market actually is now, not
        # where it was whenever the original attempt started — the wave
        # counts themselves don't need to be that fresh, but entry/stop
        # distances relative to current price do.
        already_spent = sum(s.get("cost_usd", 0) for s in resumed["steps"])
        print(f"\n  ↻ Resuming — every timeframe step already completed in a prior attempt "
              f"(${already_spent:.2f} already spent there); re-running only the signals "
              f"step that failed last time.")
        progress = resumed
        progress["current_price"] = price   # fresh, not the original attempt's stale price —
                                             # assemble_final_output() reads current_price
                                             # straight from progress, and everything downstream
                                             # (display, telegram, store) should show where the
                                             # market actually is now, not when that attempt started
        run_id = progress["run_id"]
        call_records.bind(HISTORY_DIR / sym / run_id, run_id)   # continues the run's records
        run_mode = progress["run_mode"]
        tf_hashes = {s["timeframe"]: s["data_hash"] for s in progress["steps"]}
        tf_period_keys = {s["timeframe"]: s["period_key"] for s in progress["steps"]}
        try:
            progress, signals_cost = run_signals_only_step(
                sym, asset_info, price, sentiment, prior,
                progress["context_entries"], progress["scenarios"], progress,
                profile_name, trigger, run_mode,
                on_step_complete=lambda p: persist_cascade_progress(sym, p),
            )
            total_cost = already_spent + signals_cost   # true total cost of this analysis,
                                                          # not just what this resumed call spent
        except Exception as e:
            print(f"  ❌ Cascade failed: {e}")
            mark_cascade_failed(sym, progress, str(e))
            return None
    else:
        run_mode = detect_run_mode(prior, price)
        run_id = f"{sym}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M')}"
        call_records.bind(HISTORY_DIR / sym / run_id, run_id)   # _history/<SYM>/<run_id>/calls/
        print(f"\n  Mode: {'🔄 DELTA' if run_mode == 'delta' else '🔵 FULL'}")

        progress = init_cascade_progress(sym, profile_name, run_id, run_mode, price, steps)

        try:
            progress, total_cost, tf_hashes, tf_period_keys = run_cascade_steps(
                sym, asset_info, steps, frames, price, sentiment,
                prior, run_mode, chart_style, trigger, profile_name,
                tf_cache=load_tf_cache(sym), period_key_fn=live_period_key,
                progress=progress,
                on_step_complete=lambda p: persist_cascade_progress(sym, p),
            )
        except Exception as e:
            print(f"  ❌ Cascade failed: {e}")
            mark_cascade_failed(sym, progress, str(e))
            return None

    final_output = assemble_final_output(progress)
    errors = validate_output_schema(final_output, run_mode)
    if errors:
        print(f"  ⚠ Final assembly has {len(errors)} schema issue(s) — proceeding anyway:")
        for e in errors[:10]:
            print(f"     - {e}")

    print(f"\n🔍 Validating signals...")
    final_output = post_process_signals(final_output, price)

    if run_mode == "delta":
        prior_output = load_last_output(sym)
        if prior_output:
            final_output = merge_delta_output(final_output, prior_output)
            final_output["run_mode"] = "delta"

    final_output.setdefault("run_id", run_id)
    final_output.setdefault("analyzed_at", datetime.now(timezone.utc).isoformat())
    final_output.setdefault("asset", sym)
    final_output.setdefault("current_price", price)
    final_output.setdefault("chart_style_used", "text")

    tg_msg = generate_telegram_message(final_output)
    final_output["telegram_message"] = tg_msg

    save_run(sym, final_output, tf_hashes, tf_period_keys)
    save_history(sym, final_output, total_cost, run_mode, profile=profile_name,
                 llm=call_records.summary())
    display(final_output)
    archive_cascade_progress(sym, progress)   # keep the per-step audit trail
    clear_cascade_progress(sym)

    print(f"\n🖼  Generating EW charts...")
    tf_list = [tf for tf, *_ in steps]
    try:
        export_wave_count_tree(sym, tf_list, progress.get("chart_pivots", {}),
                                final_output["scenarios"])
    except Exception as e:
        print(f"  ⚠ Wave-count tree export failed (non-fatal): {e}")
    try:
        generate_cascade_charts(
            sym, tf_list, frames,
            progress.get("chart_pivots", {}), final_output["structural_levels"],
        )
    except Exception as e:
        print(f"  ⚠ Combined chart generation failed (non-fatal): {e}")
    try:
        generate_per_scenario_charts(
            sym, tf_list, frames,
            progress.get("chart_pivots", {}), final_output["structural_levels"],
        )
    except Exception as e:
        print(f"  ⚠ Per-scenario chart generation failed (non-fatal): {e}")
    try:
        generate_per_degree_charts(
            sym, tf_list, frames,
            progress.get("chart_pivots", {}), final_output["structural_levels"],
        )
    except Exception as e:
        print(f"  ⚠ Per-degree chart generation failed (non-fatal): {e}")
    try:
        generate_interactive_chart(
            sym, tf_list, frames,
            progress.get("chart_pivots", {}), final_output["structural_levels"],
            final_output["scenarios"],
        )
    except Exception as e:
        print(f"  ⚠ Interactive chart generation failed (non-fatal): {e}")

    if send_telegram and tg_msg.get("send"):
        Telegram().send(tg_msg["text"], parse_mode=tg_msg.get("parse_mode", "Markdown"))

    update_health(**{f"last_analysis_{sym}": datetime.now(timezone.utc).isoformat()})

    del frames
    gc.collect()

    return total_cost


def regenerate_charts_from_wave_counts(symbol: str, profile_name: str = DEFAULT_PROFILE) -> bool:
    """Rebuild every chart output (combined PNG, by_timeframe/, by_degree/,
    interactive HTML) from the ALREADY-PERSISTED charts/<symbol>/
    <symbol>_wave_counts.json, with no LLM call and no analysis re-run —
    for when only the presentation needs refreshing (e.g. after
    relabel_scenario_label() changes a scenario's display label) and
    re-paying for a full cascade would be pure waste. OHLCV frames are
    fetched fresh (cheap, no LLM cost) so the candles are current;
    structural_levels for zone shading come from the last real run's saved
    output (load_last_output) since chart_pivots itself doesn't carry them.

    Returns False (and prints why) if there's nothing to regenerate from —
    no wave_counts.json yet (run the analysis at least once first), or no
    saved output to source structural_levels from."""
    asset_info = resolve_symbol(symbol)
    sym = asset_info["symbol"]

    loaded = load_chart_pivots_from_wave_count_tree(sym)
    if loaded is None:
        print(f"  ⚠ No {sym}_wave_counts.json to regenerate from — run the analysis at least once first.")
        return False
    chart_pivots, tf_order = loaded
    if not tf_order:
        tf_order = [tf for tf, *_ in reversed(PROFILES.get(profile_name, PROFILES[DEFAULT_PROFILE]))]

    last_output = load_last_output(sym)
    if last_output is None:
        print(f"  ⚠ No saved analysis output for {sym} to source structural_levels from.")
        return False
    structural_levels = last_output.get("structural_levels", {})
    saved_scenarios = last_output.get("scenarios", [])   # carries wave_count_history

    profile = PROFILES.get(profile_name, PROFILES[DEFAULT_PROFILE])
    ticker = asset_info["ticker"]
    print(f"\n⏳ Fetching current market data for {sym}...")
    try:
        frames = fetch_all(ticker, profile)
    except Exception as e:
        print(f"  ❌ Data fetch failed: {e}")
        return False

    print(f"\n🖼  Regenerating charts for {sym} from saved wave-count data (no LLM call)...")
    for label, fn in [
        ("combined", lambda: generate_cascade_charts(sym, tf_order, frames, chart_pivots, structural_levels)),
        ("per-scenario", lambda: generate_per_scenario_charts(sym, tf_order, frames, chart_pivots, structural_levels)),
        ("per-degree", lambda: generate_per_degree_charts(sym, tf_order, frames, chart_pivots, structural_levels)),
        ("interactive", lambda: generate_interactive_chart(sym, tf_order, frames, chart_pivots,
                                                            structural_levels, saved_scenarios)),
    ]:
        try:
            fn()
        except Exception as e:
            print(f"  ⚠ {label} chart regeneration failed (non-fatal): {e}")

    del frames
    gc.collect()
    return True
