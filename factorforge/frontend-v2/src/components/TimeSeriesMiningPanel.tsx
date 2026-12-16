import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, ArrowUpRight, Loader2, Play, Square } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Textarea } from '@/components/ui/Textarea';
import { useLanguage } from '@/context/LanguageContext';
import {
  cancelTimeSeries,
  getLatestTimeSeriesMining,
  getTimeSeriesConfig,
  getTimeSeriesLibrary,
  startTimeSeriesMining,
} from '@/services/api';
import type { MinedTimeSeriesFactor, TimeSeriesMiningTask } from '@/services/api';
import { formatTokens } from '@/utils/runInfo';
import { INTERVALS, TIME_SERIES_LOAD_EVENT, holdingTime } from '@/utils/timeSeries';
import type { TimeSeriesPreset } from '@/utils/timeSeries';

const REASONS: Record<string, [string, string]> = {
  sign: ['训练期与验证期方向不一致', 'sign differs between training and validation'],
  significance: ['不够显著', 'not significant'],
  cost: ['扣费后不赚钱', 'loses money after cost'],
  correlation: ['与已入选因子太像', 'too similar to an admitted factor'],
};

const inputClass = 'mt-1 w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm';
const number = (value?: number | null, digits = 2) => (value == null ? '--' : value.toFixed(digits));

