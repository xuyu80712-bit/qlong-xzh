/**
 * 数据中心页面（Data Center）
 * 匹配 TSP 深色主题：数据源 · 插件 · 服务状态
 */

import React, { useEffect, useState } from 'react';
import { api } from '../api';

const DataCenterPage: React.FC = () => {
  const [plugins, setPlugins] = useState<{ name: string; version: string; class: string }[]>([]);
  const [health, setHealth] = useState<string>('检测中…');

  useEffect(() => {
    api.listPlugins().then(setPlugins).catch(() => setPlugins([]));
    fetch('/api/health')
      .then((r) => r.json())
      .then((d) => setHealth(d.status === 'ok' ? '运行中' : '异常'))
      .catch(() => setHealth('未连接'));
  }, []);

  return (
    <div>
      <div className="page-title">数据中心</div>
      <div className="page-desc">数据源 · 插件 · 服务状态</div>

      <div className="card" style={{ marginBottom: 14 }}>
        <h3>数据源</h3>
        <table>
          <thead>
            <tr><th>数据源</th><th>类型</th><th>状态</th></tr>
          </thead>
          <tbody>
            <tr>
              <td>通达信本地数据服务</td>
              <td>日K / 分钟 / 行情</td>
              <td>{plugins.some((p) => p.name === 'tdx_local') ? <span className="pill buy">已接入</span> : <span className="pill hold">未接入</span>}</td>
            </tr>
            <tr>
              <td>Tushare Pro</td>
              <td>财务 / 日K</td>
              <td><span className="pill hold">可选</span></td>
            </tr>
            <tr>
              <td>Futu OpenD</td>
              <td>行情 / 持仓</td>
              <td><span className="pill hold">可选</span></td>
            </tr>
          </tbody>
        </table>
      </div>

      <div className="card">
        <h3>已加载插件 <span className="tag">{plugins.length} 个</span></h3>
        <table>
          <thead>
            <tr><th>名称</th><th>版本</th><th>类</th></tr>
          </thead>
          <tbody>
            {plugins.map((p) => (
              <tr key={p.name}>
                <td>{p.name}</td>
                <td className="mono">{p.version}</td>
                <td className="mono" style={{ color: 'var(--muted)' }}>{p.class}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

export default DataCenterPage;
