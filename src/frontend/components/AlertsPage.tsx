/**
 * 提醒页面（Alerts）
 * 匹配 TSP 深色主题：价格突破/跌破提醒 + 实时触发状态
 */

import React, { useCallback, useEffect, useState } from 'react';
import { api, AlertItem } from '../api';

const AlertsPage: React.FC = () => {
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [direction, setDirection] = useState<'above' | 'below'>('above');
  const [threshold, setThreshold] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await api.getAlerts();
      setAlerts(r.alerts);
      setError('');
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const add = async () => {
    if (!code || !threshold) return;
    setBusy(true);
    setError('');
    try {
      await api.addAlert({ code, name, direction, threshold: Number(threshold) });
      setCode(''); setName(''); setThreshold('');
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id: string) => {
    await api.deleteAlert(id);
    await load();
  };

  return (
    <div>
      <div className="page-title">提醒</div>
      <div className="page-desc">价格突破 / 跌破提醒</div>

      {/* 添加提醒 */}
      <div className="card" style={{ marginBottom: 14 }}>
        <h3>添加提醒</h3>
        <div className="grid c3">
          <div className="field"><label>代码</label><input value={code} onChange={(e) => setCode(e.target.value)} placeholder="600519" /></div>
          <div className="field"><label>名称（可选）</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="贵州茅台" /></div>
          <div className="field">
            <label>条件</label>
            <select value={direction} onChange={(e) => setDirection(e.target.value as 'above' | 'below')}>
              <option value="above">突破价</option>
              <option value="below">跌破价</option>
            </select>
          </div>
          <div className="field"><label>触发价</label><input type="number" value={threshold} onChange={(e) => setThreshold(e.target.value)} placeholder="1550" /></div>
          <div className="field"><label>&nbsp;</label><button className="btn" onClick={add} disabled={busy}>{busy ? '保存中…' : '添加'}</button></div>
        </div>
      </div>

      <div className="card">
        <h3>提醒列表 <span className="tag">{alerts.length} 条</span></h3>
        {error && <div className="empty" style={{ color: 'var(--down)' }}>{error}</div>}
        {alerts.length === 0 ? (
          <div className="empty">暂无提醒，用上方表单添加</div>
        ) : (
          <table>
            <thead>
              <tr><th>代码</th><th>名称</th><th>条件</th><th>触发价</th><th>现价</th><th>状态</th><th></th></tr>
            </thead>
            <tbody>
              {alerts.map((a) => (
                <tr key={a.id}>
                  <td className="mono">{a.code}</td>
                  <td>{a.name}</td>
                  <td>{a.direction === 'above' ? '突破' : '跌破'}</td>
                  <td className="mono">{a.threshold.toFixed(2)}</td>
                  <td className="mono">{a.price != null ? a.price.toFixed(2) : '—'}</td>
                  <td>
                    {a.triggered
                      ? <span className="pill buy">已触发</span>
                      : <span className="pill hold">未触发</span>}
                  </td>
                  <td><button className="btn ghost sm" onClick={() => remove(a.id)}>删除</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};

export default AlertsPage;