export const TimeSeriesMiningPanel: React.FC<{ onOpenBacktest: () => void }> = ({ onOpenBacktest }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  const t = (chinese: string, english: string) => (zh ? chinese : english);
  const [symbols, setSymbols] = useState<Record<string, string[]> | null>(null);
  const [minuteSymbols, setMinuteSymbols] = useState<string[]>([]);
  const [useMinutes, setUseMinutes] = useState(true);
  const [symbol, setSymbol] = useState('');
  const [interval, setInterval_] = useState('1h');
  const [direction, setDirection] = useState('');
  const [rounds, setRounds] = useState(3);
  const [perRound, setPerRound] = useState(3);
  const [horizon, setHorizon] = useState(24);
  const [mode, setMode] = useState<'long_short' | 'long'>('long_short');
  const [costBps, setCostBps] = useState(5);
  const [segments, setSegments] = useState<Record<'train' | 'valid' | 'test', [string, string]>>({
    train: ['2020-01-01', '2022-12-31'], valid: ['2023-01-01', '2023-12-31'], test: ['2024-01-01', '2025-12-31'],
  });
  const [task, setTask] = useState<TimeSeriesMiningTask | null>(null);
  const [library, setLibrary] = useState<{ factors: MinedTimeSeriesFactor[]; trials: number; criticalT: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  const running = task?.status === 'running';
  const roundsDone = task?.result?.rounds.length ?? 0;

  useEffect(() => {
    getTimeSeriesConfig().then((response) => {
      const found = response.data?.symbols ?? {};
      setSymbols(found);
      setMinuteSymbols(response.data?.minuteSymbols ?? []);
      setSymbol((previous) => previous || Object.keys(found)[0] || '');
    }).catch((reason) => setError(String(reason?.message ?? reason)));
  }, []);

  const hasMinutes = minuteSymbols.includes(symbol);
  const intervals = symbols?.[symbol] ?? [];
  useEffect(() => {
    if (intervals.length && !intervals.includes(interval)) setInterval_(intervals[0]);
  }, [symbol, symbols]);

  useEffect(() => {
    const sync = async () => {
      const current = sequence.current;
      try {
        const latest = (await getLatestTimeSeriesMining()).data?.task ?? null;
        if (current === sequence.current) setTask(latest);
      } catch {
        // Keep the last view through a brief connection problem.
      }
    };
    void sync();
    const timer = window.setInterval(sync, running ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [running]);

  useEffect(() => {
    if (!symbol || !intervals.includes(interval)) return undefined;
    let current = true;
    getTimeSeriesLibrary(symbol, interval)
      .then((response) => { if (current) setLibrary(response.data ?? null); })
      .catch(() => { if (current) setLibrary(null); });
    return () => { current = false; };
  }, [symbol, interval, symbols, task?.status, roundsDone]);

  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    sequence.current += 1;
    try {
      await action();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };
  const start = () => act(async () => {
    const response = await startTimeSeriesMining({
      symbol, interval, direction: direction.trim(), rounds, factorsPerRound: perRound, horizon, mode, costBps, segments,
      useMinutes: useMinutes && hasMinutes,
    });
    setTask(response.data?.task ?? null);
  });
  const stop = () => act(async () => {
    if (!task) return;
    await cancelTimeSeries(task.taskId);
    setTask({ ...task, status: 'cancelled', message: null });
  });

  const admitted = library?.factors.filter((factor) => factor.admitted) ?? [];
  const openBacktest = (factors: MinedTimeSeriesFactor[]) => {
    const preset: TimeSeriesPreset = {
      symbol, interval, horizon: factors[0].horizon, mode: factors[0].mode, costBps: factors[0].cost_bps, segments,
      formulas: factors.map(({ name, expression }) => ({ name, expression })),
    };
    window.dispatchEvent(new CustomEvent(TIME_SERIES_LOAD_EVENT, { detail: preset }));
    onOpenBacktest();
  };

  return (
    <div className="space-y-6 pb-10" data-no-translate>
      <Card className="glass">
        <CardHeader><CardTitle>{t('时序因子挖掘', 'Time-series factor mining')}</CardTitle></CardHeader>
        <CardContent className="space-y-5">
          <p className="text-sm text-muted-foreground">
            {t('GPT 为单个币种提出公式，按训练期和验证期打分后改进下一轮。测试期数据不参与挖掘，GPT 也看不到。',
              'The LLM proposes formulas for one asset and improves them on training and validation results. Test-period data is never loaded into mining.')}
          </p>
          {symbols && !Object.keys(symbols).length && (
            <p className="text-sm text-amber-600">{t('还没有 K 线数据，请先在「时序回测」页设置数据目录。', 'No bar data yet. Set the data folder on the Time Series page first.')}</p>
          )}
          <label className="block text-sm font-medium">{t('挖掘方向', 'Research direction')}
            <Textarea className="mt-1 min-h-[80px] font-normal" value={direction} onChange={(e) => setDirection(e.target.value)}
              placeholder={t('例如：放量下跌后的缓慢反弹，要求换手低', 'e.g. slow rebound after a high-volume sell-off, with low turnover')} />
          </label>
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <label className="text-sm">{t('币种', 'Asset')}
              <select className={inputClass} value={symbol} onChange={(e) => setSymbol(e.target.value)}>{Object.keys(symbols ?? {}).map((name) => <option key={name}>{name}</option>)}</select>
            </label>
            <label className="text-sm">{t('K 线频率', 'Bar interval')}
              <select className={inputClass} value={interval} onChange={(e) => setInterval_(e.target.value)}>{intervals.map((value) => <option key={value} value={value}>{INTERVALS[value]?.[zh ? 'zh' : 'en'] ?? value}</option>)}</select>
            </label>
            <label className="text-sm">{t('挖掘轮数', 'Rounds')}<input type="number" min={1} max={20} className={inputClass} value={rounds} onChange={(e) => setRounds(Number(e.target.value))} /></label>
            <label className="text-sm">{t('每轮因子数', 'Factors per round')}<input type="number" min={1} max={5} className={inputClass} value={perRound} onChange={(e) => setPerRound(Number(e.target.value))} /></label>
            <label className="text-sm">{t('持有 K 线数', 'Bars held')}<input type="number" min={1} max={336} className={inputClass} value={horizon} onChange={(e) => setHorizon(Number(e.target.value))} /><span className="text-xs text-muted-foreground">{holdingTime(horizon, interval, zh)}</span></label>
            <label className="text-sm">{t('方向', 'Direction')}
              <select className={inputClass} value={mode} onChange={(e) => setMode(e.target.value as 'long' | 'long_short')}>
                <option value="long_short">{t('可多可空', 'Long and short')}</option><option value="long">{t('只做多', 'Long only')}</option>
              </select>
            </label>
            <label className="text-sm">{t('单边成本（bps）', 'Cost per side (bps)')}<input type="number" min={0} max={100} step={0.5} className={inputClass} value={costBps} onChange={(e) => setCostBps(Number(e.target.value))} /></label>
          </div>
          <label className={`flex items-start gap-2 text-sm ${hasMinutes ? '' : 'opacity-50'}`}>
            <input type="checkbox" className="mt-1" disabled={!hasMinutes} checked={useMinutes && hasMinutes} onChange={(e) => setUseMinutes(e.target.checked)} />
            <span><span className="font-medium">{t('用 1 分钟数据构造因子', 'Build factors from 1-minute data')}</span>
              <span className="block text-xs text-muted-foreground">{hasMinutes
                ? t('把每根 K 线内部的分钟数据汇总成波动、偏度、量价分布等特征，再组成低频因子。', 'Summarizes the minutes inside each bar into volatility, skew or volume-profile features and builds lower-frequency factors from them.')
                : t('数据目录中没有该币种的 1 分钟文件。', 'The data folder has no 1-minute file for this asset.')}</span>
            </span>
          </label>
          <div className="grid gap-4 md:grid-cols-3">
            {([['train', t('训练期', 'Training')], ['valid', t('验证期', 'Validation')], ['test', t('测试期（不参与挖掘）', 'Test (not used here)')]] as const).map(([key, label]) => (
              <div key={key} className="text-sm">{label}
                <div className="flex gap-2">{[0, 1].map((side) => (
                  <input key={side} type="date" aria-label={`${label} ${side ? t('结束', 'end') : t('开始', 'start')}`} className={inputClass} value={segments[key][side]}
                    onChange={(e) => setSegments((previous) => {
                      const dates = [...previous[key]] as [string, string];
                      dates[side] = e.target.value;
                      return { ...previous, [key]: dates };
                    })} />
                ))}</div>
              </div>
            ))}
          </div>
          {error && <div className="flex items-center gap-2 text-sm text-red-500"><AlertCircle className="h-4 w-4 shrink-0" />{error}</div>}
          <div className="flex justify-end">
            {running
              ? <Button variant="outline" disabled={busy} onClick={stop}><Square className="mr-2 h-4 w-4" />{t('停止挖掘', 'Stop')}</Button>
              : <Button disabled={busy || !direction.trim() || !intervals.includes(interval)} onClick={start}><Play className="mr-2 h-4 w-4" />{t('开始时序挖掘', 'Start mining')}</Button>}
          </div>
        </CardContent>
      </Card>

      {task && (
        <Card className="glass">
          <CardHeader><CardTitle className="flex flex-wrap items-center gap-2 text-base">
            {running && <Loader2 className="h-4 w-4 animate-spin" />}
            {{ running: t('正在挖掘', 'Mining'), completed: t('最近一次挖掘：已完成', 'Last run: completed'), failed: t('最近一次挖掘：失败', 'Last run: failed'), cancelled: t('最近一次挖掘：已停止', 'Last run: stopped') }[task.status]}
            <span className="text-xs font-normal text-muted-foreground">
              {task.result && `${task.result.config.symbol} · ${task.result.config.interval} · ${t('轮次', 'round')} ${roundsDone}/${task.result.config.rounds}`}
              {task.tokens ? ` · ${formatTokens(task.tokens)} tokens` : ''}
            </span>
          </CardTitle></CardHeader>
          <CardContent className="space-y-3 text-sm">
            {task.status === 'failed' && <p className="text-red-500 [overflow-wrap:anywhere]">{task.message}</p>}
            {task.result?.rounds.map((round) => (
              <div key={round.round} className="rounded-lg border border-border/50 p-3">
                <div className="font-medium">{t(`第 ${round.round} 轮`, `Round ${round.round}`)}：{round.names.length ? round.names.join(', ') : t('没有可用因子', 'no usable factor')}</div>
                {round.hypothesis && <p className="mt-1 text-muted-foreground">{round.hypothesis}</p>}
                {round.error && <p className="mt-1 text-red-500 [overflow-wrap:anywhere]">{round.error}</p>}
                {round.skipped.map((s) => <p key={s.name + s.expression} className="mt-1 text-xs text-amber-600 [overflow-wrap:anywhere]">{t('跳过', 'Skipped')} {s.name}: {s.reason}</p>)}
              </div>
            ))}
            {running && !task.result && <p className="text-muted-foreground">{t('正在等待 GPT 提出第一批因子…', 'Waiting for the first proposals…')}</p>}
          </CardContent>
        </Card>
      )}

      {library && library.factors.length > 0 && (
        <Card className="glass">
          <CardHeader><CardTitle className="flex flex-wrap items-center justify-between gap-3 text-base">
            <span>{t('时序因子库', 'Time-series library')} · {symbol} · {interval}
              <span className="ml-2 text-xs font-normal text-muted-foreground">
                {t(`共试过 ${library.trials} 个，入选 ${admitted.length} 个`, `${library.trials} tried, ${admitted.length} admitted`)}
              </span>
            </span>
            <Button variant="outline" disabled={!admitted.length} onClick={() => openBacktest(admitted)}>{t('用入选因子做时序回测', 'Backtest admitted factors')}<ArrowUpRight className="ml-1 h-4 w-4" /></Button>
          </CardTitle></CardHeader>
          <CardContent>
            <p className="mb-3 text-xs text-muted-foreground">
              {t(`入选条件：训练期与验证期方向一致；验证期 |t| ≥ ${library.criticalT.toFixed(2)}（试得越多，门槛越高）；验证期扣费后 Sharpe 为正；与已入选因子不太像。以下都是训练期和验证期的数字。`,
                `Admission: same sign in training and validation; validation |t| ≥ ${library.criticalT.toFixed(2)} (rises with every trial); positive validation Sharpe after cost; not too similar to admitted factors. All figures are training and validation only.`)}
            </p>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b text-left text-muted-foreground">
                  <th className="py-2">{t('因子', 'Factor')}</th><th className="px-2 text-right">{t('训练 IC', 'Train IC')}</th><th className="px-2 text-right">{t('验证 IC (t)', 'Valid IC (t)')}</th>
                  <th className="px-2 text-right">{t('验证 Sharpe', 'Valid Sharpe')}</th><th className="px-2 text-right">{t('年换手', 'Turnover/yr')}</th><th className="px-2">{t('结论', 'Verdict')}</th><th />
                </tr></thead>
                <tbody>{[...library.factors].reverse().sort((a, b) => Number(b.admitted) - Number(a.admitted)).map((factor) => (
                  <tr key={factor.name} className="border-b border-border/40 align-top">
                    <td className="max-w-[360px] py-2"><div className="font-medium [overflow-wrap:anywhere]">{factor.name}</div><code className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{factor.expression}</code></td>
                    <td className="px-2 py-2 text-right font-mono">{number(factor.train_ic.ic, 4)}</td>
                    <td className="whitespace-nowrap px-2 py-2 text-right font-mono">{number(factor.valid_ic.ic, 4)} ({number(factor.valid_ic.t_stat, 1)})</td>
                    <td className="px-2 py-2 text-right font-mono">{number(factor.valid.sharpe_ratio)}</td>
                    <td className="px-2 py-2 text-right font-mono">{number(factor.valid.annualized_turnover, 0)}</td>
                    <td className={`px-2 py-2 ${factor.admitted ? 'font-medium text-emerald-700' : 'text-muted-foreground'}`}>{factor.admitted ? t('入选', 'Admitted') : factor.reasons.map((code) => REASONS[code]?.[zh ? 0 : 1] ?? code).join(zh ? '；' : '; ')}</td>
                    <td className="py-2 text-right"><button type="button" className="whitespace-nowrap text-xs font-medium text-emerald-700 hover:underline" onClick={() => openBacktest([factor])}>{t('回测', 'Backtest')}</button></td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
};
