/** 后端接口调用（后端：uvicorn src.services.api:app --port 8002） */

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
  net_inflow?: number | null;
  theme?: string;
  turnover?: number | null;
  volume_ratio?: number | null;
  float_mv?: number | null;
  matched_summary?: string;
}

export interface StockProfileBrief {
  code: string;
  name?: string | null;
  price?: number | null;
  change_pct?: number | null;
  as_of?: string | null;
  generated_at?: string;
}

export interface StockProfile {
  code: string;
  name?: string | null;
  exchange?: string;
  segment?: string;
  industry?: string | null;
  cold_excluded?: boolean;
  exclude_reason?: string;
  as_of?: string | null;
  generated_at?: string;
  sources?: string[];
  warnings?: string[];
  quote: {
    as_of?: string | null;
    time?: string | null;
    price?: number | null;
    prev_close?: number | null;
    open?: number | null;
    high?: number | null;
    low?: number | null;
    change_pct?: number | null;
    volume_lots?: number | null;
    amount_yuan?: number | null;
    turnover_rate?: number | null;
    volume_ratio?: number | null;
    avg_price?: number | null;
    limit_up?: number | null;
    limit_down?: number | null;
  };
  valuation: {
    pe?: number | null;
    pb?: number | null;
    dividend_yield?: number | null;
    eps?: number | null;
    bvps?: number | null;
    total_mv?: number | null;
    circ_mv?: number | null;
    free_float_mv?: number | null;
    total_shares_wan?: number | null;
    float_shares_wan?: number | null;
  };
  financials: {
    report_updated?: string | null;
    unit?: string;
    revenue?: number | null;
    operating_cost?: number | null;
    operating_profit?: number | null;
    net_profit?: number | null;
    total_asset?: number | null;
    net_asset?: number | null;
    total_liab?: number | null;
    operating_cashflow?: number | null;
    gross_margin?: number | null;
    net_margin?: number | null;
    debt_ratio?: number | null;
    shareholder_count?: number | null;
    ipo_price?: number | null;
  };
  meta: {
    listed_date?: string | null;
    industry_code?: string;
    margin_trading?: boolean;
    stock_connect?: boolean;
  };
  technical: {
    as_of?: string | null;
    bars?: number;
    last_close?: number | null;
    ma?: Record<string, number>;
    ma_bull?: boolean | null;
    chg_20d?: number | null;
    chg_60d?: number | null;
    high_60d?: number | null;
    low_60d?: number | null;
    pos_in_60d?: number | null;
    volume_ratio_20d?: number | null;
    warnings?: string[];
  };
  events: {
    report_date?: string | null;
    report_generated_at?: string | null;
    positive_count?: number;
    negative_count?: number;
    max_level?: number | null;
    positives?: Record<string, unknown>[];
    negatives?: Record<string, unknown>[];
  };
  market_context?: { date?: string; score?: number | null; status?: string | null };
  history?: StockProfileHistory;
}

export interface StockProfileHistory {
  available?: boolean;
  code?: string;
  as_of?: string | null;
  stock_info?: { code: string; name?: string | null; list_date?: string | null } | null;
  capital?: {
    available?: boolean;
    as_of?: string | null;
    unit?: string;
    summary?: Record<string, number | string | null> | null;
    daily?: Record<string, number | string | null>[];
    warnings?: string[];
  };
  character?: {
    available?: boolean;
    as_of?: string | null;
    windows?: Record<string, {
      window_days?: number;
      first_board_n?: number;
      sufficient?: boolean;
      analysis?: Record<string, number | string | null> | null;
    }>;
    warnings?: string[];
  };
  meta?: Record<string, unknown> | null;
  events?: Record<string, unknown>[];
  sources?: string[];
  warnings?: string[];
}

