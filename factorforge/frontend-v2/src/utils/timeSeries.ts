import type { TimeSeriesParams } from '@/services/api';

/** Sent by the mining panel to fill in the time-series backtest form. */
export const TIME_SERIES_LOAD_EVENT = 'factorforge:load-time-series';
export type TimeSeriesPreset = Omit<TimeSeriesParams, 'refitMonths'>;
