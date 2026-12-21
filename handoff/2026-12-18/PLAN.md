# Public repo for the Elliott wave AI system: plan

Status: STOPPED on 18 Dec 2026, 17:26 Mac time (CET), at Stephan's word ("dont analyze now", "i dont want to use
usage for this now"): no Claude analysis runs until he says so. Of "up to 7": items 1-4 DONE (fix 17 8724d45, fix 18
1a1972c, final numbers in tools/final/, review with finding 1 fixed in 7ee424c). Item 5 STOPPED part-way: BTC and
S&P finished, gold was killed in its first calls (see the item 5 line below). Items 6 and 7 NOT done. Checked at
the stop:
- release-fixes is at 7ee424c, not merged into the live checkout;
- the live checkout is on main 609fa37 with only his historical_analysis.py change (and a .DS_Store);
- no test process and no `claude -p` is running; the launchd jobs are unchanged (old code).
- PUSHED at his word (18 Dec, "push to main", "do it"), so a fresh clone on a new laptop has everything:
  release-fixes plus one commit with a dated copy (handoff/2026-12-18/: the record, this plan, the tools, the
  price snapshot, the Test 1 and test-run results) went to GitHub's main as a fast-forward (no force). The live
  checkout's main ref and files are NOT changed: the Monday job runs the local files and nothing pulls from GitHub.
  Claude's memory (all project memory folders + ~/.claude/CLAUDE.md) is copied to the SSD:
  /Volumes/ATM_project/Claude memory/2026-12-18/.
Before going on, ask him: Monday 21 Dec 07:30 runs the weekly analysis (3 markets, Claude usage) with the OLD code
unless item 6 is done or the job is paused - leave it, merge first (item 6), or pause it?
No agents (his word, 17 Dec): work by hand in this chat.

Earlier pause (17 Dec afternoon): the four agents stopped. Their work is in release-fixes now (fix/test1-scoring
and fix/scorer merged, the runs fixes 11-13 redone by hand); their notes stay in wt/<agent>/HANDOFF.md. Decisions 1 and 2 are taken; 3 was explained and is still open.

## Resumed 17 Dec evening, no agents (his word: "continue but use no agents")

All work now happens in `wt/integration` (branch release-fixes). fix/test1-scoring and fix/scorer are merged into it
(b058d1b, 7123644). `_history` was copied in from the live checkout; all data folders match the live checkout.
Tools: `tools/run_tests.sh <wt> <label> tests…` (offline, fake `claude`), `tools/score_snapshot.sh <wt> <label>`
(scores the snapshot into `tools/waterfall/<label>.json`), `tools/diffruns.py a.json b.json`. Proof trees (code
before a fix + the new test) are in `tools/proof/`; commit texts in `tools/commit_*.txt`.

Waterfall on the snapshot (30 trades +43.35R at the merge):

| Commit | Fix | Trades | Total R |
|---|---|---|---|
| 7123644 | merge (fixes 1-4, 7) | 30 | +43.35 |
| fd4687b | 8: trail from the ATR before the fill | 30 | +41.69 |
| afbb92e | 9: hourly bars, gap exits at the open, 2000 h time limit, complete bars | 31 | +35.33 |
| b0fbe4b | 5: order types (limit at zone middle, stop at break level, market) | 21 | +21.55 |
| be9a0bd | 6: stop counts in the fill's bar | 21 | +21.77 |
| 9118538 | 5b: scaled entries at the signal's own entry levels (default) | 30 | +27.00 |
| fe531c0 | 10: costs (BTC 0.10%, SPX 0.5 pt, XAU 0.30) | 30 | +25.12 net (+27.00 gross) |
| af9a70f | issue time of delta-run signals from the run files | 30 | +25.03 net (+26.91 gross) |

Also done: f3d77c1 (history.py: output named by save time, issued_at in trades.jsonl), a0b9f9a
(test_stop_placement.py counts every closed trade). Scorer part of step 1 is complete.

Runs fixes:
- 45cca91 fix 11a: src/data.py retries price downloads (required 15/30/60/120/240 s, optional 5/15 s) and says why
  one fails; test_price_download.py.
- a598fdc fix 11b/c: deploy/live_schedule.py, a gate launchd starts at login, every 15 min and Mon 07:30. Each market
  once from Mon 07:30, hourly retries (6 max) until Mon 23:59, no try used without network, a swing run already
  saved this week (`_meta.saved_at` in `_history/`, not `_store`'s last_run_at, which a delta run carries over) is
  not repeated, import after each round with a success, missed logged once. live_runs.sh execs the gate; plist gains
  RunAtLoad + StartInterval 900; SCHEDULING.md rewritten (install = bootout, cp, bootstrap; check with --status and
  --dry-run). test_live_schedule.py: 32 checks; on the old tree the gate sections cannot run and 3 template checks
  fail. The logs confirm the history: 7 Sep-14 Dec, 8 of 15 Mondays ran; lost 5 Oct, 7 Dec, 14 Dec (never started)
  and 26 Oct, 2 Nov, 9 Nov, 23 Nov (late wake-up start, "possibly delisted" at the first download).
  The gate is NOT installed: the plists go in by hand after the merge into main. 2de5ed0 adds two known limits to
  SCHEDULING.md (a by-hand run is seen only once saved; a lid-closed freeze comes back with old prices).
- ba810b1 fix 12: MODEL = "claude-opus-5-5[1m]" (the exact string in the 30 Nov/1 Dec transcripts; for Sep to
  mid-Nov the model is NOT known: MODEL was None and nothing recorded it, transcripts are kept ~30 days). Prices
  were Sonnet's; now Opus 5.5 ($4/$20, read $0.20, write $5 at 5 min and $8 at 1 h; the CLI writes only 1-hour
  entries). Usage keeps modelUsage keys and total_cost_usd. `_meta`, `_backtest_meta` and the cost log record
  model, effort, profile. test_model_pin.py: 15 checks; 12 fail on the old tree.
  Cost, verified from the transcripts counting each message once: the 30 Nov weekly run (3 markets, 21 sessions,
  25 calls) = $7.83 at the old prices, exactly what the run files say, and $13.44 at Opus 5.5 prices (~$4.50 a
  market). Transcript lines repeat usage per content block, so sum by message id.
