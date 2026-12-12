# Benchmark Comparison Design

Date: 2026-12-10. Status: approved by the user in conversation, same day.

## Purpose

The question is whether adding the LLM-mined factors to the JKP/Kelly 153 improves a backtest. The benchmark is the newest Kelly-only Lasso run. Each "Kelly 153 + LLM" run is set against it, month by month, on the test months they share. The comparison is shown on the Backtest page of the app.

## The benchmark

`kelly_jkp_expanding_20261210_095954` (run `3d6af64f`):

| Setting | Value |
|---|---|
| Universe | `crsp_all_p5` |
| Model | Lasso, $\alpha$ chosen on validation (0.001) |
| Refit | every month, expanding window, at least 10 years of history |
| Train / valid / test | 1987-01 to 2010-12 / 2011-01 to 2014-12 / 2015-01 to 2025-09 (129 months) |
| Factors | 97 of 153 pass the 20% missing filter; correlation pruning at $\lvert\rho\rvert \ge 0.80$ leaves 68 |
| Portfolio | equal-weight top and bottom decile, long-short, 5 bps per unit of turnover |
| Long-short result | net 4.84% a year, Sharpe 0.48, max drawdown −27.6%, Rank IC 0.054 |

The Kelly panel was rebuilt at 09:31 and the benchmark ran at 09:56, so a re-run on the same panel reproduces it.

## Decisions

| Question | Decision |
|---|---|
| Where | A panel on the Backtest page, fed by a backend endpoint. |
| Add-on runs | The existing "Kelly 153 + LLM" runs. How runs start does not change. |
| Evidence | Spanning alpha; paired return and Rank IC differences; Ledoit–Wolf Sharpe difference test; decile and cost profile. |
| Attribution | Yes. Lasso and PLS runs save their coefficients at every refit, and the benchmark is re-run once to get them. |
| How it is computed | On request, from the saved run files. Nothing is precomputed, so changing the benchmark needs no recomputation. |

## Design

### 1. Pinned benchmark

`pinned.json` in the results folder names the benchmark:

```json
{"benchmark": {"stem": "kelly_jkp_expanding_...", "run_id": "...", "pinned_at": "2026-12-10T..."}}
```

Only a Kelly-only run (`factor_source == "kelly_jkp"`) can be pinned. `enforce_backtest_retention` never removes a pinned run or its companion files, and does not count it toward `keep`. Without the pin, the benchmark would be deleted after three more Kelly runs, because Kelly-only and Kelly + LLM runs share one retention group.

### 2. Engine change: `backtest/kelly_expanding.py`

- After each refit of a linear model (Lasso, PLS5), record one row per factor in the model: `refit_date`, `factor`, `coef`. All refits are written to `<stem>_coefficients.parquet`. LightGBM runs write no file.
- The run's `config` records `transaction_cost`, `portfolio_mode`, `portfolio_optimization`, `correlation_pruning` and `correlation_threshold`. For older runs the cost is worked back exactly: total cost ÷ (average turnover × number of rebalances).
- Retention removes `<stem>_coefficients.parquet` together with the rest of the run.

The factors are cross-sectional ranks in $[-1, 1]$, so coefficients are on one scale and can be compared across factors.

### 3. Comparison module: `backtest/run_comparison.py`

Plain functions, no app state.

**Loading.** A run is its metrics JSON, plus `_predictions.parquet` and `_coefficients.parquet` when present. The monthly long-short net return series is `metrics.portfolio_analytics.long_short.daily_net_returns` (monthly despite the name). When portfolio optimisation was on, the equal-weight series `long_short_equal_weight` is used, so both sides are always equal-weight.

**Settings check.** These must be equal, or the run is not comparable: `market`, `model_type`, `train_range`, `valid_range`, `test_range`, `retrain_months`, `min_train_years`, `missing_threshold`, correlation pruning (enabled, threshold), portfolio optimisation (enabled), `transaction_cost`. A run that is not comparable is listed with the settings that differ and cannot be selected.

**Common months.** Every statistic uses only the months present in both runs; $T$ is that count. Newey-West uses `jkp_r2.default_nw_lags(T)` lags and `jkp_r2.newey_west_t`.

With $r^A_t$ the add-on run's long-short net return and $r^B_t$ the benchmark's:

