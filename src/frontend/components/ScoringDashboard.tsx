/**
 * Scoring Dashboard - 评分仪表盘组件（上传 JSON 数据，调用后端接口）
 * JSON 格式：{ "rows": [{ "date": "2024-12-31", "stock": "600000", "close": 10.5, "volume": 1000, "market_cap": 1e11 }, ...],
 *              "universe": ["600000", "600001"], "as_of": "2024-12-31" }
 */

import React, { useState } from 'react';
import { api, ScoringResult } from '../api';

interface ScoringInput {
  rows: unknown[];
  universe: string[];
  as_of: string;
}

const ScoringDashboard: React.FC<{ onScoreUpdate: (results: ScoringResult[]) => void }> = ({ onScoreUpdate }) => {
  const [input, setInput] = useState<ScoringInput | null>(null);
  const [isScoring, setIsScoring] = useState(false);
  const [results, setResults] = useState<ScoringResult[] | null>(null);
  const [error, setError] = useState('');

  const handleFile = async (file: File) => {
    try {
      const parsed = JSON.parse(await file.text());
      if (!Array.isArray(parsed.rows) || !Array.isArray(parsed.universe) || !parsed.as_of) {
        throw new Error('JSON 需包含 rows、universe、as_of');
      }
      setInput(parsed);
      setError('');
    } catch (e) {
      setInput(null);
      setError(`无法读取文件：${e}`);
    }
  };

  const handleScore = async () => {
    if (!input) {
      setError('请先上传数据文件');
      return;
    }
    setIsScoring(true);
    setError('');
    try {
      const res = await api.runScoring(input.rows, input.universe, input.as_of);
      setResults(res.results);
      onScoreUpdate(res.results);
    } catch (e) {
      setError(String(e));
      setResults(null);
    } finally {
      setIsScoring(false);
    }
  };

  return (
    <div className="scoring-dashboard">
      <h2>评分仪表盘</h2>

      <label>
        <strong>数据（JSON）:</strong>
        <br />
        <input type="file" accept=".json" onChange={(e) => e.target.files?.[0] && handleFile(e.target.files[0])} />
      </label>

      <button onClick={handleScore} disabled={isScoring}>
        {isScoring ? '评分中...' : '开始评分'}
      </button>

      {error && <div className="error">{error}</div>}

      {results && (
        <div className="results-section">
          <h3>评分结果</h3>
          <table className="results-table">
            <thead>
              <tr>
                <th>股票</th>
                <th>综合分</th>
                <th>百分位</th>
                <th>因子值</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {results.map((r) => (
                <tr key={r.universe_id}>
                  <td>{r.universe_id}</td>
                  <td>{r.score === null ? '-' : r.score.toFixed(4)}</td>
                  <td>{r.percentile === null ? '-' : r.percentile.toFixed(2)}</td>
                  <td>
                    {Object.entries(r.factor_scores)
                      .map(([k, v]) => `${k}: ${v.toPrecision(4)}`)
                      .join('; ')}
                  </td>
                  <td>
                    {r.score_unavailable ? (
                      <span className="status-invalid">无法评分：{r.score_unavailable_reason}</span>
                    ) : (
                      <span className="status-valid">✓ 有效</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

export default ScoringDashboard;