export interface DailyPickItem {
  code: string;
  name?: string;
  price?: number | null;
  change?: number | null;
  net_inflow_wan?: number | null;
  turnover?: number | null;
  volume_ratio?: number | null;
  float_mv?: number | null;
  sector?: string;
  theme?: string;
  matched_summary?: string;
  price_volume_tag?: string;
  methods?: string[];
  reasons?: string[];
}

export interface DailyPicks {
  date: string;
  generated_at?: string;
  as_of?: string | null;
  price_range?: number[];
  top_n?: number;
  exclude_cold?: boolean;
  market?: {
    score?: number | null;
    status?: string | null;
    regime?: string | null;
    regime_label?: string | null;
    rule_note?: string | null;
    themes?: string[];
  };
  method_summary?: {
    smart?: { label?: string; count?: number; candidate_total?: number; errors?: string[] };
    tech?: { label?: string; count?: number; hard_match_total?: number; shape_match_total?: number; strict_all_match_total?: number; notes?: string[] };
  };
  picks?: DailyPickItem[];
  sources?: string[];
  disclaimer?: string;
}

export interface DailyPicksArchive {
  total: number;
  dates: {
    date: string;
    generated_at?: string;
    as_of?: string | null;
    count?: number;
    regime_label?: string | null;
    market_score?: number | null;
  }[];
  latest: DailyPicks | null;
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

export interface MarketIndex {
  code: string;
  name: string;
  current: number;
  change: number;
  change_pct: number;
  open?: number;
  high?: number;
  low?: number;
  amount?: number;
  comment?: string;
}

export interface MarketMover {
  name: string;
  change_pct: number;
  source?: string;
}

export interface MarketReview {
  date: string;
  title: string;
  generated_at: string;
  created_at: string;
  db_id?: number;
  market_light: {
    score?: number | null;
    status?: string | null;
    label?: string | null;
    temperature_label?: string | null;
    guidance?: string | null;
    reasons?: string[];
    dimensions?: Record<string, { score?: number; available?: boolean }>;
  };
  breadth: {
    up_count?: number;
    down_count?: number;
    flat_count?: number;
    limit_up_count?: number;
    limit_down_count?: number;
    total_amount?: number;
    turnover_unit?: string;
    divergence_diagnosis?: string;
  };
  summary: {
    temperature?: number;
    market_status?: string;
    position_advice?: string;
    core_conclusion?: string;
  };
  indices: MarketIndex[];
  sectors: { top?: MarketMover[]; bottom?: MarketMover[] };
  concepts: { top?: MarketMover[]; bottom?: MarketMover[] };
  style_rotation: { signal?: string; comment?: string };
  next_day_plan: {
    watchlist?: string[];
    position_advice?: string;
    invalidation?: string;
    notes?: string | null;
  };
  sections: { key: string; title: string; markdown: string }[];
  markdown_report: string;
  source: string;
  db_path: string;
}

export interface MarketReviewBrief {
  date: string;
  title: string;
  generated_at: string;
  score?: number | null;
  label?: string | null;
  market_status?: string;
  source: string;
}

export interface StockNewsItem {
  level: number | null;
  level_label: string;
  tier?: string;
  name: string;
  code: string;
  summary: string;
  source: string;
  category?: string;
  keywords?: string;
}

export interface StockNewsReport {
  date: string;
  title: string;
  generated_at: string;
  mode: string;
  window: string;
  recognition_scope: string;
  sources_ok: string[];
  sources_fail: string[];
  stats: {
    news_count: number | null;
    positive_count: number | null;
    landed: number | null;
    concept: number | null;
    negative_count: number | null;
    n3: number | null;
  };
  level_counts: Record<string, number>;
  neg_level_counts: Record<string, number>;
  positive_categories: Record<string, number>;
  negative_categories: Record<string, number>;
  positives: StockNewsItem[];
  negatives: StockNewsItem[];
  themes: { name: string; count: number }[];
  risk_tips: string[];
  conclusion: string;
  code_lists: { landed: string[]; concept: string[]; negative: string[] };
  code_names: { code: string; name: string; type: string }[];
  markdown_report: string;
  source: string;
}

export interface StockNewsBrief {
  date: string;
  title: string;
  generated_at: string;
  mode: string;
  stats: StockNewsReport['stats'];
  source: string;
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
    lot_size?: number;
    slippage?: number;
    stamp_tax?: number;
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
    lot_size?: number;
    slippage?: number;
    stamp_tax?: number;
  }) =>
    post<{ total: number; results: BacktestStockResult[] }>('/backtest/run', body),
  getDecisions: (body: { board?: string; codes?: string[]; top_n?: number }) =>
    post<{ as_of: string; total: number; signals: DecisionSignal[] }>('/signals/decisions', body),
  runScoring: (rows: unknown[], universe: string[], asOf: string) =>
    post<{ count: number; results: ScoringResult[] }>('/scoring', { rows, universe, as_of: asOf }),
  screenStocks: (body: { query: string; scope: 'market' | 'board'; board?: string; page_size?: number; exclude_cold?: boolean }) =>
    post<{ total: number; match_total?: number; results: ScreeningResult[];
           as_of?: string; exclude_cold?: boolean;
           provider?: string; degraded?: boolean; degrade_reason?: string | null;
           quote_time?: string | null; notes?: string[]; coverage_note?: string | null }>('/screening', body),
  smartScreenStocks: (params?: { top_n?: number; price_min?: number; price_max?: number }) =>
    get<{
      regime: string; regime_label: string; rule_note: string;
      market_score?: number | null; market_status?: string | null;
      price_range: number[]; themes: string[]; as_of?: string | null;
      candidate_total: number; results: ScreeningResult[];
      exclude_cold: boolean; exclude_description?: string;
      provider?: string; degraded?: boolean; quote_time?: string | null;
      coverage_note?: string | null;
    }>(`/screening/smart${params ? `?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}` : ''}`),
  techScreenStocks: (params?: { top_n?: number; price_min?: number; price_max?: number }) =>
    get<{
      rule_name: string; price_range: number[]; as_of?: string;
      hard_match_total: number; shape_match_total: number; strict_all_match_total: number;
      candidate_total: number; results: ScreeningResult[]; notes: string[];
      provider?: string; degraded?: boolean; degrade_reason?: string | null;
      quote_time?: string | null; coverage_note?: string | null;
    }>(`/screening/tech${params ? `?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}` : ''}`),
  listStockProfiles: () => get<{ count: number; profiles: StockProfileBrief[] }>('/stock-profiles'),
  getStockProfile: (code: string, cached = false) =>
    get<StockProfile>(`/stock-profile/${code}${cached ? '?cached=true' : ''}`),
  getStockProfileHistory: (code: string) =>
    get<StockProfileHistory>(`/stock-profile/${code}/history`),
  getStockAnalysis: (code: string) =>
    get<{
      code: string; name: string | null; as_of: string | null; report: string; verdict: string;
      capital: Record<string, number | null> | null;
      chip: {
        available: boolean; price: number; profit_ratio: number; avg_cost: number;
        concentration_90: number | null; cost_range_90_lo: number | null; cost_range_90_hi: number | null;
        prices: number[]; chips: number[];
      } | null;
    }>(`/stock-analysis/${code}`),
  getDailyPicks: () => get<DailyPicksArchive>('/daily-picks'),
  getDailyPicksByDate: (date: string) => get<DailyPicks>(`/daily-picks/${date}`),
  generateDailyPicks: () => post<DailyPicks>('/daily-picks/generate', {}),
  listPlugins: () => get<{ name: string; version: string; class: string }[]>('/plugins'),
  listBoards: () => get<{ groups: { name: string; boards: string[] }[]; total: number }>('/boards'),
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
  sendChat: (message: string) =>
    post<{ reply: string; code?: string; name?: string | null; verdict?: string }>('/chat', { message }),
  getSettings: () => get<Settings>('/settings'),
  updateSettings: (body: Partial<Settings>) => post<Settings>('/settings', body),
  getMarketReview: (date?: string) =>
    get<MarketReview>(date ? `/market/review?date=${encodeURIComponent(date)}` : '/market/review'),
  getMarketReviews: () =>
    get<{ total: number; reviews: MarketReviewBrief[] }>('/market/reviews'),
  syncMarketReview: () =>
    post<{ added: number; updated: number; total: number; latest_date: string | null; db_available: boolean }>(
      '/market/review/sync', {},
    ),
  generateMarketReview: () =>
    post<MarketReview & { avg_change_pct?: number | null }>('/market/review/generate', {}),
  getStockNews: (date?: string) =>
    get<StockNewsReport>(date ? `/stock-news?date=${encodeURIComponent(date)}` : '/stock-news'),
  getStockNewsHistory: () =>
    get<{ total: number; reports: StockNewsBrief[] }>('/stock-news/history'),
  syncStockNews: (runExtractor = false) =>
    post<{
      added: number; updated: number; total: number; latest_date: string | null;
      source: string; report_dir: string; available: boolean; extractor_output?: string[];
    }>('/stock-news/sync', { run_extractor: runExtractor }),
  getWatchlist: () => get<WatchlistArchive>('/watchlist'),
  getWatchlistSnapshot: () => get<WatchlistSnapshot>('/watchlist/snapshot'),
  getWatchlistSnapshotByDate: (date: string) => get<WatchlistSnapshot>(`/watchlist/snapshot/${date}`),
  refreshWatchlistSnapshot: () => post<WatchlistSnapshot>('/watchlist/refresh', {}),
};

