"""
src/engine/charts.py — auto-generated EW candlestick charts, built from the
same per-timeframe wave_pivots snapshots three ways:
  - generate_cascade_charts():    one panel per cascade timeframe, every
                                   scenario overlaid, tiled into a single
                                   combined PNG (the original overview).
  - generate_per_scenario_charts(): one standalone PNG per (timeframe,
                                   scenario) pair — e.g. 4 separate daily
                                   charts for a 4-scenario run.
  - generate_per_degree_charts(): one standalone PNG per (scenario, degree)
                                   pair — the same scenario's wave count is
                                   restated at progressively finer Elliott
                                   Wave degrees as the cascade descends
                                   timeframes (e.g. Cycle on 3M vs. Minute on
                                   30m), and those are structurally different
                                   waves worth their own chart, not just a
                                   different zoom level of the same one.
  - export_wave_count_tree():     the same underlying data as JSON instead
                                   of images — every scenario's full nested
                                   wave-count trace, each entry tagged with
                                   the timeframe and degree it was stated at.

Runs automatically at the end of every cascade analysis (see
orchestrate.py::run_analysis_cascade), built entirely from data already in
hand: the same OHLCV frames the LLM analyzed (src/data.py::fetch_all) and the
wave_pivots each cascade step already stated (see schema.py's wave_pivots /
payload.py's wave_pivots_rule) — no extra data fetch, no extra LLM call.

Charting is a convenience artifact, not part of the analysis contract — the
caller wraps this in try/except and a failure here must never break a run
that otherwise succeeded, so every function here degrades gracefully
(skips a panel/scenario it can't render) rather than raising.
"""

import io
import json
import shutil
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import mplfinance as mpf
import pandas as pd
from PIL import Image

CHARTS_ROOT = Path(__file__).resolve().parents[2] / "charts"

_COLORS = ["#c62828", "#1565c0", "#2e7d32", "#ef6c00"]   # red / blue / green / orange
_TAIL_BARS = {"3M": 40, "1M": 60, "1W": 104, "1D": 180, "4H": 120, "30m": 120}
_PANEL_FIGSIZE = (9, 5.5)
_PANEL_DPI = 110
_GRID_COLS = 3
# A scenario's pivot chain is skipped on a panel if plotting it would leave
# the panel's REAL candles occupying less than this fraction of the final
# y-axis range — catches a coarser-degree chain (e.g. a Supercycle/Primary
# count, carried forward because a scenario went UNCHANGED at this tf, or
# simply reaching back to a much older origin point) being forced onto a
# much tighter window, which would squash the real candles to a sliver to
# make room for the huge combined y-range. Framed this way (share of the
# actual plotted range) rather than as a fixed span-ratio multiplier,
# because a fixed multiplier that's loose enough for one symbol's degree
# jump (e.g. SPXUSD's ~2020-origin Primary count) turned out too loose for
# another's (BTCUSD's ~2020-origin Supercycle count reaching much lower).
_MIN_CANDLE_FRACTION = 0.4


def _nearest_bar_idx(df, price: float, min_idx: int = 0) -> int:
    """Chronological nearest-price match: the bar (at or after min_idx)
    whose High/Low range comes closest to `price`. Fallback anchor used
    only when a pivot has no usable date (see _nearest_bar_idx_by_date) —
    e.g. chart_pivots persisted before wave_pivots carried dates, or an
    LLM output that somehow slipped a missing date past schema validation.
    Price-only anchoring is inherently ambiguous whenever a price level
    recurs at an unrelated later date, so prefer the date-based anchor
    whenever a date is available."""
    sub = df.iloc[min_idx:]
    if sub.empty:
        sub, min_idx = df, 0
    dist = (sub["High"] - price).abs().combine((sub["Low"] - price).abs(), min)
    return min_idx + int(dist.values.argmin())


def _naive_index(idx):
    """Strip tz-awareness from a DatetimeIndex if present, else return it
    unchanged. Real OHLCV data (yfinance) comes back tz-aware (UTC); a
    pivot's stated date is a plain "YYYY-MM-DD[ HH:MM]" string with no
    offset (matching src/data.py::df_to_ohlcv_csv's own formatting), so
    pd.Timestamp() parses it tz-naive — comparing the two directly raises
    TypeError. Only the date/time, not the offset, matters for anchoring a
    pivot to a bar, so normalizing both sides to naive is correct, not a
    hack."""
    return idx.tz_localize(None) if getattr(idx, "tz", None) is not None else idx


