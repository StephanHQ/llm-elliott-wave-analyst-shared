"""Smoke test: as-of sentiment reconstruction is historical, not live."""
import warnings; warnings.filterwarnings("ignore")
from src.sentiment_history import build_sentiment_as_of, load_cache, sentiment_as_of
from src.config import resolve_symbol
from src.data import fetch_sentiment
F=[]
def check(n,c,d=""):
    print(f"  {'✓' if c else '✗'} {n}" + ("" if c else f"  {d}")); F.append(n) if not c else None

check("cache exists and covers 180 days", load_cache() and len(load_cache()["series"])>150)

btc=resolve_symbol("BTCUSD")
a,_=build_sentiment_as_of(btc,"2026-04-15")
b,_=build_sentiment_as_of(btc,"2026-07-20")
check("two dates give DIFFERENT fear&greed (not today's value pasted in)",
      a["fear_greed_index"]!=b["fear_greed_index"], (a["fear_greed_index"],b["fear_greed_index"]))
live=fetch_sentiment("crypto")
check("as-of value differs from the live value (no leak)",
      a["fear_greed_index"]!=live.get("fear_greed_index"),
      (a["fear_greed_index"],live.get("fear_greed_index")))
check("crypto derivatives reconstructed", all(k in a for k in
      ("funding_rate_latest","oi_latest_usd","ls_ratio_latest","taker_ratio_latest")))
check("funding history stops AT the as-of date",
      max(x["time"] for x in a["funding_rate_history"])<="2026-04-15",
      max(x["time"] for x in a["funding_rate_history"]))

spx=resolve_symbol("SPXUSD")
s,missing=build_sentiment_as_of(spx,"2026-06-10")
check("index derived breadth signals are produced by the LIVE code path",
      "breadth_signal_5d" in s and "breadth_5d_spread" in s)
check("vix is as-of, not today's", s["vix"]!=None and abs(s["vix"]-22.22)<0.01, s.get("vix"))
check("put_call is reported ABSENT rather than faked", missing==["put_call_ratio"], missing)
check("absent fields are named for the model", "_unavailable_fields" in s)

# The cache holds ONE venue symbol's derivatives (BTCUSDT) and ONE COT market
# (GOLD), and sentiment_as_of's fakes ignore the symbol/market they are handed.
# Without a guard, an ETHUSD backtest run is silently served BTC's funding rate
# and long/short ratio as if they were ETH's -- contamination nothing downstream
# could detect.
eth, eth_missing = build_sentiment_as_of(resolve_symbol("ETHUSD"), "2026-05-20")
check("a non-cached crypto is NOT served the cache symbol's derivatives",
      all(k not in eth for k in ("funding_rate_latest", "oi_latest_usd",
                                 "ls_ratio_latest", "taker_ratio_latest")), sorted(eth))
check("...and the withheld fields are named rather than dropped silently",
      {"funding_rate_latest", "ls_ratio_latest"} <= set(eth_missing), eth_missing)
check("the cached crypto itself still gets them",
      "funding_rate_latest" in build_sentiment_as_of(resolve_symbol("BTCUSD"),
                                                     "2026-05-20")[0])
ag, ag_missing = build_sentiment_as_of(resolve_symbol("XAGUSD"), "2026-05-20")
# Verified before the guard: cot_silver held gold's payload byte-for-byte
# ({'cot_report_date': '2026-05-19', 'cot_managed_money_net': -422} for both).
check("silver does not receive GOLD's COT under a silver label",
      not any(k.startswith("cot_") for k in ag) and "cot_silver" in ag_missing,
      (sorted(k for k in ag if k.startswith("cot_")), ag_missing))
# The guard keys off ticker ("GC=F"), NOT symbol ("XAUUSD"): keying off the
# display name silently strips COT from gold as well, which is the whole point
# of keeping it.
au, _ = build_sentiment_as_of(resolve_symbol("XAUUSD"), "2026-05-20")
check("...while gold, whose COT the cache holds, keeps it",
      "cot_gold" in au, sorted(k for k in au if k.startswith("cot_")))

# The cache builder must MERGE, not overwrite: the exchange APIs cap at a rolling
# 180 days, and individual fetches fail at random (one run lost gold + ls_ratio,
# the next recovered both and lost dxy). Overwriting makes either one permanent.
import json, pathlib, tempfile, importlib
from unittest.mock import patch
_bsh = importlib.import_module("build_sentiment_history")
with tempfile.TemporaryDirectory() as _td:
    _out = pathlib.Path(_td)
    _prior = {"2026-01-01": {"gold": 1.0, "dxy": 2.0}, "2026-01-02": {"gold": 3.0}}
    (_out/"daily.json").write_text(json.dumps({"series": _prior}))
    # this run: newer date, and gold's fetch "failed" (absent) on a date we already hold
    _fresh = {"2026-01-02": {"dxy": 9.0}, "2026-01-03": {"gold": 4.0}}
    with patch.object(_bsh, "OUT", _out), \
         patch.object(_bsh, "fetch_yf", lambda d, st: st.update(_fresh)), \
         patch.object(_bsh, "fetch_fear_greed", lambda st: None), \
         patch.object(_bsh, "fetch_funding", lambda s_, d, st: None), \
         patch.object(_bsh, "fetch_bybit", lambda s_, d, st: None), \
         patch.object(_bsh, "fetch_okx", lambda d, st: None), \
         patch.object(_bsh, "fetch_put_call", lambda st: None), \
         patch.object(_bsh, "fetch_cot", lambda st: None), \
         patch("sys.argv", ["x", "--days", "99999"]):
        _bsh.main()
    _merged = json.loads((_out/"daily.json").read_text())["series"]
    check("rebuilding keeps dates that fell outside the new window",
          _merged.get("2026-01-01") == {"gold": 1.0, "dxy": 2.0}, _merged.get("2026-01-01"))
    check("a field missing from THIS run does not erase the stored reading",
          _merged["2026-01-02"].get("gold") == 3.0, _merged["2026-01-02"])
    check("...while a fresh reading for the same date still wins",
          _merged["2026-01-02"].get("dxy") == 9.0, _merged["2026-01-02"])
    check("new dates are added", _merged.get("2026-01-03") == {"gold": 4.0})
    _meta = json.loads((_out/"daily.json").read_text())
    check("'days' describes the merged span, not the requested window",
          _meta["days"] == 3 and _meta["requested_days"] == 99999,
          (_meta.get("days"), _meta.get("requested_days")))

xau=resolve_symbol("XAUUSD")
g,_=build_sentiment_as_of(xau,"2026-05-20")
check("commodity gold/silver + yields reconstructed",
      "gold_silver_ratio" in g and "nominal_10y_yield" in g)
print()
print(f"❌ {len(F)} failed: {F}" if F else "✓ All checks passed")
raise SystemExit(1 if F else 0)