| Statistic | Formula |
|---|---|
| Spanning alpha | OLS $r^A_t = \alpha + \beta r^B_t + \varepsilon_t$; report $12\alpha$, $\beta$, and the Newey-West $t$ of $\alpha$ (HAC on the moment conditions). |
| Return difference | $d_t = r^A_t - r^B_t$; report $12\bar d$ and the Newey-West $t$ of $\bar d$. Chart: $\sum_{s \le t} d_s$. |
| Rank IC difference | $\Delta IC_t = IC^A_t - IC^B_t$, each month's Spearman correlation of score with `ret_exc_lead1m` from the predictions; report $\overline{\Delta IC}$ and its Newey-West $t$. Needs both prediction files. |
| Sharpe difference | Ledoit and Wolf (2008): $\Delta = SR_A - SR_B$ from $(\mu_A, \mu_B, \gamma_A, \gamma_B)$ with $\gamma = E[r^2]$; delta-method SE with a Newey-West (Bartlett) covariance of the four moments; two-sided normal p-value. Shown annualised ($\times\sqrt{12}$). |
| Profile | For each run: annualised gross and net return, volatility, Sharpe, max drawdown, turnover, total cost, Rank IC; the add-on's difference from the benchmark. Decile annualised net returns side by side. |

**Attribution** (when the add-on run saved coefficients):

- For each LLM factor (`llm_` prefix): the share of refits where it had a non-zero coefficient, its mean coefficient, mean $\lvert\text{coef}\rvert$, and its last coefficient.
- At each refit, the LLM share of total weight: $\sum_{\text{LLM}} \lvert b_j\rvert / \sum_j \lvert b_j\rvert$.
- The Kelly factors that correlation pruning replaced with an LLM factor, read from the add-on run's `correlation_pruning.clusters` where the representative is an LLM factor.
- When the benchmark also has coefficients: Kelly factors whose selection rate fell most once LLM factors were added.

Each statistic carries its formula text, so the UI can show it next to the number.

### 4. API (`frontend-v2/backend/app.py`)

| Endpoint | Returns |
|---|---|
| `GET /api/v1/backtest/runs` | Saved Kelly runs (newest first): stem, run id, source, model, market, factor counts, LLM count, headline metrics, whether it is pinned, whether it can be compared with the pinned benchmark and, if not, why. |
| `PUT /api/v1/backtest/benchmark` | Body `{"stem": ...}`; pins a Kelly-only run. |
| `GET /api/v1/backtest/compare?runs=a,b&benchmark=stem` | The comparison payload for each run; `benchmark` defaults to the pinned run. |

### 5. Panel: `components/BenchmarkComparePanel.tsx`

A "Compare with benchmark" card on the Backtest page, in its own file:

1. Benchmark line, with the pinned run's settings and a "pin" action on each Kelly-only run.
2. Run picker: comparable Kelly + LLM runs are checkboxes; the rest are greyed with the reason.
3. Overlaid cumulative long-short net return: benchmark and each selected run.
4. Table: each profile metric for the benchmark and each run, with the difference; then spanning alpha, return difference, Rank IC difference and Sharpe difference, each with its $t$ or p-value. Hovering a statistic shows its formula.
5. Cumulative return difference chart.
6. Decile annualised net returns, grouped bars.
7. Attribution: LLM factor table and LLM weight share over time; Kelly factors replaced by pruning.

### 6. Re-running the benchmark

After the engine change, run `kelly_expanding` with exactly the benchmark's settings. If every monthly long-short net return matches the original to $10^{-10}$, pin the re-run (it has coefficients). If not, stop and report the difference, and do not replace the benchmark.

### 7. Test-period wall

These are 2015 to 2025 results. A new test in `tests/test_test_period_wall.py` asserts that no module in the `quantaalpha` package except `backtest/run_comparison.py` imports `run_comparison`, and that no package module names `_coefficients.parquet` except `kelly_expanding`, `retention` and `run_comparison`.

## Error handling

- A run whose metrics file cannot be read is left out of the list.
- No common months, or fewer than 12: the comparison for that run says so and gives no statistics.
- A missing prediction file: the Rank IC difference is reported as unavailable; the rest still runs.
- No pinned run: the panel asks the user to pin one, and the list endpoint still works.
- NaN and infinity become `null` in the JSON.

## Testing

- `tests/test_run_comparison.py`:
  - spanning alpha recovers a planted alpha, and is not significant on noise;
  - the return difference and its $t$ match a hand computation with `newey_west_t`;
  - with independent normal returns, the Ledoit–Wolf standard error is close to the Jobson–Korkie–Memmel value;
  - the settings check names each differing setting;
  - only common months are used;
  - attribution on a small coefficient frame.
- `tests/test_kelly_llm.py`: a Lasso run writes `_coefficients.parquet` with one row per factor per refit, and records `transaction_cost`.
- Retention keeps a pinned run past `keep`.
- An endpoint smoke test: list, pin, compare on synthetic run files.
- Check on real data: the re-run matches the benchmark, and one spanning alpha is recomputed by hand.

## Out of scope

- Choosing which LLM factors a run adds (a library snapshot or a hand-picked set).
- One-factor-at-a-time runs.
- Comparing the non-Kelly (`custom`, `combined`) engines.