def _parse_pivot_date(date_str):
    """pd.Timestamp(date_str), tz-stripped, or None if missing/unparseable."""
    if not date_str:
        return None
    try:
        ts = pd.Timestamp(date_str)
    except (ValueError, TypeError):
        return None
    return ts.tz_localize(None) if ts.tz is not None else ts


def _nearest_bar_idx_by_date(df, date_str, min_idx: int = 0):
    """Chronological nearest-DATE match: the bar (at or after min_idx)
    whose own timestamp is closest to `date_str`. This is the precise,
    non-heuristic anchor now that wave_pivots carry a real date (see
    schema.py's _WAVE_PIVOT / payload.py's wave_pivots_rule) — exact
    whenever the LLM's stated date lands on or near a real bar, unlike
    nearest-BY-PRICE matching which can silently pick the wrong bar if a
    price level recurs. Returns None (not 0) if date_str is missing or
    unparseable, so the caller can fall back to price-based anchoring
    instead of silently misplacing the pivot at bar 0."""
    target = _parse_pivot_date(date_str)
    if target is None:
        return None
    sub = df.iloc[min_idx:]
    if sub.empty:
        sub, min_idx = df, 0
    diffs = abs((_naive_index(sub.index) - target).to_numpy())   # TimedeltaIndex has
                                                                   # no .abs(); numpy's
                                                                   # timedelta64 array does
    return min_idx + int(diffs.argmin())


def _pivot_in_panel(pivot: dict, df) -> bool:
    """True if `pivot` is representable on `df`'s own bars. Checked by DATE
    when the pivot has a parseable one — exact: did this pivot's stated
    date actually fall within the date range shown here — falling back to
    the older PRICE-range check only when no usable date is available.
    Date containment is strictly more reliable than price containment: a
    price can recur at an unrelated later date and still look "in range"
    by price alone while being the wrong bar entirely."""
    target = _parse_pivot_date(pivot.get("date"))
    if target is not None:
        naive_idx = _naive_index(df.index)
        return naive_idx.min() <= target <= naive_idx.max()
    price = pivot.get("price")
    if price is None:
        return False
    return df["Low"].min() <= price <= df["High"].max()


def _fits_panel_scale(prices: list, panel_low: float, panel_high: float) -> bool:
    """False if plotting these pivot prices alongside the panel's own
    candles would shrink the candles' share of the final y-axis range below
    _MIN_CANDLE_FRACTION — the sign of a coarser-degree pivot chain carried
    forward onto a much tighter window (see module docstring above). Fewer
    than 2 prices or a degenerate (zero-height) panel can't be judged either
    way, so those pass through as fitting."""
    panel_span = panel_high - panel_low
    if len(prices) < 2 or panel_span <= 0:
        return True
    combined_span = max(prices + [panel_high]) - min(prices + [panel_low])
    return (panel_span / combined_span) >= _MIN_CANDLE_FRACTION
    return (max(prices) - min(prices)) <= _MAX_PIVOT_SPAN_RATIO * panel_span


def _pivots_to_xy(df, pivots: list) -> list:
    """Anchor each pivot to a real bar, preferring its stated date (exact)
    and falling back to nearest-price (a heuristic guess) only when no
    usable date is present — see _nearest_bar_idx_by_date /
    _nearest_bar_idx. Both anchors advance the same monotonic cursor, so
    the chain stays chronologically ordered left-to-right regardless of
    which anchor placed any individual point."""
    xy, cursor = [], 0
    for p in pivots:
        price = p.get("price")
        label = p.get("label")
        if price is None:
            continue
        idx = _nearest_bar_idx_by_date(df, p.get("date"), cursor)
        if idx is None:
            idx = _nearest_bar_idx(df, float(price), cursor)
        xy.append((idx, df.index[idx], float(price), label))
        cursor = idx
    return xy


