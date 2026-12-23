/**
 * 回测页面（Backtest）
 * 匹配 TSP 深色主题：板块/代码池 → 均线信号 → 滚动样本外回测
 */

import React, { useState } from 'react';
import { api, BacktestStockResult } from '../api';

type Scope = 'board' | 'codes';

const fmtPct = (v: number) => `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`;

function avgReturn(r: BacktestStockResult): number | null {
  if (!r.folds.length) return null;
  return r.folds.reduce((s, f) => s + f.total_return, 0) / r.folds.length;
}

function avgSharpe(r: BacktestStockResult): number | null {
  if (!r.folds.length) return null;
  return r.folds.reduce((s, f) => s + f.sharpe_ratio, 0) / r.folds.length;
}

function maxDrawdown(r: BacktestStockResult): number | null {
  if (!r.folds.length) return null;
  return Math.min(...r.folds.map((f) => f.max_drawdown));
}

const BacktestPage: React.FC = () => {
  const [scope, setScope] = useState<Scope>('board');
  const [board, setBoard] = useState('白酒');
  const [codesText, setCodesText] = useState('600519,300750,002594');
  const [signalWindow, setSignalWindow] = useState(20);
  const [rollingWindow, setRollingWindow] = useState(60);
  const [sampleOut, setSampleOut] = useState(60);

  const [results, setResults] = useState<BacktestStockResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const handleRun = async () => {
    setLoading(true);
    setError('');
    setResults([]);
    try {
      const codes = scope === 'codes'
        ? codesText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)
        : undefined;
      const res = await api.runBacktestPool({
        scope,
        board: scope === 'board' ? board : undefined,
        codes,
        signal_window: signalWindow,
        rolling_window: rollingWindow,
        sample_out_sizes: [sampleOut],
      });
      setResults(res.results);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const okResults = results.filter((r) => r.ok);
  const poolAvg = okResults.length
    ? okResults.reduce((s, r) => s + (avgReturn(r) ?? 0), 0) / okResults.length
    : null;

  return (
    <div>
      <div className="page-title">回测</div>
      <div className="page-desc">策略参数 · 回测矩阵 · 结果对比</div>

      <div className="grid c2">
        {/* 策略参数 */}
        <div className="card">
          <h3>策略参数</h3>
          <div className="field" style={{ marginBottom: 14 }}>
            <label>股票池</label>
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
              <option value="board">板块成分股</option>
              <option value="codes">指定代码列表</option>
            </select>
          </div>

          {scope === 'board' ? (
            <div className="field" style={{ marginBottom: 14 }}>
              <label>板块（名称或代码）</label>
              <input value={board} onChange={(e) => setBoard(e.target.value)} placeholder="例如：白酒 / 880766" />
            </div>
          ) : (
            <div className="field" style={{ marginBottom: 14 }}>
              <label>代码列表（逗号分隔）</label>
              <input value={codesText} onChange={(e) => setCodesText(e.target.value)} />
            </div>
          )}

          <div className="grid c2">
            <div className="field">
              <label>均线窗口（信号）</label>
              <input
                type="number" min={2} value={signalWindow}
                onChange={(e) => setSignalWindow(Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label>样本外长度（交易日）</label>
              <select value={sampleOut} onChange={(e) => setSampleOut(Number(e.target.value))}>
                <option value={30}>30</option>
                <option value={60}>60</option>
                <option value={100}>100</option>
                <option value={150}>150</option>
              </select>
            </div>
            <div className="field">
              <label>样本内窗口（交易日）</label>
              <input
                type="number" min={20} value={rollingWindow}
                onChange={(e) => setRollingWindow(Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label>&nbsp;</label>
              <button className="btn" onClick={handleRun} disabled={loading}>
                {loading ? '回测中…' : '开始回测'}
              </button>
            </div>
          </div>
        </div>

        {/* 结果 */}
        <div className="card">
          <h3>
            回测结果
            <span className="tag">{results.length > 0 ? `${okResults.length}/${results.length} 只` : ''}</span>
          </h3>

          {error && <div className="empty" style={{ color: 'var(--down)' }}>回测失败：{error}</div>}

          {!error && results.length === 0 && !loading && (
            <div className="empty">配置参数后点击「开始回测」</div>
          )}

          {results.length > 0 && (
            <>
              {poolAvg != null && (
                <div style={{ marginBottom: 14, fontSize: 13, color: 'var(--muted)' }}>
                  股票池平均收益：
                  <b className={poolAvg >= 0 ? 'up' : 'down'} style={{ fontSize: 16 }}>{fmtPct(poolAvg)}</b>
                </div>
              )}
              <table>
                <thead>
                  <tr>
                    <th>代码</th>
                    <th>名称</th>
                    <th>平均收益</th>
                    <th>平均夏普</th>
                    <th>最大回撤</th>
                    <th>分段收益</th>
                  </tr>
                </thead>
                <tbody>
                  {results.map((r) => {
                    const avg = avgReturn(r);
                    const sharpe = avgSharpe(r);
                    const dd = maxDrawdown(r);
                    return (
                      <tr key={r.code}>
                        <td className="mono">{r.code}</td>
                        <td>{r.name}</td>
                        {r.ok ? (
                          <>
                            <td className={`mono ${(avg ?? 0) >= 0 ? 'up' : 'down'}`}>{avg != null ? fmtPct(avg) : '—'}</td>
                            <td className="mono">{sharpe != null ? sharpe.toFixed(2) : '—'}</td>
                            <td className="mono down">{dd != null ? fmtPct(dd) : '—'}</td>
                            <td className="mono">
                              {r.folds.map((f, i) => (
                                <span key={i} style={{ marginRight: 6 }}>
                                  {fmtPct(f.total_return)}
                                </span>
                              ))}
                            </td>
                          </>
                        ) : (
                          <td colSpan={4} style={{ color: 'var(--down)', fontSize: 12 }}>{r.error}</td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export default BacktestPage;
