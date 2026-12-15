# Admission Test, Factor Archive and Trial Ledger Design

**Date:** 2026-12-10
**Status:** Approved 2026-12-10 and implemented. Settled while building: the universe is the qlib instrument file's membership on each month's last trading day; the archive replaces the legacy seed loader only once it holds an entry; plan in `docs/superpowers/plans/2026-12-10-admission-archive-ledger.md`.
**Revised 2026-12-10, after review:** the archive is off by default until the validation score predicts itself (see [Revision after review](#revision-after-review)); near-passes need $\lvert t \rvert \ge 2.5$; held-out test results live outside the factor libraries.
**Component:** `factorforge/quantaalpha/` (pipeline, backtest, research), `factorforge/frontend-v2/`

## Purpose

Make the mining method defensible as a contribution of its own. Four changes:

1. Keep an archive of the best factors and refine them, instead of starting each run fresh.
2. Admit a factor only if it clears a multiple-testing bar, as SEADS does (Pan, Ding and Giesecke 2026, arXiv 2609.00731).
3. Score each factor against the 153 JKP characteristics, which are run through the same test.
4. Count every factor tried.

## What the code does today

| Planned fix | Today | Gap |
|---|---|---|
| Archive and refine | `seeds.py` loads the top trajectories of earlier runs, ranked by evolution score. They are offered as crossover parents only and are never mutated. Every run begins with new original rounds. | No persistent archive. Nothing from an earlier run is ever refined. |
| Multiple-testing bar | Every backtested factor is saved to the library. The evolution score is a weighted quality score with no test behind it. | No admission decision exists. |
| Score against JKP | `jkp_r2.py` compares a signal with the JKP 153, but only in the independent backtest and on the test period. | Not run during mining. The JKP characteristics are never put through the same test as a factor. |
| Count every trial | Candidates rejected by the quality gate, failed code and failed backtests leave no record. Only backtested factors are stored. | The number of factors tried is unknown. |

## Decisions

Confirmed with the user on 2026-12-09:

| Decision | Choice |
|---|---|
| Test sample | Train + validation, monthly (currently 1987-01 to 2014-12). The test period stays held out. |
| Bar | SEADS-style Bonferroni: $\lvert t \rvert \ge \max(3.0,\ z_{1-\alpha/(2N)})$ with $\alpha = 0.05$ |
| Trial count $N$ | Every candidate from every run in the same scope (market, universe, test sample) |

Set here, open to change at review:

| Decision | Choice | Why |
|---|---|---|
| Test statistic | Newey-West $t$ of the mean monthly Rank IC | It is the SEADS gate statistic, and `jkp_r2.newey_west_t` already implements the standard error. |
| What the bar gates | Admission only. A factor that fails is still saved to the library, marked not admitted. | Failed factors are evidence. Deleting them would hide the search. |
| Later revocation | None. An admission records the $N$ and the bar it faced. Reports also show whether it clears the current bar. | A fixed rule applied at the time of the trial, as in SEADS. |
| Role of JKP | A score and, since 2026-12-10, a second gate: the Fama-MacBeth slope t with all 153 as controls must be at least `jkp_slope_t` (1.0) in the direction of the Rank IC. | Added at the user's request, following the SEADS partial-IC condition. A factor that clears the bar but fails this is a near-pass and stays in the archive. |
| Markets | US universes with the JKP file available. Elsewhere the test reports "unavailable", the trial is still counted, and nothing is admitted. | The test uses the JKP monthly return and permno keys. |
| In-run selection | Unchanged. Evolution still ranks parents on the validation-period evolution score. | Keeps this change separate from the scoring fixes made in November. |

## Design

Three new modules, each with one job, plus the wiring.

### 1. Trial ledger: `quantaalpha/research/trial_ledger.py`

An append-only JSON-lines file per scope: `data/ledger/trials_<scope>.jsonl`.
The scope key is built from market mode, universe and the test sample's start and end dates.

One line per candidate expression the LLM proposes, written once, at its final outcome:

| `outcome` | Written where |
|---|---|
| `gate_rejected` | `factors/proposal.py`, when the complexity, redundancy, consistency or blend check rejects it |
| `code_failed` | `pipeline/loop.py`, when the coder produces no values |
| `unusable_values` | `pipeline/loop.py`, when the runner drops it (no finite values, no cross-sectional variation) |
| `tested` | `pipeline/loop.py`, after the admission test, with the statistics, $N$, the bar and the decision |
| `untested` | `pipeline/loop.py`, when the test is unavailable (non-US market, JKP file missing) |

Each line also carries the experiment id, trajectory id, round, phase, factor name, expression and time.

Interface: `record(trial) -> int` appends under a file lock and returns the cumulative count including the new line; `count()`; `summary(experiment_id=None)`.
The lock matters because parallel rounds write from several processes.

$N$ counts every line, including candidates that never reached a backtest. That is the conservative reading of "every factor tried".

### 2. Admission test: `quantaalpha/backtest/admission.py`

Input: a factor's daily signal panel. Steps:

1. Take the signal on the last trading day of each month (`jkp_r2.month_end_snapshot`).
2. Join the JKP panel on (month end, permno) for next-month excess return `ret_exc_lead1m`.
3. Keep month ends from the training start to one month before the validation end, so the last return used is realised inside the validation window.
4. Each month, compute the Spearman correlation between signal and next-month return over stocks where both are present (at least 30 stocks).
5. $t$ is the Newey-West $t$-statistic of the mean of that monthly series, with `jkp_r2.default_nw_lags`.
6. Admit if $\lvert t \rvert \ge \max(3.0,\ z_{1-0.05/(2N)})$, where $N$ is the ledger count including this trial.
7. Also require $\operatorname{sign}(t)\cdot t_{\text{slope}} \ge 1.0$, where $t_{\text{slope}}$ is the Fama-MacBeth $t$ of the factor's slope with all 153 JKP characteristics as controls. A slope that cannot be estimated fails. Setting `jkp_slope_t: 0` switches this off.

The bar is 3.0 until $N$ reaches 19, about 3.48 at $N = 100$ and about 3.76 at $N = 300$.

**Scoring against JKP.** The same steps 1 to 5 are run on each of the 153 JKP characteristics, over the same months and the run's own universe. The result is cached per scope, because it does not depend on the factor. Each tested factor then gets:

- `jkp_percentile`: the share of the 153 whose $\lvert t \rvert$ is below the factor's;
- `jkp_clearing_bar`: how many of the 153 clear the bar the factor faced;
- `slope_with_jkp_t`: the Fama-MacBeth $t$ of the factor's slope with all 153 as controls (existing `jkp_r2.cross_sectional_r2`, run on the admission sample).

The characteristics are compared on $\lvert t \rvert$ because their signs are arbitrary.

Output keys are written into the experiment result as `factor.<name>.admission.*`, so the feedback step and the library both receive them.

**Selection bias.** Evolution selects on the validation window, which is part of the test sample. The bar counts every candidate, which is what covers that selection. The held-out test period remains the only clean check, and nothing here reads it.

### 3. Factor archive: `quantaalpha/research/factor_archive.py`

One JSON file per scope: `data/archive/archive_<scope>.json`. It survives across runs.

- **Entry:** expression, name, hypothesis, description, evaluator feedback, admission statistics, JKP score, admitted flag, source run and trajectory, and how many times it has been refined.
- **Who enters:** every admitted factor, and every near-pass with $\lvert t \rvert \ge 2.5$ (raised from the SEADS value of 2.0; see the revision below). Without near-passes the archive would stay empty until the first admission and nothing could be refined.
- **Ranking:** admitted first, then by $\lvert t \rvert$. Capacity 30; the lowest-ranked near-pass is dropped when full. Admitted factors are never dropped.
- **Identity:** the normalised expression (the same key the factor zoo uses), so a re-proposed formula updates its entry.

### 4. Wiring

**`pipeline/loop.py`, `factor_backtest` step.** After the runner returns, for each candidate: run the admission test, record the trial, write `admission.*` metrics into the result and update the archive. A failure in this block is logged and recorded as `untested`; it never stops the round. The loop keeps five steps.

**`pipeline/factor_mining.py`, run start.** When `archive.enabled`, archive entries are loaded as seed trajectories in place of `load_seed_trajectories`. The legacy loader still runs when the archive is disabled.

**`pipeline/evolution/controller.py`.**
- Archive seeds remain crossover elites, as seeds are today.
- New: each mutation round also refines up to `archive.refine_per_round` archive entries, highest-ranked and least-refined first, always in `refine` mode. This is the "refine instead of starting fresh" step.
- The refine prompt shows the entry's $t$, the bar it missed or cleared, and its JKP score, so the LLM knows what to improve.

**`factors/library.py`.** Each factor entry gains an `admission` block. Library metadata gains the scope's ledger path.

**`utils/run_history.py` and the backend.** A run summary gains: candidates tried, tested and admitted in this run, the cumulative $N$ for the scope and the current bar. A new endpoint returns the archive for a scope.

**Frontend.** Run History shows tried / tested / admitted and the bar per run. Factor Library and the factor page show the admission result and JKP score. All values come from the backend; nothing is hard-coded.

**Config** (`configs/experiment.yaml`):

```yaml
admission:
  enabled: true
  alpha: 0.05
  t_floor: 3.0
  jkp_slope_t: 1.0
  near_pass_t: 2.5
  min_stocks: 30
archive:
  enabled: false
  capacity: 30
  refine_per_round: 2
```

## Revision after review

Two warnings from the 2026-12-10 review, and what changed.

**Memory makes errors last.** A factor's net Sharpe in 2011–12 barely predicted its net Sharpe in 2013–14 (rank correlation 0.22), so lessons kept across runs would mostly record noise.

- The archive is off by default (`archive.enabled: false`, and the code default). The trial ledger and the admission test stay on.
- The legacy seeds are off too (`seed_from_previous_runs: 0`): they are ranked by the same four-year score, so nothing is carried across runs.
- A near-pass needs $\lvert t \rvert \ge 2.5$. Pure noise reaches $\lvert t \rvert \ge 2.0$ with probability 0.0455 (about 14 of 300 tested factors) and $\lvert t \rvert \ge 2.5$ with probability 0.0124 (about 4 of 300).
- Prompts show an archived factor by its admission test only, never by its stored validation metrics or the evaluator's feedback (`StrategyTrajectory.prompt_metrics` and `prompt_feedback`).
- Still open: the in-run evolution score is a weighted score of point estimates on four years of validation. Re-enable the archive after it is replaced by a longer window and a significance-based rule.

**Keep the test period out of memory.** Mining was already locked to validation. In addition:

- Test results live in `data/held_out/test_results_<library>.json` (`factors/held_out_results.py`), not in the factor libraries mining reads. The app moves any test result left in a library there at startup.
- `tests/test_test_period_wall.py` fails if any module in the package other than `factors/split_evaluation.py` opens that store or names its folder, if any module imports `split_evaluation`, or if the quality score changes with a test result.
- Every request for a test result is logged in `data/held_out/access_log.jsonl`.
- The factor page opens on the validation split; the test split is opened by hand.

## Error handling

| Case | Behaviour |
|---|---|
| JKP file not mounted | Test `unavailable` with the reason; trial recorded as `untested`; mining continues |
| Fewer than 60 usable months | Test `unavailable` (too short); recorded as `untested` |
| Instrument codes do not map to permno | Same as above |
| Ledger or archive file corrupt | Unreadable lines are skipped with a warning and still counted; the archive is rebuilt empty and the old file is kept beside it |
| Two processes write at once | File lock on both files |

## Testing

Unit tests on synthetic panels, in `factorforge/tests/`:

- `test_admission.py`: a planted signal is admitted and noise is not; the bar equals 3.0 for $N \le 18$ and the Bonferroni value above; the last month used ends inside validation; the JKP benchmark runs the identical function.
- `test_trial_ledger.py`: every outcome is counted once; counts are right under concurrent writers; scopes do not mix.
- `test_factor_archive.py`: entry rules, ranking, capacity, admitted entries never dropped, identity by normalised expression.
- `test_evolution_archive.py`: archive entries are refined in mutation rounds, in `refine` mode, up to the cap, and remain crossover elites.

One end-to-end check on real data: run the admission test on an existing library factor and on the JKP 153, and confirm the numbers by hand for one month.

## Out of scope

- China and crypto admission tests (need a monthly return source other than JKP).
- Changing the in-run evolution score.
- The SQLite run database from the 2026-11-15 spec. The ledger is a plain file so it can be loaded into that database later.
- FDR control and e-values.
