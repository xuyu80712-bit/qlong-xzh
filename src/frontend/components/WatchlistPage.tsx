/**
 * 关注池跟踪：展示 CSV 导入的关注股票、按交易日归档的跟踪快照、板块聚合与异动聚焦。
 * 行情为最近交易日收盘口径（盘前/盘中均明确标注），涨红跌绿。
 */
import React, { useEffect, useState } from 'react';
import { api, WatchlistArchive, WatchlistSnapshot, WatchlistStock } from '../api';

const fmt = (v?: number | null, digits = 2): string =>
  v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(digits);

const fmtMoney = (v?: number | null): string => {
  if (v == null) return '—';
  if (Math.abs(v) >= 1e8) return `${(v / 1e8).toFixed(2)} 亿`;
  return `${(v / 1e4).toFixed(0)} 万`;
};

const pct = (v?: number | null) =>
  v == null ? '—' : <span className={v >= 0 ? 'up' : 'down'}>{`${v >= 0 ? '+' : ''}${v.toFixed(2)}%`}</span>;

const POSITIVE_FLAGS = ['涨停', '大涨', '有利好', '放量', '高换手'];
const HIGHLIGHT_LABEL: Record<string, string> = {
  limit_up: '涨停',
  surge: '大涨 ≥5%',
  slump: '大跌 ≤-5%',
  limit_down: '跌停',
  high_turnover: '高换手 ≥20%',
  volume: '放量 ≥30 亿',
  news_positive: '利好命中',
  news_negative: '利空命中',
};
const HIGHLIGHT_ORDER = ['limit_up', 'surge', 'slump', 'limit_down', 'high_turnover', 'volume', 'news_positive', 'news_negative'];
const POSITIVE_GROUPS = ['limit_up', 'surge', 'volume', 'high_turnover', 'news_positive'];

interface Props {
  onOpenProfile?: (code: string) => void;
}

