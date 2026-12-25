/**
 * 每日选股：展示每天按大盘情绪 + 8 条件技术形态选出的股票归档，支持历史日期切换与当日重新生成
 */
import React, { useEffect, useState } from 'react';
import { api, DailyPicks, DailyPicksArchive, DailyPickItem } from '../api';

const fmt = (v?: number | null, digits = 2): string =>
  v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(digits);

const fmtMoney = (v?: number | null): string => {
  if (v == null) return '—';
  if (Math.abs(v) >= 1e4) return `${(v / 1e4).toFixed(2)} 亿`;
  return `${Number(v).toFixed(2)} 万`;
};

const pct = (v?: number | null) =>
  v == null ? '—' : <span className={v >= 0 ? 'up' : 'down'}>{`${v >= 0 ? '+' : ''}${v.toFixed(2)}%`}</span>;

const METHOD_LABEL: Record<string, string> = {
  smart: '大盘情绪主线',
  tech: '8 条件技术形态',
};

interface Props {
  onOpenProfile?: (code: string) => void;
}

const DailyPicksPage: React.FC<Props> = ({ onOpenProfile }) => {
  const [archive, setArchive] = useState<DailyPicksArchive | null>(null);
  const [current, setCurrent] = useState<DailyPicks | null>(null);
  const [selectedDate, setSelectedDate] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');

  const loadArchive = async (preferDate?: string) => {
    setLoading(true);
    setError('');
    try {
      const a = await api.getDailyPicks();
      setArchive(a);
      const target = preferDate || a.dates[0]?.date || '';
      if (target) {
        setSelectedDate(target);
        setCurrent(target === a.latest?.date ? a.latest : await api.getDailyPicksByDate(target));
      } else {
        setCurrent(null);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void loadArchive(); }, []);

  const selectDate = async (date: string) => {
    setSelectedDate(date);
    setLoading(true);
    setError('');
    try {
      if (date === archive?.latest?.date && archive.latest) {
        setCurrent(archive.latest);
      } else {
        setCurrent(await api.getDailyPicksByDate(date));
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const generate = async () => {
    setGenerating(true);
    setError('');
    try {
      const p = await api.generateDailyPicks();
      setCurrent(p);
      setSelectedDate(p.date);
      void loadArchive(p.date);
    } catch (e) {
      setError(String(e));
    } finally {
      setGenerating(false);
    }
  };

  const m = current?.market;
  const picks: DailyPickItem[] = current?.picks || [];

  return (
    <div>
      <div className="page-title">每日选股</div>
      <div className="page-desc">每天按大盘情绪主线与 8 条件技术形态选出的股票，按交易日归档并逐只标注入选理由</div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--muted)' }}>归档交易日（{archive?.total ?? 0}）：</span>
            {(archive?.dates || []).slice(0, 12).map((d) => (
              <button key={d.date}
                className={`btn ghost sm${selectedDate === d.date ? ' active' : ''}`}
                style={selectedDate === d.date ? { borderColor: 'var(--accent)', color: 'var(--accent)' } : undefined}
                onClick={() => void selectDate(d.date)}>
                {d.date} <span style={{ opacity: 0.7 }}>({d.count ?? 0})</span>
              </button>
            ))}
            {(archive?.dates || []).length === 0 && !loading && (
              <span style={{ fontSize: 12, color: 'var(--muted)' }}>暂无归档，点击右侧按钮生成今日选股</span>
            )}
          </div>
          <button className="btn" onClick={() => void generate()} disabled={generating || loading}>
            {generating ? '选股计算中（约 2 分钟）…' : '生成今日选股'}
          </button>
        </div>
      </div>

      {error && <div className="empty" style={{ color: 'var(--down)', marginBottom: 14 }}>操作失败：{error}</div>}

      {current && (
        <>
          <div className="card" style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 20, fontWeight: 700, color: '#fff' }}>{current.date} 选股结果</span>
              {m?.regime_label && <span className="pill hold">{m.regime_label}</span>}
              {m?.score != null && <span className="pill hold">大盘 {m.score} 分</span>}
              <span className="pill hold">{current.price_range?.join('–')} 元</span>
              <span className="pill hold">已剔除冷门</span>
            </div>
            <div style={{ marginTop: 10, display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 12, color: 'var(--muted)' }}>
              <span>行情时点：{current.as_of || '—'}</span>
              <span>生成时间：{current.generated_at || '—'}</span>
              <span>入选 {picks.length} 只（情绪主线 {current.method_summary?.smart?.count ?? 0} · 技术形态 {current.method_summary?.tech?.count ?? 0}）</span>
            </div>
            {m?.rule_note && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>选股规则：{m.rule_note}</div>}
            {(m?.themes?.length || 0) > 0 && (
              <div style={{ marginTop: 6, fontSize: 12, color: 'var(--muted)' }}>主线方向：{(m?.themes || []).join(' · ')}</div>
            )}
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>当日入选 <span className="tag">{current.date}</span></h3>
            {picks.length === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--muted)' }}>当日无满足条件的入选股票</div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {picks.map((p, idx) => (
                  <div key={p.code} style={{ borderTop: '1px solid var(--panel2)', paddingTop: 10 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <span className="mono" style={{ fontWeight: 700, fontSize: 15, color: 'var(--accent)' }}>{p.code}</span>
                      <strong style={{ fontSize: 15, color: '#fff' }}>{p.name || '—'}</strong>
                      <span className="mono">{fmt(p.price)}</span>
                      <span className="mono">{pct(p.change)}</span>
                      <span className="pill hold">#{idx + 1}</span>
                      {(p.methods || []).map((method) => (
                        <span key={method} className="pill">{METHOD_LABEL[method] || method}</span>
                      ))}
                      {p.sector && <span style={{ fontSize: 12, color: 'var(--muted)' }}>{p.sector}</span>}
                      {onOpenProfile && (
                        <button className="btn ghost sm" style={{ marginLeft: 'auto' }}
                          onClick={() => onOpenProfile(p.code)}>看档案</button>
                      )}
                    </div>
                    <div style={{ marginTop: 8, display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 12 }}>
                      <span>主力净额：<strong className={p.net_inflow_wan != null && p.net_inflow_wan >= 0 ? 'up' : 'down'}>{fmtMoney(p.net_inflow_wan)}</strong></span>
                      <span>换手率：{p.turnover == null ? '—' : `${fmt(p.turnover)}%`}</span>
                      <span>量比：{fmt(p.volume_ratio)}</span>
                      <span>流通市值：{fmtMoney(p.float_mv)}</span>
                      {p.matched_summary && <span>形态命中：{p.matched_summary}</span>}
                    </div>
                    {(p.reasons || []).length > 0 && (
                      <div style={{ marginTop: 6, fontSize: 12, color: 'var(--muted)' }}>
                        入选理由：{p.reasons?.join('；')}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card" style={{ marginBottom: 14 }}>
            <h3>选股口径与候选统计</h3>
            <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap', fontSize: 12, color: 'var(--muted)' }}>
              <span>大盘情绪智能选股：命中 {current.method_summary?.smart?.count ?? 0} 只 / 候选 {current.method_summary?.smart?.candidate_total ?? 0} 只</span>
              <span>8 条件技术形态：硬门槛 {current.method_summary?.tech?.hard_match_total ?? 0} 只 / 形态交集 {current.method_summary?.tech?.shape_match_total ?? 0} 只 / 严格全中 {current.method_summary?.tech?.strict_all_match_total ?? 0} 只</span>
            </div>
            {(current.method_summary?.tech?.notes || []).length > 0 && (
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>
                {current.method_summary?.tech?.notes?.map((n, i) => <div key={i}>· {n}</div>)}
              </div>
            )}
            <div style={{ marginTop: 10, fontSize: 11, color: 'var(--muted)' }}>
              数据来源：{(current.sources || []).join(' · ')}；{current.disclaimer}
            </div>
          </div>
        </>
      )}
    </div>
  );
};

export default DailyPicksPage;
