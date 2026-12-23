import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import BacktestPage from './components/BacktestPage';
import DecisionSignalsPage from './components/DecisionSignalsPage';
import StockScreeningPage from './components/StockScreeningPage';
import './theme.css';

const NAV_ITEMS: [string, string][] = [
  ['screening', '选股'],
  ['backtest', '回测'],
  ['signals', '决策信号'],
  ['portfolio', '持仓'],
  ['data', '数据中心'],
  ['alerts', '提醒'],
  ['chat', 'AI 对话'],
  ['settings', '设置'],
];

function Placeholder({ name }: { name: string }) {
  return (
    <div>
      <div className="page-title">{name}</div>
      <div className="page-desc">该面板尚未实现</div>
      <div className="card"><div className="empty">敬请期待</div></div>
    </div>
  );
}

const App = () => {
  const [active, setActive] = useState('screening');

  const renderPage = () => {
    switch (active) {
      case 'screening':
        return <StockScreeningPage />;
      case 'backtest':
        return <BacktestPage />;
      case 'signals':
        return <DecisionSignalsPage />;
      default:
        return <Placeholder name={NAV_ITEMS.find(([id]) => id === active)![1]} />;
    }
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="logo">TSP<span>·</span>智能分析</div>
          <div className="sub">A股自选股智能分析系统</div>
        </div>
        <nav className="nav">
          {NAV_ITEMS.map(([id, label]) => (
            <div
              key={id}
              className={`nav-item${active === id ? ' active' : ''}`}
              onClick={() => setActive(id)}
            >
              <span className="dot" />
              {label}
            </div>
          ))}
        </nav>
        <div className="nav-foot">数据源：通达信 · Tushare · Futu …</div>
      </aside>

      <div className="main">
        <div className="topbar">
          <div className="search">
            <span style={{ color: 'var(--muted)' }}>🔍</span>
            <input placeholder="搜索股票 / 代码 / 板块…" />
            <span className="kbd">/</span>
          </div>
          <div className="top-right">
            <span className="badge">FREE</span>
            <span>深色</span>
          </div>
        </div>

        <div className="content">{renderPage()}</div>
      </div>
    </div>
  );
};

createRoot(document.getElementById('root')!).render(<App />);
