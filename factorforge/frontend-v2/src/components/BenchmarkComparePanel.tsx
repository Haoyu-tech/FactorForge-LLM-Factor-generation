/**
 * Compare saved Kelly backtests with the pinned benchmark run.
 *
 * Every number comes from /api/v1/backtest/compare
 * (quantaalpha.backtest.run_comparison); hovering a test statistic shows the
 * formula the backend used. These are test-period results, for review by hand.
 */
import React, { useCallback, useEffect, useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { AlertCircle, GitCompare, Loader2, Pin, RefreshCw } from 'lucide-react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { useLanguage } from '@/context/LanguageContext';
import { compareBacktests, listBacktestRuns, pinBacktestBenchmark } from '@/services/api';
import type {
  BacktestComparison,
  BacktestRunList,
  BacktestRunSummary,
  RunComparison,
  RunProfile,
} from '@/services/api';

const BENCHMARK_COLOR = '#9CA3AF';
const RUN_COLORS = ['#6366F1', '#10B981', '#F59E0B', '#EF4444', '#06B6D4'];
const AXIS_TICK = { fill: '#9CA3AF', fontSize: 11 };
const TOOLTIP_STYLE = { background: '#111827', border: '1px solid #374151', fontSize: 12 };

type Num = number | null | undefined;
const pct = (value: Num, digits = 2) => (value == null ? '--' : `${(value * 100).toFixed(digits)}%`);
const fixed = (value: Num, digits = 2) => (value == null ? '--' : value.toFixed(digits));
const count = (value: Num) => (value == null ? '--' : String(Math.round(value)));
const withSign = (text: string, value: Num) => (value != null && value > 0 ? `+${text}` : text);
const significant = (t: Num) => t != null && Math.abs(t) >= 1.96;

/** Source, run id and save time, e.g. "153 + LLM · 4f2a9c1e · 2026-12-10 10:30". */
const runLabel = (run: Pick<BacktestRunSummary, 'factor_source' | 'run_id' | 'stem' | 'created_at'>) => {
  const source = run.factor_source === 'kelly_llm' ? '153 + LLM' : '153';
  const id = run.run_id || run.stem.slice(-15);
  return `${source} · ${id} · ${run.created_at.slice(0, 16).replace('T', ' ')}`;
};

const StatCell: React.FC<{ main: string; note?: string; strong?: boolean }> = ({ main, note, strong }) => (
  <td className="text-right py-2 px-2 whitespace-nowrap">
    <span className={strong ? 'font-semibold text-emerald-400' : ''}>{main}</span>
    {note && <span className="ml-1 text-xs text-muted-foreground">{note}</span>}
  </td>
);

interface ProfileRow {
  label: string;
  key: keyof RunProfile;
  format: (value: Num) => string;
}

export const BenchmarkComparePanel: React.FC<{ refreshKey?: string }> = ({ refreshKey }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  const tr = (zhText: string, enText: string) => (zh ? zhText : enText);

  const [list, setList] = useState<BacktestRunList | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [comparison, setComparison] = useState<BacktestComparison | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingCompare, setLoadingCompare] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setLoadingList(true);
    setError(null);
    try {
      const response = await listBacktestRuns();
      const data = response.data ?? null;
      setList(data);
      // Keep choices that can still be compared; otherwise start with the newest three.
      const comparable = (data?.runs ?? [])
        .filter((run) => run.comparable && run.stem !== data?.benchmark)
        .map((run) => run.stem);
      setSelected((current) => {
        const kept = current.filter((stem) => comparable.includes(stem));
        return kept.length ? kept : comparable.slice(0, 3);
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingList(false);
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList, refreshKey]);

  useEffect(() => {
    if (!list?.benchmark || selected.length === 0) {
      setComparison(null);
      return;
    }
    let cancelled = false;
    setLoadingCompare(true);
    compareBacktests(selected, list.benchmark)
      .then((response) => {
        if (!cancelled) setComparison(response.data ?? null);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoadingCompare(false);
      });
    return () => {
      cancelled = true;
    };
  }, [list?.benchmark, selected]);

  const pin = async (stem: string) => {
    setError(null);
    try {
      await pinBacktestBenchmark(stem);
      setSelected([]);
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const toggle = (stem: string) =>
    setSelected((current) => (current.includes(stem) ? current.filter((item) => item !== stem) : [...current, stem]));

  const benchmarkRun = list?.runs.find((run) => run.stem === list.benchmark) ?? null;
  const others = (list?.runs ?? []).filter((run) => run.stem !== list?.benchmark);
  const results: RunComparison[] = (comparison?.comparisons ?? []).filter((item) => item.comparable && item.months);
  const colorOf = (stem: string) => RUN_COLORS[Math.max(0, selected.indexOf(stem)) % RUN_COLORS.length];
  const labelOf = (stem: string) => {
    if (stem === 'benchmark') return tr('基准', 'Benchmark');
    const run = list?.runs.find((item) => item.stem === stem);
    return run ? runLabel(run) : stem;
  };
  const formula = (key: string) => comparison?.formulas?.[key] ?? '';

  // Chart rows, merged on month-end dates.
  const byDate = (pick: (item: RunComparison) => { date: string; value: number }[], withBenchmark: boolean) => {
    const rows = new Map<string, Record<string, number | string>>();
    results.forEach((item, index) => {
      pick(item).forEach((point) => {
        const row = rows.get(point.date) ?? { date: point.date };
        row[item.stem] = point.value;
        rows.set(point.date, row);
      });
      if (withBenchmark && index === 0) {
        (item.curves ?? []).forEach((point) => {
          const row = rows.get(point.date) ?? { date: point.date };
          row.benchmark = point.benchmark;
          rows.set(point.date, row);
        });
      }
    });
    return Array.from(rows.values()).sort((a, b) => String(a.date).localeCompare(String(b.date)));
  };
  const cumulativeData = byDate((item) => (item.curves ?? []).map((p) => ({ date: p.date, value: p.run })), true);
  const differenceData = byDate((item) => (item.curves ?? []).map((p) => ({ date: p.date, value: p.difference })), false);
  const shareData = byDate((item) => item.attribution?.llm_weight_share ?? [], false);
  const decileData = Array.from({ length: 10 }, (_, index) => {
    const row: Record<string, number | string | null> = { group: `D${index + 1}` };
    if (results[0]?.deciles) row.benchmark = results[0].deciles.benchmark[index];
    results.forEach((item) => {
      row[item.stem] = item.deciles?.run[index] ?? null;
    });
    return row;
  });

  const profileRows: ProfileRow[] = [
    { label: tr('年化净收益', 'Annualised net return'), key: 'annualized_net_return', format: (v) => pct(v) },
    { label: tr('年化毛收益', 'Annualised gross return'), key: 'annualized_gross_return', format: (v) => pct(v) },
    { label: tr('年化波动率', 'Annualised volatility'), key: 'annualized_volatility', format: (v) => pct(v) },
    { label: tr('夏普比率', 'Sharpe ratio'), key: 'sharpe_ratio', format: (v) => fixed(v) },
    { label: tr('最大回撤', 'Max drawdown'), key: 'max_drawdown', format: (v) => pct(v) },
    { label: 'Rank IC', key: 'rank_ic', format: (v) => fixed(v, 4) },
    { label: tr('年化换手', 'Annual turnover'), key: 'annualized_turnover', format: (v) => fixed(v, 1) },
    { label: tr('累计交易成本', 'Total transaction cost'), key: 'total_transaction_cost', format: (v) => pct(v) },
    { label: tr('末次重估因子数', 'Factors in model (last refit)'), key: 'factor_count_last', format: count },
    { label: tr('其中 LLM 因子', 'of which LLM'), key: 'llm_factor_count_last', format: count },
    { label: 'Lasso α', key: 'lasso_alpha', format: (v) => (v == null ? '--' : String(v)) },
  ];

  const chartLegend = (name: unknown) => labelOf(String(name));
  const percentTooltip = (value: unknown, name: unknown): [string, string] => [
    pct(Number(value)),
    labelOf(String(name)),
  ];

  return (
    <Card className="glass card-hover">
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span className="flex items-center gap-2">
            <GitCompare className="h-5 w-5" />
            {tr('与基准比较：Kelly 153 + LLM 因子是否带来增量', 'Compare with benchmark: do LLM factors add to Kelly 153?')}
          </span>
          <Button size="sm" variant="ghost" onClick={loadList} disabled={loadingList}>
            {loadingList ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          </Button>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        <p className="text-xs text-muted-foreground">
          {tr(
            '测试期（2015 年起）结果，仅供人工复核，不进入挖掘、提示词或记忆。所有统计量在两次运行共同覆盖的月份上逐月配对计算，t 值为 Newey-West 调整；悬停查看公式。',
            'Test-period (2015 on) results, for review by hand only; never fed to mining, prompts or memory. Every statistic pairs the two runs month by month over the months both cover; t-statistics are Newey-West. Hover for formulas.',
          )}
        </p>

        {error && (
          <div className="flex items-center gap-2 text-sm text-red-400">
            <AlertCircle className="h-4 w-4" />
            {error}
          </div>
        )}

        {benchmarkRun ? (
          <div className="rounded-lg border border-border/50 p-3 text-sm space-y-1">
            <div className="flex items-center gap-2">
              <Pin className="h-4 w-4 text-primary" />
              <span className="font-medium">{tr('基准', 'Benchmark')}：{runLabel(benchmarkRun)}</span>
              {benchmarkRun.has_coefficients && <Badge variant="outline">{tr('含系数', 'coefficients')}</Badge>}
            </div>
            <div className="text-xs text-muted-foreground">
              {benchmarkRun.model_type} · {benchmarkRun.market} · {benchmarkRun.test_range} ·{' '}
              {tr('末次重估因子数', 'factors at last refit')} {count(benchmarkRun.factor_count_last)} ·{' '}
              {tr('相关性剔除阈值', 'pruning |ρ| ≥')} {benchmarkRun.correlation_threshold ?? tr('关闭', 'off')}
            </div>
            <div className="text-xs">
              Sharpe {fixed(benchmarkRun.sharpe_ratio)} · {tr('年化净收益', 'ann. net return')}{' '}
              {pct(benchmarkRun.annualized_net_return)} · {tr('最大回撤', 'max drawdown')} {pct(benchmarkRun.max_drawdown)} ·
              Rank IC {fixed(benchmarkRun.rank_ic, 4)}
            </div>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">
            {tr('尚未固定基准：在下方选择一个仅 Kelly 的运行并点击图钉。', 'No benchmark is pinned: pin a Kelly-only run from the list below.')}
          </p>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-muted-foreground border-b border-border/50">
              <tr>
                <th className="py-2 pr-2" />
                <th className="text-left py-2 pr-4">{tr('已保存的运行', 'Saved runs')}</th>
                <th className="text-left py-2 px-2">{tr('模型', 'Model')}</th>
                <th className="text-right py-2 px-2">{tr('因子数', 'Factors')}</th>
                <th className="text-right py-2 px-2">LLM</th>
                <th className="text-right py-2 px-2">Sharpe</th>
                <th className="text-right py-2 px-2">{tr('年化净收益', 'Ann. net')}</th>
                <th className="text-right py-2 px-2">Rank IC</th>
                <th className="py-2 pl-2" />
              </tr>
            </thead>
            <tbody>
              {others.length === 0 && (
                <tr>
                  <td colSpan={9} className="py-3 text-muted-foreground">
                    {tr('还没有其他 Kelly 运行。用相同设置运行一次 “Kelly 153 + LLM” 即可在此比较。', 'No other Kelly runs yet. Run "Kelly 153 + LLM" with the same settings to compare it here.')}
                  </td>
                </tr>
              )}
              {others.map((run) => {
                const reason = (run.differences ?? [])
                  .map((item) => `${item.setting}: ${String(item.benchmark)} → ${String(item.run)}`)
                  .join('; ');
                const selectable = Boolean(run.comparable);
                return (
                  <tr key={run.stem} className={`border-b border-border/30 ${selectable ? '' : 'opacity-60'}`}>
                    <td className="py-2 pr-2">
                      <input
                        type="checkbox"
                        checked={selected.includes(run.stem)}
                        disabled={!selectable}
                        onChange={() => toggle(run.stem)}
                      />
                    </td>
                    <td className="py-2 pr-4" title={run.stem}>
                      <span style={{ color: selected.includes(run.stem) ? colorOf(run.stem) : undefined }}>{runLabel(run)}</span>
                      {list?.benchmark && !selectable && reason && (
                        <div className="text-xs text-muted-foreground">{tr('设置不同：', 'Different settings: ')}{reason}</div>
                      )}
                    </td>
                    <td className="py-2 px-2">{run.model_type ?? '--'}</td>
                    <td className="text-right py-2 px-2">{count(run.factor_count_last)}</td>
                    <td className="text-right py-2 px-2">{count(run.llm_factor_count)}</td>
                    <td className="text-right py-2 px-2">{fixed(run.sharpe_ratio)}</td>
                    <td className="text-right py-2 px-2">{pct(run.annualized_net_return)}</td>
                    <td className="text-right py-2 px-2">{fixed(run.rank_ic, 4)}</td>
                    <td className="py-2 pl-2 text-right">
                      {run.factor_source === 'kelly_jkp' && (
                        <Button size="sm" variant="ghost" title={tr('设为基准', 'Pin as benchmark')} onClick={() => pin(run.stem)}>
                          <Pin className="h-3 w-3" />
                        </Button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {loadingCompare && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            {tr('正在计算比较…', 'Computing the comparison…')}
          </div>
        )}

        {(comparison?.comparisons ?? [])
          .filter((item) => !item.comparable)
          .map((item) => (
            <p key={item.stem} className="text-xs text-muted-foreground">
              {labelOf(item.stem)}：{item.reason ?? tr('设置不同，未比较', 'different settings, not compared')}
            </p>
          ))}

        {results.length > 0 && (
          <>
            <section className="space-y-2">
              <h4 className="text-sm font-medium" title={formula('cumulative_return')}>
                {tr('多空组合累计净收益', 'Cumulative long-short net return')}
              </h4>
              <ResponsiveContainer width="100%" height={300}>
                <LineChart data={cumulativeData} margin={{ top: 10, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#374151" opacity={0.2} vertical={false} />
                  <XAxis dataKey="date" tick={AXIS_TICK} tickLine={false} axisLine={false} minTickGap={40}
                    tickFormatter={(value) => String(value).slice(0, 7)} />
                  <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false}
                    tickFormatter={(value) => `${(Number(value) * 100).toFixed(0)}%`} />
                  <Tooltip contentStyle={TOOLTIP_STYLE}
                    formatter={percentTooltip} />
                  <Legend formatter={chartLegend} />
                  <Line type="monotone" dataKey="benchmark" stroke={BENCHMARK_COLOR} strokeWidth={2}
                    strokeDasharray="5 3" dot={false} />
                  {results.map((item) => (
                    <Line key={item.stem} type="monotone" dataKey={item.stem} stroke={colorOf(item.stem)}
                      strokeWidth={2} dot={false} />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </section>

            <section className="space-y-2 overflow-x-auto">
              <h4 className="text-sm font-medium">{tr('逐项比较与检验', 'Side by side, with tests')}</h4>
              <table className="w-full text-sm">
                <thead className="text-muted-foreground border-b border-border/50">
                  <tr>
                    <th className="text-left py-2 pr-4">{tr('指标', 'Measure')}</th>
                    <th className="text-right py-2 px-2">{tr('基准', 'Benchmark')}</th>
                    {results.map((item) => (
                      <th key={item.stem} className="text-right py-2 px-2" style={{ color: colorOf(item.stem) }}>
                        {labelOf(item.stem)} <span className="text-muted-foreground">(Δ)</span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {profileRows.map((row) => {
                    const base = results[0].profile?.benchmark?.[row.key] as Num;
                    return (
                      <tr key={row.key} className="border-b border-border/30" title={formula('profile')}>
                        <td className="py-2 pr-4">{row.label}</td>
                        <td className="text-right py-2 px-2">{row.format(base)}</td>
                        {results.map((item) => {
                          const value = item.profile?.run?.[row.key] as Num;
                          const delta = value != null && base != null ? value - base : null;
                          return (
                            <StatCell key={item.stem} main={row.format(value)}
                              note={delta == null ? undefined : `(${withSign(row.format(delta), delta)})`} />
                          );
                        })}
                      </tr>
                    );
                  })}
                  <tr className="border-b border-border/30" title={formula('spanning_alpha')}>
                    <td className="py-2 pr-4">{tr('跨越 α（年化）', 'Spanning α (annual)')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => (
                      <StatCell key={item.stem} main={pct(item.spanning?.alpha_annual)}
                        note={`t=${fixed(item.spanning?.alpha_t)}`} strong={significant(item.spanning?.alpha_t)} />
                    ))}
                  </tr>
                  <tr className="border-b border-border/30" title={formula('spanning_alpha')}>
                    <td className="py-2 pr-4">{tr('对基准的 β', 'β on benchmark')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => (
                      <StatCell key={item.stem} main={fixed(item.spanning?.beta)} note={`R²=${fixed(item.spanning?.r2)}`} />
                    ))}
                  </tr>
                  <tr className="border-b border-border/30" title={formula('return_difference')}>
                    <td className="py-2 pr-4">{tr('月收益差（年化）', 'Return difference (annual)')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => (
                      <StatCell key={item.stem} main={pct(item.return_difference?.mean_annual)}
                        note={`t=${fixed(item.return_difference?.t)} · ${pct(item.return_difference?.positive_share, 0)} ${tr('月份为正', 'months up')}`}
                        strong={significant(item.return_difference?.t)} />
                    ))}
                  </tr>
                  <tr className="border-b border-border/30" title={formula('rank_ic_difference')}>
                    <td className="py-2 pr-4">{tr('Rank IC 差', 'Rank IC difference')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => {
                      const ic = item.rank_ic_difference;
                      return ic?.available ? (
                        <StatCell key={item.stem} main={withSign(fixed(ic.mean, 4), ic.mean)}
                          note={`t=${fixed(ic.t)}`} strong={significant(ic.t)} />
                      ) : (
                        <td key={item.stem} className="text-right py-2 px-2 text-xs text-muted-foreground">{ic?.reason ?? '--'}</td>
                      );
                    })}
                  </tr>
                  <tr className="border-b border-border/30" title={formula('sharpe_difference')}>
                    <td className="py-2 pr-4">{tr('夏普差（Ledoit–Wolf）', 'Sharpe difference (Ledoit–Wolf)')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => {
                      const sharpe = item.sharpe_difference;
                      return sharpe?.available ? (
                        <StatCell key={item.stem} main={withSign(fixed(sharpe.difference), sharpe.difference)}
                          note={`p=${fixed(sharpe.p_value, 3)}`}
                          strong={sharpe.p_value != null && sharpe.p_value < 0.05} />
                      ) : (
                        <td key={item.stem} className="text-right py-2 px-2 text-xs text-muted-foreground">{sharpe?.reason ?? '--'}</td>
                      );
                    })}
                  </tr>
                  <tr>
                    <td className="py-2 pr-4 text-muted-foreground">{tr('共同月份 / NW 滞后', 'Common months / NW lags')}</td>
                    <td className="text-right py-2 px-2">--</td>
                    {results.map((item) => (
                      <td key={item.stem} className="text-right py-2 px-2 text-muted-foreground">
                        {item.months} ({item.first_month} – {item.last_month}) / {item.nw_lags}
                      </td>
                    ))}
                  </tr>
                </tbody>
              </table>
            </section>

            <section className="space-y-2">
              <h4 className="text-sm font-medium" title={formula('cumulative_difference')}>
                {tr('累计月收益差（相对基准）', 'Cumulative return difference against the benchmark')}
              </h4>
              <ResponsiveContainer width="100%" height={220}>
                <LineChart data={differenceData} margin={{ top: 10, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#374151" opacity={0.2} vertical={false} />
                  <XAxis dataKey="date" tick={AXIS_TICK} tickLine={false} axisLine={false} minTickGap={40}
                    tickFormatter={(value) => String(value).slice(0, 7)} />
                  <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false}
                    domain={[(low: number) => Math.min(low, -0.01), (high: number) => Math.max(high, 0.01)]}
                    tickFormatter={(value) => `${(Number(value) * 100).toFixed(1)}%`} />
                  <ReferenceLine y={0} stroke={BENCHMARK_COLOR} strokeDasharray="4 4" />
                  <Tooltip contentStyle={TOOLTIP_STYLE}
                    formatter={percentTooltip} />
                  <Legend formatter={chartLegend} />
                  {results.map((item) => (
                    <Line key={item.stem} type="monotone" dataKey={item.stem} stroke={colorOf(item.stem)}
                      strokeWidth={2} dot={false} />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </section>

            <section className="space-y-2">
              <h4 className="text-sm font-medium">{tr('十分组年化净收益（D10 为预测最高组）', 'Decile annualised net returns (D10 = highest score)')}</h4>
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={decileData} margin={{ top: 10, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#374151" opacity={0.2} vertical={false} />
                  <XAxis dataKey="group" tick={AXIS_TICK} tickLine={false} axisLine={false} />
                  <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false}
                    tickFormatter={(value) => `${(Number(value) * 100).toFixed(0)}%`} />
                  <Tooltip contentStyle={TOOLTIP_STYLE}
                    formatter={percentTooltip} />
                  <Legend formatter={chartLegend} />
                  <Bar dataKey="benchmark" fill={BENCHMARK_COLOR} />
                  {results.map((item) => (
                    <Bar key={item.stem} dataKey={item.stem} fill={colorOf(item.stem)} />
                  ))}
                </BarChart>
              </ResponsiveContainer>
            </section>

            <section className="space-y-4">
              <h4 className="text-sm font-medium">{tr('哪些 LLM 因子在起作用', 'Which LLM factors carry the weight')}</h4>
              {shareData.length > 0 && (
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground" title={formula('llm_weight_share')}>
                    {tr('每次重估时 LLM 因子占 Lasso 系数绝对值之和的比例', 'Share of total |Lasso coefficient| held by LLM factors at each refit')}
                  </p>
                  <ResponsiveContainer width="100%" height={200}>
                    <LineChart data={shareData} margin={{ top: 10, right: 16, left: 0, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#374151" opacity={0.2} vertical={false} />
                      <XAxis dataKey="date" tick={AXIS_TICK} tickLine={false} axisLine={false} minTickGap={40}
                        tickFormatter={(value) => String(value).slice(0, 7)} />
                      <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false}
                        tickFormatter={(value) => `${(Number(value) * 100).toFixed(0)}%`} />
                      <Tooltip contentStyle={TOOLTIP_STYLE}
                        formatter={percentTooltip} />
                      <Legend formatter={chartLegend} />
                      {results.map((item) => (
                        <Line key={item.stem} type="stepAfter" dataKey={item.stem} stroke={colorOf(item.stem)}
                          strokeWidth={2} dot={false} />
                      ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              )}
              {results.map((item) => {
                const attribution = item.attribution;
                if (!attribution) return null;
                return (
                  <div key={item.stem} className="space-y-2">
                    <h5 className="text-sm" style={{ color: colorOf(item.stem) }}>{labelOf(item.stem)}</h5>
                    {!attribution.available ? (
                      <p className="text-xs text-muted-foreground">{attribution.reason}</p>
                    ) : (
                      <table className="w-full text-sm">
                        <thead className="text-muted-foreground border-b border-border/50">
                          <tr>
                            <th className="text-left py-1 pr-4">{tr('LLM 因子', 'LLM factor')}</th>
                            <th className="text-right py-1 px-2" title={formula('selection_rate')}>{tr('入选比例', 'Selected')}</th>
                            <th className="text-right py-1 px-2">{tr('平均系数', 'Mean coef')}</th>
                            <th className="text-right py-1 px-2">{tr('平均 |系数|', 'Mean |coef|')}</th>
                            <th className="text-right py-1 px-2">{tr('末次系数', 'Last coef')}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(attribution.llm_factors ?? []).slice(0, 15).map((row) => (
                            <tr key={row.factor} className="border-b border-border/30">
                              <td className="py-1 pr-4 [overflow-wrap:anywhere]">{row.factor}</td>
                              <td className="text-right py-1 px-2">{pct(row.selection_rate, 0)}</td>
                              <td className="text-right py-1 px-2">{fixed(row.mean_coef, 5)}</td>
                              <td className="text-right py-1 px-2">{fixed(row.mean_abs_coef, 5)}</td>
                              <td className="text-right py-1 px-2">{fixed(row.last_coef, 5)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                    {attribution.pruning.kelly_replaced_by_llm.length > 0 && (
                      <p className="text-xs text-muted-foreground">
                        {tr('相关性剔除中被 LLM 因子替代的 Kelly 因子：', 'Kelly factors pruning replaced with an LLM factor: ')}
                        {attribution.pruning.kelly_replaced_by_llm
                          .map((row) => `${row.removed} → ${row.kept} (ρ=${fixed(row.correlation)})`).join('; ')}
                      </p>
                    )}
                    {attribution.pruning.llm_removed_for_kelly.length > 0 && (
                      <p className="text-xs text-muted-foreground">
                        {tr('因与 Kelly 因子高度相关而被剔除的 LLM 因子：', 'LLM factors pruned as near-copies of a Kelly factor: ')}
                        {attribution.pruning.llm_removed_for_kelly
                          .map((row) => `${row.removed} ≈ ${row.kept} (ρ=${fixed(row.correlation)})`).join('; ')}
                      </p>
                    )}
                    {(attribution.kelly_selection_change ?? []).length > 0 && (
                      <p className="text-xs text-muted-foreground">
                        {tr('加入 LLM 因子后 Lasso 更少选用的 Kelly 因子：', 'Kelly factors Lasso selects less once LLM factors join: ')}
                        {(attribution.kelly_selection_change ?? [])
                          .map((row) => `${row.factor} ${pct(row.benchmark_rate, 0)} → ${pct(row.run_rate, 0)}`).join('; ')}
                      </p>
                    )}
                  </div>
                );
              })}
            </section>
          </>
        )}
      </CardContent>
    </Card>
  );
};
