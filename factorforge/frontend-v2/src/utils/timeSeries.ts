import type { TimeSeriesParams } from '@/services/api';

export const INTERVALS: Record<string, { zh: string; en: string; hours: number }> = {
  '30m': { zh: '30 分钟', en: '30 minutes', hours: 0.5 },
  '1h': { zh: '1 小时', en: '1 hour', hours: 1 },
  '4h': { zh: '4 小时', en: '4 hours', hours: 4 },
  '1d': { zh: '1 天', en: '1 day', hours: 24 },
};

/** "≈ 8 hours" or "≈ 5 days" for a holding period given in bars. */
export function holdingTime(bars: number, interval: string, zh: boolean): string {
  const hours = bars * (INTERVALS[interval]?.hours ?? 1);
  return hours >= 48 ? `≈ ${Number((hours / 24).toFixed(1))} ${zh ? '天' : 'days'}` : `≈ ${hours} ${zh ? '小时' : 'hours'}`;
}

/** Sent by the mining panel to fill in the time-series backtest form. */
export const TIME_SERIES_LOAD_EVENT = 'factorforge:load-time-series';
export type TimeSeriesPreset = Omit<TimeSeriesParams, 'refitMonths'>;
