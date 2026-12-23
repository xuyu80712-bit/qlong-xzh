/** 后端接口调用（后端：uvicorn src.services.api:app --port 8000） */

const BASE = import.meta.env?.VITE_API_BASE ?? '/api';

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw new Error(detail.detail ?? `请求失败：${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`请求失败：${res.status}`);
  return res.json() as Promise<T>;
}

async function del<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(`请求失败：${res.status}`);
  return res.json() as Promise<T>;
}

export interface ParsedDsl {
  original: string;
  expression: string;
  is_valid: boolean;
  errors: string[];
  variables: string[];
  functions: string[];
}

export interface BacktestResult {
  start_date: string;
  end_date: string;
  sample_out_days: number;
  total_return: number;
  sharpe_ratio: number;
  max_drawdown: number;
  win_rate: number | null;
  n_trades: number;
  confidence_interval: [number, number];
}

export interface ScoringResult {
  universe_id: string;
  score: number | null;
  percentile: number | null;
  score_unavailable: boolean;
  score_unavailable_reason: string | null;
  factor_scores: Record<string, number>;
  factor_errors: Record<string, string>;
}

export interface ScreeningResult {
  code: string;
  name: string;
  price?: number | null;
  change?: number | null;
  sector?: string | null;
  market?: number | null;
  score?: number | null;
  percentile?: number | null;
  market_cap?: number | null;
}

export interface BacktestFold {
  start_date: string;
  end_date: string;
  sample_out_days: number;
  total_return: number;
  sharpe_ratio: number;
  max_drawdown: number;
  win_rate: number | null;
  n_trades: number;
}

export interface BacktestStockResult {
  code: string;
  name: string;
  ok: boolean;
  error: string | null;
  folds: BacktestFold[];
}

export interface DecisionSignal {
  code: string;
  name: string;
  signal: 'buy' | 'hold' | 'sell';
  score: number;
  percentile: number | null;
  market_cap?: number | null;
  factors: Record<string, number>;
  factor_errors: Record<string, string>;
}

export interface Position {
  code: string;
  name: string;
  quantity: number;
  cost: number;
  price?: number | null;
  value?: number | null;
  pnl?: number | null;
}

export interface AlertItem {
  id: string;
  code: string;
  name: string;
  direction: 'above' | 'below';
  threshold: number;
  price?: number | null;
  triggered?: boolean;
}

export interface Settings {
  stock_list: string;
  screening_enabled: boolean;
  email_notify: boolean;
  tushare_token: string;
  tickflow_key: string;
  mx_apikey: string;
}

export const api = {
  parseDsl: (expression: string, variables?: string[]) =>
    post<ParsedDsl>('/dsl/parse', { expression, variables }),
  runBacktest: (body: {
    dates: string[];
    close: number[];
    signals: number[];
    sample_out_sizes?: number[];
    rolling_window?: number;
  }) =>
    post<{ count: number; by_sample_out: Record<string, unknown>; results: BacktestResult[] }>('/backtest', body),
  runBacktestPool: (body: {
    scope: 'board' | 'codes';
    board?: string;
    codes?: string[];
    signal_window?: number;
    rolling_window?: number;
    sample_out_sizes?: number[];
    initial_capital?: number;
    transaction_cost?: number;
  }) =>
    post<{ total: number; results: BacktestStockResult[] }>('/backtest/run', body),
  getDecisions: (body: { board?: string; codes?: string[]; top_n?: number }) =>
    post<{ as_of: string; total: number; signals: DecisionSignal[] }>('/signals/decisions', body),
  runScoring: (rows: unknown[], universe: string[], asOf: string) =>
    post<{ count: number; results: ScoringResult[] }>('/scoring', { rows, universe, asOf }),
  screenStocks: (body: { query: string; scope: 'market' | 'board'; board?: string; page_size?: number }) =>
    post<{ total: number; results: ScreeningResult[]; as_of?: string }>('/screening', body),
  listPlugins: () => get<{ name: string; version: string; class: string }[]>('/plugins'),
  getSignals: (limit = 20) =>
    get<{ total: number; summary: Record<string, unknown>; signals: SignalRecord[] }>(`/signals?limit=${limit}`),
  getPortfolio: () =>
    get<{ total: number; positions: Position[]; total_cost: number; total_value: number; total_pnl: number }>('/portfolio'),
  addPosition: (body: { code: string; name?: string; quantity: number; cost: number }) =>
    post<Position>('/portfolio', body),
  deletePosition: (code: string) => del<{ deleted: string }>(`/portfolio/${code}`),
  getAlerts: () => get<{ total: number; alerts: AlertItem[] }>('/alerts'),
  addAlert: (body: { code: string; name?: string; direction: string; threshold: number }) =>
    post<AlertItem>('/alerts', body),
  deleteAlert: (id: string) => del<{ deleted: string }>(`/alerts/${id}`),
  sendChat: (message: string) => post<{ reply: string }>('/chat', { message }),
  getSettings: () => get<Settings>('/settings'),
  updateSettings: (body: Partial<Settings>) => post<Settings>('/settings', body),
};

export interface SignalRecord {
  stock: string;
  signal_type: string;
  score: number;
  factors: Record<string, number>;
  timestamp: string;
}
