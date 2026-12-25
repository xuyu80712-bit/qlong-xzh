/**
 * 个股利好页面
 * 数据来自「个股利好提取器 v1.3」生成的细化报告，经后端解析同步至系统本地存储。
 * 利好五级用红色梯度（L5 最红），利空三级用暗红梯度（N3 最深），与源报告一致。
 */
import React, { useEffect, useMemo, useState } from 'react';
import { api, StockNewsBrief, StockNewsItem, StockNewsReport } from '../api';
import { MarkdownBlock } from './MarketReviewPage';

const LEVEL_COLORS: Record<number, string> = {
  5: '#c81e12', 4: '#e0561f', 3: '#c2410c', 2: '#1d70b8', 1: '#6b7280',
};
const NEG_COLORS: Record<number, string> = { 3: '#8b0000', 2: '#c0392b', 1: '#a1756f' };
const LEVEL_NAMES = ['L5 硬利好', 'L4 准硬利好', 'L3 强催化', 'L2 软利好', 'L1 传闻预期'];
const NEG_NAMES = ['N3 重大利空', 'N2 实质利空', 'N1 软利空'];

/** 复制代码清单到剪贴板（含降级方案，避免非安全上下文拒绝） */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

function formatTime(v?: string): string {
  if (!v) return '—';
  const m = v.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : v.slice(0, 16);
}

function DistBars({
  title, entries, colors,
}: {
  title: string;
  entries: [string, number][];
  colors: Record<number, string>;
}) {
  const total = entries.reduce((s, [, n]) => s + n, 0) || 1;
  return (
    <div>
      <div className="mr-subtitle">{title}</div>
      {entries.map(([label, count]) => {
        const lv = Number(label.slice(1, 2)) || 0;
        return (
          <div key={label} className="sn-bar-row">
            <span className="sn-bar-label" style={{ color: colors[lv] }}>{label}</span>
            <div className="sn-bar-track">
              <div className="sn-bar-fill" style={{ width: `${(count / total) * 100}%`, background: colors[lv] }} />
            </div>
            <span className="mono sn-bar-num">{count}</span>
          </div>
        );
      })}
    </div>
  );
}