def _resolve_panel_scenarios(chart_pivots: dict, tf: str, tf_order: list) -> dict:
    """For timeframe `tf`, return {scenario_id: {...entry, source_tf}} — this
    tf's own captured wave_pivots where available, else the most recent
    EARLIER (higher) timeframe's capture for that scenario_id (nothing new
    stated at this degree, but still the current best-known path — mirrors
    how the manual SPXUSD charts carried a shared count across a timeframe
    group). `tf_order` is highest-to-lowest cascade order."""
    try:
        pos = tf_order.index(tf)
    except ValueError:
        pos = len(tf_order) - 1
    resolved = {}
    for j in range(pos, -1, -1):
        for entry in chart_pivots.get(tf_order[j], []):
            sid = entry.get("scenario_id")
            if sid and sid not in resolved:
                resolved[sid] = {**entry, "source_tf": tf_order[j]}
    return resolved


def _tf_structural_zones(structural_levels: dict, tf: str, key: str) -> list:
    return [z for z in structural_levels.get(key, []) if z.get("timeframe") == tf]


def _tail_df(df, tf):
    return None if df is None else df.tail(_TAIL_BARS.get(tf, 120))


def _resolve_render_tf(tf: str, entry: dict, frames: dict, tf_order: list) -> str:
    """Pick which timeframe's candles a SINGLE scenario entry should actually
    be plotted against. _pivots_to_xy anchors each pivot to a real bar by
    its stated date when available (exact — see _pivot_in_panel /
    _nearest_bar_idx_by_date), falling back to nearest-BY-PRICE only for a
    pivot missing a usable date. Either way, a wave count routinely mixes a
    recent, tightly-scoped tip with a much older origin point (e.g. a
    Cycle-degree count's wave-0 origin from months/years back, restated
    alongside this week's sub-wave detail) — no single timeframe's tail
    window is guaranteed to contain the whole chain, INCLUDING the entry's
    own "native" timeframe (the one it was captured while analyzing).

    Two separate failure modes need two separate directions:
      - Containment failure (a point priced outside the panel's own range)
        means the chain reaches further back than this tf's tail window
        covers — climb toward progressively COARSER timeframes (tf_order is
        coarse-to-fine, so toward index 0), which cover more calendar time.
      - Legibility failure (every point technically in-range, but they all
        land on the same 1-2 candles — e.g. a degree captured at 1M whose
        entire chain formed within the last few weeks) means the opposite:
        the points are too tightly clustered in TIME for this tf's bar
        width. Climbing coarser only makes that worse (wider bars = fewer
        distinct positions for the same cluster); a FINER timeframe spreads
        the same dates across more, narrower bars instead.

    Pass 1 climbs coarser from `tf` and returns the first candidate
    satisfying BOTH containment and legibility; if only containment is ever
    satisfied (never legibility), pass 2 tries progressively FINER
    timeframes from `tf` for one satisfying both. Falls back to the best
    coarse containment-only match if nothing fully qualifies (rare; some
    points may still anchor imprecisely or land in a tight cluster there,
    but it's strictly better than skipping the panel entirely, which is
    what happens on the shared combined panel instead — fine there since
    other scenarios still fill it, but there's nothing else on a
    single-scenario file to fall back on)."""
    pivots = entry.get("pivots", [])
    if not pivots:
        return tf
    try:
        start = tf_order.index(tf)
    except ValueError:
        start = len(tf_order) - 1

    def _evaluate(candidate_tf):
        df = _tail_df(frames.get(candidate_tf), candidate_tf)
        if df is None or not len(df):
            return None
        contained = all(_pivot_in_panel(p, df) for p in pivots)
        return contained, (contained and _spans_enough_bars(df, pivots))

    fallback = tf
    for j in range(start, -1, -1):
        candidate_tf = tf_order[j]
        result = _evaluate(candidate_tf)
        if result is None:
            continue
        contained, legible = result
        if contained:
            fallback = candidate_tf
            if legible:
                return candidate_tf

    for j in range(start + 1, len(tf_order)):
        candidate_tf = tf_order[j]
        result = _evaluate(candidate_tf)
        if result is None:
            continue
        contained, legible = result
        if contained and legible:
            return candidate_tf

    return fallback


