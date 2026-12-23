/**
 * 提醒页面（Alerts）
 * 匹配 TSP 深色主题：价格 / 信号 / 风险提醒
 */

import React from 'react';

const AlertsPage: React.FC = () => (
  <div>
    <div className="page-title">提醒</div>
    <div className="page-desc">价格 · 信号 · 风险提醒</div>

    <div className="card">
      <h3>提醒列表 <span className="tag">0 条</span></h3>
      <table>
        <thead>
          <tr><th>类型</th><th>标的</th><th>条件</th><th>时间</th></tr>
        </thead>
        <tbody>
          <tr><td colSpan={4} style={{ textAlign: 'center' }}><div className="empty">暂无提醒</div></td></tr>
        </tbody>
      </table>
    </div>
  </div>
);

export default AlertsPage;
