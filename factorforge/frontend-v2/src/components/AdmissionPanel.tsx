import React, { useEffect, useState } from 'react';
import { useLanguage } from '@/context/LanguageContext';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { getFactorArchive } from '@/services/api';
import type { AdmissionView, ArchiveScope } from '@/services/api';

/** Every number here is read from the backend's admission record; none is computed in the browser. */

const num = (value: number | null | undefined, digits = 2) =>
  typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';

const pct = (value: number | null | undefined) =>
  typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(0)}%` : '—';

const OUTCOME_LABELS: Record<string, [string, string]> = {
  tested: ['已检验', 'Tested'],
  untested: ['未能检验', 'Not testable'],
  gate_rejected: ['质量门拒绝', 'Rejected by quality gate'],
  code_failed: ['代码失败', 'Code failed'],
  unusable_values: ['取值不可用', 'Unusable values'],
};

export function outcomeLabel(outcome: string, zh: boolean): string {
  const label = OUTCOME_LABELS[outcome];
  return label ? label[zh ? 0 : 1] : outcome;
}

function verdict(admission: AdmissionView, zh: boolean): { text: string; tone: string } {
  if (admission.status !== 'tested') {
    return { text: outcomeLabel(admission.status || 'untested', zh), tone: 'bg-secondary text-muted-foreground' };
  }
  if (admission.admitted) return { text: zh ? '已准入' : 'Admitted', tone: 'bg-success/15 text-success' };
  if (admission.nearPass) return { text: zh ? '接近通过' : 'Near-pass', tone: 'bg-warning/15 text-warning' };
  return { text: zh ? '未准入' : 'Not admitted', tone: 'bg-secondary text-muted-foreground' };
}

/** One-line result for list rows and cards. */
export const AdmissionBadge: React.FC<{ admission?: AdmissionView | null }> = ({ admission }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  if (!admission) return null;
  const { text, tone } = verdict(admission, zh);
  const detail = admission.status === 'tested'
    ? `t = ${num(admission.tStat)} · ${zh ? '门槛' : 'bar'} ${num(admission.bar)} · N = ${admission.trialCount ?? '—'}`
    : (admission.reason || '');
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-medium ${tone}`} title={detail}>
      {text}
      {admission.status === 'tested' && <span className="font-mono font-normal">t {num(admission.tStat)}</span>}
    </span>
  );
};

