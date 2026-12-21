"""
src/engine/interactive.py — self-contained interactive EW chart: ONE HTML
file per symbol, replacing the by_timeframe/by_degree PNG sprawl (24 + 8
static crops per run) with a single explorable page.

Why this exists (see the conversation that led here): every bug chased in
charts.py's static PNGs — mismatched timeframe/scenario comparisons, cramped
labels, empty panels — came from pre-deciding which crop to render before
anyone looked at it. An interactive chart doesn't need that decision: pick a
timeframe, see its candles with every scenario's wave count overlaid, and
pan/zoom/hover for detail instead of us pre-rendering every possible zoom
level as a static image. A separate collapsible panel shows the SAME
underlying degree progression the by-degree PNGs used to render one file per
node for, now as an actual expandable tree.

This is also why it needs NONE of charts.py's bar-anchoring machinery
(_nearest_bar_idx_by_date, _pivot_in_panel, _visible_pivot_tail,
_resolve_render_tf): those exist because mplfinance's candlestick x-axis is
CATEGORICAL (bar index, not real time), so a static panel has to snap each
pivot to some bar's index — an approximation forced by the rendering
library, not the data. Plotly's x-axis here is a genuine continuous time
axis, so a pivot just gets plotted at its own real (date, price) coordinate
directly, exactly like the candles. Dated pivots (see schema.py's
_WAVE_PIVOT / payload.py's wave_pivots_rule) make that exact instead of a
guess.

Vendors Plotly's finance bundle inline (MIT licensed, src/engine/vendor/)
so the generated page works fully offline at view time — no CDN dependency,
no network call when someone opens the file later.

HTML_TEMPLATE below is assembled with plain string .replace() on unique
__TOKEN__ markers, NOT str.format() — the template is dense with CSS/JS
curly braces, and hand-escaping every literal { and } for .format() is
exactly the kind of thing that silently breaks on the next edit (it already
did once, while this file was being written). Tokens sidestep that whole
class of bug.
"""

import json
from pathlib import Path

from .charts import (
    CHARTS_ROOT, _resolve_panel_scenarios, _tf_structural_zones, _degree_snapshots_by_scenario,
    wave_count_detail_index, wave_count_detail_for,
)

_VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
_PLOTLY_JS_PATH = _VENDOR_DIR / "plotly-finance-2.35.2.min.js"

_SCENARIO_COLORS = ["#c62828", "#1565c0", "#2e7d32", "#ef6c00"]


def _frame_records(df) -> list[dict]:
    """OHLCV rows as plain JSON-ready dicts — the FULL fetched history for
    this timeframe, deliberately NOT tail-truncated the way charts.py's
    static panels are (_tail_df exists there to keep a fixed-size PNG
    legible; an interactive page has no such constraint, and truncating it
    the same way just cuts off exactly the older candles someone would
    otherwise pan/zoom back to see an older pivot's context against)."""
    if df is None or not len(df):
        return []
    records = []
    for ts, row in df.iterrows():
        records.append({
            "date": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2),
            "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2),
            "volume": float(row["Volume"]),
        })
    return records


def _scenario_traces_payload(entry: dict) -> dict:
    """A resolved scenario entry -> the plain fields the JS side needs.
    Pivots are passed through AS-IS (label, price, date) — no bar-index
    anchoring here; Plotly plots each one directly at its own coordinate on
    the shared time axis, so a pivot missing a date (older chart_pivots
    predating this feature) just won't place correctly rather than being
    silently mis-anchored to the wrong bar."""
    return {
        "label": entry.get("label"),
        "probability_pct": entry.get("probability_pct"),
        "direction_bias": entry.get("direction_bias"),
        "degree": entry.get("degree"),
        "source_tf": entry.get("source_tf"),
        "pivots": [
            {"label": p.get("label"), "price": p.get("price"), "date": p.get("date")}
            for p in entry.get("pivots", [])
            if p.get("price") is not None and p.get("date")
        ],
    }


