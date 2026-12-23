/**
 * 持仓页面（Portfolio）
 * 匹配 TSP 深色主题：本地持仓 + 通达信实时行情 + 盈亏
 */

import React, { useCallback, useEffect, useState } from 'react';
import { api, Position } from '../api';

const fmtMoney = (v?: number | null) =>
  v == null ? '—' : `¥${v.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`;

const PortfolioPage: React.FC = () => {
  const [positions, setPositions] = useState<Position[]>([]);
  const [summary, setSummary] = useState({ total_cost: 0, total_value: 0, total_pnl: 0 });
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [quantity, setQuantity] = useState('');
  const [cost, setCost] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await api.getPortfolio();
      setPositions(r.positions);
      setSummary({ total_cost: r.total_cost, total_value: r.total_value, total_pnl: r.total_pnl });
      setError('');
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const add = async () => {
    if (!code || !quantity || !cost) return;
    setBusy(true);
    setError('');
    try {
      await api.addPosition({ code, name, quantity: Number(quantity), cost: Number(cost) });
      setCode(''); setName(''); setQuantity(''); setCost('');
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (c: string) => {
    await api.deletePosition(c);
    await load();
  };

  return (
    <div>
      <div className="page-title">持仓</div>
      <div className="page-desc">本地持仓 + 通达信实时行情</div>

      <div className="grid c3" style={{ marginBottom: 14 }}>
        <div className="card stat">
          <span className="num">{fmtMoney(summary.total_value)}</span>
          <span className="lbl">总市值</span>
        </div>
        <div className="card stat">
          <span className="num">{fmtMoney(summary.total_cost)}</span>
          <span className="lbl">总成本</span>
        </div>
        <div className="card stat">
          <span className={`num ${summary.total_pnl >= 0 ? 'up' : 'down'}`}>{fmtMoney(summary.total_pnl)}</span>
          <span className="lbl">总盈亏</span>
        </div>
      </div>

      {/* 添加持仓 */}
      <div className="card" style={{ marginBottom: 14 }}>
        <h3>添加持仓</h3>
        <div className="grid c3">
          <div className="field"><label>代码</label><input value={code} onChange={(e) => setCode(e.target.value)} placeholder="600519" /></div>
          <div className="field"><label>名称（可选）</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="贵州茅台" /></div>
          <div className="field"><label>数量（股）</label><input type="number" value={quantity} onChange={(e) => setQuantity(e.target.value)} /></div>
          <div className="field"><label>成本价</label><input type="number" value={cost} onChange={(e) => setCost(e.target.value)} placeholder="1450" /></div>
          <div className="field"><label>&nbsp;</label><button className="btn" onClick={add} disabled={busy}>{busy ? '保存中…' : '添加'}</button></div>
        </div>
      </div>

      <div className="card">
        <h3>持仓明细 <span className="tag">{positions.length} 只</span></h3>
        {error && <div className="empty" style={{ color: 'var(--down)' }}>{error}</div>}
        {positions.length === 0 ? (
          <div className="empty">暂无持仓，用上方表单添加</div>
        ) : (
          <table>
            <thead>
              <tr><th>代码</th><th>名称</th><th>数量</th><th>成本</th><th>现价</th><th>盈亏</th><th></th></tr>
            </thead>
            <tbody>
              {positions.map((p) => (
                <tr key={p.code}>
                  <td className="mono">{p.code}</td>
                  <td>{p.name}</td>
                  <td className="mono">{p.quantity}</td>
                  <td className="mono">{p.cost.toFixed(2)}</td>
                  <td className="mono">{p.price != null ? p.price.toFixed(2) : '—'}</td>
                  <td className={`mono ${(p.pnl ?? 0) >= 0 ? 'up' : 'down'}`}>{fmtMoney(p.pnl)}</td>
                  <td><button className="btn ghost sm" onClick={() => remove(p.code)}>删除</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};

export default PortfolioPage;
