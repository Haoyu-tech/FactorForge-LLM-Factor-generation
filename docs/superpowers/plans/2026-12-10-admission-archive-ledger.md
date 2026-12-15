# Admission Test, Factor Archive and Trial Ledger Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Count every factor tried, admit a factor only if it clears a Bonferroni bar over that count, score it against the JKP 153 run through the same test, and keep an archive of the best factors that later runs refine.

**Architecture:** Three new modules with one job each (`research/trial_ledger.py`, `backtest/admission.py`, `research/factor_archive.py`), wired into the existing five-step loop at `factor_backtest`, into the evolution controller's mutation rounds, and surfaced through the factor library, run history, backend and frontend. Spec: `docs/superpowers/specs/2026-12-10-admission-archive-ledger-design.md`.

**Tech Stack:** Python 3.10, pandas, numpy, scipy, pyarrow, pytest; FastAPI backend; React + TypeScript frontend. All paths below are relative to `factorforge/`. Tests run with `.venv/bin/python -m pytest tests/<file> -q`.

---

## Facts settled before planning

- Mining signal panels (`combined_factors_df.parquet`, `result.h5`) span 1987-02 to 2025-09 with `P<permno>` instrument codes, so the train + validation sample is available and `jkp_r2.month_end_snapshot` maps them to permno. The panel also holds test-period values; the admission code cuts it at the validation end.
- The run's universe is read from the qlib store: `instruments/<market>.txt` (instrument, start, end; several rows per instrument) and `calendars/day.txt`. A stock is in the universe in a month if a membership span covers that month's last trading day.
- `factor.<name>.admission.*` rows in `exp.result` do not disturb the evolution score: `scoring._lookup` matches exact names first and none of the new names ends with a suffix it searches for.

## File structure

| File | Responsibility |
|---|---|
| Create `quantaalpha/research/trial_ledger.py` | Scope key, append-only JSONL ledger, counts and summaries |
| Create `quantaalpha/backtest/admission.py` | Bonferroni bar, monthly Rank-IC test, universe, JKP benchmark, JKP score |
| Create `quantaalpha/research/factor_archive.py` | Persistent ranked archive, entry rules, conversion to seed trajectories |
| Create `quantaalpha/pipeline/admission_step.py` | Glue called by the loop: outcomes per candidate, ledger, result rows, archive |
| Modify `quantaalpha/pipeline/loop.py` | Call the glue in `factor_calculate`, `factor_backtest`, `feedback` |
| Modify `quantaalpha/factors/proposal.py` | Record quality-gate rejections |
| Modify `quantaalpha/pipeline/evolution/controller.py`, `trajectory.py` | Archive refinement in mutation rounds; admission line in the parent summary |
| Modify `quantaalpha/pipeline/factor_mining.py` | Load the archive at run start; pass config |
| Modify `quantaalpha/factors/library.py` | `admission` block per factor |
| Modify `quantaalpha/utils/run_history.py`, `frontend-v2/backend/app.py` | Trial counts, bar, archive endpoint |
| Modify `frontend-v2/src/pages/RunHistoryPage.tsx`, `FactorLibraryPage.tsx`, `FactorPage.tsx`, `services`, `types` | Show the above |
| Modify `configs/experiment.yaml` | `admission` and `archive` sections |

## Interfaces (fixed across tasks)

```python
# research/trial_ledger.py
OUTCOMES = ("gate_rejected", "code_failed", "unusable_values", "tested", "untested")
def admission_scope(env=None) -> dict          # market_mode, market, sample [start, end]
def scope_key(scope=None) -> str               # e.g. us_crsp_all_p5_198701_201412
def ledger_path(data_dir, scope=None) -> Path  # <data_dir>/ledger/trials_<key>.jsonl
class TrialLedger:
    def __init__(self, path)
    def record(self, trial: dict, decide=None) -> dict  # appends under lock; sets trial["n"]; decide(n) -> extra fields
    def count(self) -> int                      # every non-empty line, unreadable ones included
    def read(self) -> list[dict]
    def summary(self, experiment_id=None) -> dict  # tried, tested, admitted, byOutcome, cumulativeTrials

# backtest/admission.py
def bonferroni_bar(n, alpha=0.05, floor=3.0) -> float
def sample_window(env) -> tuple[Timestamp, Timestamp]      # first and last signal month end
def universe_index(provider_uri, market, first_eom, last_eom) -> pd.MultiIndex | None
def rank_ic_test(signals, returns, min_stocks=30) -> dict[str, dict]   # (eom, permno) inputs
def load_sample(env, project_root) -> Sample    # .available, .reason, .jkp, .universe, .window
def test_candidates(daily_panel, sample, min_stocks=30) -> dict[str, dict]
def jkp_benchmark(sample, cache_path, min_stocks=30) -> dict[str, float]  # characteristic -> t
def jkp_score(t, bar, benchmark) -> dict        # jkp_percentile, jkp_clearing_bar, jkp_count
MIN_MONTHS = 60

# research/factor_archive.py
def expression_key(expression) -> str
def archive_path(data_dir, scope=None) -> Path  # <data_dir>/archive/archive_<key>.json
class FactorArchive:
    def __init__(self, path, capacity=30, near_pass_t=2.0)
    def entries(self) -> list[dict]             # ranked: admitted first, then |t|
    def offer(self, entry: dict) -> bool        # insert or update; False if it does not qualify or is dropped
    def annotate(self, expression, **fields) -> None
    def mark_refined(self, expression) -> None
    def refinement_targets(self, k) -> list[dict]
def entry_to_trajectory(entry, slot) -> StrategyTrajectory
```

