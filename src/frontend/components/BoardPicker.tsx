/**
 * 板块选择器：从 /api/boards 拉取板块目录，提供下拉候选 + 自由输入。
 * 回测、决策信号等页面共用。
 */
import React, { useEffect, useState } from 'react';
import { api } from '../api';

interface Props {
  value: string;
  onChange: (v: string) => void;
  label?: string;
  datalistId?: string;
}

const BoardPicker: React.FC<Props> = ({ value, onChange, label = '板块', datalistId = 'board-options' }) => {
  const [boards, setBoards] = useState<string[]>([]);
  const [loadErr, setLoadErr] = useState('');

  useEffect(() => {
    let alive = true;
    api.listBoards()
      .then((r) => { if (alive) setBoards(r.groups.flatMap((g) => g.boards)); })
      .catch((e) => { if (alive) setLoadErr(String(e)); });
    return () => { alive = false; };
  }, []);

  return (
    <div className="field">
      <label>{label}（名称或代码）</label>
      <input
        list={datalistId}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="选择或输入板块名 / 板块代码（如 半导体 / 880766）"
      />
      <datalist id={datalistId}>
        {boards.map((b) => <option key={b} value={b} />)}
      </datalist>
      <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 6 }}>
        {loadErr
          ? `板块清单加载失败：${loadErr}`
          : boards.length > 0
            ? `可选 ${boards.length} 个板块，也可直接输入板块代码（如 880766）`
            : '板块清单加载中…'}
      </div>
    </div>
  );
};

export default BoardPicker;
