/**
 * 大盘复盘页面
 * 数据来自 Daily Stock Analysis.exe 的复盘库，经后端同步至系统本地存储。
 * A 股习惯：上涨为红、下跌为绿。
 */
import React, { useEffect, useState } from 'react';
import { api, MarketReview, MarketReviewBrief, MarketMover } from '../api';

const RISE = '#f85149';
const FALL = '#3fb950';

const pctColor = (v?: number | null) =>
  v == null ? undefined : v > 0 ? RISE : v < 0 ? FALL : undefined;
const pctText = (v?: number | null) =>
  v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}%`;

/** 源报告使用 green_up 配色；按 A 股习惯把涨跌圆点互换 */
function normalizeColorEmoji(text: string): string {
  return text.replace(/🟢/g, '◆TEMP_RISE◆').replace(/🔴/g, '🟢').replace(/◆TEMP_RISE◆/g, '🔴');
}

function formatAmount(v?: number): string {
  if (v == null) return '—';
  return v >= 10000 ? `${(v / 10000).toFixed(2)} 万亿` : `${v.toFixed(0)} 亿`;
}

function formatTime(v?: string): string {
  if (!v) return '—';
  const m = v.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : v.slice(0, 16);
}

/** 轻量 Markdown 渲染：标题 / 引用 / 表格 / 列表 / 段落（不使用 innerHTML） */
export function MarkdownBlock({ text }: { text: string }) {
  const lines = normalizeColorEmoji(text || '').split(/\r?\n/);
  const blocks: React.ReactNode[] = [];
  let i = 0;
  let key = 0;

  const inline = (s: string): React.ReactNode[] =>
    s.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, idx) => {
      if (part.startsWith('**') && part.endsWith('**')) {
        return <strong key={idx}>{part.slice(2, -2)}</strong>;
      }
      if (part.startsWith('`') && part.endsWith('`')) {
        return <code key={idx}>{part.slice(1, -1)}</code>;
      }
      return <React.Fragment key={idx}>{part}</React.Fragment>;
    });

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      const level = h[1].length;
      const tag = level <= 2 ? 'h3' : 'h4';
      blocks.push(React.createElement(tag, { key: key++, className: 'mr-md-h' }, inline(h[2])));
      i++; continue;
    }

    if (line.trim().startsWith('>')) {
      const quote: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quote.push(lines[i].trim().replace(/^>\s?/, ''));
        i++;
      }
      blocks.push(
        <blockquote key={key++} className="mr-md-quote">{quote.map((q, idx) => <div key={idx}>{inline(q)}</div>)}</blockquote>,
      );
      continue;
    }

    if (line.trim().startsWith('|') && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const split = (s: string) => s.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
      const head = split(line);
      i += 2;
      const body: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        body.push(split(lines[i]));
        i++;
      }
      blocks.push(
        <div key={key++} className="mr-table-wrap">
          <table className="mr-table">
            <thead><tr>{head.map((c, idx) => <th key={idx}>{inline(c)}</th>)}</tr></thead>
            <tbody>{body.map((row, r) => <tr key={r}>{row.map((c, cIdx) => <td key={cIdx}>{inline(c)}</td>)}</tr>)}</tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ''));
        i++;
      }
      blocks.push(<ul key={key++} className="mr-md-list">{items.map((t, idx) => <li key={idx}>{inline(t)}</li>)}</ul>);
      continue;
    }

    const para: string[] = [];
    while (i < lines.length && lines[i].trim()
      && !/^(#{1,4})\s/.test(lines[i])
      && !lines[i].trim().startsWith('>')
      && !lines[i].trim().startsWith('|')
      && !/^\s*[-*]\s+/.test(lines[i])) {
      para.push(lines[i]);
      i++;
    }
    blocks.push(<p key={key++} className="mr-md-p">{inline(para.join(' '))}</p>);
  }
  return <div className="mr-md">{blocks}</div>;
}

function MoverList({ title, items }: { title: string; items?: MarketMover[] }) {
  return (
    <div>
      <div className="mr-subtitle">{title}</div>
      {(items ?? []).length === 0 ? (
        <div className="mr-muted">无数据</div>
      ) : (
        (items ?? []).map((it, idx) => (
          <div key={`${it.name}-${idx}`} className="mr-mover">
            <span className="mr-rank">{idx + 1}</span>
            <span className="mr-mover-name">{it.name}</span>
            <span className="mono" style={{ color: pctColor(it.change_pct), fontWeight: 600 }}>
              {pctText(it.change_pct)}
            </span>
          </div>
        ))
      )}
    </div>
  );
}

const MarketReviewPage: React.FC = () => {
  const [briefs, setBriefs] = useState<MarketReviewBrief[]>([]);
  const [review, setReview] = useState<MarketReview | null>(null);
  const [selected, setSelected] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [syncMsg, setSyncMsg] = useState('');

  const loadList = async () => {
    try {
      const res = await api.getMarketReviews();
      setBriefs(res.reviews);
      return res.reviews;
    } catch (e) {
      setError(String(e));
      return [];
    }
  };

  const loadOne = async (date?: string) => {
    setLoading(true);
    setError('');
    try {
      const r = await api.getMarketReview(date);
      setReview(r);
      setSelected(r.date);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    (async () => {
      const list = await loadList();
      if (list.length > 0) await loadOne(list[0].date);
    })();
  }, []);

  const handleSync = async () => {
    setSyncMsg('');
    setLoading(true);
    try {
      const res = await api.syncMarketReview();
      setSyncMsg(res.db_available
        ? `同步完成：新增 ${res.added} 条、更新 ${res.updated} 条，最新 ${res.latest_date ?? '—'}`
        : '未找到源复盘数据库，仍展示系统已保存的复盘');
      await loadList();
      await loadOne(selected || undefined);
    } catch (e) {
      setSyncMsg(`同步失败：${e}`);
    } finally {
      setLoading(false);
    }
  };

  const handleGenerate = async () => {
    setSyncMsg('');
    setLoading(true);
    setError('');
    try {
      const r = await api.generateMarketReview();
      setReview(r);
      setSelected(r.date);
      setSyncMsg('本地复盘已生成（通达信指数 + Tushare 全市场宽度）');
      await loadList();
    } catch (e) {
      setError(`生成失败：${String(e)}`);
    } finally {
      setLoading(false);
    }
  };

  const light = review?.market_light ?? {};
  const breadth = review?.breadth ?? {};
  const summary = review?.summary ?? {};
  const plan = review?.next_day_plan ?? {};

  return (
    <div>
      <div className="page-title">大盘复盘</div>
      <div className="page-desc">
        来源：Daily Stock Analysis.exe 复盘库
        {review ? ` · 生成于 ${formatTime(review.generated_at)}` : ''}
      </div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div className="mr-toolbar">
          <div className="field" style={{ minWidth: 180 }}>
            <label>交易日期</label>
            <select value={selected} onChange={(e) => { setSelected(e.target.value); loadOne(e.target.value); }}>
              {briefs.map((b) => <option key={b.date} value={b.date}>{b.date} · {b.label ?? b.title}</option>)}
            </select>
          </div>
          <div className="field" style={{ flex: 1 }}>
            <label>复盘状态</label>
            <div className="mr-muted" style={{ paddingTop: 6 }}>
              {review ? `${review.title} · 信号 ${light.score ?? '—'}/100` : '尚未导入复盘'}
            </div>
          </div>
          <button className="btn" onClick={handleSync} disabled={loading} style={{ alignSelf: 'flex-end' }}>
            {loading ? '处理中…' : '同步最新复盘'}
          </button>
          <button className="btn ghost" onClick={handleGenerate} disabled={loading} style={{ alignSelf: 'flex-end' }}>
            {loading ? '处理中…' : '生成本地复盘'}
          </button>
        </div>
        {syncMsg && <div className="mr-hint">{syncMsg}</div>}
        {error && <div className="empty" style={{ color: RISE }}>加载失败：{error}</div>}
      </div>

      {!review ? (
        <div className="card"><div className="empty">暂无大盘复盘数据，点击「同步最新复盘」导入</div></div>
      ) : (
        <>
          <div className="grid c3" style={{ marginBottom: 14 }}>
            <div className="card">
              <div className="stat">
                <span className="num">{light.score ?? '—'}</span>
                <span className="lbl">盘面信号 · {light.label ?? '—'} / {light.temperature_label ?? '—'}</span>
              </div>
              <div className="mr-hint" style={{ marginTop: 10 }}>{light.guidance}</div>
              {(light.reasons ?? []).map((r, idx) => <div key={idx} className="mr-muted mr-line">· {r}</div>)}
            </div>
            <div className="card">
              <div className="stat">
                <span className="num" style={{ color: pctColor(breadth.up_count! - (breadth.down_count ?? 0)) }}>
                  {breadth.up_count ?? '—'} / {breadth.down_count ?? '—'}
                </span>
                <span className="lbl">上涨 / 下跌家数 · 涨停 {breadth.limit_up_count ?? '—'} / 跌停 {breadth.limit_down_count ?? '—'}</span>
              </div>
              <div className="mr-hint" style={{ marginTop: 10 }}>
                两市成交额 {formatAmount(breadth.total_amount)} · 情绪温度 {summary.temperature ?? '—'}
              </div>
              <div className="mr-muted mr-line">{breadth.divergence_diagnosis}</div>
            </div>
            <div className="card">
              <div className="stat">
                <span className="num" style={{ fontSize: 20 }}>{summary.market_status ?? '—'}</span>
                <span className="lbl">市场状态 · 仓位建议 {summary.position_advice ?? '—'}</span>
              </div>
              <div className="mr-muted mr-line" style={{ marginTop: 10 }}>{summary.core_conclusion}</div>
              {review.style_rotation?.signal && (
                <div className="mr-hint mr-line">风格轮动：{review.style_rotation.signal}</div>
              )}
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>主要指数 <span className="tag">涨红跌绿 · 来源：{review.source}</span></h3>
            <div className="mr-table-wrap">
              <table className="mr-table">
                <thead>
                  <tr><th>指数</th><th>最新</th><th>涨跌幅</th><th>开盘</th><th>最高</th><th>最低</th><th>成交额(亿)</th><th>点评</th></tr>
                </thead>
                <tbody>
                  {(review.indices ?? []).map((idx) => (
                    <tr key={idx.code}>
                      <td><strong>{idx.name}</strong> <span className="mr-muted">{idx.code}</span></td>
                      <td className="mono">{idx.current?.toFixed(2) ?? '—'}</td>
                      <td className="mono" style={{ color: pctColor(idx.change_pct), fontWeight: 700 }}>
                        {pctText(idx.change_pct)}
                      </td>
                      <td className="mono">{idx.open?.toFixed(2) ?? '—'}</td>
                      <td className="mono">{idx.high?.toFixed(2) ?? '—'}</td>
                      <td className="mono">{idx.low?.toFixed(2) ?? '—'}</td>
                      <td className="mono">{idx.amount != null ? (idx.amount / 1e8).toFixed(0) : '—'}</td>
                      <td className="mr-muted">{idx.comment}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {(review.sections ?? []).length > 0 && (
            <div className="card" style={{ marginBottom: 14 }}>
              <h3>复盘正文 <span className="tag">结构化章节</span></h3>
              {(review.sections ?? []).map((sec) => (
                <div key={sec.key} style={{ marginTop: 10 }}>
                  <h4 className="mr-subtitle">{sec.title}</h4>
                  <MarkdownBlock text={sec.markdown} />
                </div>
              ))}
            </div>
          )}

          <div className="grid c2" style={{ marginBottom: 14 }}>
            <div className="card">
              <h3>题材与行业 <span className="tag">领涨 / 领跌</span></h3>
              <div className="grid c2">
                <MoverList title="领涨题材 Top 5" items={review.concepts?.top} />
                <MoverList title="领跌题材 Top 5" items={review.concepts?.bottom} />
              </div>
              <div className="grid c2" style={{ marginTop: 14 }}>
                <MoverList title="领涨行业 Top 5" items={review.sectors?.top} />
                <MoverList title="领跌行业 Top 5" items={review.sectors?.bottom} />
              </div>
            </div>
            <div className="card">
              <h3>明日交易计划 <span className="tag">来自复盘原文</span></h3>
              <div className="mr-subtitle">关注方向</div>
              <ul className="mr-md-list">
                {(plan.watchlist ?? []).map((w, idx) => <li key={idx}>{w}</li>)}
              </ul>
              <div className="mr-subtitle">仓位建议</div>
              <div className="mr-muted">{plan.position_advice ?? '—'}</div>
              <div className="mr-subtitle">触发失效条件</div>
              <div className="mr-muted">{plan.invalidation ?? '—'}</div>
              {review.style_rotation?.comment && (
                <>
                  <div className="mr-subtitle">风格解读</div>
                  <div className="mr-muted">{review.style_rotation.comment}</div>
                </>
              )}
            </div>
          </div>

          <div className="card">
            <h3>完整复盘报告 <span className="tag">{review.date} · {review.source}</span></h3>
            <MarkdownBlock text={review.markdown_report} />
          </div>
        </>
      )}
    </div>
  );
};

export default MarketReviewPage;
