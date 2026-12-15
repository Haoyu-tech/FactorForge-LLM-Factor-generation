/**
 * Market (universe) ids shared by mining, the factor library and backtests.
 * Mirrors quantaalpha/market/universes.py; the backend validates every id.
 */
export type UsMarket = 'sp500' | 'crsp_all' | 'crsp_all_p5' | 'crsp_top3000';
export type MarketId = UsMarket | 'csi300' | 'csi500' | 'sme_composite' | 'binance_usdm';

/** The CRSP all-market store's universes: all common stocks, then the two screens. */
export type CrspFilter = 'none' | 'price5' | 'top3000';

export const CRSP_FILTER_MARKET: Record<CrspFilter, UsMarket> = {
  none: 'crsp_all',
  price5: 'crsp_all_p5',
  top3000: 'crsp_top3000',
};

export function isCrspMarket(market: string | undefined): boolean {
  return market === 'crsp_all' || market === 'crsp_all_p5' || market === 'crsp_top3000';
}

export function crspFilterOf(market: string | undefined): CrspFilter {
  return market === 'crsp_all_p5' ? 'price5' : market === 'crsp_top3000' ? 'top3000' : 'none';
}

export const US_MARKET_OPTIONS: Array<{ id: UsMarket; zh: string; en: string }> = [
  { id: 'sp500', zh: 'S&P 500（历史成分股）', en: 'S&P 500 (historical members)' },
  { id: 'crsp_all', zh: 'CRSP 全部普通股', en: 'CRSP all common stocks' },
  { id: 'crsp_all_p5', zh: 'CRSP 普通股，上月末价格 ≥ $5', en: 'CRSP common stocks, price ≥ $5' },
  { id: 'crsp_top3000', zh: 'CRSP 市值前 3000 家公司', en: 'CRSP top 3000 firms by market cap' },
];

export function marketLabel(market: string | undefined, zh: boolean): string {
  const us = US_MARKET_OPTIONS.find((option) => option.id === market);
  if (us) return zh ? us.zh : us.en;
  switch (market) {
    case 'csi300': return zh ? 'CSI 300（沪深300）' : 'CSI 300';
    case 'csi500': return zh ? 'CSI 500（中证500）' : 'CSI 500';
    case 'sme_composite': return zh ? '中小综指' : 'SME Composite';
    case 'binance_usdm': return zh ? 'Binance USDⓈ-M USDT 永续' : 'Binance USDⓈ-M USDT perpetuals';
    default: return market || '--';
  }
}
