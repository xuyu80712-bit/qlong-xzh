/**
 * 选股页面（Stock Screening）
 * 匹配 TSP 深色主题：条件选股（通达信自然语言）与板块成分股评分两种模式
 */

import React, { useState } from 'react';
import { api, ScreeningResult } from '../api';

type Scope = 'market' | 'board';

const PRESET_CONDITIONS = ['主力净流入', '涨停', 'MACD金叉', '放量突破', '股价5到20元'];

function signalOf(r: ScreeningResult, scope: Scope): 'buy' | 'sell' | 'hold' {
  if (scope === 'board') {
    const s = r.score ?? 0;
    return s >= 0.7 ? 'buy' : s >= 0.5 ? 'hold' : 'sell';
  }
  const c = r.change ?? 0;
  return c > 0.5 ? 'buy' : c < -0.5 ? 'sell' : 'hold';
}

const SIGNAL_LABEL = { buy: '买入', sell: '卖出', hold: '持有' } as const;

const StockScreeningPage: React.FC = () => {
  const [scope, setScope] = useState<Scope>('market');
  const [query, setQuery] = useState('主力净流入');
  const [board, setBoard] = useState('白酒');
  const [results, setResults] = useState<ScreeningResult[]>([]);
  const [total, setTotal] = useState(0);
  const [matchTotal, setMatchTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [asOf, setAsOf] = useState('');
  const [excludeCold, setExcludeCold] = useState(true);
  const [smartInfo, setSmartInfo] = useState<{ label: string; note: string; score?: number | null; candidates: number } | null>(null);
  const [techInfo, setTechInfo] = useState<{ hard: number; shape: number; strict: number; notes: string[] } | null>(null);
  const [degradedInfo, setDegradedInfo] = useState<{
    provider: string; reason?: string | null; quoteTime?: string | null;
    notes?: string[]; coverageNote?: string | null;
  } | null>(null);

  const setDegraded = (res: { provider?: string; degraded?: boolean; degrade_reason?: string | null;
    quote_time?: string | null; notes?: string[]; coverage_note?: string | null }) => {
    setDegradedInfo(res.degraded
      ? { provider: res.provider || 'unknown', reason: res.degrade_reason,
          quoteTime: res.quote_time, notes: res.notes, coverageNote: res.coverage_note }
      : null);
  };

  const handleSmart = async () => {
    setLoading(true);
    setError('');
    setResults([]);
    setSmartInfo(null);
    setTechInfo(null);
    setDegradedInfo(null);
    try {
      const res = await api.smartScreenStocks({ top_n: 3, price_min: 4, price_max: 15 });
      setResults(res.results);
      setTotal(res.results.length);
      setMatchTotal(res.candidate_total);
      setAsOf(res.as_of ?? '');
      setSmartInfo({
        label: res.regime_label,
        note: res.rule_note,
        score: res.market_score,
        candidates: res.candidate_total,
      });
      setDegraded(res);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const handleTech = async () => {
    setLoading(true);
    setError('');
    setResults([]);
    setSmartInfo(null);
    setTechInfo(null);
    setDegradedInfo(null);
    try {
      const res = await api.techScreenStocks({ top_n: 3, price_min: 4, price_max: 15 });
      setResults(res.results);
      setTotal(res.results.length);
      setMatchTotal(res.candidate_total);
      setAsOf(res.as_of ?? '');
      setTechInfo({
        hard: res.hard_match_total,
        shape: res.shape_match_total,
        strict: res.strict_all_match_total,
        notes: res.notes,
      });
      setDegraded(res);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const handleScreen = async (overrideExclude?: boolean) => {
    setLoading(true);
    setError('');
    setResults([]);
    setSmartInfo(null);
    setTechInfo(null);
    setDegradedInfo(null);
    try {
      const res = await api.screenStocks({
        query,
        scope,
        board: scope === 'board' ? board : undefined,
        page_size: 30,
        exclude_cold: overrideExclude ?? excludeCold,
      });
      setResults(res.results);
      setTotal(res.total);
      setMatchTotal(res.match_total ?? null);
      setAsOf(res.as_of ?? '');
      setDegraded(res);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const renderValue = (r: ScreeningResult, col: 'price' | 'change' | 'score' | 'cap' | 'inflow') => {
    switch (col) {
      case 'price':
        return r.price != null ? r.price.toFixed(2) : '—';
      case 'change':
        if (r.change == null) return '—';
        return <span className={r.change >= 0 ? 'up' : 'down'}>{`${r.change >= 0 ? '+' : ''}${r.change.toFixed(2)}%`}</span>;
      case 'score':
        return r.score != null ? r.score.toFixed(3) : '—';
      case 'cap':
        return r.market_cap != null ? `${(r.market_cap / 1e8).toFixed(0)} 亿` : '—';
      case 'inflow':
        return r.net_inflow != null ? `${(r.net_inflow / 1e8).toFixed(2)} 亿` : '—';
    }
  };

  return (
    <div>
      <div className="page-title">选股</div>
      <div className="page-desc">条件筛选 · 板块评分 · 智能排序</div>

      {/* 筛选条件 */}
      <div className="card" style={{ marginBottom: 14 }}>
        <div className="grid c3">
          <div className="field">
            <label>选股范围</label>
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
              <option value="market">全市场条件选股</option>
              <option value="board">板块成分股评分</option>
            </select>
          </div>

          {scope === 'market' ? (
            <div className="field">
              <label>选股条件（自然语言）</label>
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="例如：主力净流入 + MACD金叉"
              />
            </div>
          ) : (
            <div className="field">
              <label>板块（名称或代码）</label>
              <input
                value={board}
                onChange={(e) => setBoard(e.target.value)}
                placeholder="例如：白酒 / 880766"
              />
            </div>
          )}

          <div className="field">
            <label>&nbsp;</label>
            <button className="btn" onClick={() => handleScreen()} disabled={loading}>
              {loading ? '筛选中…' : '开始筛选'}
            </button>
          </div>
        </div>

        <div style={{ marginTop: 12, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <button className="btn" onClick={() => void handleSmart()} disabled={loading}>
            {loading ? '筛选中…' : '按大盘情绪智能选股（4–15 元 · 3 只）'}
          </button>
          <button className="btn" onClick={() => void handleTech()} disabled={loading}>
            {loading ? '筛选中…' : '按 8 条件技术形态选股（4–15 元 · 3 只）'}
          </button>
          <span style={{ opacity: 0.65, fontSize: 12 }}>情绪法读盘面主线；技术法按涨幅/市值/换手/量比/量价/均线/强于大盘/主力流入分层排序</span>
        </div>

        <div style={{ marginTop: 12, display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap' }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={excludeCold}
              onChange={(e) => {
                const next = e.target.checked;
                setExcludeCold(next);
                if (results.length > 0) void handleScreen(next);
              }}
            />
            排除冷门股
          </label>
          <span style={{ opacity: 0.65, fontSize: 12 }}>
            {excludeCold
              ? '已排除 300/301、688、920、北交所、B股、银行/证券/保险、ST/退市'
              : '当前不过滤板块与行业'}
          </span>
        </div>

        {scope === 'market' && (
          <div style={{ marginTop: 12, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {PRESET_CONDITIONS.map((c) => (
              <button key={c} className="btn ghost sm" onClick={() => setQuery(c)}>
                {c}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* 结果 */}
      <div className="card">
        <h3>
          筛选结果
          <span className="tag">
            {total > 0
              ? (matchTotal && matchTotal > total ? `命中 ${matchTotal} 只 · 显示 ${total} 只` : `${total} 只`)
              : ''} {asOf ? `· ${asOf.slice(0, 10)}` : ''}
          </span>
        </h3>

        {smartInfo && (
          <div style={{ marginBottom: 10, fontSize: 12, opacity: 0.8 }}>
            <strong>{smartInfo.label}</strong>
            {smartInfo.score != null ? ` · 盘面信号 ${smartInfo.score}/100` : ''}
            {` · 候选 ${smartInfo.candidates} 只 · ${smartInfo.note}`}
          </div>
        )}

        {techInfo && (
          <div style={{ marginBottom: 10, fontSize: 12, opacity: 0.8 }}>
            <strong>8 条件技术形态选股</strong>
            {` · 硬门槛 ${techInfo.hard} 只 · 多头排列+强于大盘 ${techInfo.shape} 只 · 含价量齐升标签全满足 ${techInfo.strict} 只`}
            {techInfo.notes.map((n, i) => <div key={i} style={{ marginTop: 3 }}>{n}</div>)}
          </div>
        )}

        {degradedInfo && (
          <div style={{ marginBottom: 10, padding: '8px 10px', borderRadius: 6, fontSize: 12,
                        background: 'var(--panel2)', borderLeft: '3px solid var(--orange)' }}>
            <strong style={{ color: 'var(--orange)' }}>
              ⚠ 数据源降级：{degradedInfo.provider === 'eastmoney_mx' ? '东方财富妙想条件选股' : degradedInfo.provider}
            </strong>
            {degradedInfo.quoteTime ? ` · 盘中时点 ${degradedInfo.quoteTime}` : ''}
            {degradedInfo.reason && <div style={{ marginTop: 3, opacity: 0.8 }}>原因：{degradedInfo.reason}</div>}
            {(degradedInfo.notes || []).map((n, i) => (
              <div key={i} style={{ marginTop: 3, opacity: 0.8 }}>{n}</div>
            ))}
          </div>
        )}

        {error && <div className="empty" style={{ color: 'var(--down)' }}>选股失败：{error}</div>}

        {!error && results.length === 0 && !loading && (
          <div className="empty">暂无结果，输入条件后点击「开始筛选」</div>
        )}

        {results.length > 0 && (() => {
          const hasInflow = results.some((r) => r.net_inflow != null);
          return (
          <table>
            <thead>
              <tr>
                <th>代码</th>
                <th>名称</th>
                {scope === 'market' ? (
                  <>
                    <th>现价</th>
                    <th>涨跌</th>
                    <th>所属板块</th>
                    {hasInflow && <th>主力净额</th>}
                    {techInfo && <th>命中条件</th>}
                  </>
                ) : (
                  <>
                    <th>综合分</th>
                    <th>市值</th>
                  </>
                )}
                <th>信号</th>
              </tr>
            </thead>
            <tbody>
              {results.map((r) => {
                const sig = signalOf(r, scope);
                return (
                  <tr key={r.code}>
                    <td className="mono">{r.code}</td>
                    <td>{r.name}</td>
                    {scope === 'market' ? (
                      <>
                        <td className="mono">{renderValue(r, 'price')}</td>
                        <td className="mono">{renderValue(r, 'change')}</td>
                        <td>{r.sector || '—'}</td>
                        {hasInflow && <td className="mono">{renderValue(r, 'inflow')}</td>}
                        {techInfo && <td>{r.matched_summary ?? '—'}</td>}
                      </>
                    ) : (
                      <>
                        <td className="mono">{renderValue(r, 'score')}</td>
                        <td className="mono">{renderValue(r, 'cap')}</td>
                      </>
                    )}
                    <td><span className={`pill ${sig}`}>{SIGNAL_LABEL[sig]}</span></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          );
        })()}
      </div>
    </div>
  );
};

export default StockScreeningPage;
