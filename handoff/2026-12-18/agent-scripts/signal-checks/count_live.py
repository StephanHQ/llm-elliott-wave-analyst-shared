"""Apply the new final checks to the 58 stored live trade rows (final prices)."""
import json
from src.engine.validation import check_trade_geometry, validate_rr

rows = []
for m in ["BTCUSD", "SPXUSD", "XAUUSD"]:
    for line in open(f"_history/{m}/trades.jsonl"):
        rows.append(json.loads(line))
print("rows:", len(rows))

geo_fail, rr_fail, rr_fail_any, below3_stored = [], [], [], []
for r in rows:
    sig = {k: r[k] for k in ("direction", "entry_zone", "stop_loss", "targets")}
    sig["risk_reward"] = r.get("risk_reward_stated")
    probs = check_trade_geometry(sig)
    rr = validate_rr(sig)
    key = (r["run_id"], r["signal_id"])
    rec = dict(key=key, stored_blended=r["risk_reward_blended"], stored_best=r["risk_reward_best"],
               blended=rr.get("blended_rr"), best=rr.get("best_rr"), risk=rr.get("risk_points"),
               probs=probs)
    if probs:
        geo_fail.append(rec)
    if not rr.get("meets_minimum"):
        rr_fail_any.append(rec)
        if not probs:
            rr_fail.append(rec)
    if r["risk_reward_blended"] is not None and r["risk_reward_blended"] < 3.0:
        below3_stored.append(rec)

def show(title, recs):
    print(f"\n{title}: {len(recs)}")
    for x in recs:
        run, sid = x["key"]
        print(f"  {run:22s} {sid:38s} blended stored {x['stored_blended']!s:>6} final {x['blended']!s:>6} | "
              f"best stored {x['stored_best']!s:>6} final {x['best']!s:>6} | risk {x['risk']}"
              + (f" | {x['probs'][0]}" if x["probs"] else ""))

show("Fix A, geometry fails (rejected)", geo_fail)
show("Fix B, R:R < 3.0 on final prices, geometry OK (rejected)", rr_fail)
show("R:R check alone fails, whatever the geometry", rr_fail_any)
show("stored risk_reward_blended < 3.0 (the brief's count)", below3_stored)
a = {x["key"] for x in geo_fail}; b_any = {x["key"] for x in rr_fail_any}
print("\noverlap Fix A and R:R-alone:", sorted(a & b_any))
print("rejected in total:", len(a | {x['key'] for x in rr_fail}), "of", len(rows),
      "-> trades left:", len(rows) - len(a | {x['key'] for x in rr_fail}))
bgt = [x for x in rows if (x["risk_reward_blended"] or 0) > (x["risk_reward_best"] or 0)]
print("stored rows with blended > best:", [(x["run_id"], x["signal_id"]) for x in bgt])
