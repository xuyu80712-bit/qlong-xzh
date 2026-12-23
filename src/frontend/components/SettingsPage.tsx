/**
 * 设置页面（Settings）
 * 匹配 TSP 深色主题：自选股 · 选股开关 · 通知 · API Key
 */

import React, { useState } from 'react';

const SettingsPage: React.FC = () => {
  const [stockList, setStockList] = useState('600519,300750,002594');
  const [screening, setScreening] = useState(false);
  const [emailNotify, setEmailNotify] = useState(true);
  const [saved, setSaved] = useState(false);

  const save = () => {
    localStorage.setItem('stock_list', stockList);
    localStorage.setItem('screening_enabled', String(screening));
    localStorage.setItem('email_notify', String(emailNotify));
    setSaved(true);
    setTimeout(() => setSaved(false), 1500);
  };

  return (
    <div>
      <div className="page-title">设置</div>
      <div className="page-desc">自选股 · 数据源 · API Key · 通知</div>

      <div className="grid c2">
        <div className="card">
          <h3>自选股与开关</h3>
          <div className="field" style={{ marginBottom: 6 }}>
            <label>自选股列表（逗号分隔）</label>
            <input value={stockList} onChange={(e) => setStockList(e.target.value)} />
          </div>
          <div className="toggle">
            <div><div className="lbl">选股开关</div><div className="hint">开启全市场快照 + LLM 重排</div></div>
            <div className={`switch${screening ? ' on' : ''}`} onClick={() => setScreening((v) => !v)} />
          </div>
          <div className="toggle">
            <div><div className="lbl">邮件通知</div><div className="hint">每日收盘后发报告到邮箱</div></div>
            <div className={`switch${emailNotify ? ' on' : ''}`} onClick={() => setEmailNotify((v) => !v)} />
          </div>
          <div style={{ marginTop: 14 }}>
            <button className="btn" onClick={save}>{saved ? '已保存 ✓' : '保存设置'}</button>
          </div>
        </div>

        <div className="card">
          <h3>API Key</h3>
          <div className="field">
            <label>Tushare Token</label>
            <input type="password" placeholder="输入 token" />
          </div>
          <div className="field">
            <label>TickFlow API Key</label>
            <input type="password" placeholder="输入 key" />
          </div>
          <div className="field">
            <label>妙想（东方财富）Key</label>
            <input type="password" placeholder="输入 key" />
          </div>
          <div style={{ marginTop: 8 }}>
            <button className="btn ghost">保存 Key</button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default SettingsPage;
