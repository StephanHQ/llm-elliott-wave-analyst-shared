# Scheduled jobs: what runs when, and how to install them

`deploy/accumulate.sh` grows the blind backtest sample, and `deploy/live_runs.sh`
produces the live signals. Three jobs:

| job | script | launchd starts it | what it does |
|---|---|---|---|
| cache | `accumulate.sh --cache-only` | weekly, Sun 03:10 | refresh `_cache/sentiment_history` |
| accumulate | `accumulate.sh` | monthly, 1st 04:10 | cache, one as-of run per symbol, import live runs, score signals |
| live | `live_runs.sh` → `live_schedule.py` | at login, every 15 min, Mon 07:30 | the weekly live analysis per symbol, which generates the SIGNALS |

The live job is the one that decides how fast this becomes answerable. Signals
are scored in R-multiples (continuous) where scenarios are binary hit/miss,
which is worth about an order of magnitude of statistical power: ~30-70
completed trades to establish a +3R mean, against 81-760 binary observations.
At ~2 signals per run and a 53% reach rate, three symbols weekly gives ~3
completed trades a week — months to a decidable n, rather than years.

Why the split: rebuilds *merge*, so the cache job can only add data — but the
exchange APIs cap at a rolling 180 days, and a date not captured before it ages
past the cap is unrecoverable. The cache must therefore run far more often than
the sampling it supports. See `docs/backtest_findings.md` §6.

## The live job: a gate that launchd starts often

launchd starts `deploy/live_runs.sh`, which hands over to
`deploy/live_schedule.py`. The gate decides what is due:

- Before Monday 07:30 (the Mac's local time) it does nothing.
- From Monday 07:30 to 23:59 it runs each of the three markets once
  (`main.py run <SYM> --profile swing`, under `caffeinate` so the Mac stays
  awake), then `import_live_runs.py`.
- A market that fails is tried again an hour later at the earliest, 6 tries at
  most.
- With no network it waits 2 minutes, then leaves the markets for its next
  start without using up a try.
- A market whose swing run was already saved this week is not run again, for
  example one you started by hand. The gate reads the save time in
  `_history/<SYM>/` (`_meta.saved_at`).
- After Monday 23:59 it logs a market still not done once as missed, and runs
  nothing more that week.

It prints nothing when nothing is due. Its state for each week is in
`_backtest_history/_accumulate_logs/live_weeks/<Monday>.json`, and its messages
are in `<date>-live.log` in the same folder.

Why a gate: launchd used to start the run once, at Monday 07:30. From 7 Sep to
14 Dec 2026 that lost 7 of 15 Mondays. Four runs started when the Mac woke and
failed at the first download, most likely before the network was up, and
nothing tried again. Three never started, because the Mac was asleep or off at
07:30: launchd runs a missed calendar job after sleep, but not after a
power-off.

To analyse one market by hand at any time:
`.venv/bin/python main.py run BTCUSD --profile swing`.

Known limits:

- The gate sees a run started by hand only once it has finished and saved its
  output. If the gate starts while such a run is still going, it runs that
  market as well, and the week has two runs of it.
- `caffeinate` cannot keep a Mac awake with the lid closed on battery. A run
  can then freeze and continue hours later with old prices (16 Nov 2026: 7
  hours). The gate counts a run that died as a try, but it cannot see one that
  froze and came back.

## Install or update (macOS, launchd)

The plists name this Mac's paths (`/Users/alisa/dev/LLM_Stock_Analyst`). On
another machine, change them first. Then, from the repository folder:

```bash
for a in cache accumulate live; do
  launchctl bootout gui/$(id -u)/com.llmstockanalyst.$a 2>/dev/null   # the old copy, if loaded
  cp deploy/com.llmstockanalyst.$a.plist ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.llmstockanalyst.$a.plist
done
```

After a change to one plist, running the loop for that job alone is enough
(`for a in live; do …`). Then check:

```bash
launchctl list | grep llmstockanalyst   # loaded, with the last exit code
./deploy/live_runs.sh --status          # this week's state
./deploy/live_runs.sh --dry-run         # what the gate would do now
./deploy/live_runs.sh --dry-run --now 2026-12-21T07:45   # ...or at another time
```

`launchctl kickstart gui/$(id -u)/com.llmstockanalyst.live` starts the gate at
once; it still runs only what is due.

launchd is used rather than cron because `crontab` on current macOS needs Full
Disk Access just to *edit* the table (it hangs without it).

## Where the repository may live

Keep it outside `~/Documents`, `~/Desktop` and `~/Downloads`. macOS protects
those folders, and a background job there fails with exit code 126
("Operation not permitted") unless `/bin/bash` is given Full Disk Access. This
repository lives in `~/dev/`, which is not protected.

## Which symbols, and why only three

`BTCUSD SPXUSD XAUUSD`. The sentiment cache holds one venue symbol's
derivatives (BTCUSDT) and one COT market (GOLD). `src/sentiment_history.py`
withholds rather than substitutes for anything else, so an ETHUSD run would be
recorded with its derivatives absent — a weaker sample entry, not a comparable
one. Adding a symbol means extending the cache first.

## Do not change the analysis config while accumulating

Runs only pool into one sample if produced the same way. `PROFILE=swing`,
`SENTIMENT=as_of`, frozen at tag `analysis-v1`. Scoring fixes are fine — they
re-score existing runs. Prompt/schema/cascade changes start a new sample.