/** Full admission-test result of one factor. */
export const AdmissionPanel: React.FC<{ admission?: AdmissionView | null }> = ({ admission }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  if (!admission) return null;
  const { text, tone } = verdict(admission, zh);
  const cell = (label: string, value: React.ReactNode, hint?: string) => (
    <div className="rounded-lg bg-secondary/30 p-3" title={hint}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 font-mono text-sm">{value}</div>
    </div>
  );
  return (
    <div>
      <h4 className="text-sm font-medium mb-2 flex items-center gap-2">
        {zh ? '准入检验（多重检验门槛）' : 'Admission test (multiple-testing bar)'}
        <span className={`rounded-md px-2 py-0.5 text-xs font-medium ${tone}`}>{text}</span>
      </h4>
      {admission.status !== 'tested' ? (
        <p className="text-sm text-muted-foreground">
          {admission.reason || (zh ? '该因子没有准入检验结果。' : 'No admission-test result for this factor.')}
          {admission.trialCount != null && (zh ? `（已计入尝试次数，第 ${admission.trialCount} 个）` : ` (counted as trial ${admission.trialCount})`)}
        </p>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {cell(zh ? '月度 Rank IC 均值的 t 值' : 't of mean monthly Rank IC', num(admission.tStat),
              zh ? `Newey-West，滞后 ${admission.nwLags ?? '—'} 期` : `Newey-West, ${admission.nwLags ?? '—'} lags`)}
            {cell(zh ? '门槛 |t|' : 'Bar on |t|', num(admission.bar),
              zh ? `max(${num(admission.tFloor, 1)}, Bonferroni，α = ${admission.alpha ?? '—'})` : `max(${num(admission.tFloor, 1)}, Bonferroni at alpha = ${admission.alpha ?? '—'})`)}
            {cell(zh ? '已尝试因子数 N' : 'Factors tried, N', admission.trialCount ?? '—',
              zh ? '该市场、股票池和样本上累计尝试的候选因子数，含未进入回测的' : 'Every candidate tried on this market, universe and sample, including those never backtested')}
            {cell(zh ? 'Rank IC 均值' : 'Mean Rank IC', num(admission.rankIcMean, 4))}
            {cell(zh ? '样本月数' : 'Months', admission.months ?? '—',
              admission.sample ? `${admission.sample[0]} – ${admission.sample[1]}` : undefined)}
            {cell(zh ? '月均股票数' : 'Stocks per month', num(admission.averageStocks, 0))}
            {cell(zh ? '高于 JKP 特征的比例' : 'Above share of JKP', pct(admission.jkpPercentile),
              zh ? `|t| 高于 ${admission.jkpCount ?? '—'} 个 JKP 特征中的这一比例（同一检验）` : `Share of the ${admission.jkpCount ?? '—'} JKP characteristics, run through the same test, with a lower |t|`)}
            {cell(zh ? '控制 JKP 后的斜率 t' : 'Slope t with JKP controls',
              <>
                {num(admission.slopeWithJkpT)}
                {admission.jkpSlopeBar != null && (
                  <span className={`ml-2 text-xs font-sans ${admission.clearsJkpSlope ? 'text-success' : 'text-warning'}`}>
                    {admission.clearsJkpSlope
                      ? (zh ? `达到 ${num(admission.jkpSlopeBar, 1)}` : `meets ${num(admission.jkpSlopeBar, 1)}`)
                      : (zh ? `未达到 ${num(admission.jkpSlopeBar, 1)}` : `below ${num(admission.jkpSlopeBar, 1)}`)}
                  </span>
                )}
              </>,
              zh ? '以全部 JKP 特征为控制变量的 Fama-MacBeth 斜率 t 值；准入要求其方向与 Rank IC 一致且不低于门槛' : 'Fama-MacBeth slope t with all JKP characteristics as controls; admission needs it to reach the threshold in the direction of the Rank IC')}
          </div>
          <p className="mt-2 text-xs text-muted-foreground">
            {zh
              ? `${admission.clearsBar === false ? '未达到 |t| 门槛。' : ''}${admission.jkpSlopeBar != null && admission.clearsJkpSlope === false ? '未通过控制 JKP 后的斜率条件。' : ''}样本 ${admission.sample ? `${admission.sample[0]} 至 ${admission.sample[1]}` : '—'}（训练 + 验证，不含测试期）。同一门槛下有 ${admission.jkpClearingBar ?? '—'} / ${admission.jkpCount ?? '—'} 个 JKP 特征通过。`
              : `${admission.clearsBar === false ? 'Fails the |t| bar. ' : ''}${admission.jkpSlopeBar != null && admission.clearsJkpSlope === false ? 'Fails the slope condition with JKP controls. ' : ''}Sample ${admission.sample ? `${admission.sample[0]} to ${admission.sample[1]}` : '—'} (training + validation; the test period is not read). ${admission.jkpClearingBar ?? '—'} of ${admission.jkpCount ?? '—'} JKP characteristics clear the same bar.`}
          </p>
        </>
      )}
    </div>
  );
};