def _render_panel(symbol: str, tf: str, df, panel_scenarios: dict, structural_levels: dict,
                   title_suffix: str = ""):
    """Render one timeframe's candlestick + multi-scenario EW overlay as a
    standalone matplotlib figure, return it (caller saves/closes). Returns
    None if there's no usable data for this panel. `panel_scenarios` may hold
    just one scenario (e.g. a per-scenario or per-degree chart) — the overlay
    logic doesn't care how many it's given."""
    if df is None or len(df) < 2:
        return None
    df = _tail_df(df, tf)
    panel_low, panel_high = df["Low"].min(), df["High"].max()

    mc = mpf.make_marketcolors(up="#26a69a", down="#ef5350", inherit=True)
    style = mpf.make_mpf_style(base_mpf_style="charles", marketcolors=mc,
                                gridstyle=":", gridcolor="#e8e8e8")

    alines_segs, alines_colors = [], []
    label_sets = {}   # sid -> [(x, price, label)]
    legend_lines = []
    any_ongoing = False
    scenario_ids = sorted(panel_scenarios.keys())

    for i, sid in enumerate(scenario_ids):
        entry = panel_scenarios[sid]
        pivots = entry.get("pivots", [])
        prices = [p["price"] for p in pivots if p.get("price") is not None]
        if not _fits_panel_scale(prices, panel_low, panel_high):
            # This scenario's pivot chain is from a much coarser degree than
            # what's visible in this panel's own candles (e.g. a Primary I-V
            # chain carried forward onto a 30m window) — plotting it would
            # squash the real candles into a sliver to fit the huge y-range.
            # Skip it on THIS panel rather than force a mismatched scale; it
            # still renders correctly on whichever higher timeframe panel it
            # actually matches.
            continue
        xy = _pivots_to_xy(df, pivots)
        if len(xy) < 2:
            continue
        color = _COLORS[i % len(_COLORS)]
        alines_segs.append([(ts, price) for _, ts, price, _ in xy])
        alines_colors.append(color)
        label_sets[sid] = (color, [(pos, price, label) for pos, _, price, label in xy if label])

        prob = entry.get("probability_pct")
        bias = entry.get("direction_bias", "")
        label_txt = (entry.get("label") or "")[:70]
        note = "" if entry.get("source_tf") == tf else f" (carried from {entry['source_tf']})"
        legend_lines.append(f"[{sid}] {prob}% {bias} — {label_txt}{note}")
        if any(lbl and lbl.strip().endswith("?") for *_, lbl in xy):
            any_ongoing = True

    if not alines_segs:
        alines_kwargs = {}
    else:
        alines_kwargs = dict(alines=dict(
            alines=alines_segs, colors=alines_colors, linewidths=1.3, alpha=0.8))

    fig, axes = mpf.plot(
        df, type="candle", style=style, volume=True, figsize=_PANEL_FIGSIZE,
        returnfig=True, title=f"\n{symbol} — {tf}{title_suffix}", tight_layout=False, **alines_kwargs,
    )
    ax = axes[0]

    seen_positions = {}
    for sid, (color, labels) in label_sets.items():
        for x, price, label in labels:
            key = (x, round(price, 1))
            n = seen_positions.get(key, 0)
            seen_positions[key] = n + 1
            ax.annotate(
                label, xy=(x, price), xytext=(13 * n, 0), textcoords="offset points",
                fontsize=8, fontweight="bold", color="white", ha="center", va="center",
                bbox=dict(boxstyle="round,pad=0.25", fc=color, ec="white", lw=0.8),
                zorder=10,
            )

    for z in _tf_structural_zones(structural_levels, tf, "demand_zones")[:5]:
        ax.axhspan(z["price_low"], z["price_high"], color="#4caf50", alpha=0.06)
    for z in _tf_structural_zones(structural_levels, tf, "supply_zones")[:5]:
        ax.axhspan(z["price_low"], z["price_high"], color="#f44336", alpha=0.06)

    if any_ongoing:
        legend_lines.append("'?' = wave still in progress, not yet complete")
    if legend_lines:
        fig.text(0.01, 0.01, "\n".join(legend_lines), fontsize=6.5, va="bottom", color="#333333")

    return fig


def _render_and_save(symbol: str, tf: str, df, panel_scenarios: dict, structural_levels: dict,
                      out_path: Path, title_suffix: str = "") -> bool:
    """Render one single-file panel (as opposed to generate_cascade_charts'
    tiled-canvas panels) straight to `out_path`. Returns False (printing a
    warning) if nothing could be rendered, True on success. Shared by
    generate_per_scenario_charts() and generate_per_degree_charts()."""
    try:
        fig = _render_panel(symbol, tf, df, panel_scenarios, structural_levels, title_suffix)
    except Exception as e:
        print(f"  ⚠ Chart {out_path.name} failed, skipping: {e}")
        return False
    if fig is None:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=_PANEL_DPI, bbox_inches="tight")
    import matplotlib.pyplot as plt
    plt.close(fig)
    return True


