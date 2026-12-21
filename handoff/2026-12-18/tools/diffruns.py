"""List the rows whose status, R or exit changed between two scored runs."""
import json, sys
a = {r["ref"]: r for r in json.load(open(sys.argv[1]))["results"]}
b = {r["ref"]: r for r in json.load(open(sys.argv[2]))["results"]}
key = lambda r: (r["status"], r.get("r_gross"), r.get("r_net"), r.get("exit_reason"))
n = 0
for k in a:
    x, y = a[k], b[k]
    if key(x) != key(y):
        n += 1
        print(f"  {y['market']} {str(y['signal_time_utc'])[:16]} {str(y['horizon'])[:8]:<8} {y['direction']:<5} "
              f"{x['status']} {x.get('r_gross')} {x.get('exit_reason') or ''} -> {y['status']} {y.get('r_gross')} "
              f"{y.get('exit_reason') or ''}  fill {str(x.get('fill_time_utc'))[5:16]} @ {x.get('fill_price')} -> "
              f"{str(y.get('fill_time_utc'))[5:16]} @ {y.get('fill_price')}")
print(f"  {n} row(s) changed")
