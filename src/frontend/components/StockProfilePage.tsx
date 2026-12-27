import React, { useEffect, useState } from 'react';
import { api, StockProfile, StockProfileBrief, StockProfileHistory } from '../api';

const fmt = (v?: number | null, digits = 2): string =>
  v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(digits);

const fmtMoney = (v?: number | null): string => {
  if (v == null) return '—';
  if (Math.abs(v) >= 1e8) return `${(v / 1e8).toFixed(2)} 亿`;
  if (Math.abs(v) >= 1e4) return `${(v / 1e4).toFixed(2)} 万`;
  return Number(v).toFixed(2);
};

const pct = (v?: number | null) =>
  v == null ? '—' : <span className={v >= 0 ? 'up' : 'down'}>{`${v >= 0 ? '+' : ''}${v.toFixed(2)}%`}</span>;

const KV: React.FC<{ items: [string, React.ReactNode][] }> = ({ items }) => (
  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '10px 16px' }}>
    {items.map(([k, v]) => (
      <div key={k} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 13 }}>
        <span style={{ color: 'var(--muted)' }}>{k}</span>
        <span className="mono">{v}</span>
      </div>
    ))}
  </div>
);

const ChipCurve: React.FC<{ prices: number[]; chips: number[]; price: number; avgCost: number }> =
  ({ prices, chips, price, avgCost }) => {
    const W = 640, H = 150, padL = 12, padR = 12, padT = 16, padB = 22;
    const lo = prices[0], hi = prices[prices.length - 1];
    const n = prices.length;
    const maxChip = Math.max(...chips, 1e-9);
    const xs = (i: number) => padL + (i / Math.max(n - 1, 1)) * (W - padL - padR);
    const ys = (c: number) => padT + (1 - c / maxChip) * (H - padT - padB);
    const xOf = (p: number) => padL + ((p - lo) / (hi - lo || 1)) * (W - padL - padR);
    const line = prices.map((_p, i) => `${i === 0 ? 'M' : 'L'}${xs(i).toFixed(1)},${ys(chips[i]).toFixed(1)}`).join(' ');
    const area = `${line} L${xs(n - 1).toFixed(1)},${(H - padB).toFixed(1)} L${xs(0).toFixed(1)},${(H - padB).toFixed(1)} Z`;
    return (
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ maxWidth: 680, margin: '10px 0' }}>
        <path d={area} fill="rgba(56,150,255,0.14)" />
        <path d={line} fill="none" stroke="#3896ff" strokeWidth="1.6" />
        <line x1={xOf(price)} y1={padT} x2={xOf(price)} y2={H - padB} stroke="#ff6b6b" strokeWidth="1" strokeDasharray="3,3" />
        <text x={xOf(price)} y={padT - 4} fill="#ff6b6b" fontSize="10" textAnchor="middle">现价 {price.toFixed(2)}</text>
        <line x1={xOf(avgCost)} y1={padT} x2={xOf(avgCost)} y2={H - padB} stroke="#ffa940" strokeWidth="1" strokeDasharray="2,2" />
        <text x={xOf(avgCost)} y={H - padB + 14} fill="#ffa940" fontSize="10" textAnchor="middle">成本 {avgCost.toFixed(2)}</text>
      </svg>
    );
  };

interface Props {
  initialCode?: string;
}

