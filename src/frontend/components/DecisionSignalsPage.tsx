/**
 * 决策信号页面（Decision Signals）
 * 匹配 TSP 深色主题：对板块/代码池评分，展示买入/持有/卖出信号与因子明细
 */

import React, { useState } from 'react';
import { api, DecisionSignal } from '../api';

type Scope = 'board' | 'codes';

const SIGNAL_LABEL = { buy: '买入', hold: '持有', sell: '卖出' } as const;

const FACTOR_LABELS: Record<string, string> = {
  momentum: '动量',
  volatility: '波动率',
  volume_ratio: '量比',
  market_cap: '市值',
};

function formatFactor(key: string, value: number): string {
  switch (key) {
    case 'momentum':
    case 'volatility':
      return `${(value * 100).toFixed(2)}%`;
    case 'market_cap':
      return `${(value / 1e8).toFixed(0)} 亿`;
    case 'volume_ratio':
      return value.toFixed(2);
    default:
      return value.toFixed(3);
  }
}

const DecisionSignalsPage: React.FC = () => {
  const [scope, setScope] = useState<Scope>('board');
  const [board, setBoard] = useState('白酒');
  const [codesText, setCodesText] = useState('600519,300750,002594');
  const [topN, setTopN] = useState(20);

  const [signals, setSignals] = useState<DecisionSignal[]>([]);
  const [asOf, setAsOf] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const handleGenerate = async () => {
    setLoading(true);
    setError('');
    setSignals([]);
    try {
      const codes = scope === 'codes'
        ? codesText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)
        : undefined;
      const res = await api.getDecisions({
        board: scope === 'board' ? board : undefined,
        codes,
        top_n: topN,
      });
      setSignals(res.signals);
      setAsOf(res.as_of);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const buy = signals.filter((s) => s.signal === 'buy').length;
  const hold = signals.filter((s) => s.signal === 'hold').length;
  const sell = signals.filter((s) => s.signal === 'sell').length;

  return (
    <div>
      <div className="page-title">决策信号</div>
      <div className="page-desc">多因子综合评分生成的买卖决策</div>

      {/* 条件 */}
      <div className="card" style={{ marginBottom: 14 }}>
        <div className="grid c3">
          <div className="field">
            <label>信号来源</label>
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
              <option value="board">板块成分股</option>
              <option value="codes">指定代码列表</option>
            </select>
          </div>
          {scope === 'board' ? (
            <div className="field">
              <label>板块（名称或代码）</label>
              <input value={board} onChange={(e) => setBoard(e.target.value)} placeholder="例如：白酒 / 880766" />
            </div>
          ) : (
            <div className="field">
              <label>代码列表（逗号分隔）</label>
              <input value={codesText} onChange={(e) => setCodesText(e.target.value)} />
            </div>
          )}
          <div className="field">
            <label>&nbsp;</label>
            <button className="btn" onClick={handleGenerate} disabled={loading}>
              {loading ? '生成中…' : '生成信号'}
            </button>
          </div>
        </div>
      </div>

      {/* 结果 */}
      <div className="card">
        <h3>
          今日信号
          <span className="tag">
            {signals.length > 0 ? (
              <>
                买入 {buy} · 持有 {hold} · 卖出 {sell}
                {asOf ? ` · ${asOf.slice(0, 10)}` : ''}
              </>
            ) : ''}
          </span>
        </h3>

        {error && <div className="empty" style={{ color: 'var(--down)' }}>生成失败：{error}</div>}

        {!error && signals.length === 0 && !loading && (
          <div className="empty">选择板块或代码后点击「生成信号」</div>
        )}

        {signals.map((s) => (
          <div key={s.code} className="signal">
            <span className={`pill ${s.signal}`}>{SIGNAL_LABEL[s.signal]}</span>
            <span className="code">{s.code}</span>
            <span className="name">
              {s.name}
              <span style={{ display: 'block', fontSize: 11, marginTop: 3 }}>
                {Object.entries(s.factors)
                  .filter(([k]) => k !== 'market_cap')
                  .map(([k, v]) => `${FACTOR_LABELS[k] ?? k} ${formatFactor(k, v)}`)
                  .join(' · ')}
              </span>
            </span>
            <span className="score up" style={{ textAlign: 'right', minWidth: 52 }}>
              {s.score.toFixed(3)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
};

export default DecisionSignalsPage;
