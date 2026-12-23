/**
 * 选股页面（Stock Screening）
 * 匹配 TSP 深色主题：条件选股（通达信自然语言）与板块成分股评分两种模式
 */

import React, { useState } from 'react';
import { api, ScreeningResult } from '../api';

type Scope = 'market' | 'board';

const PRESET_CONDITIONS = ['主力净流入', '涨停', 'MACD金叉', '放量突破'];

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
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [asOf, setAsOf] = useState('');

  const handleScreen = async () => {
    setLoading(true);
    setError('');
    setResults([]);
    try {
      const res = await api.screenStocks({
        query,
        scope,
        board: scope === 'board' ? board : undefined,
        page_size: 30,
      });
      setResults(res.results);
      setTotal(res.total);
      setAsOf(res.as_of ?? '');
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const renderValue = (r: ScreeningResult, col: 'price' | 'change' | 'score' | 'cap') => {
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
            <button className="btn" onClick={handleScreen} disabled={loading}>
              {loading ? '筛选中…' : '开始筛选'}
            </button>
          </div>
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
            {total > 0 ? `${total} 只` : ''} {asOf ? `· ${asOf.slice(0, 10)}` : ''}
          </span>
        </h3>

        {error && <div className="empty" style={{ color: 'var(--down)' }}>选股失败：{error}</div>}

        {!error && results.length === 0 && !loading && (
          <div className="empty">暂无结果，输入条件后点击「开始筛选」</div>
        )}

        {results.length > 0 && (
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
        )}
      </div>
    </div>
  );
};

export default StockScreeningPage;
