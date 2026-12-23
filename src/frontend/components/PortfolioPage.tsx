/**
 * 持仓页面（Portfolio）
 * 匹配 TSP 深色主题：展示真实账户持仓（Futu / IBKR 导入）
 */

import React from 'react';

const PortfolioPage: React.FC = () => (
  <div>
    <div className="page-title">持仓</div>
    <div className="page-desc">来自 Futu / IBKR 账户的真实持仓</div>

    <div className="grid c3" style={{ marginBottom: 14 }}>
      <div className="card stat"><span className="num">—</span><span className="lbl">总收益率</span></div>
      <div className="card stat"><span className="num">—</span><span className="lbl">总市值</span></div>
      <div className="card stat"><span className="num">—</span><span className="lbl">今日盈亏</span></div>
    </div>

    <div className="card">
      <h3>持仓明细 <span className="tag">0 只</span></h3>
      <table>
        <thead>
          <tr><th>代码</th><th>名称</th><th>数量</th><th>成本</th><th>现价</th><th>盈亏</th></tr>
        </thead>
        <tbody>
          <tr><td colSpan={6} style={{ textAlign: 'center' }}><div className="empty">尚未接入持仓源（Futu OpenD / IBKR Flex），配置后自动导入</div></td></tr>
        </tbody>
      </table>
    </div>
  </div>
);

export default PortfolioPage;