- 8e13c8f fix 13: src/engine/call_records.py. Each CLI attempt in a run writes
  `_history/<SYM>/<run_id>/calls/NNN_<label>.json` (as-of runs: `_backtest_store/<SYM>/<run_id>/calls/`): exact
  prompt, system prompt by hash (text once per run), argv with placeholders, model asked/answered, effort, CLI
  path+version, raw stdout/stderr, outcome, usage, total_cost_usd, resumed session, times. Secrets redacted (env
  *KEY*/*TOKEN*/*SECRET*/*PASSWORD* values, sk-ant-, Telegram tokens; never numbers). contextvar binding
  (@scoped + bind), lazy folders, numbering continues on resume, os.link (no overwrite), never raises. `_meta.llm` /
  `_backtest_meta.llm` = summary. Calls outside a run are not recorded. test_call_records.py: 29 checks with a fake
  claude on PATH, incl. real run_analysis_cascade and run_historical_analysis; the old tree cannot import it.
  Size ~3 MB a run, ~470 MB a year.
- Merge note: historical_analysis.py now differs from his uncommitted live copy (which equals 658574a). Before the
  merge into main, check that and drop his copy (it is already in the branch).

Runs fixes 11-13 are complete.

Integration follow-ups:
- d552fa0 follow-up 1: rejected signals go to trades.jsonl (issued false, rejected_by, reasons,
  proposed_signal_type), live and past-data runs. validation.final_check() is the one decision; the scorer's
  checks_of() re-runs it on every issued row's own prices (never the stored R:R). summarize(): top level = all
  issued; pass_checks; fail_checks (shadow trades, by_check). An issued row never repeats a rejected one.
  backtest_signals.py prints a Checks column + both groups; test_stop_placement.py issued only.
  test_rejected_signals.py 46 checks (1 control passes on the old code). Snapshot `tools/waterfall/fu1_checks`:
  all issued 58 rows, 30 trades, +25.03R net (unchanged); pass 43 rows, 23 trades, +21.26R net; fail 15
  (3 geometry, 12 under 3:1), 7 trades, 6 won, +3.77R net.
- b3074aa follow-up 2: config.REJECT_ENTRY_BEYOND_INVALIDATION = True (switch). final_check: geometry, then
  "wave_invalidation" (any zone end or entry level at/beyond confirmation_levels.wave_invalidation_price), then
  3:1. Adds 1 of the 58 rows: SPX swing 14 Sep (entry 7690.12 > inv 7681.19; it lost -0.82R net). Snapshot
  `fu2_invalidation`: pass 42 rows, 22 trades, +22.08R net; fail 16 (3 geometry, 1 invalidation, 12 R:R),
  8 trades, +2.95R net. TELL STEPHAN in the checkpoint (switch, default on). test_signal_checks.py section 10
  (14 checks, 7 fail on the old code).
- 6826e76 follow-up 3: model instructions version "2026-12-18" (config.PROMPT_VERSION, in _meta and
  _backtest_meta): system_prompt.md signals bullet + hard rule 6 (3:1 from the zone middle to the average
  target), price-order bullet + hard rule 12; payload._risk_reward_rule() for both builders; RR_REJECT_BELOW /
  RR_WARN_BELOW deleted. test_prompt_version.py pins sha256 of system_prompt.md + payload.py per version
  (an unversioned edit fails). For the public repo: live runs 17-26 Aug used the prompt files as of dba67da,
  27 Aug-30 Nov as of dcfee73 (verify per run when exporting).
- 277718b follow-up 5: the Telegram message and the console show "RR 3.5:1 (best case 10.0:1)", the measure the
  checks apply first, never best_rr alone. test_signal_checks.py section 11 (3 checks, 2 fail on the old code).
- 0609b48 follow-up 6: post_process_signals = prices present (incomplete_prices) -> EW recalculation -> on the
  final prices _structure_checks (entry, stop, targets, confirm; recorded + _validations) and _final_checks
  (entry_zone REJECT first, then geometry, invalidation, 3:1). Only NEW/UPDATE can be rejected anywhere (an
  INVALIDATED withdrawal was turned into NO_TRADE by the first pass). validate_stop_structural looked on the far
  side of the stop; now the protected side (above a LONG stop, below a SHORT one), still a warning only. Replay of
  the 57 stored rows with a run file (`tools/fu6_replay.py`): 57/57 stops and targets near structure, no entry
  REJECT, 16 fail the final checks as in the scorer; `fu6_structure` snapshot 0 rows changed. Section 12: 18
  checks, 11 fail on the old code, 7 controls pass.

Found while doing follow-up 6 (follow-up 8): the model's own withdrawals (signal_type INVALIDATED) reach nothing.
store.py keeps the withdrawn signal ACTIVE; telegram.py sends only NEW/UPDATE; recorded_signals() does not write it.
Live data: 4 withdrawals of 3 BTC signals, all in the pre-cascade runs (18 Aug 10:01 delta run: the 17 Aug swing
long; 22 Aug 17:29 full run: the 17 Aug and 18 Aug swing longs and the 18 Aug intraday long). All three had exited
in the scorer before 22 Aug; only the 17 Aug swing long was open at its first withdrawal (25 % filled at 64029.64,
price 64134.7): +0.90R net as scored, about 0 if closed then.
DECIDED: no code change. Since 26 Aug every run (live and past-data) goes through the cascade, whose signals step
offers only NEW | UPDATE | NO_TRADE (0 of 30 cascade runs withdrew; the schema still allows INVALIDATED and
system_prompt.md still lists it); past-data runs have no prior signals; confirm.py's loop runs only in the cloud
scheduler, not on the Mac. The withdrawals were never delivered, so the score rightly keeps the trades as delivered.
Write-up: say so, with the one trade. Later, if wanted (a method change, new prompt version): let the signals
step withdraw and pass it on (store.py status, Telegram, a withdrawals record the scorer applies).

18 Dec, his word "okaz do it up to 7" (= items 1-6 of the list: fixes 17 and 18, the final numbers, the
self-review, one test run per market on his subscription, the merge into main with the new Monday schedule; then
7 = he sees the final numbers). Still no agents.
- 8724d45 fix 17 DONE: src/baseline.py (mirror_signal, mirror_rows, coin_flip exact + draws, baseline_report,
  coin_flip_baseline), backtest_signals.py --baseline [--draws N] [--seed S]. Added beyond the design: a second,
  stricter coin unit, one coin per market and day (a day's signals on a market share one view, so one coin each
  overstates the evidence), and the exact distribution over all combinations in cents of R (the draws must agree).
  Snapshot `fu17_baseline` (0 rows changed): all issued +25.03R vs coin mean +3.09R, share >= real 1.5% per signal /
  3.0% per market-day; without the largest +6.65R vs -5.45R: 3.1% / 4.3%; passing checks 5.2% / 7.4%, without the
  largest 10.4% / 10.9%; BTC 20% / 25%, SPX 18% / 33%, XAU 0.4% / 0.2%. test_baseline.py 66 checks (the commit
  message says 70: miscounted; old code: all new fail, 3 controls pass). Limit for the write-up: it tests direction
  against a coin, not against "follow the trend".
- 1a1972c fix 18 DONE, and narrower than first thought. CORRECTION: Test 1 was NOT affected (its race starts with
  the next day's daily bar, `bars.index > as_of`, where the data ended), so it needs no re-score. Two kinds of as-of
  run exist: past-data runs (Test 1, AB_*, HI_*, made 27-28 Aug for older dates: price = the as-of day's close, data
  to 24:00 UTC for BTC) and same-day runs (the monthly accumulate job on the 1st, saved 01:25-09:39 UTC: price = the
  latest at the run). Rule now: issued at the close of the as-of day's daily bar (config.AS_OF_DAY_CLOSE: crypto
  24:00 UTC, index 16:00 NY, commodity 17:00 NY, unknown types end of day UTC) or at the save time if earlier
  (backtest.as_of_issue_time); historical_analysis.py writes it (timestamp, issued_at, issued_at_source, run_id) and
  analyzed_at; load_signals times old as-of rows from their run file's generated_at in the sibling _backtest_store.
  Live snapshot 0 rows changed. The 17 as-of trades (all same-day runs, Sep-Dec 2026): 10 trades +4.10R net with the
  16:00 stamps -> 9 trades +0.43R net (SPX intraday LONG 1 Nov +4.47R expires before its fill). test_as_of_time.py 24
  checks (commit says 25: miscounted; old code: 12 fail, 4 controls pass). All 14 offline test files pass.
- Item 3 DONE (18 Dec): tools/final/final_numbers.py WORKTREE SNAPSHOT TOOLS (offline, ~5 s) writes
  tools/final/final_numbers.json + .md; it cross-checks itself against waterfall/fu18_timing.json and
  fu18_asof_new.json (both equal). Test 1 and blind numbers re-run offline (tools/final/test1.txt, blind.txt,
  *_exclusive.json) and match the handoff. Headlines: all issued 30 trades, 15 won, +25.03R net (+26.91 gross,
  costs 1.88R), without the largest +6.65R; passing checks 22 trades +22.08R, without the largest +3.70R; BTC
  +16.70R but -1.68R without its largest, SPX -0.01R, XAU +8.34R (7 of 7 won); by exit month Aug +17.85R (7
  trades), Sep-Dec +7.18R (23 trades); largest drop 3.33R, longest losing run 4. Coin flip (per signal / per
  market-day): 1.5% / 3.0%; without the largest 3.1% / 4.3%; passing checks 5.2% / 7.4%. Pullbacks at the zone
  middle instead of the entry levels: 21 trades +19.88R (+2.56R without the largest), coin 4.5%; breakouts at the
  zone edge: 3 orders move, no result changes. Monthly as-of runs: 9 trades +0.43R (2 won). Withdrawn trade
  (follow-up 8): +0.90R as scored, about +0.01R if closed at the withdrawal. 1R = the full plan's risk (every
  entry order filled at its price, then stopped), not the zone middle.
- Item 4 (self-review of 609fa37..release-fixes, by hand) DONE except one fix. Read in full: deploy gate +
  plist + live_runs.sh, engine (cli_client, call_records, claude, cost, display, orchestrate, telegram, history,
  payload, validation), config, prompt, ew_math, smc_conditions, data.py, historical_analysis.py, the scorer's
  trade simulation, fills, entry orders, trail, repeats, checks, UTC bars, Test 1's race and fair game. No
  number-changing defect. FINDING 1 (to fix before the public repo; not on the Mac's path): src/log_rotation.py
  run_maintenance (only in `main.py start` and scheduler.py, every 6 h; never in `main.py run`, which is why the
  17 Aug run files still exist) deletes _history/<SYM>/*.json older than 90 days and rotates a market's
  trades.jsonl away past 10 MB, i.e. the record the scorer reads. Fix in progress: run_maintenance rotates only
  the store logs (_cost_log, _confirm_log); test_log_rotation.py WRITTEN (worktree, uncommitted, not yet run).
  Next: prove it fails on the current code (tools/run_tests.sh <wt> fu19_before test_log_rotation.py), change
  src/log_rotation.py (drop cleanup_old_history and the per-asset rotation; update the docstring), run it and
  the full suite (15 files), commit. Cosmetic, left: entry_order's docstring still says pullbacks enter at the
  zone middle; S&P's last hourly bar of a session is 30 minutes but treated as 1 hour (expiry checks a little
  stricter, never looser).
- 18 Dec ~17:10: disk freed at his word (11 GB; see memory mac-diskguard). FINDING 1 FIXED: 7ee424c "Never delete or
  rotate away the record in the production loop" (test_log_rotation.py 5 checks; old code: 4 fail, control passes;
  full suite 15 files pass, guard 0; tools/commit_fu19.txt). Item 4 DONE.
- Item 5 STOPPED 18 Dec 17:26 Mac time (CET) at his word ("dont analyze now"). summary.log: BTCUSD 16:57-17:10 exit 0
  (831 s), SPXUSD 17:10-17:21 exit 0 (654 s), XAUUSD started 17:21 and was killed by hand (python 45970 ignored
  SIGTERM and started a new claude -p; SIGKILL on python first, then the call; zsh does not split "kill $ALL", so
  the first tries did nothing). import_live_runs.py NOT run. The test copy's data (with the partial gold folder
  _history/XAUUSD/XAUUSD-20261218T1621) is copied to testrun-20261218/data/ (36 MB). To finish later (his go): check
  the BTC and SPX runs as listed below (reading files only), and run gold alone.
  Was: started ~16:57 Mac time, background: tools/testrun/run3.sh on an isolated copy on the internal disk
  (scratchpad testrun/ = git archive 7ee424c + rsync of the live _store, _history, _cache, _backtest_*, charts),
  main.py run <SYM> --profile swing for BTCUSD, SPXUSD, XAUUSD under caffeinate in launchd's plain environment (no
  --telegram: nothing is sent; no API key in the env), then import_live_runs.py; results + data copied to
  claude-scratch/elliott-public-repo/testrun-20261218/ (summary.log, <SYM>.log, import.log, data/). Check after: exit 0
  each, _meta.model / effort / prompt_version "2026-12-18" / profile / llm in the run files, calls/ records with
  models_reported claude-opus-5-5, final checks applied (rr_validation, rejected rows issued false), trades.jsonl rows
  with issued_at, the import.
- Item 6 checked, not done: live checkout on main 609fa37, his historical_analysis.py == 658574a (in the branch),
  release-fixes 7ee424c fast-forwards main; installed cache and accumulate plists == branch, only live differs. Steps:
  git checkout -- historical_analysis.py; git merge --ff-only release-fixes; then for live only: bootout, cp, bootstrap
  (SCHEDULING.md); check launchctl list, ./deploy/live_runs.sh --status and --dry-run --now 2026-12-21T07:45.
  RunAtLoad starts the gate at once: Friday = after the cutoff of the week of 14 Dec, so it logs that week's markets
  as missed once (true: 14 Dec never started).
- (resolved) BLOCKED 18 Dec ~16:40 Mac time (CET; the Mac clock is on CET, so "Dubai" times written before may be Mac
  time too): the Mac's internal disk is full (0.1-0.35 GB free since 17 Dec 10:15; the disk
  guard finds nothing it may clean and told him "Restart VS Code: that gives back about 2 GB"). Commands fail at
  random (ENOSPC on /tmp/claude-501). Items 5 (test runs: Claude writes its session files to ~/.claude on the
  internal disk) and 6 (merge into ~/dev/LLM_Stock_Analyst) wait for space. Monday 21 Dec's live runs also need
  space (run files, call records ~3 MB a run, Claude's session files), old code or new. Nothing deleted.

Next (resume here):
1. Fix 17, the random baseline. DONE (8724d45), see above. Design as decided:
   - new src/baseline.py. mirror_signal(sig, around): the opposite trade at the same distances from the price when
     it was issued (around = price_at_signal): x -> 2*around - x for entry_zone, stop_loss (and stop), targets
     (numbers, or dicts' "price"), confirmation_levels entry_levels[].price, break_level and
     wave_invalidation_price; direction flipped; price_at_signal, times, validity, entry_model and sizes kept. So
     a pullback stays a pullback (limit above the market instead of below) and R:R and costs stay about equal.
   - mirror_rows(rows): a repeat row (find_repeats) is mirrored around its FIRST row's price, so the twins keep the
     same repeat structure. Score real rows and twins with score_signals on the snapshot.
   - Per row: a = r_net if status "filled" else 0; b = the twin's. A draw takes a or b by a fair coin per row; total
     = sum. 100,000 draws, numpy default_rng(seed 20261218). Exact mean = sum((a+b)/2), var = sum(((a-b)/2)**2).
     Report the real total, the draw mean, 5th/50th/95th percentiles, the share of draws at or above the real total,
     and the all-twins total. Groups: all issued; passing today's checks; each with and without the largest trade
     (BTC 18 Aug swing long, +18.38R net).
   - backtest_signals.py --baseline [--draws N] [--seed S]: prints it and puts it in the --out JSON.
   - test_baseline.py (known answers): a mirrored LONG pullback is a SHORT pullback at the mirrored prices; a winner's
     twin on a symmetric price path loses; repeats keep their structure; exact mean/variance match the draws; same
     seed same result. Prove it fails on the code before (defensive import). Then the full suite + snapshot.
2. Fix 18 DONE (1a1972c), see above; the text below is the first, partly wrong reading. (confirmed 17 Dec, was "name it in the report"): past-data runs are timed at 16:00 UTC on their as-of
   day (historical_analysis.py: analyzed_at and the trades.jsonl timestamp), but truncate_df keeps the daily bar
   of that day and get_price_at_date takes its close as the current price (BTC 1 Jul 2024: 62851.98, the close at
   24:00 UTC, 8 hours later). So Test 1 and any as-of trade start before the end of the data the model saw. Time
   them at the end of that day's daily bar (BTC 24:00 UTC; SPX and gold the New York close), re-score Test 1. No
   model calls. Known-answer test, proven on the old code.
3. The re-score write-up: all issued vs passing the checks, the baseline, sensitivity to BACKTEST_PULLBACK_ENTRY
   "zone_middle" and BACKTEST_BREAKOUT_TRIGGER "zone_edge", and follow-up 8 (the one withdrawn trade).
4. A self-review of the whole diff (by hand, no agents), then the checkpoint report to Stephan (numbers, cost
   $13.44 vs $7.83 per weekly run, the unknown model for Sep to mid-Nov, the gate, the invalidation switch, the
   prompt version and the two prompt texts of the live period).
Follow-up 4 (schema field for the retraced leg) is later; 7 is done by checks_of.

## How to resume

1. Check that the SSD is mounted. `git -C ~/dev/LLM_Stock_Analyst worktree list` should show the live checkout (main)
   and wt/integration, wt/scorer, wt/signal-checks, wt/runs and wt/test1-scoring.
2. Read wt/scorer/HANDOFF.md, wt/runs/HANDOFF.md and wt/test1-scoring/HANDOFF.md, plus each worktree's `git status`
   and `git log release-fixes..HEAD`. Unfinished changes are left uncommitted in the worktrees, and helper scripts
   are in wt/<agent>/agent-notes/.
3. Finish each part, either with a new Opus agent (the original brief below + its HANDOFF.md) or by hand. Then
   continue with "Next" in the State section.
4. Nothing live has changed:
   - the live checkout is still on main, with his historical_analysis.py change uncommitted there;
   - the launchd jobs are unchanged, so Monday 21 Dec runs the old code as before;
   - nothing has been pushed to GitHub.
5. Still open with Stephan: decision 3 (sealed weekly signals).

## State (17 Dec 2026)

- **Work branch** `release-fixes` in ~/dev/LLM_Stock_Analyst. Its first commit, 658574a, is his 1 Sep fix, committed
  unchanged. The live checkout stays on main with that file still modified: after the merge, check its content
  matches and restore it.
- **Worktrees** (SSD): `wt/integration` (release-fixes), plus `wt/scorer`, `wt/signal-checks`, `wt/runs` and
  `wt/test1-scoring` (branches fix/*). Each holds a copy of the data folders.
- **Price snapshot:** `data_snapshot/` (hourly bars from 1 Jul to 17 Dec 2026, UTC, with fingerprints in
  snapshot.json), made by `make_price_snapshot.py`. All scoring uses it.
- **Four Opus agents (max effort) did the work; all four stopped on 17 Dec.** Their scopes, for a new agent's brief:
  - scorer: fixes 1-3, 5-10 and the scorer side of 4;
  - signal-checks: fix 4 at signal creation, and fix 15;
  - runs: fixes 11-13;
  - test1-scoring: fix 16.
- **Next:**
  1. Merge the fix branches into release-fixes and run every test.
  2. Re-score August to November on the snapshot.
  3. Fix 17, the random baseline, on the fixed scorer.
  4. A fresh review agent goes over the whole diff.
  5. Checkpoint report to Stephan with the new numbers.
  6. One test run per market on his subscription.
  7. Merge into main, restore his live file, and install the new launchd plists by hand.

He asked for this on 17 Dec 2026:
> "i want to create a public github repo, which i can show traders of a hedge fund (they are experienced but are not
> programmer, algo or quant traders). make a plan of what we should insert there. also all mentioned bugs should be
> taken care of before we create this repo to show them. it should be a new separate repo. it should be possible to
> replicate this kind of trading by using this repo. i know llm is not 100% deterministic but the way we worked in
> there can be reproduced."

## Goal

The repo serves two kinds of reader:
- **A trader** reads the front page in 10 to 15 minutes. It says what the system does, how a signal looks, what came
  out and where it fails.
- **A technical colleague** can reproduce every number with one command. They can also run the system on their own
  Claude account.

## Ground rules

- **A new repo with a fresh history.** It lives on the SSD, at `/Volumes/ATM_project/<name>` (global CLAUDE.md rule).
  It is never a fork or a copy of `~/dev/LLM_Stock_Analyst`, so nothing from that project's history goes public.
- **The weekly launchd jobs keep running** from `~/dev/LLM_Stock_Analyst` on the internal disk. That repo is the only
  one excepted from the SSD rule, and the SSD's USB adapter drops out.
- **So the fixes land there first**, on a branch, with tests. The public repo is then filled from it by an export
  script, which copies an allowlist of files and rewrites paths. It also runs a secret scan and runs the tests and the
  reproduction in the public folder.
- **Nothing goes public** until every item in step 1 is fixed, tested, re-scored and reviewed, and Stephan has given
  his final OK.
- **Creating the repo on GitHub is his last step.** The gh CLI is not installed, so it is done through GitHub Desktop
  or the web, after that OK.

## Step 1: fix everything, in `~/dev/LLM_Stock_Analyst`

Each fix gets a known-answer test. The test is proven to fail on the old code and to pass on the new.

### Scoring (src/backtest.py, backtest_signals.py, import_live_runs.py, src/engine/history.py)

1. **Only 60 days of prices** (`BACKTEST_OHLCV_PERIOD = "60d"`, `yf.download(period=...)`). Play each signal from its
   own time, and load enough history before it for the ATR.
2. **Re-runs stored as new rows in trades.jsonl, so 6 repeats were counted twice.** Count each signal once. The
   identity is: market, horizon, direction, zone, stop and targets, within one validity window.
3. **`validity` is ignored.** A trade must open within the signal's time limit. Otherwise the result is "expired, never
   entered".
4. **A stop inside the entry zone is accepted.** Three signals had one, two of them because
   `ew_math.post_process_ew_signal` moved the zone past the stop. Reject such a signal where it is made (ew_math /
   validation), and never score it.
5. **A bar entirely beyond the zone still fills, at the zone edge.** The entry check looks at one side only (LONG
   `l <= zone_high`, SHORT `h >= zone_low`). Fill only when the bar's range overlaps the zone, at a price the bar
   really traded.
   - Respect the entry type. A pullback into the zone is a limit order. A breakout (`ew_count_break_confirm`) is a stop
     order.
   - Carry `entry_trigger` into trades.jsonl. The run files have it, but `src/engine/history.py` (save_history),
     which writes trades.jsonl, drops it. (The earlier brief wrongly named import_live_runs.py.)
6. **The entry bar is never checked** (the loop starts at j=1). Check the stop and the targets on the entry bar too,
   with the worst case first.
7. **Time zone.** `tz_localize(None)` on New York-time ^GSPC and GC=F data shifts S&P 500 and gold bars by about 4
   hours. Use UTC everywhere.
8. **The trailing stop.** It intends 1.5 × ATR(14), but the ATR is used only if `entry_bar_idx >= 14` (backtest.py:340).
   Otherwise it falls back to 0.75 × risk (backtest.py:132), which happened on 28 of the 30 trades. Compute the ATR
   from the bars before entry.
9. **The best-case order inside a bar.** The trailing exit is credited at `max(entry, h - dist)` on the same bar that
   made the high. Score on hourly bars. When one bar touches both a new high and the trail, assume the worse order.
   On the 18 Aug Bitcoin trade, +23.3R becomes about +16R to +21R.
10. **No trading costs.** Add a cost per market for spread and fees, set in config and shown in the results.
    Tight stops make this matter: 0.1% round trip on the 18 Aug Bitcoin trade (risk 185 USD at about 64,100) is about
    0.35R.

### Running

11. **The Monday job.**
    - 4 of 15 Mondays failed because yfinance returned empty data. Add retries with backoff, then a second source.
    - 3 Mondays did not start, because the Mac was off or asleep at 07:30. Add a catch-up run at the next wake or
      login on the same day.
    - The jobs are in `deploy/live_runs.sh` and the plists `com.llmstockanalyst.*`.
12. **The model is not pinned** (`MODEL = None` in src/config.py). Pin the model and the effort in config, and write
    both into every run file. The default is `claude-opus-5-5`, which is what ran on 30 Nov, at `low` effort.
13. **Raw answers are not stored.** Run files hold the parsed results and a `data_hash`, but not the exact input or the
    full answer. Store both for every call, so that from now on the whole chain from answer to statistics replays.
14. **Commit his uncommitted 1 Sep fix** in `historical_analysis.py`. Its file time is 2 Sep 01:41 Dubai.

### Method

15. **The 3:1 rule** (prompt: "minimum 3:1, no exceptions"). The code checks it only on `best_rr`: from the better end
    of the zone to the farthest target (validation.py:57). It rejects a signal only if `best_rr` and `blended_rr` are
    both below 1.5. Enforce it on the measure Stephan chooses (decision 2), and show the old signals both ways.
16. **Test 1, the probability scoring** (backtest_scenarios.py:403-410 and 472). Each count runs its own level race,
    so several alternatives can "win" at once. That makes the Brier score and the calibration unfair to the model.
    Re-score the stored past-data runs so that the alternatives compete and exactly one can come first. This needs no
    new model calls. The training-cutoff leakage stays a stated limit.
17. **There is no random baseline.** Build random signals at the same times with the same stop and target geometry
    and random direction, many draws per signal, scored by the same scorer. Report where the real result lies in
    that distribution.

### Then

- Re-score August to November with the fixed code.
- **Checkpoint with Stephan.** He sees the final numbers before anything else is built. They will most likely be
  lower, through item 9 alone. If the edge disappears, he decides whether it is still worth showing.
- Make a new version of the technical report (`…_20261217` → next date) with the final numbers.
- Correct the trader version too: it still says "Since March 2026" and has the old numbers.

## Step 2: what goes into the public repo

```
README.md                for traders: what it is, one signal with its chart, results with honest limits, what was fixed, disclaimer
docs/how-it-works.md     the method in plain words: the Elliott rules used, the 7 calls of a run, how a signal is made and checked
docs/scoring-rules.md    how a paper trade opens and closes: every rule in one sentence, each linked to its test
docs/results.md          all trades, per market, with and without the largest trade, against the random baseline, with costs
docs/what-was-fixed.md   the 17 problems, before and after, in plain words
docs/run-it-yourself.md  install, Claude access, first run, weekly schedule, cost, own data
docs/report.pdf          the technical report with the final numbers
prompts/                 the exact prompts, versioned (each run file names the version)
src/                     the cleaned code (analysis, checks, scorer, statistics, charts)
runs/                    every recorded run from Aug to Nov 2026, and the raw answers from now on
results/                 trades.csv, one PNG chart per trade, statistics
tests/                   known-answer tests for the scorer and the checks
reproduce.py             one command: recorded runs → signals → trades → statistics → charts, identical every time
.github/workflows/       tests and reproduction on every change; a green tick means the numbers reproduce
```

Charts:
- The current code makes Plotly HTML charts, about 11 MB in `charts/`. GitHub does not render HTML, so the README
  needs PNGs.
- Optional: the interactive charts on GitHub Pages.

Example signals for the README:
- the gold short of 14 Sep (rebound into 4,424-4,476, stop 4,565.2, valid 14 days);
- the 18 Aug Bitcoin trade, which made most of the profit, with the inside-a-bar caveat;
- the S&P 500 short of 27 Aug (bug 5), as the example of what a fix changes.

What stays out:
- **Keys and secrets.** The code reads `CLAUDE_CODE_OAUTH_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and
  `TWELVE_DATA_API_KEY` from the environment. The tracked files hold placeholders only (checked 17 Dec).
- **Telegram** stays optional and off.
- **Personal paths**, `/Users/alisa/...` and the launchd plists. Templates replace them.
- **Unused cloud files:** `deploy/cloud-init.yml`, the DigitalOcean backup, docker-compose.
- **Raw third-party data**, because these terms restrict passing data on:
  - prices: Yahoo via yfinance;
  - sentiment: Binance futures, Bybit, OKX, alternative.me, CFTC, CBOE;
  - past-data intraday prices: Twelve Data.

  The repo downloads the data and publishes fingerprints (row counts, first and last bar, hashes), so anyone can check
  they have the same bars.
- **Any client or employer name.**
- **The old buggy totals**, except in what-was-fixed.md.

## What "reproduce" means

- **Exact.** From the recorded runs, anyone gets the same signals, trades and statistics to the cent. GitHub Actions
  checks this on every change.
- **Asking the model again.** The same input to the same model gives different answers. The API rejects temperature,
  top_p and top_k (a 400 on every model since API version 2026-10-21, per the claude-api skill), so randomness cannot
  be fixed. The repo stores every answer and includes the repeat test that measures how much answers differ.
- **The August to November runs** can be replayed only from the parsed signal on. Their raw answers were never stored,
  and CLI transcripts exist only for 1 Sep, 30 Nov and 1 Dec. Runs after the fix replay from the raw answer on.
- **Model retirement.** Once a model is retired it cannot be asked again, but its recorded answers stay valid.
- **Price history.** Yahoo keeps hourly bars for about 730 days, so re-downloading for the 2026 signals works until
  about mid-2028. 30-minute bars last only 60 days, which is why past inputs are fingerprinted, not rebuilt.
- **Own data.** A CSV import lets a fund use its own prices (for example Bloomberg). The format is: timestamp in UTC,
  open, high, low, close, volume.

## Running it yourself

These points go into run-it-yourself.md.

- **Claude access.** Either the Claude Code CLI with a subscription, as Stephan runs it, or the API.
  - For the API on one's own machine: sign in with `ant auth login` (a Claude Console account, separate from
    claude.ai), or set `ANTHROPIC_API_KEY`.
  - The page must also say: if Claude Code warns that its own `/login` is expiring or has ended, run `/login` first.
    Otherwise Claude Code can switch to the Console sign-in without asking, which bills the Console organization.
- **Model.** `claude-opus-5-5` at $4 in and $20 out per million tokens, cache reads $0.20. Set the effort explicitly
  with `output_config.effort = "low"`: Opus 5.5 defaults to medium, and its thinking cannot be turned off. Use prompt
  caching for the system prompt that all 7 calls share. A cheaper option is `claude-sonnet-5-5` at $2 / $10, but only
  if Stephan chooses it.
- **Refusal fallback.** Following the skill default, API calls use the server-side fallback. The run file records
  which model answered, and runs answered by a fallback model are marked and kept out of the pinned-model statistics.
  Tell Stephan when the code is written.
- **Cost.**
  - On 30 Nov, a weekly run of BTC, S&P 500 and gold (7 calls each, 2 of them cached) cost $7.83 as reported by the
    CLI ($2.91 + $2.51 + $2.41).
  - A token-based estimate at Opus 5.5 API prices gives $10.36: 21 calls, about 1.03M cache-write, 0.38M cache-read
    and 0.26M output tokens.
  - So say about $8 to $10 per weekly run.
- **Schedule.** Templates for cron or launchd, plus the catch-up run.
- **Twelve Data.** A free key is needed only to repeat the past-data test.

## Step 3: before it goes public

1. Run the export script, then a secret and personal-data scan of every file.
2. Fresh Opus agents review three things, in parallel:
   - the fixes against their tests;
   - every number in the docs against the output of reproduce.py;
   - the README, read as a trader would read it.
3. Do a clean-machine test: GitHub Actions on a fresh VM, following only run-it-yourself.md.
4. Get Stephan's final OK. Only then create the repo as public and push.

## Step 4 (optional): a forward test traders can trust

From January 2027, the model, the prompts and the rules are frozen and published.
- Each week the SHA-256 fingerprint of the signal file is committed publicly before the market moves.
- The signals themselves are published after they expire. That is a time-stamp anyone can check, without publishing
  live signals, which in some places counts as an investment recommendation.
- Report after about 60 trades. The 17 Dec report's power estimate says that is the number needed.

## Cost of steps 1 to 3

No model calls are needed, except one test run per market on Stephan's subscription before the pipeline changes are
merged.

## Where each branch stands (17 Dec)

- **fix/signal-checks**, merged into release-fixes (fast-forward to 54e82e9, 17 Dec).
  - **New checks:** they reject 15 of the 58 stored rows, leaving 43.
    - 3 for geometry: SPX swing 27 Aug, XAU intraday 27 Aug, XAU swing 21 Sep.
    - 12 under 3:1, measured on the final prices.
  - **Root cause of the bad geometry:** the model placed its entries on a smaller leg than the wave it named. This is
    not a maths error.
  - **Two more bugs fixed:** reward to risk was not re-measured after the stop moved (SPX 28 Sep intraday: 6.91 stored,
    2.42 real), and validate_entry_zone crashed (AttributeError).
  - **Tests:** test_signal_checks.py (66 checks, 47 fail on the base), test_ew_math.py and test_cascade.py all pass in
    the integration worktree.
  - **Helper scripts:** agent-scripts/signal-checks/ (count_live.py, rerun_pipeline.py).

- **fix/scorer**, stopped cleanly on 17 Dec. Five commits, not merged yet:
  - 9b9708d, fix 1;
  - fae3d7a, fix 2;
  - b0f1337, fix 3;
  - 2850713, fix 4 (scorer side);
  - d3877eb, fix 7.

  No uncommitted changes. Notes are in wt/scorer/HANDOFF.md. Proof scripts are in _scorer_proofs/ and run outputs in
  agent-notes/ (both untracked).
  - **Tests:**
    - The new test_scorer.py has 31 checks, all pass. 22 of them fail on the old scorer, as they should; the other
      9 are controls.
    - test_backtest_scenarios.py and test_ew_math.py pass after every commit.
    - test_cascade.py has not been re-run since these commits. It makes a charts/ folder; delete it afterwards.
  - **Check against the 17 Dec report:** fixes 1-4, fed the report's New York-time prices, give exactly its numbers
    (31 trades +48.65R; 30 trades +49.65R without the fill at an untraded price). The only difference is in the
    counting. The BTC update of 26 Aug 21:18 changed a target, so it counts as its own signal: 5 repeats, not 6. It
    expired without being entered.
  - **Numbers now (UTC snapshot, fixes 1-4 and 7):** 30 trades, 15 won, mean +1.45R, median -0.17R, total +43.35R.
    - BTC: 15 trades, +28.70R.
    - SPX: 9 trades, -0.03R.
    - Gold: 6 trades, +14.68R.

    The 58 rows: 30 filled, 5 repeats, 20 expired, 3 bad geometry. Gold's 7 Sep intraday short (+6.34R) drops out:
    in real UTC time its entry bar ends after its 24-hour validity.
  - **Findings:**
    - trades.jsonl is written by src/engine/history.py, not import_live_runs.py (corrected in fix 5 above).
    - **Delta runs inherit the time of the run before them** (src/engine/delta.py). Some signals are stamped up to
      about 2 hours before they really existed (BTC 18 Aug: stamped 10:01, saved 12:14). That lets the scorer use
      prices from before the signal. Use the issue time from the run files instead.
    - historical_analysis.py stamps past-data runs at 16:00 UTC on the as-of day ("assume EOD"). That is a possible
      look-ahead in the backtest history. It is out of scope; name it in the report.
    - test_stop_placement.py drops every trade that hit all its targets: it looks for "ALL_TARGETS_HIT", but the
      engine says "ALL_TARGETS". It also crashes on expired signals.
    - The old 500-bar cap reported a capped trade as still open, valued at the last bar of all the data.
  - **Next, in order** (details in its HANDOFF.md, section 5):
    1. Fix 5 (fills by entry type), 6 (entry bar), 8 (ATR), 9 (hourly bars, trail, cap) and 10 (costs). Fix 9 should
       shrink the 18 Aug BTC trade from +23.26R to about +21.1R.
    2. The true issue time for delta runs.
    3. entry_trigger and issued_at into trades.jsonl.
    4. The test_stop_placement.py fix.
    5. A final run on the snapshot, continuing the waterfall fix by fix.
  - **Technical choice, mine to make:** a breakout order can trigger at the signal's own break level or at the zone
    edge facing the price. Only two S&P 500 signals differ. The default will be the break level, and the report gives
    both.

- **fix/test1-scoring**, stopped cleanly on 17 Dec. Commit 4ac0daf, not merged yet. Notes in
  wt/test1-scoring/HANDOFF.md and agent-notes/. Outputs in test1_results/; the price snapshot is in
  data_snapshot/test1/.
  - **Old numbers:** rows 1-3 and the calibration reproduce exactly. Rows 4-5 have no code on any branch; they exist
    only in docs/backtest_findings.md.
  - **The old Brier was unfair:** even perfect foresight could only reach 0.231 against the constant's 0.173.
  - **New design:** the alternatives race each other and the first count confirmed wins. Scored with a multi-class
    Brier and a log score, against an even split, fair-game odds from the level positions alone, and a closest-level
    base rate.
  - **Test 1 (14 dates):**
    - The model beats an even split: Brier 0.465 vs 0.702, p = 0.012.
    - It does worse than the level geometry alone: 0.310 (log-score p = 0.005).
    - The main count came first on 9 of 14 dates, against 8.7 expected.
  - **Blind 2026 runs (12 runs on 4 dates):** worse than the geometry on all 4 dates, and no better than an even split.
  - **Limits:** 14 dates, one market, leakage before the 31 Jan 2026 cutoff, and p-values not corrected for about 12
    comparisons.
  - **Left to do:** the final report sections, then the merge. It passes on the current release-fixes tip.

- **fix/runs**, stopped cleanly on 17 Dec. No commits; the branch is still at 658574a. Notes in wt/runs/HANDOFF.md
  and agent-notes/.
  - **Uncommitted, half done:** src/data.py (fix 11a). Downloads retry 6 times over 7.75 min and end with a clear
    error. It compiles but is untested. Still to do: the current-price fallback, the side-data downloads, and
    test_price_download.py.
  - **Cause of the Monday failures (from the logs):** all four failed runs started late, when the Mac woke, before
    its network was up. The first download failed within seconds with yfinance's misleading "possibly delisted; no
    price data found". There was no retry anywhere and no later attempt that day. An offline test reproduces the
    exact log lines. 14 Dec: the Mac was off at 07:30 and the job has no catch-up after a restart.
  - **Correction:** from September to November the Mac was on UTC+1 to UTC+3, not Dubai time.
  - **Model (fix 12, open):** the 30 Nov runs requested `claude-opus-5-5[1m]` (the 1M-context version), not plain
    `claude-opus-5-5`. The agent leans towards pinning the exact string that ran. The cost constants in src/config.py
    are Sonnet's, so recorded costs for Opus runs are understated; whether to change them is an open question in the
    handover.
  - **Next steps, in order:** finish 11a, then the weekly gate with catch-up (11b/c), then fixes 12 and 13.

## Follow-ups for integration (from the agents)

1. **Rejected signals vanish from trades.jsonl,** so the filter's effect can't be measured. Decision (mine,
   technical): record them with status "rejected" and the reasons, never trade them, and score them as shadow trades
   to show what the filter removes. This goes in import_live_runs.py and the scorer, after fix/scorer is merged.
2. **Entries between the invalidation and the stop** only get a warning (SPX swing 14 Sep). My recommendation: a hard
   rule, because such an entry contradicts the count. It would reject 1 more stored signal. Tell Stephan in the
   checkpoint.
3. **Prompt version 2.** Apply the proposed wording, after the other merges:
   - system_prompt.md, lines 69 and 177: 3:1 from the zone middle to the average target, and the geometry order;
   - payload.py, both risk_reward_rule strings;
   - then delete RR_REJECT_BELOW and RR_WARN_BELOW from config.py and payload.py.
   Version the prompt.
4. **Schema/prompt (later):** a separate field for the leg the entries retrace, so entries and target projection
   can't disagree. It also explains XAU 14 Sep intraday, which traded at 4414.9-4432.06 instead of the model's
   4384.9-4396.8.
5. **telegram.py** shows best_rr as the signal's reward to risk. Show the zone-middle measure.
6. **Structure checks** (entry zone, stop, targets against structural levels) run on the model's prices before the
   recalculation. Re-run them on the final prices.
7. **26 of the 58 stored rows** carry reward-to-risk values that don't match their own prices. The re-score must
   recompute from prices and never use the stored values.

## Decisions for Stephan (asked 17 Dec 2026, answered the same day)

- **Decision 1:** he wrote "yes" to the sentence that named both licences. I took **view-and-test-only**, because it
  can be loosened to MIT later, while MIT can't be taken back. The exact licence text goes to him in step 3 (a
  Business Source License style or a short evaluation licence). The name `StephanHQ/elliott-wave-llm` stays unless he
  objects.
- **Decision 2:** "okay lets do how you suggest". The 3:1 rule is measured from the middle of the entry zone to the
  average target (blended_rr >= 3.0).
- **Decision 3:** he asked "wdym". I explained the sealed weekly signals; waiting for his yes or no.

The original questions:

1. **Name, account and licence.** For example `StephanHQ/elliott-wave-llm`, public under his name. MIT lets anyone
   copy and reuse it. "View and test only" keeps the reuse rights with him. Recommendation: view-and-test-only if he
   might sell it or bring it into a fund; MIT if it is for reputation.
2. **The 3:1 rule.** Which measure should the code enforce? Recommendation: from the middle of the entry zone to the
   average target, which would have rejected 11 of the 58 signals.
3. **Weekly sealed signals (step 4):** yes or no.
