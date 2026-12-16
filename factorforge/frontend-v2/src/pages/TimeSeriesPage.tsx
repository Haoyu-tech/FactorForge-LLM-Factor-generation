import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2, Play, Settings2, Square, TrendingUp } from 'lucide-react';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Button } from '@/components/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Textarea } from '@/components/ui/Textarea';
import { useLanguage } from '@/context/LanguageContext';
import {
  cancelTimeSeries,
  getLatestTimeSeries,
  getTimeSeriesConfig,
  startTimeSeries,
  updateSystemConfig,
} from '@/services/api';
import type { TimeSeriesConfig, TimeSeriesSummary, TimeSeriesTask } from '@/services/api';
import { INTERVALS, TIME_SERIES_LOAD_EVENT, holdingTime } from '@/utils/timeSeries';
import type { TimeSeriesPreset } from '@/utils/timeSeries';

const EXAMPLES = [
  'reversal_4 = -1 * ($close / DELAY($close, 4) - 1)',
  'momentum_24 = $close / DELAY($close, 24) - 1',
  'volume_shock = TS_ZSCORE($volume, 48) * SIGN($return)',
  'range_position_48 = ($close - TS_MIN($low, 48)) / (TS_MAX($high, 48) - TS_MIN($low, 48) + 1e-12)',
].join('\n');

const MINUTE_EXAMPLES = [
  'intrabar_volatility = TS_MEAN(M_STD($return), 24)',
  'intrabar_skew = TS_MEAN(M_SKEW($return), 24)',
  'up_volume_share = TS_MEAN(M_SUM($volume * ($return > 0)) / (M_SUM($volume) + 1e-12), 24)',
  'vwap_gap = $close / (M_SUM($close * $volume) / (M_SUM($volume) + 1e-12)) - 1',
  'late_volume_share = TS_MEAN(M_SUM($volume * ($progress > 0.75)) / (M_SUM($volume) + 1e-12), 24)',
  'price_volume_corr = TS_MEAN(M_CORR($close, $volume), 24)',
].join('\n');

const percent = (value?: number | null) => (value == null ? '--' : `${(value * 100).toFixed(2)}%`);
const number = (value?: number | null, digits = 2) => (value == null ? '--' : value.toFixed(digits));

/** One `name = formula` per line; the name is optional. */
function parseFormulas(text: string) {
  return text.split('\n').map((line) => line.trim()).filter((line) => line && !line.startsWith('#')).map((line, i) => {
    const named = line.match(/^([^=$()]+?)\s*=(?!=)\s*(.+)$/);
    return named ? { name: named[1].trim(), expression: named[2] } : { name: `factor_${i + 1}`, expression: line };
  });
}

const inputClass = 'w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm';