function CodeBlock({
  title, codes, names, tone,
}: {
  title: string;
  codes: string[];
  names: Record<string, string>;
  tone: 'landed' | 'concept' | 'negative';
}) {
  const [copied, setCopied] = useState(false);
  const handleCopy = async () => {
    const ok = await copyText(codes.join('\n'));
    if (ok) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    }
  };
  return (
    <div className="sn-code-block">
      <div className="sn-code-head">
        <span className={`sn-code-title sn-${tone}`}>{title}（{codes.length} 只）</span>
        <button className="btn sn-copy-btn" onClick={handleCopy} disabled={!codes.length}>
          {copied ? '已复制' : '一键复制'}
        </button>
      </div>
      {codes.length === 0 ? (
        <div className="mr-muted">无</div>
      ) : (
        <div className="sn-code-chips">
          {codes.map((c) => (
            <span key={c} className={`sn-chip sn-chip-${tone}`} title={names[c] ?? c}>
              <span className="mono">{c}</span> {names[c] ?? ''}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function DetailTable({ items, isNegative }: { items: StockNewsItem[]; isNegative: boolean }) {
  if (items.length === 0) return <div className="empty">无匹配记录</div>;
  return (
    <div className="mr-table-wrap">
      <table className="mr-table">
        <thead>
          <tr>
            <th>{isNegative ? '警示' : '评级'}</th>
            {!isNegative && <th>层级</th>}
            <th>个股</th><th>代码</th>
            <th>{isNegative ? '利空类别' : '事件类别'}</th>
            <th>事件摘要</th>
            {isNegative && <th>命中关键词</th>}
            <th>来源</th>
          </tr>
        </thead>
        <tbody>
          {items.map((it, idx) => (
            <tr key={`${it.code}-${it.level}-${idx}`}>
              <td>
                <span className="sn-badge" style={{
                  background: isNegative ? NEG_COLORS[it.level ?? 1] : LEVEL_COLORS[it.level ?? 1],
                }}>{it.level_label}</span>
              </td>
              {!isNegative && <td className="mr-muted">{it.tier}</td>}
              <td><strong>{it.name}</strong></td>
              <td className="mono">{it.code}</td>
              <td className="mr-muted">{it.category}</td>
              <td className="sn-summary" title={it.summary}>{it.summary}</td>
              {isNegative && <td className="mr-muted">{it.keywords}</td>}
              <td className="mr-muted">{it.source}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const StockNewsPage: React.FC = () => {
  const [briefs, setBriefs] = useState<StockNewsBrief[]>([]);
  const [report, setReport] = useState<StockNewsReport | null>(null);
  const [selected, setSelected] = useState('');
  const [tab, setTab] = useState<'positive' | 'negative'>('positive');
  const [tier, setTier] = useState<'all' | '订单落地' | '概念发酵'>('all');
  const [level, setLevel] = useState('all');
  const [keyword, setKeyword] = useState('');
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');

  const loadList = async (): Promise<StockNewsBrief[]> => {
    try {
      const res = await api.getStockNewsHistory();
      setBriefs(res.reports);
      return res.reports;
    } catch (e) {
      setError(String(e));
      return [];
    }
  };

  const loadOne = async (date?: string) => {
    setLoading(true);
    setError('');
    try {
      const r = await api.getStockNews(date);
      setReport(r);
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

  const handleSync = async (runExtractor: boolean) => {
    setMsg('');
    setLoading(true);
    try {
      const res = await api.syncStockNews(runExtractor);
      setMsg(res.available
        ? `${runExtractor ? '提取并同步完成' : '同步完成'}：新增 ${res.added} 条、更新 ${res.updated} 条，最新 ${res.latest_date ?? '—'}`
        : '未找到源报告目录，仍展示系统已保存的报告');
      await loadList();
      await loadOne(selected || undefined);
    } catch (e) {
      setMsg(`操作失败：${e}`);
    } finally {
      setLoading(false);
    }
  };

  const nameMap = useMemo(() => {
    const m: Record<string, string> = {};
    (report?.code_names ?? []).forEach((x) => { m[x.code] = x.name; });
    return m;
  }, [report]);

  const filtered = useMemo(() => {
    const list = tab === 'positive' ? (report?.positives ?? []) : (report?.negatives ?? []);
    const kw = keyword.trim().toLowerCase();
    return list.filter((it) => {
      if (tab === 'positive' && tier !== 'all' && it.tier !== tier) return false;
      if (level !== 'all' && `L${it.level}` !== level && `N${it.level}` !== level) return false;
      if (kw && !`${it.code} ${it.name} ${it.summary} ${it.category ?? ''}`.toLowerCase().includes(kw)) return false;
      return true;
    });
  }, [report, tab, tier, level, keyword]);

  const stats: StockNewsReport['stats'] = report?.stats ?? {
    news_count: null, positive_count: null, landed: null,
    concept: null, negative_count: null, n3: null,
  };
  const posLevelEntries = LEVEL_NAMES.map((n) => [n, report?.level_counts?.[n.slice(0, 2)] ?? 0] as [string, number]);
  const negLevelEntries = NEG_NAMES.map((n) => [n, report?.neg_level_counts?.[n.slice(0, 2)] ?? 0] as [string, number]);
  const posCats = Object.entries(report?.positive_categories ?? {}).sort((a, b) => b[1] - a[1]);
  const negCats = Object.entries(report?.negative_categories ?? {}).sort((a, b) => b[1] - a[1]);

  return (
    <div>
      <div className="page-title">个股利好</div>
      <div className="page-desc">
        来源：个股利好提取器 v1.3（利好五级 + 利空三级）
        {report ? ` · 生成于 ${formatTime(report.generated_at)}` : ''}
      </div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div className="mr-toolbar">
          <div className="field" style={{ minWidth: 170 }}>
            <label>报告日期</label>
            <select value={selected} onChange={(e) => { setSelected(e.target.value); loadOne(e.target.value); }}>
              {briefs.map((b) => <option key={b.date} value={b.date}>{b.date} · 利好 {b.stats?.positive_count ?? '—'}</option>)}
            </select>
          </div>
          <div className="field" style={{ flex: 1, minWidth: 180 }}>
            <label>数据窗口</label>
            <div className="mr-muted" style={{ paddingTop: 6 }}>{report?.window ?? '—'}</div>
          </div>
          <button className="btn" onClick={() => handleSync(false)} disabled={loading} style={{ alignSelf: 'flex-end' }}>
            同步报告
          </button>
          <button className="btn sn-primary" onClick={() => handleSync(true)} disabled={loading} style={{ alignSelf: 'flex-end' }}>
            {loading ? '提取中…' : '立即提取（近24小时）'}
          </button>
        </div>
        {msg && <div className="mr-hint">{msg}</div>}
        {error && <div className="empty" style={{ color: '#f85149' }}>加载失败：{error}</div>}
      </div>

      {!report ? (
        <div className="card"><div className="empty">暂无个股利好报告，点击「同步报告」或「立即提取」</div></div>
      ) : (
        <>
          <div className="grid c4" style={{ marginBottom: 14 }}>
            <div className="card">
              <div className="stat"><span className="num">{stats.news_count ?? '—'}</span><span className="lbl">窗口内快讯</span></div>
              <div className="mr-muted mr-line">来源：{(report.sources_ok ?? []).join('、') || '—'}</div>
            </div>
            <div className="card">
              <div className="stat"><span className="num" style={{ color: '#f85149' }}>{stats.positive_count ?? '—'}</span>
                <span className="lbl">个股利好 · L5 硬利好 {report.level_counts?.L5 ?? '—'}</span></div>
              <div className="mr-muted mr-line">订单落地 {stats.landed ?? '—'} / 概念发酵 {stats.concept ?? '—'}</div>
            </div>
            <div className="card">
              <div className="stat"><span className="num" style={{ color: '#c0392b' }}>{stats.negative_count ?? '—'}</span>
                <span className="lbl">个股利空 · N3 重大 {stats.n3 ?? '—'}</span></div>
              <div className="mr-muted mr-line">利好利空互斥，命中利空不进利好</div>
            </div>
            <div className="card">
              <div className="stat"><span className="num" style={{ fontSize: 20 }}>
                {(report.code_lists?.landed?.length ?? 0) + (report.code_lists?.concept?.length ?? 0)} / {report.code_lists?.negative?.length ?? 0}
              </span><span className="lbl">沪深主板代码 · 利好 / 利空</span></div>
              <div className="mr-muted mr-line">已剔除 ST、科创、创业、北交、港股</div>
            </div>
          </div>

          <div className="grid c3" style={{ marginBottom: 14 }}>
            <div className="card">
              <h3>利好评级分布 <span className="tag">越红越硬</span></h3>
              <DistBars title="" entries={posLevelEntries} colors={LEVEL_COLORS} />
            </div>
            <div className="card">
              <h3>利空等级分布 <span className="tag">暗红警示</span></h3>
              <DistBars title="" entries={negLevelEntries} colors={NEG_COLORS} />
            </div>
            <div className="card">
              <h3>事件类别 <span className="tag">利好 / 利空</span></h3>
              <div className="mr-subtitle">利好类别</div>
              {posCats.map(([k, v]) => <div key={k} className="sn-kv"><span>{k}</span><span className="mono">{v}</span></div>)}
              <div className="mr-subtitle">利空类别</div>
              {negCats.map(([k, v]) => <div key={k} className="sn-kv"><span>{k}</span><span className="mono">{v}</span></div>)}
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>沪深主板代码清单 <span className="tag">可直接复制到通达信 / 同花顺建板块</span></h3>
            <div className="grid c3">
              <CodeBlock title="利好·订单落地" codes={report.code_lists?.landed ?? []} names={nameMap} tone="landed" />
              <CodeBlock title="利好·概念发酵" codes={report.code_lists?.concept ?? []} names={nameMap} tone="concept" />
              <CodeBlock title="利空" codes={report.code_lists?.negative ?? []} names={nameMap} tone="negative" />
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <div className="sn-detail-head">
              <div className="sn-tabs">
                <button className={`sn-tab ${tab === 'positive' ? 'active' : ''}`} onClick={() => setTab('positive')}>
                  个股利好明细 ({report.positives?.length ?? 0})
                </button>
                <button className={`sn-tab ${tab === 'negative' ? 'active' : ''}`} onClick={() => setTab('negative')}>
                  个股利空跟踪 ({report.negatives?.length ?? 0})
                </button>
              </div>
              <div className="mr-toolbar">
                {tab === 'positive' && (
                  <div className="field">
                    <label>层级</label>
                    <select value={tier} onChange={(e) => setTier(e.target.value as typeof tier)}>
                      <option value="all">全部</option><option value="订单落地">订单落地</option>
                      <option value="概念发酵">概念发酵</option>
                    </select>
                  </div>
                )}
                <div className="field">
                  <label>评级</label>
                  <select value={level} onChange={(e) => setLevel(e.target.value)}>
                    <option value="all">全部</option>
                    {(tab === 'positive' ? ['L5', 'L4', 'L3', 'L2', 'L1'] : ['N3', 'N2', 'N1']).map((lv) =>
                      <option key={lv} value={lv}>{lv}</option>)}
                  </select>
                </div>
                <div className="field" style={{ minWidth: 180 }}>
                  <label>关键词过滤</label>
                  <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="代码 / 名称 / 摘要" />
                </div>
              </div>
            </div>
            <DetailTable items={filtered} isNegative={tab === 'negative'} />
            <div className="mr-muted" style={{ marginTop: 8 }}>显示 {filtered.length} 条</div>
          </div>

          <div className="grid c2" style={{ marginBottom: 14 }}>
            <div className="card">
              <h3>当日利好主线 <span className="tag">来源：报告原文</span></h3>
              {(report.themes ?? []).map((t) => (
                <div key={t.name} className="sn-kv"><span>{t.name}</span><span className="mono">{t.count} 条</span></div>
              ))}
              <div className="mr-subtitle">结论</div>
              <div className="mr-muted">{report.conclusion}</div>
            </div>
            <div className="card">
              <h3>风险与甄别提示 <span className="tag">来源：报告原文</span></h3>
              <ul className="mr-md-list">
                {(report.risk_tips ?? []).map((t, i) => <li key={i}>{t}</li>)}
              </ul>
              {(report.sources_fail ?? []).length > 0 && (
                <div className="mr-muted mr-line">抓取失败源：{report.sources_fail.join('、')}</div>
              )}
            </div>
          </div>

          <div className="card">
            <details>
              <summary className="sn-details-toggle">展开完整 Markdown 报告（{report.title}）</summary>
              <div style={{ marginTop: 12 }}>
                <MarkdownBlock text={report.markdown_report} />
              </div>
            </details>
          </div>
        </>
      )}
      <div className="mr-muted" style={{ marginTop: 12 }}>
        免责声明：本报告由程序基于公开财经快讯自动整理，仅供信息参考，不构成任何投资建议。传闻/计划类信息未证实，请以公司公告为准。
      </div>
    </div>
  );
};

export default StockNewsPage;
