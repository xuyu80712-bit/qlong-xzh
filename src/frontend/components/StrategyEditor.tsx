/**
 * Strategy Editor - 策略编辑器组件（通过后端接口解析 DSL 表达式）
 */

import React, { useEffect, useState } from 'react';
import { api, ParsedDsl } from '../api';

interface StrategyEditorProps {
  onStrategyChange: (strategy: any) => void;
  /** 额外的校验错误（由外部逻辑给出） */
  errors: string[];
  variables?: string[]; // 可选：数据中存在的列名，用于校验变量
}

const StrategyEditor: React.FC<StrategyEditorProps> = ({ onStrategyChange, errors, variables }) => {
  const [dslExpression, setDslExpression] = useState('');
  const [parsed, setParsed] = useState<ParsedDsl | null>(null);

  useEffect(() => {
    if (!dslExpression.trim()) return;
    let cancelled = false;
    api
      .parseDsl(dslExpression, variables)
      .then((result) => {
        if (cancelled) return;
        setParsed(result);
        onStrategyChange({ dsl: dslExpression, parsed: result, isValid: result.is_valid });
      })
      .catch((err) => {
        if (!cancelled) onStrategyChange({ dsl: dslExpression, parsed: null, isValid: false, error: String(err) });
      });
    return () => {
      cancelled = true;
    };
  }, [dslExpression, variables, onStrategyChange]);

  return (
    <div className="strategy-editor">
      <h2>策略编辑器</h2>

      <div className="editor">
        <label>
          <strong>DSL 表达式:</strong>
          <br />
          <textarea
            value={dslExpression}
            onChange={(e) => setDslExpression(e.target.value)}
            placeholder="例如：close.pct_change() > 0.05"
          />
        </label>
      </div>

      <div className="validation">
        {parsed?.is_valid ? (
          <div className="success">✓ 表达式有效</div>
        ) : (
          <div className="error">
            ✗ 表达式无效:
            {errors.map((err, i) => (
              <div key={i}>{err}</div>
            ))}
            {parsed?.errors.map((err, i) => <div key={`p${i}`}>{err}</div>)}
          </div>
        )}
      </div>

      <div className="preview">
        <h3>规范形式</h3>
        <pre>{parsed?.expression ?? '-'}</pre>
        <small>变量：{parsed?.variables.join(', ') || '-'}；函数：{parsed?.functions.join(', ') || '-'}</small>
      </div>
    </div>
  );
};

export default StrategyEditor;