def _degree_tree_payload(chart_pivots: dict, tf_order: list,
                          scenarios: list | None = None) -> dict:
    """{scenario_id: [{degree, timeframes: [...], label, probability_pct,
    direction_bias, pivots}, ...]} in cascade (coarse-to-fine) order — the
    same "one node per distinct degree" collapse generate_per_degree_charts()
    uses (consecutive cascade steps restating the SAME degree merge into one
    node, keeping the finest/most-refined pivots for it), reused here to
    drive the wave-structure tree panel instead of a PNG file. Each
    scenario's degree progression is a straight chain (no branching), so the
    JS side just nests these in order to render it as a tree."""
    detail_idx = wave_count_detail_index(scenarios)
    tree = {}
    for sid, snapshots in _degree_snapshots_by_scenario(chart_pivots, tf_order).items():
        nodes = []
        for tf, degree, entry in snapshots:
            # What this timeframe actually said about the count. Nodes used to
            # carry only degree/probability/pivots, so the tree could show that
            # 1D narrowed Minor -> Minute but never WHY; the reasoning lived in
            # a wave_count that the next step overwrote. wave_count_history
            # keeps it, so the node can now carry it (see charts.py).
            detail = wave_count_detail_for(detail_idx, sid, tf)
            if nodes and nodes[-1]["degree"] == degree:
                node = nodes[-1]
                if tf not in node["timeframes"]:
                    node["timeframes"].append(tf)
                node["pivots"] = entry.get("pivots", [])   # keep the finer (later) restatement
                node["probability_pct"] = entry.get("probability_pct")
                node["detail"] = detail or node.get("detail", {})
            else:
                nodes.append({
                    "degree": degree,
                    "timeframes": [tf],
                    "label": entry.get("label"),
                    "probability_pct": entry.get("probability_pct"),
                    "direction_bias": entry.get("direction_bias"),
                    "pivots": entry.get("pivots", []),
                    "detail": detail,
                })
        tree[sid] = nodes
    return tree


def export_interactive_chart_data(symbol: str, tf_order: list, frames: dict,
                                   chart_pivots: dict, structural_levels: dict,
                                   scenarios: list | None = None) -> dict:
    """Build the single JSON payload the interactive HTML page embeds:
    {tf_order, frames: {tf: [...ohlcv records]}, scenarios_by_tf: {tf:
    {scenario_id: {...}}}, zones: {tf: {demand_zones: [...], supply_zones:
    [...]}}, degree_tree: {scenario_id: [...]}}. Pure data assembly, no
    rendering — split out from generate_interactive_chart() so it's
    independently testable without needing Plotly or a filesystem write."""
    data = {
        "symbol": symbol, "tf_order": tf_order, "frames": {}, "scenarios_by_tf": {}, "zones": {},
        "degree_tree": _degree_tree_payload(chart_pivots, tf_order, scenarios),
    }
    for tf in tf_order:
        df = frames.get(tf)
        data["frames"][tf] = _frame_records(df)

        resolved = _resolve_panel_scenarios(chart_pivots, tf, tf_order)
        data["scenarios_by_tf"][tf] = {
            sid: _scenario_traces_payload(entry) for sid, entry in resolved.items()
        }

        data["zones"][tf] = {
            "demand_zones": [
                {"low": z["price_low"], "high": z["price_high"]}
                for z in _tf_structural_zones(structural_levels, tf, "demand_zones")[:5]
            ],
            "supply_zones": [
                {"low": z["price_low"], "high": z["price_high"]}
                for z in _tf_structural_zones(structural_levels, tf, "supply_zones")[:5]
            ],
        }
    return data