---

### Task 1: Trial ledger

**Files:** Create `quantaalpha/research/trial_ledger.py`; Test `tests/test_trial_ledger.py`

- [ ] Write tests: `record` returns consecutive `n`; `decide` receives the count including the new line and its fields are stored; `count` includes an unreadable line; `summary(experiment_id)` reports tried / tested / admitted for one run and the cumulative count for the scope; two scopes use different files; eight processes writing 25 lines each give 200 lines with `n` equal to 1..200.
- [ ] Run them and see them fail on the missing module.
- [ ] Implement with `fcntl.flock` on `<file>.lock`, one `json.dumps` line per trial, append mode.
- [ ] Run the tests until they pass.

### Task 2: Admission test

**Files:** Create `quantaalpha/backtest/admission.py`; Test `tests/test_admission.py`

- [ ] Write tests: `bonferroni_bar` is 3.0 for N ≤ 18 and matches `NormalDist().inv_cdf(1 - 0.05 / (2N))` at 19, 100, 300; `rank_ic_test` on a five-stock hand example equals the Spearman values computed by hand and the Newey-West t from `jkp_r2.newey_west_t`; a planted signal over 120 months gets |t| > 3 and noise does not; months with fewer than `min_stocks` pairs are skipped; `sample_window` ends one month before the validation end; `universe_index` reads spans and uses the last trading day; `jkp_benchmark` returns exactly what `rank_ic_test` returns for the characteristic columns and reuses its cache; `jkp_score` percentile and count; fewer than 60 months gives `available: False`.
- [ ] Run, fail, implement, pass.

### Task 3: Factor archive

**Files:** Create `quantaalpha/research/factor_archive.py`; Test `tests/test_factor_archive.py`

- [ ] Write tests: |t| below `near_pass_t` and not admitted is refused; near-pass and admitted enter; ranking; capacity drops the weakest near-pass and never an admitted entry; the same expression with different spacing updates one entry and keeps `refined`; `refinement_targets` orders by fewest refinements then rank; a corrupt file is moved aside and the archive starts empty; `entry_to_trajectory` yields a successful trajectory carrying the admission block.
- [ ] Run, fail, implement, pass.

### Task 4: Loop glue and gate rejections

**Files:** Create `quantaalpha/pipeline/admission_step.py`; Modify `quantaalpha/pipeline/loop.py`, `quantaalpha/factors/proposal.py`; Test `tests/test_admission_step.py`

- [ ] Write tests with fake experiments: a candidate whose column is in the panel and clears the bar is recorded `tested` and admitted, gets `factor.<name>.admission.*` rows and enters the archive; a candidate with a `result.h5` but no column is `unusable_values`; one with neither is `code_failed`; an unavailable sample gives `untested` with the reason; an exception inside the test is caught and recorded `untested`; `record_gate_rejections` writes one line per rejection.
- [ ] Implement `record_gate_rejections`, `record_failed_batch`, `run_admission`, `attach_feedback`.
- [ ] Call them from `loop.py` (`factor_calculate` on coder failure, `factor_backtest` on runner failure and success, `feedback`) and from the rejection sites in `proposal.py`.
- [ ] Run the new tests and the existing suite.

### Task 5: Archive refinement in evolution

**Files:** Modify `quantaalpha/pipeline/evolution/controller.py`, `trajectory.py`, `quantaalpha/pipeline/factor_mining.py`, `configs/experiment.yaml`; Test `tests/test_evolution_archive.py`

- [ ] Write tests: with an archive attached, a mutation round's tasks are the pool targets plus at most `refine_per_round` archive entries, each with `mutation_mode == "refine"` and an `archive_expression`; archive entries are also crossover elites; completing such a task calls `mark_refined`; the parent summary text contains the t-statistic and bar; with no archive the task list is unchanged.
- [ ] Implement `EvolutionController.attach_archive`, the extra targets in `_prepare_mutation_targets`, the mode override, the summary line; load the archive in `run_evolution_loop` in place of `load_seed_trajectories` when `archive.enabled`.
- [ ] Add the `admission` and `archive` config sections.
- [ ] Run the new tests and the existing evolution tests.

### Task 6: Library, run history, backend

**Files:** Modify `quantaalpha/factors/library.py`, `quantaalpha/utils/run_history.py`, `frontend-v2/backend/app.py`; Test `tests/test_run_history.py` (extend), `tests/test_admission_step.py` (library block)

- [ ] Library entry gains `admission` from `experiment.admission[factor_name]`; metadata gains `trial_ledger`.
- [ ] `summarize_run` gains `trials` (tried, tested, admitted, byOutcome, cumulativeTrials, currentBar) read from the scope's ledger.
- [ ] Backend: `GET /api/v1/archive?marketMode=&market=` returns the ranked archive, the cumulative count and the current bar; the factor list and detail responses pass `admission` through.

### Task 7: Frontend

**Files:** Modify `frontend-v2/src/pages/RunHistoryPage.tsx`, `FactorLibraryPage.tsx`, `FactorPage.tsx`, `services/api.ts`, `types`

- [ ] Run History: tried / tested / admitted and the bar per run. Factor Library and factor page: admitted flag, t, bar, N, JKP percentile, slope t with JKP controls. Every value comes from the API.
- [ ] `npm run build` passes.

### Task 8: End-to-end check on real data

- [ ] Run `load_sample`, `test_candidates` and `jkp_benchmark` on a factor from the latest `us_crsp_all_p5` library; recompute one month's Rank IC independently and compare.
- [ ] Run the full test suite.