export const TimeSeriesPage: React.FC<{ isActive: boolean }> = ({ isActive }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  const t = (chinese: string, english: string) => (zh ? chinese : english);
  const [config, setConfig] = useState<TimeSeriesConfig | null>(null);
  const [dataDir, setDataDir] = useState('');
  const [task, setTask] = useState<TimeSeriesTask | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [symbol, setSymbol] = useState('');
  const [interval, setInterval_] = useState('1h');
  const [horizon, setHorizon] = useState(4);
  const [mode, setMode] = useState<'long_short' | 'long'>('long_short');
  const [costBps, setCostBps] = useState(5);
  const [formulas, setFormulas] = useState(EXAMPLES);
  const [segments, setSegments] = useState<Record<'train' | 'valid' | 'test', [string, string]>>({
    train: ['2020-01-01', '2022-12-31'], valid: ['2023-01-01', '2023-12-31'], test: ['2024-01-01', '2025-12-31'],
  });
  // A poll sent before a start or stop must not overwrite the newer state.
  const sequence = useRef(0);

  const fail = (reason: unknown) => setError(reason instanceof Error ? reason.message : String(reason));

  const loadConfig = async () => {
    const data = (await getTimeSeriesConfig()).data;
    if (!data) return;
    setConfig(data);
    setDataDir(data.dataDir);
    const symbols = Object.keys(data.symbols);
    setSymbol((previous) => (symbols.includes(previous) ? previous : symbols[0] ?? ''));
  };

  useEffect(() => {
    if (isActive) loadConfig().catch(fail);
  }, [isActive]);

  useEffect(() => {
    const load = (event: Event) => {
      const preset = (event as CustomEvent<TimeSeriesPreset>).detail;
      setSymbol(preset.symbol);
      setInterval_(preset.interval);
      setHorizon(preset.horizon);
      setMode(preset.mode);
      setCostBps(preset.costBps);
      setSegments(preset.segments);
      setFormulas(preset.formulas.map((f) => `${f.name} = ${f.expression}`).join('\n'));
      window.scrollTo({ top: 0 });
    };
    window.addEventListener(TIME_SERIES_LOAD_EVENT, load);
    return () => window.removeEventListener(TIME_SERIES_LOAD_EVENT, load);
  }, []);

  const running = task?.status === 'running';
  useEffect(() => {
    if (!isActive) return undefined;
    const sync = async () => {
      const current = sequence.current;
      try {
        const latest = (await getLatestTimeSeries()).data?.task ?? null;
        if (current === sequence.current) setTask(latest);
      } catch {
        // Keep the last view through a brief connection problem.
      }
    };
    void sync();
    const timer = window.setInterval(sync, running ? 1500 : 10000);
    return () => window.clearInterval(timer);
  }, [isActive, running]);

  const intervals = config?.symbols[symbol] ?? [];
  useEffect(() => {
    if (intervals.length && !intervals.includes(interval)) setInterval_(intervals[0]);
  }, [symbol, config]);

  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    sequence.current += 1;
    try {
      await action();
    } catch (reason) {
      fail(reason);
    } finally {
      setBusy(false);
    }
  };

  const start = () => act(async () => {
    const response = await startTimeSeries({
      symbol, interval, horizon, mode, costBps, refitMonths: 3, segments, formulas: parseFormulas(formulas),
    });
    setTask(response.data?.task ?? null);
  });
  const stop = () => act(async () => {
    if (task) setTask((await cancelTimeSeries(task.taskId)).data?.task ?? null);
  });
  const saveDataDir = () => act(async () => {
    await updateSystemConfig({ TIMESERIES_DATA_DIR: dataDir.trim() });
    await loadConfig();
  });

  const result = task?.status === 'completed' ? task.result : null;
  const metrics = result?.metrics;
  const losingValidation = metrics?.validation_trials.every((trial) => (trial.sharpe_ratio ?? 0) <= 0);
  const rows: Array<[string, (s: TimeSeriesSummary) => string]> = [
    [t('年化净收益', 'Annualized net return'), (s) => percent(s.annualized_net_return)],
    ['Sharpe', (s) => number(s.sharpe_ratio)],
    [t('Sharpe 的 t 值', 'Sharpe t value'), (s) => number(s.sharpe_t_stat)],
    [t('最大回撤', 'Max drawdown'), (s) => percent(s.max_drawdown)],
    [t('年化波动', 'Annualized volatility'), (s) => percent(s.annualized_volatility)],
    [t('扣费前年均收益', 'Yearly gross return'), (s) => percent(s.annualized_gross_mean)],
    [t('年均交易成本', 'Yearly trading cost'), (s) => percent(s.annualized_cost)],
    [t('年均资金费率支出', 'Yearly funding paid'), (s) => (metrics?.funding_included ? percent(s.annualized_funding) : '--')],
    [t('年换手（倍）', 'Turnover per year (x)'), (s) => number(s.annualized_turnover, 1)],
    [t('平均仓位', 'Average position size'), (s) => percent(s.average_exposure)],
  ];

  return (
    <div className="space-y-6" data-no-translate>
      <div>
        <h1 className="text-2xl font-bold">{t('时序回测', 'Time-Series Backtest')}</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {t('对单个币种预测涨跌并决定做多、做空或空仓，不与其他币种比较。',
            'Forecasts one asset and goes long, short or flat. It does not compare assets.')}
        </p>
      </div>

      <Card className="glass">
        <CardHeader><CardTitle className="flex items-center gap-2"><Settings2 className="h-5 w-5 text-primary" />{t('回测配置', 'Settings')}</CardTitle></CardHeader>
        <CardContent className="space-y-5">
          <div>
            <label className="mb-1 block text-sm font-medium" htmlFor="ts-dir">{t('K 线数据目录', 'Bar data folder')}</label>
            <div className="flex gap-2">
              <input id="ts-dir" className={inputClass} value={dataDir} onChange={(e) => setDataDir(e.target.value)} placeholder="E:\data\crypto" />
              <Button variant="outline" className="shrink-0 whitespace-nowrap" disabled={busy || running || !dataDir.trim() || dataDir === config?.dataDir} onClick={saveDataDir}>{t('保存', 'Save')}</Button>
            </div>
            {config && !Object.keys(config.symbols).length && (
              <p className="mt-1 text-xs text-amber-600">
                {t('目录中没有找到数据。文件名需形如 btc_usdt_perp_1h_*.csv，频率可为 30m、1h、4h、1d，分钟因子另需 1m。',
                  'No data found. Files must be named like btc_usdt_perp_1h_*.csv (30m, 1h, 4h or 1d; minute factors also need 1m).')}
              </p>
            )}
          </div>

          <div className="grid grid-cols-2 gap-4 md:grid-cols-5">
            <label className="text-sm">{t('币种', 'Asset')}
              <select className={`${inputClass} mt-1`} value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                {Object.keys(config?.symbols ?? {}).map((name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            <label className="text-sm">{t('K 线频率', 'Bar interval')}
              <select className={`${inputClass} mt-1`} value={interval} onChange={(e) => setInterval_(e.target.value)}>
                {intervals.map((value) => <option key={value} value={value}>{INTERVALS[value]?.[zh ? 'zh' : 'en'] ?? value}</option>)}
              </select>
            </label>
            <label className="text-sm">{t('持有 K 线数', 'Bars held')}
              <input type="number" min={1} max={336} className={`${inputClass} mt-1`} value={horizon} onChange={(e) => setHorizon(Number(e.target.value))} />
              <span className="text-xs text-muted-foreground">{holdingTime(horizon, interval, zh)}</span>
            </label>
            <label className="text-sm">{t('方向', 'Direction')}
              <select className={`${inputClass} mt-1`} value={mode} onChange={(e) => setMode(e.target.value as 'long' | 'long_short')}>
                <option value="long_short">{t('可多可空', 'Long and short')}</option>
                <option value="long">{t('只做多', 'Long only')}</option>
              </select>
            </label>
            <label className="text-sm">{t('单边成本（bps）', 'Cost per side (bps)')}
              <input type="number" min={0} max={100} step={0.5} className={`${inputClass} mt-1`} value={costBps} onChange={(e) => setCostBps(Number(e.target.value))} />
            </label>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            {([['train', t('训练期', 'Training')], ['valid', t('验证期', 'Validation')], ['test', t('测试期', 'Test')]] as const).map(([key, label]) => (
              <div key={key} className="text-sm">{label}
                <div className="mt-1 flex gap-2">
                  {[0, 1].map((side) => (
                    <input key={side} type="date" aria-label={`${label} ${side ? t('结束', 'end') : t('开始', 'start')}`} className={inputClass} value={segments[key][side]}
                      onChange={(e) => setSegments((previous) => {
                        const dates = [...previous[key]] as [string, string];
                        dates[side] = e.target.value;
                        return { ...previous, [key]: dates };
                      })} />
                  ))}
                </div>
              </div>
            ))}
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between">
              <label className="text-sm font-medium" htmlFor="ts-formulas">{t('因子公式（每行一个：名称 = 公式）', 'Factor formulas (one per line: name = formula)')}</label>
              <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" className="shrink-0 whitespace-nowrap" disabled={!config?.minuteSymbols.includes(symbol)}
                title={t('需要 1 分钟数据', 'Needs 1-minute data')} onClick={() => setFormulas(MINUTE_EXAMPLES)}>
                {t('载入分钟因子示例', 'Load minute examples')}
              </Button>
              <Button variant="outline" className="shrink-0 whitespace-nowrap" disabled={!config?.libraryFormulas.length}
                onClick={() => setFormulas(config!.libraryFormulas.map((f) => `${f.name} = ${f.expression}`).join('\n'))}>
                {t('载入因子库可用公式', 'Load usable library formulas')} ({config?.libraryFormulas.length ?? 0})
              </Button>
              </div>
            </div>
            <Textarea id="ts-formulas" className="font-mono text-xs" rows={7} value={formulas} onChange={(e) => setFormulas(e.target.value)} />
            <p className="mt-1 text-xs text-muted-foreground">
              {t('可用字段：$open、$high、$low、$close、$volume、$return。窗口按 K 线根数计算，因子库里的 20 日在这里是 20 根 K 线。RANK、ZSCORE 等多币种比较函数不可用。',
                'Fields: $open, $high, $low, $close, $volume, $return. Windows count bars, so a 20-day library window means 20 bars here. Cross-asset functions such as RANK and ZSCORE are not available.')}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t('用分钟数据构造因子：M_SUM、M_MEAN、M_STD、M_SKEW、M_KURT、M_MAX、M_MIN、M_FIRST、M_LAST、M_CORR 把每根 K 线内部的 1 分钟数据汇总成一个数，再按普通字段使用，例如 TS_MEAN(M_STD($return), 24)。括号内的字段是分钟值，$progress 是该分钟在 K 线内的位置（0 到 1）。',
                'Factors from minute data: M_SUM, M_MEAN, M_STD, M_SKEW, M_KURT, M_MAX, M_MIN, M_FIRST, M_LAST and M_CORR reduce the 1-minute bars inside each bar to one number, e.g. TS_MEAN(M_STD($return), 24). Fields inside them are minute values; $progress is the position within the bar (0 to 1).')}
            </p>
          </div>

          {error && <div className="flex items-center gap-2 text-sm text-red-500"><AlertCircle className="h-4 w-4 shrink-0" />{error}</div>}
          <div className="flex justify-end">
            {running
              ? <Button variant="outline" disabled={busy} onClick={stop}><Square className="mr-2 h-4 w-4" />{t('停止', 'Stop')}</Button>
              : <Button disabled={busy || !symbol || !intervals.includes(interval) || !parseFormulas(formulas).length} onClick={start}><Play className="mr-2 h-4 w-4" />{t('开始时序回测', 'Run backtest')}</Button>}
          </div>
        </CardContent>
      </Card>

      {running && <Card className="glass"><CardContent className="flex items-center gap-2 py-5 text-sm"><Loader2 className="h-4 w-4 animate-spin" />{t('正在运行', 'Running')}{task?.message ? `：${task.message}` : ''}</CardContent></Card>}
      {task?.status === 'failed' && <Card className="glass"><CardContent className="flex items-center gap-2 py-5 text-sm text-red-500"><AlertCircle className="h-4 w-4 shrink-0" />{t('运行失败：', 'Failed: ')}{task.message}</CardContent></Card>}

      {result && metrics && (
        <Card className="glass">
          <CardHeader>
            <CardTitle className="flex flex-wrap items-center gap-2">
              <TrendingUp className="h-5 w-5 text-green-500" />{t('测试期结果', 'Test-period results')}
              <span className="text-xs font-normal text-muted-foreground">
                {result.config.symbol} · {result.config.interval} · {result.config.segments.test.join(' ~ ')} · {t('持有', 'hold')} {result.config.horizon} {t('根', 'bars')} · {result.config.mode === 'long' ? t('只做多', 'long only') : t('可多可空', 'long and short')} · {result.config.costBps} bps
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-6">
            {losingValidation && (
              <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                {t('验证期里所有交易门槛都不赚钱，这里用的是亏得最少的一个。按正常流程，这组因子不该拿去交易。',
                  'Every trading threshold lost money in validation; the least bad one is shown. These factors should not be traded.')}
              </div>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b text-muted-foreground"><th className="py-2 text-left">{t('指标', 'Metric')}</th><th className="text-right">{t('策略', 'Strategy')}</th><th className="text-right">{t('一直持有', 'Buy and hold')}</th></tr></thead>
                <tbody>{rows.map(([label, format]) => (
                  <tr key={label} className="border-b border-border/40"><td className="py-1.5">{label}</td><td className="text-right font-mono">{format(metrics.strategy)}</td><td className="text-right font-mono">{format(metrics.buy_and_hold)}</td></tr>
                ))}</tbody>
              </table>
            </div>
            <p className="text-sm text-muted-foreground">
              {t('预测 IC', 'Forecast IC')} {number(metrics.forecast_ic.ic, 4)}（t = {number(metrics.forecast_ic.t_stat)}） · {t('开仓时方向正确率', 'Directional accuracy')} {percent(metrics.directional_accuracy)} · {t('盈亏平衡成本', 'Break-even cost')} {number(metrics.strategy.breakeven_cost_bps)} bps
              {!metrics.funding_included && ` · ${t('未找到资金费率数据，收益未计入资金费', 'No funding data found; funding is not included')}`}
            </p>

            <div className="h-72">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={metrics.curve}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#374151" opacity={0.2} vertical={false} />
                  <XAxis dataKey="date" tick={{ fill: '#9CA3AF', fontSize: 11 }} tickLine={false} axisLine={false} minTickGap={60} />
                  <YAxis tickFormatter={(v: number) => `${(v * 100).toFixed(0)}%`} tick={{ fill: '#9CA3AF', fontSize: 11 }} tickLine={false} axisLine={false} />
                  <Tooltip formatter={(v: number) => percent(v)} />
                  <Legend />
                  <Line type="monotone" dataKey="strategy" name={t('策略（已扣费）', 'Strategy (net)')} stroke="#10B981" dot={false} strokeWidth={2} isAnimationActive={false} />
                  <Line type="monotone" dataKey="hold" name={t('一直持有', 'Buy and hold')} stroke="#94A3B8" dot={false} strokeWidth={2} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>

            <div className="grid gap-6 lg:grid-cols-2">
              <div className="overflow-x-auto">
                <h4 className="mb-2 text-sm font-medium">{t('不同成本下的策略表现', 'Strategy at different costs')}</h4>
                <table className="w-full text-sm">
                  <thead><tr className="border-b text-muted-foreground"><th className="py-1 text-left">{t('单边成本', 'Cost per side')}</th><th className="text-right">{t('年化净收益', 'Net return')}</th><th className="text-right">Sharpe</th></tr></thead>
                  <tbody>{metrics.cost_sensitivity.map((row) => <tr key={row.cost_bps} className="border-b border-border/40"><td className="py-1">{row.cost_bps} bps</td><td className="text-right font-mono">{percent(row.annualized_net_return)}</td><td className="text-right font-mono">{number(row.sharpe_ratio)}</td></tr>)}</tbody>
                </table>
              </div>
              <div className="overflow-x-auto">
                <h4 className="mb-2 text-sm font-medium">{t('分年收益', 'Returns by year')}</h4>
                <table className="w-full text-sm">
                  <thead><tr className="border-b text-muted-foreground"><th className="py-1 text-left">{t('年份', 'Year')}</th><th className="text-right">{t('策略', 'Strategy')}</th><th className="text-right">{t('一直持有', 'Buy and hold')}</th></tr></thead>
                  <tbody>{metrics.yearly.map((row) => <tr key={row.year} className="border-b border-border/40"><td className="py-1">{row.year}</td><td className="text-right font-mono">{percent(row.strategy)}</td><td className="text-right font-mono">{percent(row.hold)}</td></tr>)}</tbody>
                </table>
              </div>
            </div>

            <div className="overflow-x-auto">
              <h4 className="mb-2 text-sm font-medium">{t('单因子时序 IC（括号内为 t 值）', 'Time-series IC per factor (t value in brackets)')}</h4>
              <table className="w-full text-sm">
                <thead><tr className="border-b text-muted-foreground"><th className="py-1 text-left">{t('因子', 'Factor')}</th><th className="text-right">{t('训练期', 'Training')}</th><th className="text-right">{t('验证期', 'Validation')}</th><th className="text-right">{t('测试期', 'Test')}</th></tr></thead>
                <tbody>{metrics.factor_ic.map((row) => (
                  <tr key={row.name} className="border-b border-border/40"><td className="py-1 [overflow-wrap:anywhere]">{row.name}</td>
                    {(['train', 'valid', 'test'] as const).map((part) => <td key={part} className="text-right font-mono">{number(row[part].ic, 4)} ({number(row[part].t_stat, 1)})</td>)}</tr>
                ))}</tbody>
              </table>
            </div>
            {result.skipped.length > 0 && (
              <div className="text-sm text-amber-600">{t('已跳过的公式：', 'Skipped formulas: ')}{result.skipped.map((s) => `${s.name} (${s.reason})`).join('; ')}</div>
            )}
            <p className="text-xs text-muted-foreground">
              {t('信号在每根 K 线收盘时产生，下一根开盘价成交。模型每 3 个月用此前数据重新训练，交易门槛只用验证期选择。',
                'Signals form at each bar close and fill at the next open. The model is refitted every 3 months on earlier data; the trading threshold is chosen on validation only.')}
            </p>
          </CardContent>
        </Card>
      )}
    </div>
  );
};