const StockProfilePage: React.FC<Props> = ({ initialCode }) => {
  const [code, setCode] = useState(initialCode || '603809');
  const [profile, setProfile] = useState<StockProfile | null>(null);
  const [history, setHistory] = useState<StockProfileHistory | null>(null);
  const [profiles, setProfiles] = useState<StockProfileBrief[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [analysis, setAnalysis] = useState<string | null>(null);
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [chipCurve, setChipCurve] = useState<{ prices: number[]; chips: number[]; price: number; avgCost: number } | null>(null);

  const refreshList = async () => {
    try {
      const r = await api.listStockProfiles();
      setProfiles(r.profiles);
    } catch {
      // 列表失败不阻塞主查询
    }
  };

  useEffect(() => { void refreshList(); }, []);

  const load = async (cached = false) => {
    if (!/^\d{6}$/.test(code.trim())) {
      setError('请输入 6 位股票代码');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const [p, h] = await Promise.all([
        api.getStockProfile(code.trim(), cached),
        api.getStockProfileHistory(code.trim()).catch(() => null),
      ]);
      setProfile(p);
      setHistory(h);
      void refreshList();
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const loadHistoryOnly = async (c: string) => {
    setCode(c);
    setProfile(null);
    setHistory(null);
    setAnalysis(null);
    setError('');
    const [p, h] = await Promise.all([
      api.getStockProfile(c, true).catch(() => null),
      api.getStockProfileHistory(c).catch(() => null),
    ]);
    setProfile(p);
    setHistory(h);
  };

  const loadAnalysis = async () => {
    if (!/^\d{6}$/.test(code.trim())) {
      setError('请输入 6 位股票代码');
      return;
    }
    setAnalysisLoading(true);
    setError('');
    try {
      const r = await api.getStockAnalysis(code.trim());
      setAnalysis(r.report);
      if (r.chip?.available && r.chip.prices?.length) {
        setChipCurve({ prices: r.chip.prices, chips: r.chip.chips, price: r.chip.price, avgCost: r.chip.avg_cost });
      } else {
        setChipCurve(null);
      }
    } catch (e) {
      setError(`综合分析失败：${String(e)}`);
    } finally {
      setAnalysisLoading(false);
    }
  };

  useEffect(() => {
    if (initialCode && /^\d{6}$/.test(initialCode)) void loadHistoryOnly(initialCode);
  }, [initialCode]);

  const q = profile?.quote;
  const v = profile?.valuation;
  const f = profile?.financials;
  const t = profile?.technical;
  const e = profile?.events;
  const m = profile?.meta;

  return (
    <div>
      <div className="page-title">个股档案</div>
      <div className="page-desc">通达信实时行情 / 估值 / 财务 / K线 + 本地利好与行业缓存 + 历史资金画像 / 股性档案，逐项标注来源与时点</div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div className="field" style={{ minWidth: 180 }}>
            <label>股票代码（6 位）</label>
            <input value={code} onChange={(ev) => setCode(ev.target.value)}
              onKeyDown={(ev) => { if (ev.key === 'Enter') void load(); }} placeholder="如 603809" />
          </div>
          <button className="btn" onClick={() => void load(false)} disabled={loading}>
            {loading ? '建档中…' : '建立 / 更新档案'}
          </button>
          <button className="btn ghost" onClick={() => void load(true)} disabled={loading}>读本地缓存</button>
          <button className="btn" onClick={() => void loadAnalysis()} disabled={analysisLoading}>
            {analysisLoading ? '分析中…' : '综合分析'}
          </button>
          <span style={{ opacity: 0.6, fontSize: 12 }}>数据源：通达信 2026-12-24 收盘口径 + 本地利好报告</span>
        </div>
        {profiles.length > 0 && (
          <div style={{ marginTop: 12, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span style={{ fontSize: 12, color: 'var(--muted)' }}>已建档（{profiles.length}）：</span>
            {profiles.slice(0, 12).map((p) => (
              <button key={p.code} className="btn ghost sm" onClick={() => void loadHistoryOnly(p.code)}>
                {p.code} {p.name || ''}
              </button>
            ))}
          </div>
        )}
      </div>

      {error && <div className="empty" style={{ color: 'var(--down)', marginBottom: 14 }}>建档失败：{error}</div>}

      {analysis && (
        <div className="card" style={{ marginBottom: 14 }}>
          <h3>综合分析报告</h3>
          {chipCurve && <ChipCurve {...chipCurve} />}
          <pre style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'var(--mono), monospace',
                        fontSize: 12.5, lineHeight: 1.7, color: 'var(--text)', margin: 0 }}>{analysis}</pre>
        </div>
      )}

      {history && (
        <div className="grid c2" style={{ marginBottom: 14 }}>
          <div className="card">
            <h3>历史资金画像 <span className="tag">截至 {history.capital?.as_of || '—'}</span></h3>
            {!history.capital?.summary ? (
              <div style={{ fontSize: 12, color: 'var(--muted)' }}>历史资金画像库无该代码汇总记录</div>
            ) : (
              <>
                <KV items={[
                  ['统计天数', fmt(Number(history.capital.summary.days), 0)],
                  ['连续主力净流入天数', fmt(Number(history.capital.summary.consecutive_inflow_days), 0)],
                  ['5 日主力净额（万）', fmtMoney(Number(history.capital.summary.main_net_5d_wan))],
                  ['10 日资金流（万）', fmtMoney(Number(history.capital.summary.flow_10d_yuan))],
                  ['15 日资金流（万）', fmtMoney(Number(history.capital.summary.flow_15d_yuan))],
                  ['超大单 5 日净额（万）', fmtMoney(Number(history.capital.summary.elg_net_5d_wan))],
                  ['大单 5 日净额（万）', fmtMoney(Number(history.capital.summary.lg_net_5d_wan))],
                  ['最新主力净额（万）', fmtMoney(Number(history.capital.summary.latest_n001_yuan))],
                ]} />
                <div style={{ marginTop: 10, fontSize: 11, color: 'var(--muted)' }}>
                  来源：{history.sources?.[0] || 'data/legacy/stock_profile.db'}；金额原始单位为元，已换算为万元
                </div>
              </>
            )}
          </div>
          <div className="card">
            <h3>历史股性档案 <span className="tag">快照 {history.character?.as_of || '—'}</span></h3>
            {!history.character?.available ? (
              <div style={{ fontSize: 12, color: 'var(--muted)' }}>历史股性库无该代码记录</div>
            ) : (
              <>
                {Object.entries(history.character.windows || {}).map(([w, win]) => (
                  <div key={w} style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 12, marginBottom: 4 }}>
                      <strong>{w} 窗口</strong> · 首板样本 {win.first_board_n ?? 0}
                      {!win.sufficient && <span style={{ color: 'var(--muted)' }}>（样本不足，胜率留空）</span>}
                    </div>
                    <KV items={win.analysis ? [
                      ['首板次日胜率', win.analysis.first_board_next_win_rate == null ? '—' : `${fmt(Number(win.analysis.first_board_next_win_rate))}%`],
                      ['首板次日溢价', win.analysis.first_board_next_avg_premium == null ? '—' : `${fmt(Number(win.analysis.first_board_next_avg_premium))}%`],
                      ['炸板率', win.analysis.limit_up_then_break_rate == null ? '—' : `${fmt(Number(win.analysis.limit_up_then_break_rate))}%`],
                      ['最高连板', fmt(Number(win.analysis.max_consecutive_boards), 0)],
                      ['晋级率', win.analysis.promotion_rate == null ? '—' : `${fmt(Number(win.analysis.promotion_rate))}%`],
                      ['日均成交额（万）', fmtMoney(Number(win.analysis.avg_amount_wan))],
                    ] : []} />
                  </div>
                ))}
                <div style={{ fontSize: 11, color: 'var(--muted)' }}>
                  来源：data/legacy/stock_character.db；样本不足不推算 0 胜率
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {history && (history.events?.length || 0) > 0 && (
        <div className="card" style={{ marginBottom: 14 }}>
          <h3>历史涨停 / 生命周期事件 <span className="tag">archive.db</span></h3>
          {(history.events || []).map((ev, idx) => (
            <div key={idx} style={{ fontSize: 12, borderTop: '1px solid var(--panel2)', paddingTop: 6, marginTop: 6 }}>
              <span className="mono">{String(ev.enter_date || '—')}</span>{' '}
              <span className="pill hold">{String(ev.enter_kind || '事件')}</span>{' '}
              连板 {String(ev.limit_count ?? '—')} · 状态 {String(ev.status || '—')} · 结束 {String(ev.finished_date || '—')}
            </div>
          ))}
        </div>
      )}

      {profile && (
        <>
          <div className="card" style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 24, fontWeight: 700, color: '#fff' }}>{profile.name || '未知名称'}</span>
              <span className="mono" style={{ fontSize: 16, color: 'var(--accent)' }}>{profile.code}</span>
              {profile.segment && <span className="pill hold">{profile.segment}</span>}
              {profile.exchange && <span className="pill hold">{profile.exchange}</span>}
              {profile.industry && <span className="pill hold">{profile.industry}</span>}
              {profile.cold_excluded && <span className="pill sell">冷门排除</span>}
            </div>
            <div style={{ marginTop: 10, display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 12, color: 'var(--muted)' }}>
              <span>上市日期：{m?.listed_date || '—'}</span>
              <span>融资融券：{m?.margin_trading ? '是' : '否'}</span>
              <span>沪股通/深股通：{m?.stock_connect ? '是' : '否'}</span>
              <span>行情日期：{q?.as_of || '—'} {q?.time || ''}</span>
              <span>建档时间：{profile.generated_at || '—'}</span>
            </div>
            {profile.warnings && profile.warnings.length > 0 && (
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--down)' }}>提示：{profile.warnings.join('；')}</div>
            )}
          </div>

          <div className="grid c2" style={{ marginBottom: 14 }}>
            <div className="card">
              <h3>行情快照 <span className="tag">{q?.as_of || '—'}</span></h3>
              <KV items={[
                ['现价', fmt(q?.price)],
                ['涨跌幅', pct(q?.change_pct)],
                ['昨收 / 今开', `${fmt(q?.prev_close)} / ${fmt(q?.open)}`],
                ['最高 / 最低', `${fmt(q?.high)} / ${fmt(q?.low)}`],
                ['成交量（手）', fmt(q?.volume_lots, 0)],
                ['成交额', fmtMoney(q?.amount_yuan)],
                ['换手率', q?.turnover_rate == null ? '—' : `${fmt(q?.turnover_rate)}%`],
                ['量比', fmt(q?.volume_ratio)],
                ['涨停 / 跌停', `${fmt(q?.limit_up)} / ${fmt(q?.limit_down)}`],
                ['均价', fmt(q?.avg_price)],
              ]} />
            </div>
            <div className="card">
              <h3>估值与市值 <span className="tag">通达信 ExtInfo</span></h3>
              <KV items={[
                ['市盈率 PE', fmt(v?.pe)],
                ['市净率 PB', fmt(v?.pb)],
                ['股息率', v?.dividend_yield == null ? '—' : `${fmt(v?.dividend_yield)}%`],
                ['每股收益 / 每股净资产', `${fmt(v?.eps)} / ${fmt(v?.bvps)}`],
                ['总市值', fmtMoney(v?.total_mv)],
                ['流通市值', fmtMoney(v?.circ_mv)],
                ['自由流通市值', fmtMoney(v?.free_float_mv)],
                ['总股本 / 流通股本（万股）', `${fmt(v?.total_shares_wan, 1)} / ${fmt(v?.float_shares_wan, 1)}`],
              ]} />
            </div>
          </div>

          <div className="grid c2" style={{ marginBottom: 14 }}>
            <div className="card">
              <h3>财务快照 <span className="tag">财报更新 {f?.report_updated || '—'}</span></h3>
              <KV items={[
                ['营业收入', fmtMoney(f?.revenue)],
                ['净利润', fmtMoney(f?.net_profit)],
                ['营业利润', fmtMoney(f?.operating_profit)],
                ['毛利率 / 净利率', `${fmt(f?.gross_margin)}% / ${fmt(f?.net_margin)}%`],
                ['总资产 / 净资产', `${fmtMoney(f?.total_asset)} / ${fmtMoney(f?.net_asset)}`],
                ['资产负债率', f?.debt_ratio == null ? '—' : `${fmt(f?.debt_ratio)}%`],
                ['经营现金流', fmtMoney(f?.operating_cashflow)],
                ['股东人数', fmt(f?.shareholder_count, 0)],
              ]} />
              <div style={{ marginTop: 10, fontSize: 11, color: 'var(--muted)' }}>金额单位：{f?.unit || '万元'}</div>
            </div>
            <div className="card">
              <h3>技术画像 <span className="tag">{t?.as_of || '—'} · {t?.bars || 0} 根日线</span></h3>
              <KV items={[
                ['MA5 / MA10 / MA20', `${fmt(t?.ma?.ma5)} / ${fmt(t?.ma?.ma10)} / ${fmt(t?.ma?.ma20)}`],
                ['MA60', fmt(t?.ma?.ma60)],
                ['均线多头排列', t?.ma_bull == null ? '—' : (t.ma_bull ? '是' : '否')],
                ['近 20 日涨跌', pct(t?.chg_20d)],
                ['近 60 日涨跌', pct(t?.chg_60d)],
                ['60 日区间位置', t?.pos_in_60d == null ? '—' : `${fmt(t?.pos_in_60d, 1)}%`],
                ['60 日高 / 低', `${fmt(t?.high_60d)} / ${fmt(t?.low_60d)}`],
                ['当日量 / 20日均量', fmt(t?.volume_ratio_20d)],
              ]} />
            </div>
          </div>

          <div className="card">
            <h3>利好 / 利空事件 <span className="tag">报告日 {e?.report_date || '—'}</span></h3>
            <div style={{ display: 'flex', gap: 20, marginBottom: 10, fontSize: 13 }}>
              <span>利好 <strong className="up">{e?.positive_count ?? 0}</strong> 条</span>
              <span>利空 <strong className="down">{e?.negative_count ?? 0}</strong> 条</span>
              <span>最高利好级别：{e?.max_level ? `L${e.max_level}` : '—'}</span>
            </div>
            {[...(e?.positives || []), ...(e?.negatives || [])].length === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--muted)' }}>最新个股利好报告中无该代码条目</div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {[...(e?.positives || []), ...(e?.negatives || [])].map((item, idx) => (
                  <div key={idx} style={{ fontSize: 12, borderTop: '1px solid var(--panel2)', paddingTop: 8 }}>
                    <span className="pill hold">{String(item.level_label || item.neg_level_label || '事件')}</span>{' '}
                    <span style={{ color: 'var(--muted)' }}>{String(item.category || '')}</span>{' '}
                    {String(item.summary || item.title || '')}
                    {item.source ? <span style={{ color: 'var(--muted)' }}> · {String(item.source)}</span> : null}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{ marginTop: 12, fontSize: 11, color: 'var(--muted)' }}>
            数据来源：{(profile.sources || []).join(' · ')}；行情时点 {q?.as_of || '—'}，财报更新 {f?.report_updated || '—'}，
            利好报告 {e?.report_date || '—'}。档案已保存至 var/stock_profiles/{profile.code}.json。
          </div>
        </>
      )}
    </div>
  );
};

export default StockProfilePage;
