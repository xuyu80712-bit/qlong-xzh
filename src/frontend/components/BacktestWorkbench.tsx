/**
 * Backtest Workbench - 回测工作台组件（上传 JSON 数据，调用后端接口）
 * JSON 格式：{ "dates": ["2024-01-02", ...], "close": [...], "signals": [...] }
 */

import React, { useState } from 'react';
import { api, BacktestResult } from '../api';

interface BacktestInput {
  dates: string[];
  close: number[];
  signals: number[];
}

const BacktestWorkbench: React.FC<{ onResult: (results: BacktestResult[]) => void }> = ({ onResult }) => {
  const [input, setInput] = useState<BacktestInput | null>(null);
  const [fileName, setFileName] = useState('');
  const [sampleOut, setSampleOut] = useState(100);
  const [rollingWindow, setRollingWindow] = useState(250);
  const [isRunning, setIsRunning] = useState(false);
  const [results, setResults] = useState<BacktestResult[] | null>(null);
  const [error, setError] = useState('');

  const handleFile = async (file: File) => {
    try {
      const parsed = JSON.parse(await file.text());
      if (!Array.isArray(parsed.dates) || !Array.isArray(parsed.close) || !Array.isArray(parsed.signals)) {
        throw new Error('JSON 需包含 dates、close、signals 三个数组');
      }
      setInput(parsed);
      setFileName(file.name);
      setError('');
    } catch (e) {
      setInput(null);
      setError(`无法读取文件：${e}`);
    }
  };

  const handleRun = async () => {
    if (!input) {
      setError('请先上传数据文件');
      return;
    }
    setIsRunning(true);
    setError('');
    try {
      const res = await api.runBacktest({ ...input, sample_out_sizes: [sampleOut], rolling_window: rollingWindow });
      setResults(res.results);
      onResult(res.results);
    } catch (e) {
      setError(String(e));
      setResults(null);
    } finally {
      setIsRunning(false);
    }
  };

  return (
    <div className="backtest-workbench">
      <h2>回测工作台</h2>

      <label>
        <strong>数据（JSON）:</strong>
        <br />
        <input type="file" accept=".json" onChange={(e) => e.target.files?.[0] && handleFile(e.target.files[0])} />
        {fileName && <span> 已读取：{fileName}（{input?.dates.length ?? 0} 个交易日）</span>}
      </label>

      <div className="config-section">
        <label>
          样本外长度：
          <select value={sampleOut} onChange={(e) => setSampleOut(Number(e.target.value))}>
            <option value={50}>50 个交易日</option>
            <option value={100}>100 个交易日</option>
            <option value={150}>150 个交易日</option>
            <option value={200}>200 个交易日</option>
          </select>
        </label>
        <label>
          滚动窗口：
          <select value={rollingWindow} onChange={(e) => setRollingWindow(Number(e.target.value))}>
            <option value={60}>60 个交易日</option>
            <option value={120}>120 个交易日</option>
            <option value={250}>250 个交易日</option>
          </select>
        </label>
      </div>

      <button onClick={handleRun} disabled={isRunning}>
        {isRunning ? '运行中...' : '开始回测'}
      </button>

      {error && <div className="error">{error}</div>}

      {results && (
        <div className="results-section">
          <h3>回测结果（{results.length} 段）</h3>
          <table>
            <thead>
              <tr>
                <th>区间</th>
                <th>总收益</th>
                <th>夏普</th>
                <th>最大回撤</th>
                <th>成交笔数</th>
              </tr>
            </thead>
            <tbody>
              {results.map((r) => (
                <tr key={`${r.start_date}-${r.sample_out_days}`}>
                  <td>
                    {r.start_date} 至 {r.end_date}
                  </td>
                  <td>{(r.total_return * 100).toFixed(2)}%</td>
                  <td>{r.sharpe_ratio.toFixed(2)}</td>
                  <td>{(r.max_drawdown * 100).toFixed(2)}%</td>
                  <td>{r.n_trades}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

export default BacktestWorkbench;