_HTML_TEMPLATE = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__SYMBOL__ — Elliott Wave (interactive)</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #f7f6f3;
    --surface: #ffffff;
    --border: #e3e0d9;
    --text: #22201c;
    --text-muted: #756f64;
    --accent: #1565c0;
    --accent-text: #ffffff;
    --btn-bg: #efece5;
    --btn-hover: #e5e1d7;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #17181a;
      --surface: #1d1f22;
      --border: #302f2b;
      --text: #ece9e2;
      --text-muted: #8f8b81;
      --accent: #5b9bf0;
      --accent-text: #0e1116;
      --btn-bg: #24262a;
      --btn-hover: #2c2f34;
    }
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; height: 100%; background: var(--bg); color: var(--text);
    font-family: "IBM Plex Sans", -apple-system, "Segoe UI", Roboto, sans-serif;
  }
  #toolbar {
    padding: 12px 18px; border-bottom: 1px solid var(--border); background: var(--surface);
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  }
  #toolbar .label {
    font-size: 12px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.06em;
    margin-right: 2px; font-weight: 500;
  }
  #toolbar .symbol { color: var(--text); font-weight: 600; letter-spacing: 0.02em; }
  #tf-buttons { display: flex; gap: 6px; }
  button.tf-btn {
    font-family: "IBM Plex Mono", ui-monospace, monospace;
    font-size: 12.5px; padding: 6px 13px; border: 1px solid var(--border); border-radius: 6px;
    background: var(--btn-bg); cursor: pointer; color: var(--text); transition: background 0.12s ease;
  }
  button.tf-btn.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
  button.tf-btn:hover:not(.active) { background: var(--btn-hover); }
  button.tf-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  #chart { width: 100vw; height: calc(100vh - 53px); }
  #meta {
    font-family: "IBM Plex Mono", ui-monospace, monospace;
    font-size: 11.5px; color: var(--text-muted); margin-left: auto; padding-right: 2px;
    font-variant-numeric: tabular-nums;
  }
  button.tree-toggle {
    font-size: 12.5px; padding: 6px 13px; border: 1px solid var(--border); border-radius: 6px;
    background: var(--btn-bg); cursor: pointer; color: var(--text); transition: background 0.12s ease;
  }
  button.tree-toggle.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
  button.tree-toggle:hover:not(.active) { background: var(--btn-hover); }

  #tree-panel {
    position: fixed; top: 53px; right: 0; bottom: 0; width: 380px; max-width: 90vw;
    background: var(--surface); border-left: 1px solid var(--border);
    overflow-y: auto; padding: 16px 18px; transform: translateX(100%);
    transition: transform 0.18s ease; box-shadow: -4px 0 18px rgba(0,0,0,0.08); z-index: 20;
  }
  #tree-panel.open { transform: translateX(0); }
  #tree-panel h2 {
    font-size: 13px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-muted);
    margin: 0 0 14px 0; font-weight: 500;
  }
  .tree-scenario { margin-bottom: 4px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
  .tree-scenario:last-child { border-bottom: none; }
  .tree-scenario > summary {
    cursor: pointer; font-weight: 600; font-size: 13.5px; padding: 8px 4px;
    list-style: none; display: flex; align-items: baseline; gap: 6px;
  }
  .tree-scenario > summary::-webkit-details-marker { display: none; }
  .tree-scenario > summary::before { content: "▸"; color: var(--text-muted); font-size: 11px; }
  .tree-scenario[open] > summary::before { content: "▾"; }
  .tree-scenario .sid-badge {
    font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 11px; padding: 1px 6px;
    border-radius: 4px; color: #fff;
  }
  .tree-scenario .prob { color: var(--text-muted); font-weight: 400; font-size: 12px; }
  .tree-degree { margin-left: 14px; border-left: 1px solid var(--border); padding-left: 12px; margin-top: 4px; }
  .tree-detail { margin: 6px 0 8px; font-size: 12px; line-height: 1.55; }
  .tree-detail .d-pattern { color: var(--text); font-weight: 600; font-size: 11.5px; }
  .tree-detail .d-pct { color: var(--text-muted); font-weight: 400; }
  .tree-detail .d-text { margin: 4px 0; color: var(--text-muted); }
  .tree-detail .d-fibs { margin: 4px 0; padding-left: 16px; color: var(--text-muted); font-size: 11.5px; }
  .tree-detail .d-fibs li { margin: 1px 0; }
  .tree-detail .d-cont { margin-top: 5px; padding: 5px 8px; border-left: 2px solid var(--border);
    background: var(--btn-bg); color: var(--text-muted); font-size: 11.5px; }
  .tree-degree > summary {
    cursor: pointer; font-size: 12.5px; padding: 5px 2px; list-style: none;
    display: flex; align-items: baseline; gap: 6px; color: var(--text);
  }
  .tree-degree > summary::-webkit-details-marker { display: none; }
  .tree-degree > summary::before { content: "▸"; color: var(--text-muted); font-size: 10px; }
  .tree-degree[open] > summary::before { content: "▾"; }
  .tree-degree .degree-name { font-weight: 500; }
  .tree-degree .tf-tag {
    font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 10.5px; color: var(--text-muted);
  }
  .tree-pivots {
    list-style: none; margin: 4px 0 6px 0; padding: 0;
    font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 11px; color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }
  .tree-pivots li { padding: 1px 0; display: flex; gap: 8px; }
  .tree-pivots .p-label { color: var(--text); min-width: 3.5em; }
</style>
</head>
<body>
<div id="toolbar">
  <span class="label"><span class="symbol">__SYMBOL__</span> — timeframe</span>
  <div id="tf-buttons"></div>
  <button class="tree-toggle" id="tree-toggle-btn">Wave structure ▾</button>
  <span id="meta"></span>
</div>
<div id="chart"></div>
<div id="tree-panel">
  <h2>Nested wave structure</h2>
  <div id="tree-content"></div>
</div>

<script>
__PLOTLY_JS__
</script>
<script>
const CHART_DATA = __CHART_DATA_JSON__;
const SCENARIO_COLORS = __COLORS_JSON__;
// Plotly renders on-chart text as SVG <text> elements with an inline
// font-family. A webfont (IBM Plex Sans, loaded async via Google Fonts —
// used for the surrounding HTML toolbar/tree panel) can leave SVG text
// invisible if the chart paints before the font finishes loading, since
// SVG text doesn't reliably reflow/fallback the way HTML text does. Use a
// plain system stack for anything Plotly itself draws instead.
const PLOT_FONT_STACK = "-apple-system, \"Segoe UI\", Roboto, Helvetica, Arial, sans-serif";

function buildTraces(tf) {
  const frame = CHART_DATA.frames[tf] || [];
  const traces = [];

  traces.push({
    type: "candlestick",
    name: tf + " candles",
    x: frame.map(r => r.date),
    open: frame.map(r => r.open), high: frame.map(r => r.high),
    low: frame.map(r => r.low), close: frame.map(r => r.close),
    increasing: {line: {color: "#26a69a"}}, decreasing: {line: {color: "#ef5350"}},
    showlegend: false,
  });

  const scenarios = CHART_DATA.scenarios_by_tf[tf] || {};
  const sids = Object.keys(scenarios).sort();
  sids.forEach((sid, i) => {
    const s = scenarios[sid];
    if (!s.pivots || s.pivots.length < 2) return;
    const color = SCENARIO_COLORS[i % SCENARIO_COLORS.length];
    const carried = s.source_tf && s.source_tf !== tf;
    traces.push({
      type: "scatter", mode: "lines+markers+text",
      name: `[${sid}] ${s.probability_pct}% ${s.direction_bias || ""}`
            + (carried ? ` (from ${s.source_tf})` : ""),
      x: s.pivots.map(p => p.date), y: s.pivots.map(p => p.price),
      text: s.pivots.map(p => p.label), textposition: "top center",
      textfont: {size: 11, color: color, family: PLOT_FONT_STACK},
      line: {color: color, width: 1.6}, marker: {color: color, size: 5},
      hovertemplate: "<b>%{text}</b><br>%{y:,.2f}<br>%{x}<br>"
                     + `${s.degree || ""} degree — ${s.label || ""}`
                     + "<extra></extra>",
      yaxis: "y",
    });
  });

  return traces;
}

function buildShapes(tf) {
  const zones = CHART_DATA.zones[tf] || {demand_zones: [], supply_zones: []};
  const shapes = [];
  (zones.demand_zones || []).forEach(z => shapes.push({
    type: "rect", xref: "paper", x0: 0, x1: 1, y0: z.low, y1: z.high,
    fillcolor: "#4caf50", opacity: 0.07, line: {width: 0}, layer: "below",
  }));
  (zones.supply_zones || []).forEach(z => shapes.push({
    type: "rect", xref: "paper", x0: 0, x1: 1, y0: z.low, y1: z.high,
    fillcolor: "#f44336", opacity: 0.07, line: {width: 0}, layer: "below",
  }));
  return shapes;
}

function themeTokens() {
  const cs = getComputedStyle(document.documentElement);
  return {
    bg: cs.getPropertyValue("--surface").trim(),
    text: cs.getPropertyValue("--text").trim(),
    muted: cs.getPropertyValue("--text-muted").trim(),
    border: cs.getPropertyValue("--border").trim(),
  };
}

function render(tf) {
  const t = themeTokens();
  const layout = {
    paper_bgcolor: t.bg, plot_bgcolor: t.bg,
    font: {family: PLOT_FONT_STACK, color: t.text, size: 12},
    margin: {t: 10, r: 10, l: 55, b: 40},
    xaxis: {rangeslider: {visible: false}, type: "date", gridcolor: t.border, color: t.muted},
    yaxis: {title: "Price", side: "right", gridcolor: t.border, color: t.muted},
    shapes: buildShapes(tf),
    legend: {orientation: "h", y: -0.08, font: {color: t.text}},
    hovermode: "closest",
    dragmode: "pan",
  };
  Plotly.newPlot("chart", buildTraces(tf), layout, {
    responsive: true, scrollZoom: true, displaylogo: false,
    modeBarButtonsToRemove: ["lasso2d", "select2d", "toImage"],
  });
  const frame = CHART_DATA.frames[tf] || [];
  document.getElementById("meta").textContent =
    frame.length ? `${frame.length} bars · ${frame[0].date.slice(0,10)} → ${frame[frame.length-1].date.slice(0,10)}` : "no data";
}

const btnContainer = document.getElementById("tf-buttons");
let currentTf = null;
CHART_DATA.tf_order.forEach(tf => {
  const btn = document.createElement("button");
  btn.className = "tf-btn";
  btn.textContent = tf;
  btn.onclick = () => setActive(tf);
  btn.dataset.tf = tf;
  btnContainer.appendChild(btn);
});

function setActive(tf) {
  currentTf = tf;
  document.querySelectorAll(".tf-btn").forEach(b => b.classList.toggle("active", b.dataset.tf === tf));
  render(tf);
}

if (window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (currentTf) render(currentTf);
  });
}