/** The scope's factor archive, cumulative trial count and the bar the next candidate faces. */
export const ArchivePanel: React.FC<{ marketMode: 'us' | 'cn' | 'crypto'; market: string; refreshKey?: unknown }> = ({ marketMode, market, refreshKey }) => {
  const { language } = useLanguage();
  const zh = language === 'zh';
  const [scopes, setScopes] = useState<ArchiveScope[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setScopes(null);
    setError(null);
    getFactorArchive(marketMode, market)
      .then((resp) => { if (!cancelled) setScopes(resp.data?.scopes ?? []); })
      .catch((err) => { if (!cancelled) setError(err?.message || String(err)); });
    return () => { cancelled = true; };
  }, [marketMode, market, refreshKey]);

  if (error) return null;
  if (!scopes || scopes.length === 0) return null;
  const month = (value: string) => (/^\d{6}$/.test(value) ? `${value.slice(0, 4)}-${value.slice(4)}` : value);

  return (
    <>
      {scopes.map((scope) => (
        <Card className="glass" key={scope.scope}>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">
              {zh ? '因子档案与尝试计数' : 'Factor archive and trial count'}
              <span className="ml-2 text-xs font-normal text-muted-foreground font-mono">
                {zh ? '准入样本' : 'admission sample'} {month(scope.sample[0])} – {month(scope.sample[1])}
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm">
              <div className="rounded-lg bg-secondary/30 p-3">
                <div className="text-xs text-muted-foreground">{zh ? '累计尝试因子数 N' : 'Factors tried so far, N'}</div>
                <div className="mt-1 font-mono">{scope.cumulativeTrials}</div>
              </div>
              <div className="rounded-lg bg-secondary/30 p-3">
                <div className="text-xs text-muted-foreground">{zh ? '下一个候选的门槛 |t|' : 'Bar for the next candidate, |t|'}</div>
                <div className="mt-1 font-mono">{num(scope.nextBar, 3)}</div>
              </div>
              <div className="rounded-lg bg-secondary/30 p-3">
                <div className="text-xs text-muted-foreground">{zh ? '已检验 / 已准入' : 'Tested / admitted'}</div>
                <div className="mt-1 font-mono">{scope.tested} / {scope.admitted}</div>
              </div>
              <div className="rounded-lg bg-secondary/30 p-3">
                <div className="text-xs text-muted-foreground">{zh ? '各结果的数量' : 'By outcome'}</div>
                <div className="mt-1 text-xs leading-5">
                  {Object.entries(scope.byOutcome).map(([outcome, count]) => (
                    <span key={outcome} className="block">{outcomeLabel(outcome, zh)}: <span className="font-mono">{count}</span></span>
                  ))}
                </div>
              </div>
            </div>
            {scope.entries.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                {zh ? '档案为空：尚无因子准入或接近通过。' : 'The archive is empty: no factor has been admitted or come close yet.'}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-muted-foreground border-b border-border/60">
                    <tr className="text-left">
                      <th className="py-2 pr-3 font-medium">{zh ? '因子' : 'Factor'}</th>
                      <th className="py-2 px-3 font-medium">{zh ? '结果' : 'Result'}</th>
                      <th className="py-2 px-3 font-medium text-right">t</th>
                      <th className="py-2 px-3 font-medium text-right" title={zh ? '检验时面对的门槛和 N' : 'The bar and N it faced when tested'}>{zh ? '门槛 @ N' : 'Bar @ N'}</th>
                      <th className="py-2 px-3 font-medium text-right" title={zh ? '按今天的 N 是否仍通过' : 'Whether its t clears the bar a new candidate faces today'}>{zh ? '过当前门槛' : 'Clears current bar'}</th>
                      <th className="py-2 px-3 font-medium text-right">{zh ? '高于 JKP' : 'Above JKP'}</th>
                      <th className="py-2 px-3 font-medium text-right">{zh ? '已精炼次数' : 'Refined'}</th>
                      <th className="py-2 pl-3 font-medium">{zh ? '来源运行' : 'Source run'}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {scope.entries.map((entry) => (
                      <tr key={entry.expression} className="border-b border-border/30 align-top">
                        <td className="py-2 pr-3">
                          <div className="font-medium" data-no-translate="">{entry.name}</div>
                          <code className="text-xs text-muted-foreground break-all line-clamp-2" data-no-translate="">{entry.expression}</code>
                        </td>
                        <td className="py-2 px-3"><AdmissionBadge admission={entry.admission} /></td>
                        <td className="py-2 px-3 text-right font-mono">{num(entry.admission?.tStat)}</td>
                        <td className="py-2 px-3 text-right font-mono whitespace-nowrap">{num(entry.admission?.bar)} @ {entry.admission?.trialCount ?? '—'}</td>
                        <td className="py-2 px-3 text-right">{entry.clearsNextBar ? (zh ? '是' : 'Yes') : (zh ? '否' : 'No')}</td>
                        <td className="py-2 px-3 text-right font-mono">{pct(entry.admission?.jkpPercentile)}</td>
                        <td className="py-2 px-3 text-right font-mono">{entry.refined}</td>
                        <td className="py-2 pl-3 font-mono text-xs" data-no-translate="">{entry.source?.experiment_id ?? '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      ))}
    </>
  );
};