def generate_cascade_charts(symbol: str, tf_order: list, frames: dict,
                             chart_pivots: dict, structural_levels: dict) -> Path | None:
    """Build one candlestick+EW panel per timeframe in `tf_order` (highest to
    lowest, all scenarios overlaid), tile them into a single combined PNG,
    save to charts/<symbol>/<symbol>_combined.png (overwritten every run),
    and return that path. Returns None if nothing could be rendered (e.g. no
    wave_pivots at all yet). Never raises — any per-panel failure just
    drops that panel; a total failure returns None."""
    panels = []
    for tf in tf_order:
        try:
            panel_scenarios = _resolve_panel_scenarios(chart_pivots, tf, tf_order)
            fig = _render_panel(symbol, tf, frames.get(tf), panel_scenarios, structural_levels)
        except Exception as e:
            print(f"  ⚠ Chart panel {tf} failed, skipping: {e}")
            fig = None
        if fig is None:
            continue
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=_PANEL_DPI, bbox_inches="tight")
        import matplotlib.pyplot as plt
        plt.close(fig)
        buf.seek(0)
        panels.append((tf, Image.open(buf)))

    if not panels:
        print("  ⚠ No chart panels could be rendered — skipping combined chart.")
        return None

    panel_w = max(im.width for _, im in panels)
    panel_h = max(im.height for _, im in panels)
    cols = min(_GRID_COLS, len(panels))
    rows = -(-len(panels) // cols)   # ceil

    canvas = Image.new("RGB", (panel_w * cols, panel_h * rows), "white")
    for i, (tf, im) in enumerate(panels):
        r, c = divmod(i, cols)
        canvas.paste(im, (c * panel_w, r * panel_h))

    out_dir = CHARTS_ROOT / symbol
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{symbol}_combined.png"
    canvas.save(out_path)
    print(f"  ✓ Combined chart saved: {out_path}  ({len(panels)}/{len(tf_order)} timeframes)")
    return out_path


def _visible_pivot_tail(pivots: list, df) -> list:
    """Return the longest TRAILING run of `pivots` that are representable
    on `df`'s own bars (see _pivot_in_panel — by date when available, else
    by price) — i.e. the most recent portion of a chain that actually
    belongs on this panel. A wave count's older points (typically its
    origin) commonly sit outside a finer timeframe's tail window; anchoring
    one of those anyway (see _pivots_to_xy) places it at an unrelated bar
    and draws a nonsensical line. Trimming to the visible tail instead
    means every plotted point is genuinely representable on THIS panel —
    used by generate_per_scenario_charts(), which (unlike by-degree charts)
    must always render the literally-requested timeframe's own candles,
    since its whole point is comparing scenarios side by side at one shared
    scale."""
    tail = []
    for p in reversed(pivots):
        if not _pivot_in_panel(p, df):
            break
        tail.append(p)
    return list(reversed(tail))


_MIN_PIVOT_BAR_SPAN = 3   # a visible pivot chain must stretch across at least this
                          # many distinct bars to be legible at all — otherwise every
                          # point lands on the same 1-2 candles (e.g. several days of
                          # fine sub-wave detail, all still inside this month's still-
                          # forming 1M candle) and the labels just pile up illegibly.


def _spans_enough_bars(df, pivots: list, min_bars: int = _MIN_PIVOT_BAR_SPAN) -> bool:
    """True if `pivots`, anchored onto `df` the same way _render_panel will,
    land on at least `min_bars` distinct bar positions. Being priced inside
    the panel's range (_visible_pivot_tail) isn't enough on its own — recent
    fine-grained detail can be entirely priced-in-range yet still collapse
    onto a single coarse candle, which is just as illegible as pivots
    anchored off-panel, for a different reason (bar granularity rather than
    price range)."""
    xy = _pivots_to_xy(df, pivots)
    if len(xy) < 2:
        return False
    idxs = [i for i, *_ in xy]
    return (max(idxs) - min(idxs)) >= min_bars


def generate_per_scenario_charts(symbol: str, tf_order: list, frames: dict,
                                  chart_pivots: dict, structural_levels: dict) -> list[Path]:
    """Build one standalone PNG per (timeframe, scenario) pair — e.g. 4
    separate files for a 4-scenario run at the daily timeframe — instead of
    every scenario sharing one overlaid panel. Uses the same per-tf scenario
    resolution (own snapshot, else carried forward from the nearest earlier
    timeframe) as generate_cascade_charts().

    Always renders `tf`'s own candles — never substitutes a different
    timeframe (unlike by-degree charts) — because the point of this folder
    is comparing every scenario at the SAME shared scale; if scenario A's
    "30m" file quietly showed 1D candles while scenario D's showed 1M, the
    files would no longer be comparable despite sitting in the same
    nominal-timeframe group. Where a scenario's full pivot chain doesn't fit
    `tf`'s own candle range (e.g. an old origin point from a much coarser
    degree), only the visible TRAILING portion is overlaid (see
    _visible_pivot_tail) — the title says so when that trims anything, and
    says so differently when nothing at all is visible at this scale (that
    scenario's structure simply isn't expressed at this timeframe; see
    by_degree/ for its native scale instead). Saved to
    charts/<symbol>/by_timeframe/<symbol>_<tf>_<scenario_id>.png. The whole
    directory is cleared before regenerating (not just overwritten
    file-by-file) so a scenario that's since been dropped/invalidated
    doesn't leave a stale chart behind for someone browsing the folder.
    Never raises — a per-file failure just skips that file."""
    out_dir = CHARTS_ROOT / symbol / "by_timeframe"
    shutil.rmtree(out_dir, ignore_errors=True)
    saved = []
    for tf in tf_order:
        panel_scenarios = _resolve_panel_scenarios(chart_pivots, tf, tf_order)
        df = _tail_df(frames.get(tf), tf)
        for sid, entry in panel_scenarios.items():
            out_path = out_dir / f"{symbol}_{tf}_{sid}.png"
            pivots = entry.get("pivots", [])
            visible = _visible_pivot_tail(pivots, df) \
                if df is not None and len(df) else pivots
            if len(visible) >= 2 and df is not None and len(df) and _spans_enough_bars(df, visible):
                note = "" if len(visible) == len(pivots) else " (older pivots off this timeframe's range)"
            else:
                visible, note = [], " (wave count not visible at this scale — see by_degree/)"
            title_suffix = f" — [{sid}]{note}"
            render_entry = {**entry, "pivots": visible}
            if _render_and_save(symbol, tf, frames.get(tf), {sid: render_entry},
                                 structural_levels, out_path, title_suffix):
                saved.append(out_path)

    if saved:
        print(f"  ✓ Per-scenario charts saved: {len(saved)} files in {out_dir}")
    else:
        print("  ⚠ No per-scenario charts could be rendered.")
    return saved


def _degree_snapshots_by_scenario(chart_pivots: dict, tf_order: list) -> dict:
    """{scenario_id: [(tf, degree, entry), ...]} in cascade order
    (highest/coarsest timeframe first), one row per timeframe where that
    scenario stated a FRESH wave_count — this deliberately does NOT carry
    UNCHANGED steps forward (unlike _resolve_panel_scenarios), since the
    point here is to find where each degree was actually (re)stated."""
    by_scenario = {}
    for tf in tf_order:
        for entry in chart_pivots.get(tf, []):
            sid = entry.get("scenario_id")
            degree = entry.get("degree")
            if not sid or not degree:
                continue
            by_scenario.setdefault(sid, []).append((tf, degree, entry))
    return by_scenario


def generate_per_degree_charts(symbol: str, tf_order: list, frames: dict,
                                chart_pivots: dict, structural_levels: dict) -> list[Path]:
    """Build one standalone PNG per (scenario, degree) pair. A single
    scenario's wave count is restated at progressively finer EW degrees as
    the cascade descends timeframes (e.g. scenario A's Cycle-degree pivots
    on 3M vs. its Minute-degree pivots on 30m) — those are structurally
    different waves, nested inside one another, not the same chart at a
    different zoom, so each degree gets its own file. Where several
    consecutive timeframes restate the SAME degree for a scenario, only the
    finest (most recently refined) of that run is kept. The timeframe a
    degree was captured at isn't always a safe timeframe to PLOT it on,
    though — that capture tf's own tail window can still miss an older
    origin point the pivot chain references (see _resolve_render_tf), so
    rendering climbs toward a coarser timeframe when needed, same as
    generate_per_scenario_charts(). Saved to
    charts/<symbol>/by_degree/<symbol>_<scenario_id>_<degree>.png. The whole
    directory is cleared before regenerating (not just overwritten
    file-by-file) so a scenario/degree that's since been dropped/invalidated
    doesn't leave a stale chart behind for someone browsing the folder.
    Never raises — a per-file failure just skips that file."""
    out_dir = CHARTS_ROOT / symbol / "by_degree"
    shutil.rmtree(out_dir, ignore_errors=True)
    saved = []
    for sid, snapshots in _degree_snapshots_by_scenario(chart_pivots, tf_order).items():
        deduped = []
        for tf, degree, entry in snapshots:
            if deduped and deduped[-1][1] == degree:
                deduped[-1] = (tf, degree, entry)   # keep the finer (later) tf's restatement
            else:
                deduped.append((tf, degree, entry))

        for tf, degree, entry in deduped:
            out_path = out_dir / f"{symbol}_{sid}_{degree}.png"
            title_suffix = f" — [{sid}] {degree}"
            render_tf = _resolve_render_tf(tf, entry, frames, tf_order)
            entry_for_render = {**entry, "source_tf": render_tf}
            if _render_and_save(symbol, render_tf, frames.get(render_tf), {sid: entry_for_render},
                                 structural_levels, out_path, title_suffix):
                saved.append(out_path)

    if saved:
        print(f"  ✓ Per-degree charts saved: {len(saved)} files in {out_dir}")
    else:
        print("  ⚠ No per-degree charts could be rendered.")
    return saved


def wave_count_detail_index(scenarios: list | None) -> dict:
    """{scenario_id: {timeframe: <that timeframe's OWN full wave_count>}} built
    from each scenario's wave_count_history (delta.py::merge_cascade_scenarios).

    chart_pivots only ever carried pivots/degree/probability, so every view
    could show WHERE a count sat but never WHAT that timeframe actually said
    about it — the wave_position_detail, fibonacci_targets and
    wave_continuation were merged away. History preserves them; this indexes
    them for the tree/chart exports. Returns {} for None/empty input, so every
    caller stays optional and pre-Tier-1 saved runs (no history) degrade to
    exactly the old behaviour."""
    idx = {}
    for s in scenarios or []:
        sid = s.get("scenario_id")
        if not sid:
            continue
        for entry in s.get("wave_count_history") or []:
            tf = entry.get("timeframe")
            if tf:
                idx.setdefault(sid, {})[tf] = entry
    return idx


_DETAIL_KEYS = ("pattern_type", "wave_position_detail", "wave_completion_pct",
                "fibonacci_targets", "ew_rule_violations", "wave_continuation")


def wave_count_detail_for(idx: dict, sid: str, tf: str) -> dict:
    """The subset of a timeframe's own wave_count worth carrying into a view —
    everything chart_pivots dropped. {} when there's no history for that
    (scenario, timeframe)."""
    entry = (idx.get(sid) or {}).get(tf) or {}
    return {k: entry[k] for k in _DETAIL_KEYS if entry.get(k) is not None}


def export_wave_count_tree(symbol: str, tf_order: list, chart_pivots: dict,
                            scenarios: list | None = None) -> Path | None:
    """Dump every scenario's full nested wave-count trace to JSON: for each
    scenario_id, every timeframe that stated a fresh wave_count — in cascade
    (coarse-to-fine) order — tagged with the degree, probability, and pivots
    stated AT THAT STEP. Nothing is deduped or carried-forward here (unlike
    the by-degree charts' dedup, or the by-timeframe charts' carry-forward
    fallback) — this is the raw trace, so e.g. two consecutive timeframes
    both restating the same degree both show up, each with its own pivots.
    Same underlying source as generate_per_scenario_charts() /
    generate_per_degree_charts(), just as machine-readable JSON instead of
    images — answers "what was scenario A's wave count on 1D, and what
    degree was it?" without re-parsing chart titles. Saved to
    charts/<symbol>/<symbol>_wave_counts.json (overwritten every run).
    Returns None (and prints a warning) if chart_pivots is empty."""
    detail_idx = wave_count_detail_index(scenarios)
    scenarios = {}
    for tf in tf_order:
        for entry in chart_pivots.get(tf, []):
            sid = entry.get("scenario_id")
            if not sid:
                continue
            bucket = scenarios.setdefault(sid, {
                "label": entry.get("label"),
                "direction_bias": entry.get("direction_bias"),
                "wave_counts": [],
            })
            bucket["label"] = entry.get("label") or bucket["label"]
            bucket["direction_bias"] = entry.get("direction_bias") or bucket["direction_bias"]
            bucket["wave_counts"].append({
                "timeframe": tf,
                "degree": entry.get("degree"),
                "probability_pct": entry.get("probability_pct"),
                "pivots": entry.get("pivots"),
                # what this timeframe actually SAID about the count, not just
                # where it drew it — empty when the run predates wave_count_history
                **wave_count_detail_for(detail_idx, sid, tf),
            })

    if not scenarios:
        print("  ⚠ No wave-count data to export — skipping wave_counts.json.")
        return None

    out_dir = CHARTS_ROOT / symbol
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{symbol}_wave_counts.json"
    out_path.write_text(json.dumps(
        {"symbol": symbol, "tf_order": tf_order, "scenarios": scenarios}, indent=2))
    print(f"  ✓ Wave-count tree saved: {out_path}  ({len(scenarios)} scenarios)")
    return out_path


def relabel_scenario_label(symbol: str, scenario_id: str, new_label: str) -> bool:
    """Rename a scenario's display label directly in the persisted
    charts/<symbol>/<symbol>_wave_counts.json — the one editable source of
    truth every chart (PNG and interactive) reads its label text from. This
    only changes what a scenario is CALLED, never its wave_count/pivots/
    probability; those still come from the LLM's own analysis. The edit is
    local to this file, not the store's own theses/signals, so it does NOT
    survive the next `main.py run` (which regenerates wave_counts.json fresh
    from that run's own chart_pivots) — call regenerate_charts_from_wave_counts()
    after this to refresh every chart output with the new label, without
    needing a full (costly) re-run of the analysis itself.

    Returns True on success, False if the wave-count file or scenario_id
    doesn't exist (nothing is written in that case)."""
    path = CHARTS_ROOT / symbol / f"{symbol}_wave_counts.json"
    if not path.exists():
        print(f"  ⚠ No wave-count file at {path} — run the analysis at least once first.")
        return False
    data = json.loads(path.read_text())
    scenario = data.get("scenarios", {}).get(scenario_id)
    if scenario is None:
        print(f"  ⚠ Scenario '{scenario_id}' not found in {path} "
              f"(available: {sorted(data.get('scenarios', {}).keys())}).")
        return False
    old_label = scenario.get("label")
    scenario["label"] = new_label
    path.write_text(json.dumps(data, indent=2))
    print(f"  ✓ [{scenario_id}] relabeled: {old_label!r} → {new_label!r}")
    return True


def load_chart_pivots_from_wave_count_tree(symbol: str) -> tuple[dict, list] | None:
    """Reverse of export_wave_count_tree(): reconstruct a chart_pivots dict
    (keyed by timeframe, same shape generate_*_charts() expect) from the
    persisted charts/<symbol>/<symbol>_wave_counts.json, so chart outputs
    can be regenerated (e.g. after relabel_scenario_label()) without a full
    LLM re-run. Returns (chart_pivots, tf_order), or None if the file
    doesn't exist."""
    path = CHARTS_ROOT / symbol / f"{symbol}_wave_counts.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    tf_order = data.get("tf_order", [])
    chart_pivots = {}
    for sid, scenario in data.get("scenarios", {}).items():
        for wc in scenario.get("wave_counts", []):
            tf = wc.get("timeframe")
            if not tf:
                continue
            chart_pivots.setdefault(tf, []).append({
                "scenario_id": sid,
                "label": scenario.get("label"),
                "probability_pct": wc.get("probability_pct"),
                "direction_bias": scenario.get("direction_bias"),
                "degree": wc.get("degree"),
                "pivots": wc.get("pivots") or [],
            })
    return chart_pivots, tf_order