// ── Wave structure tree panel ──────────────────────────────────────────
function escapeHtml(s) {
  const d = document.createElement("div");
  d.textContent = s == null ? "" : String(s);
  return d.innerHTML;
}

function fmtPrice(p) {
  return p == null ? "?" : Number(p).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

function buildTree() {
  const container = document.getElementById("tree-content");
  const sids = Object.keys(CHART_DATA.degree_tree || {}).sort();
  if (!sids.length) {
    container.innerHTML = '<p style="color:var(--text-muted);font-size:12.5px;">No wave-count data available.</p>';
    return;
  }
  sids.forEach((sid, i) => {
    const nodes = CHART_DATA.degree_tree[sid];
    if (!nodes || !nodes.length) return;
    const color = SCENARIO_COLORS[i % SCENARIO_COLORS.length];
    const first = nodes[0];

    const scenarioEl = document.createElement("details");
    scenarioEl.className = "tree-scenario";
    scenarioEl.open = (i === 0);
    const summary = document.createElement("summary");
    summary.innerHTML =
      `<span class="sid-badge" style="background:${color}">${escapeHtml(sid)}</span>`
      + `<span class="prob">${first.probability_pct != null ? first.probability_pct : "?"}% ${escapeHtml(first.direction_bias || "")}</span>`;
    scenarioEl.appendChild(summary);

    // Nest each successive degree INSIDE the previous one -- a straight
    // chain, coarse to fine, mirroring how the analysis itself refines.
    let parent = scenarioEl;
    nodes.forEach(node => {
      const degEl = document.createElement("details");
      degEl.className = "tree-degree";
      degEl.open = true;
      const degSummary = document.createElement("summary");
      degSummary.innerHTML =
        `<span class="degree-name">${escapeHtml(node.degree)}</span>`
        + `<span class="tf-tag">${node.timeframes.map(escapeHtml).join(", ")} · ${node.pivots.length} pivots</span>`;
      degEl.appendChild(degSummary);

      // What this timeframe actually said about the count, at this degree.
      // Sourced from wave_count_history, so each node shows its OWN reading
      // rather than every node inheriting the finest step's surviving text.
      const d = node.detail || {};
      if (d.wave_position_detail || d.pattern_type || (d.fibonacci_targets || []).length
          || d.wave_continuation) {
        const det = document.createElement("div");
        det.className = "tree-detail";
        let html = "";
        if (d.pattern_type) {
          html += `<div class="d-pattern">${escapeHtml(d.pattern_type)}`
               + (d.wave_completion_pct != null
                  ? ` <span class="d-pct">${d.wave_completion_pct}% complete</span>` : "")
               + `</div>`;
        }
        if (d.wave_position_detail) {
          html += `<p class="d-text">${escapeHtml(d.wave_position_detail)}</p>`;
        }
        if ((d.fibonacci_targets || []).length) {
          html += `<ul class="d-fibs">`
               + d.fibonacci_targets.map(f => `<li>${escapeHtml(f)}</li>`).join("")
               + `</ul>`;
        }
        const wc = d.wave_continuation;
        if (wc) {
          const tg = (wc.targets || [])
            .map(t => `${fmtPrice(t.price)} <span class="d-pct">(${escapeHtml(t.ext_ratio)}x)</span>`)
            .join(" · ");
          html += `<div class="d-cont"><b>still extending?</b> `
               + (wc.extending_probability_pct != null ? `${wc.extending_probability_pct}% · ` : "")
               + `invalidated ${fmtPrice(wc.invalidation_price)}`
               + (tg ? `<br>targets ${tg}` : "") + `</div>`;
        }
        det.innerHTML = html;
        degEl.appendChild(det);
      }

      const list = document.createElement("ul");
      list.className = "tree-pivots";
      node.pivots.forEach(p => {
        const li = document.createElement("li");
        li.innerHTML =
          `<span class="p-label">${escapeHtml(p.label)}</span>`
          + `<span>${fmtPrice(p.price)}</span>`
          + `<span>${escapeHtml(p.date || "")}</span>`;
        list.appendChild(li);
      });
      degEl.appendChild(list);
      parent.appendChild(degEl);
      parent = degEl;
    });

    container.appendChild(scenarioEl);
  });
}
buildTree();

const treeToggleBtn = document.getElementById("tree-toggle-btn");
const treePanel = document.getElementById("tree-panel");
treeToggleBtn.onclick = () => {
  const open = treePanel.classList.toggle("open");
  treeToggleBtn.classList.toggle("active", open);
  treeToggleBtn.textContent = open ? "Wave structure ▴" : "Wave structure ▾";
};

// Default to the first timeframe with at least one scenario overlay, else the first tf.
const defaultTf = CHART_DATA.tf_order.find(
  tf => Object.keys(CHART_DATA.scenarios_by_tf[tf] || {}).length > 0
) || CHART_DATA.tf_order[0];
setActive(defaultTf);
</script>
</body>
</html>
"""


def generate_interactive_chart(symbol: str, tf_order: list, frames: dict,
                                chart_pivots: dict, structural_levels: dict,
                                scenarios: list | None = None) -> Path | None:
    """Build the single self-contained interactive HTML page for `symbol` —
    timeframe buttons swap the candlestick dataset; every scenario resolved
    for that timeframe (see _resolve_panel_scenarios — own capture, else
    carried forward) overlays as a distinctly colored line+marker trace,
    clickable in the legend to toggle on/off, hoverable for degree/
    probability/date detail. A separate collapsible panel shows each
    scenario's full nested degree tree (see _degree_tree_payload).
    Pan/zoom/hover are Plotly's native behavior — nothing here pre-decides
    a crop the way the static PNGs had to. Saved to
    charts/<symbol>/<symbol>_interactive.html (overwritten every run).
    Returns None (and prints a warning) if the vendored Plotly bundle is
    missing or no frames could be exported. Never raises — the caller
    wraps chart generation in try/except and a failure here must never
    break an otherwise-successful run."""
    if not _PLOTLY_JS_PATH.exists():
        print(f"  ⚠ Vendored Plotly bundle not found at {_PLOTLY_JS_PATH} — skipping interactive chart.")
        return None

    chart_data = export_interactive_chart_data(
        symbol, tf_order, frames, chart_pivots, structural_levels, scenarios)
    if not any(chart_data["frames"].values()):
        print("  ⚠ No OHLCV frames to export — skipping interactive chart.")
        return None

    plotly_js = _PLOTLY_JS_PATH.read_text()
    html = (
        _HTML_TEMPLATE
        .replace("__SYMBOL__", symbol)
        .replace("__PLOTLY_JS__", plotly_js)
        .replace("__CHART_DATA_JSON__", json.dumps(chart_data))
        .replace("__COLORS_JSON__", json.dumps(_SCENARIO_COLORS))
    )

    out_dir = CHARTS_ROOT / symbol
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{symbol}_interactive.html"
    out_path.write_text(html)
    print(f"  ✓ Interactive chart saved: {out_path}")
    return out_path
