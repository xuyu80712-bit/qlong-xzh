/**
 * 设置页面（Settings）
 * 匹配 TSP 深色主题：自选股 · 开关 · API Key（持久化到后端）
 */

import React, { useEffect, useState } from 'react';
import { api, Settings } from '../api';

const SettingsPage: React.FC = () => {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    api.getSettings().then(setSettings).catch((e) => setError(String(e)));
  }, []);

  const update = (patch: Partial<Settings>) =>
    setSettings((s) => (s ? { ...s, ...patch } : s));

  const save = async () => {
    if (!settings) return;
    setError('');
    try {
      const r = await api.updateSettings(settings);
      setSettings(r);
      setSaved(true);
      setTimeout(() => setSaved(false), 1500);
    } catch (e) {
      setError(String(e));
    }
  };

  if (!settings) {
    return <div className="card"><div className="empty">加载中…</div></div>;
  }

  return (
    <div>
      <div className="page-title">设置</div>
      <div className="page-desc">自选股 · 数据源 · 通知</div>

      {error && <div className="card" style={{ marginBottom: 14, color: 'var(--down)' }}>{error}</div>}

      <div className="grid c2">
        <div className="card">
          <h3>自选股与开关</h3>
          <div className="field" style={{ marginBottom: 6 }}>
            <label>自选股列表（逗号分隔）</label>
            <input value={settings.stock_list} onChange={(e) => update({ stock_list: e.target.value })} />
          </div>
          <div className="toggle">
            <div><div className="lbl">选股开关</div><div className="hint">开启全市场快照 + LLM 重排</div></div>
            <div
              className={`switch${settings.screening_enabled ? ' on' : ''}`}
              onClick={() => update({ screening_enabled: !settings.screening_enabled })}
            />
          </div>
          <div className="toggle">
            <div><div className="lbl">邮件通知</div><div className="hint">每日收盘后发报告到邮箱</div></div>
            <div
              className={`switch${settings.email_notify ? ' on' : ''}`}
              onClick={() => update({ email_notify: !settings.email_notify })}
            />
          </div>
          <div style={{ marginTop: 14 }}>
            <button className="btn" onClick={save}>{saved ? '已保存 ✓' : '保存设置'}</button>
          </div>
        </div>

        <div className="card">
          <h3>API Key</h3>
          <div className="field">
            <label>Tushare Token</label>
            <input type="password" value={settings.tushare_token}
              onChange={(e) => update({ tushare_token: e.target.value })} placeholder="输入 token" />
          </div>
          <div className="field">
            <label>TickFlow API Key</label>
            <input type="password" value={settings.tickflow_key}
              onChange={(e) => update({ tickflow_key: e.target.value })} placeholder="输入 key" />
          </div>
          <div className="field">
            <label>妙想（东方财富）Key</label>
            <input type="password" value={settings.mx_apikey}
              onChange={(e) => update({ mx_apikey: e.target.value })} placeholder="输入 key" />
          </div>
          <div style={{ marginTop: 14, color: 'var(--muted)', fontSize: 12 }}>
            这些 Key 已持久化保存；对应数据源接入后将生效。
          </div>
          <div style={{ marginTop: 8 }}>
            <button className="btn ghost" onClick={save}>保存 Key</button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default SettingsPage;