const WatchlistPage: React.FC<Props> = ({ onOpenProfile }) => {
  const [archive, setArchive] = useState<WatchlistArchive | null>(null);
  const [current, setCurrent] = useState<WatchlistSnapshot | null>(null);
  const [selectedDate, setSelectedDate] = useState('');
  const [boardFilter, setBoardFilter] = useState('');
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const load = async (preferDate?: string) => {
    setLoading(true);
    setError('');
    try {
      const a = await api.getWatchlist();
      setArchive(a);
      const target = preferDate || a.latest?.date || a.snapshots.dates[0]?.date || '';
      if (target) {
        setSelectedDate(target);
        setCurrent(target === a.latest?.date && a.latest
          ? a.latest : await api.getWatchlistSnapshotByDate(target));
      } else {
        setCurrent(null);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, []);

  const selectDate = async (date: string) => {
    setSelectedDate(date);
    setLoading(true);
    setError('');
    try {
      setCurrent(date === archive?.latest?.date && archive.latest
        ? archive.latest : await api.getWatchlistSnapshotByDate(date));
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const refresh = async () => {
    setRefreshing(true);
    setError('');
    try {
      const s = await api.refreshWatchlistSnapshot();
      setCurrent(s);
      setSelectedDate(s.date);
      void load(s.date);
    } catch (e) {
      setError(String(e));
    } finally {
      setRefreshing(false);
    }
  };

  const s = current?.summary;
  const items: WatchlistStock[] = (current?.items || []).filter(
    (i) => !boardFilter || i.board === boardFilter,
  );
  const boards = current?.boards || [];
  const highlights = current?.highlights || {};

  return (
    <div>
      <div className="page-title">关注池跟踪</div>
      <div className="page-desc">
        按 CSV 板块清单逐只跟踪，按交易日归档快照；行情取最近交易日收盘口径，自动标注涨停/大涨/大跌/高换手/放量/利好命中
      </div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--muted)' }}>快照交易日（{archive?.snapshots.total ?? 0}）：</span>
            {(archive?.snapshots.dates || []).slice(0, 12).map((d) => (
              <button key={d.date}
                className={`btn ghost sm${selectedDate === d.date ? ' active' : ''}`}
                style={selectedDate === d.date ? { borderColor: 'var(--accent)', color: 'var(--accent)' } : undefined}
                onClick={() => void selectDate(d.date)}>
                {d.date} <span style={{ opacity: 0.7 }}>({d.limit_up_count ?? 0} 涨停)</span>
              </button>
            ))}
          </div>
          <button className="btn" onClick={() => void refresh()} disabled={refreshing || loading}>
            {refreshing ? '正在取行情…' : '刷新跟踪快照'}
          </button>
        </div>
        <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>
          清单来源：{archive?.source || '—'} · {archive?.board_count ?? 0} 个板块 / {archive?.total ?? 0} 只股票 · 导入时间 {archive?.imported_at || '—'}
        </div>
      </div>

      {error && <div className="empty" style={{ color: 'var(--down)', marginBottom: 14 }}>操作失败：{error}</div>}

      {current && s && (
        <>
          <div className="card" style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 20, fontWeight: 700, color: '#fff' }}>{current.date} 跟踪概览</span>
              <span className="pill hold">{current.market_session}</span>
              <span className="pill hold">行情时点 {current.as_of || '—'}</span>
              <span className="pill buy">涨 {s.up_count}</span>
              <span className="pill sell">跌 {s.down_count}</span>
              <span className="pill buy">涨停 {s.limit_up_count}</span>
            </div>
            <div style={{ marginTop: 12, display: 'flex', gap: 22, flexWrap: 'wrap', fontSize: 13 }}>
              <span>覆盖：<strong className="mono">{s.quoted}/{s.total}</strong> 只</span>
              <span>平均涨跌：<strong>{pct(s.avg_change_pct)}</strong></span>
              <span>合计成交：<strong className="mono">{fmtMoney(s.amount_yuan)}</strong></span>
              <span>跌停：<strong className="mono">{s.limit_down_count}</strong> 只</span>
              <span>利好命中：<strong className="mono">{s.news_hit_count}</strong> 只</span>
              <span>板块：<strong className="mono">{s.board_count}</strong> 个</span>
            </div>
            <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>
              生成时间 {current.generated_at} · 对比上一快照 {current.previous_date || '无（首份）'} · 利好报告日 {current.news_report_date || '—'}
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>异动聚焦 <span className="tag">{current.date}</span></h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              {HIGHLIGHT_ORDER.filter((k) => (highlights[k] || []).length > 0).map((k) => (
                <div key={k} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', flexWrap: 'wrap' }}>
                  <span className={`pill ${POSITIVE_GROUPS.includes(k) ? 'buy' : 'sell'}`}
                    style={{ minWidth: 96, textAlign: 'center' }}>
                    {HIGHLIGHT_LABEL[k]} {highlights[k].length}
                  </span>
                  {highlights[k].map((x) => (
                    <span key={x.code} className="mono" style={{ fontSize: 12 }}>
                      {x.name}({x.code}) {pct(x.change_pct)}
                    </span>
                  ))}
                </div>
              ))}
              {HIGHLIGHT_ORDER.every((k) => !(highlights[k] || []).length) && (
                <div style={{ fontSize: 12, color: 'var(--muted)' }}>本交易日无触发异动规则的个股</div>
              )}
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>板块聚合 <span className="tag">按 CSV 板块</span></h3>
            <div className="mr-table-wrap">
              <table className="mr-table">
                <thead>
                  <tr><th>板块</th><th>只数</th><th>平均涨跌</th><th>涨/跌</th><th>涨停</th><th>成交额</th><th>领涨股</th></tr>
                </thead>
                <tbody>
                  {boards.map((b) => (
                    <tr key={b.board}>
                      <td><button className="btn ghost sm" onClick={() => setBoardFilter(b.board)}>{b.board}</button></td>
                      <td className="mono">{b.count}</td>
                      <td>{pct(b.avg_change_pct)}</td>
                      <td className="mono"><span className="up">{b.up_count}</span> / <span className="down">{b.down_count}</span></td>
                      <td className="mono">{b.limit_up_count}</td>
                      <td className="mono">{fmtMoney(b.amount_yuan)}</td>
                      <td>{b.leader ? `${b.leader.name}(${b.leader.code}) ${b.leader.change_pct >= 0 ? '+' : ''}${fmt(b.leader.change_pct)}%` : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <h3 style={{ marginBottom: 0 }}>逐只明细 <span className="tag">{items.length} 只</span></h3>
              <button className={`btn ghost sm${boardFilter === '' ? ' active' : ''}`}
                style={boardFilter === '' ? { borderColor: 'var(--accent)', color: 'var(--accent)' } : undefined}
                onClick={() => setBoardFilter('')}>全部</button>
              {boards.map((b) => (
                <button key={b.board} className={`btn ghost sm${boardFilter === b.board ? ' active' : ''}`}
                  style={boardFilter === b.board ? { borderColor: 'var(--accent)', color: 'var(--accent)' } : undefined}
                  onClick={() => setBoardFilter(b.board)}>{b.board}</button>
              ))}
            </div>
            <div className="mr-table-wrap">
              <table className="mr-table">
                <thead>
                  <tr><th>代码</th><th>名称</th><th>板块</th><th>收盘价</th><th>涨跌幅</th><th>换手率</th><th>成交额</th><th>跟踪信号</th><th>操作</th></tr>
                </thead>
                <tbody>
                  {items.map((i) => (
                    <tr key={i.code}>
                      <td className="mono" style={{ color: 'var(--accent)' }}>{i.code}</td>
                      <td>{i.name}{i.name_diff && <span style={{ color: 'var(--muted)', fontSize: 11 }}> ({i.name_diff})</span>}</td>
                      <td style={{ color: 'var(--muted)' }}>{i.board}</td>
                      <td className="mono">{fmt(i.price)}</td>
                      <td className="mono">{pct(i.change_pct)}</td>
                      <td className="mono">{i.turnover_rate == null ? '—' : `${fmt(i.turnover_rate)}%`}</td>
                      <td className="mono">{fmtMoney(i.amount_yuan)}</td>
                      <td>
                        {i.flags.length === 0 && <span style={{ color: 'var(--muted)', fontSize: 11 }}>平稳</span>}
                        {i.flags.map((f) => (
                          <span key={f} className={`pill ${POSITIVE_FLAGS.includes(f) ? 'buy' : 'sell'}`}
                            style={{ marginRight: 4 }}>{f}</span>
                        ))}
                        {i.news.top_positive && (
                          <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4, maxWidth: 320 }}>
                            {i.news.top_positive}
                          </div>
                        )}
                      </td>
                      <td>
                        {onOpenProfile && (
                          <button className="btn ghost sm" onClick={() => onOpenProfile(i.code)}>看档案</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>跟踪口径</h3>
            <div style={{ fontSize: 12, color: 'var(--muted)', lineHeight: 1.8 }}>
              <div>数据来源：{current.sources.join(' · ')}</div>
              <div>行情口径：{current.provider}，as_of {current.as_of || '—'}，当前 {current.market_session}，非实时盘中价</div>
              {(current.warnings || []).map((w, idx) => <div key={idx} style={{ color: 'var(--down)' }}>· {w}</div>)}
              <div style={{ marginTop: 6 }}>{current.disclaimer}</div>
            </div>
          </div>
        </>
      )}

      {!current && !loading && (
        <div className="empty">尚无跟踪快照，点击「刷新跟踪快照」生成首份</div>
      )}
    </div>
  );
};

export default WatchlistPage;