export interface SignalRecord {
  stock: string;
  signal_type: string;
  score: number;
  factors: Record<string, number>;
  timestamp: string;
}

export interface WatchlistStock {
  code: string;
  name: string;
  board: string;
  segment: string;
  price: number | null;
  change_pct: number | null;
  amount_yuan: number | null;
  turnover_rate: number | null;
  flags: string[];
  news: {
    report_date: string | null;
    positive_count: number;
    negative_count: number;
    max_level: number | null;
    top_positive: string | null;
  };
  source_name?: string | null;
  name_diff?: string | null;
  prev_change_pct?: number | null;
  change_delta?: number | null;
  prev_flags?: string[];
}

export interface WatchlistBoardSummary {
  board: string;
  count: number;
  avg_change_pct: number | null;
  up_count: number;
  down_count: number;
  limit_up_count: number;
  amount_yuan: number | null;
  leader: { code: string; name: string; change_pct: number } | null;
}

export interface WatchlistSnapshot {
  date: string;
  as_of: string | null;
  generated_at: string;
  market_session: string;
  provider: string;
  source_list: string | null;
  summary: {
    total: number;
    quoted: number;
    board_count: number;
    up_count: number;
    down_count: number;
    flat_count: number;
    limit_up_count: number;
    limit_down_count: number;
    avg_change_pct: number | null;
    amount_yuan: number | null;
    news_hit_count: number;
    new_codes: string[];
  };
  highlights: Record<string, { code: string; name: string; board: string;
    change_pct: number | null; turnover_rate: number | null; amount_yuan: number | null }[]>;
  boards: WatchlistBoardSummary[];
  items: WatchlistStock[];
  previous_date: string | null;
  news_report_date: string | null;
  sources: string[];
  warnings: string[];
  disclaimer: string;
}

export interface WatchlistArchive {
  source: string;
  imported_at: string;
  board_count: number;
  total: number;
  boards: { board: string; count: number; stocks: { code: string; name: string }[] }[];
  duplicate_codes: { code: string; first_board: string; board: string }[];
  skipped_rows: string[];
  snapshots: { total: number; dates: { date: string; as_of: string | null; generated_at: string;
    total: number; limit_up_count: number; avg_change_pct: number | null }[] };
  latest: WatchlistSnapshot | null;
}
