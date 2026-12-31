# -*- coding: utf-8 -*-
"""
LocModel 短线活股基础池 —— 每日尾盘选股池引擎
================================================================
用户指定规则（2026-12-28）：
  R1 价格区间：4 ~ 15 元（入池按事件日收盘价；尾盘候选按实时价复核）
  R2 入池标准：
     a) 近 30 个自然日内曾经涨停封板 → 入池
     b) 当日涨停炸板（冲板/封板失败/烂板未封住）→ 符合价格条件直接入池
  R3 固定排除：300/301/688/920/北交所、ST/*ST/退市风险、银行、证券；
     基本面暴雷/大额减持/立案调查 → 人工黑名单 pool/blocklist.json（无自动数据源，诚实声明）
  R4 维护：滚动 30 日无涨停/炸板记录自动移出；当日新增当日入池；每票自动生成档案
  R5 尾盘选股只允许在池内筛选，不跑池外
  R6 双轨打分：【成功涨停】/【炸板试盘】权重不同；炸板票重点看承接，不当强势涨停

数据源（均已实测可用）：
  Tushare Pro（token: G:\\Daily Stock Analysis\\.env → TUSHARE_TOKEN）
    daily + stk_limit  → 涨停/炸板判定（close>=up_limit 封死；high触板但close<up_limit 炸板）
    stock_basic        → 名称/行业/排除清单
    top_list           → 龙虎榜（主力资金代理：净买额 + 上榜解释）
    trade_cal          → 交易日序列
  本地 qlong 系统：
    var\\hot_mainline\\hot_mainline_*.json → 主线强度/评级/个股归属/金主线数
    TDXClient.quotes()  → 尾盘实时价复核
    TDXClient.minute()  → 当日炸板承接度（触板后修复度）

用法：
  python LocModel\\live_pool.py update       # 重建/维护池（幂等；收盘后跑）
  python LocModel\\live_pool.py candidates   # 生成尾盘候选清单（实时价复核+承接分析）
  python LocModel\\live_pool.py status       # 池概况
"""
import io
import json
import os
import re
import sys
import time
import datetime as dt
from pathlib import Path

import requests

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
os.chdir(r'G:\qlong-xzh')  # TDXClient 依赖 .env 的相对路径

BASE = Path(__file__).resolve().parent  # LocModel
POOL_DIR = BASE / 'pool'
PROFILE_DIR = POOL_DIR / 'profiles'
ARCHIVE_DIR = POOL_DIR / 'archive'
POOL_FILE = POOL_DIR / 'pool.json'
BLOCK_FILE = POOL_DIR / 'blocklist.json'
SNAP_DIR = Path(r'G:\qlong-xzh\var\hot_mainline')
ENV_TOKEN = Path(r'G:\Daily Stock Analysis\.env')

TUSHARE_URL = 'http://api.tushare.pro'
PRICE_MIN, PRICE_MAX = 4.0, 15.0
LOOKBACK_DAYS = 30
EXCL_PREFIX = ('300', '301', '688', '689', '920', '43', '83', '87')  # 创业板/科创板/北交所
EXCL_INDUSTRIES = ('银行', '证券')
GOLD_LINE = 70          # 金主线强度阈值（与 qlong 看板口径一致）
TOL = 0.005             # 涨停价判定容差（分）
LIVE_PRICE_BAND = (3.2, 17.0)   # 池内价格在此带的票做实时价复核（省配额）
LIVE_PRICE_CAP = 80


# --------------------------------------------------------------- Tushare
_TOKEN = None


def _token() -> str:
    global _TOKEN
    if _TOKEN is None:
        text = ENV_TOKEN.read_text(encoding='utf-8')
        m = re.search(r'^TUSHARE_TOKEN=(\S+)', text, re.M)
        if not m:
            raise RuntimeError('未在 G:\\Daily Stock Analysis\\.env 中找到 TUSHARE_TOKEN')
        _TOKEN = m.group(1).strip()
    return _TOKEN


def _call(api: str, params: dict, retries: int = 2):
    body = {'api_name': api, 'token': _token(), 'params': params, 'fields': ''}
    last = None
    for _ in range(retries + 1):
        try:
            r = requests.post(TUSHARE_URL, json=body, timeout=25)
            j = r.json()
            if j.get('code') == 0:
                fields = j['data']['fields']
                return [dict(zip(fields, row)) for row in j['data']['items']]
            last = j.get('msg')
        except Exception as e:  # noqa: BLE001
            last = str(e)
        time.sleep(1.0)
    print(f'  [warn] tushare {api} 失败: {last}')
    return []


def _first(row: dict, names):
    for n in names:
        v = row.get(n)
        if v is not None and str(v) not in ('', 'None'):
            try:
                return float(v)
            except (TypeError, ValueError):
                return v
    return None


def _mk_event(code, d, typ, r, ul):
    return {'code': code, 'date': d, 'type': typ,
            'open': float(r['open']), 'high': float(r['high']),
            'low': float(r['low']), 'close': float(r['close']),
            'pct_chg': round(float(r.get('pct_chg') or 0), 2),
            'amount_wan': round(float(r.get('amount') or 0) / 10.0, 1),  # 千元→万元
            'up_limit': round(ul, 2)}


def fetch_all(end_date: str):
    """拉取回看窗口内全部涨停/炸板事件 + 最新收盘价 + 龙虎榜。返回 (events, latest_close, lhb, td_dates, coverage)"""
    end = dt.datetime.strptime(end_date, '%Y%m%d').date()
    start = (end - dt.timedelta(days=LOOKBACK_DAYS)).strftime('%Y%m%d')
    cal = _call('trade_cal', {'exchange': 'SSE', 'start_date': start,
                              'end_date': end_date, 'is_open': '1'})
    td_dates = sorted(str(r['cal_date']) for r in cal)
    events, latest_close, lhb = [], {}, {}
    ok = 0
    for d in td_dates:
        rows = _call('daily', {'trade_date': d})
        if not rows:
            continue
        ok += 1
        for r in rows:
            latest_close[str(r['ts_code'])[:6]] = float(r['close'])
        lim = _call('stk_limit', {'trade_date': d})
        ul_map = {str(r['ts_code'])[:6]: float(r['up_limit'])
                  for r in lim if r.get('up_limit') is not None}
        for r in rows:
            code = str(r['ts_code'])[:6]
            ul = ul_map.get(code)
            if ul is None:
                continue
            if float(r['close']) >= ul - TOL:
                events.append(_mk_event(code, d, '涨停', r, ul))
            elif float(r['high']) >= ul - TOL:
                events.append(_mk_event(code, d, '炸板', r, ul))
        tl = _call('top_list', {'trade_date': d})
        for r in tl:
            code = str(r['ts_code'])[:6]
            net = _first(r, ('net_buy', 'net_amount'))
            lhb.setdefault(code, []).append({
                'date': d,
                'net': round(net, 1) if net is not None else None,
                'explain': str(_first(r, ('explain', 'reason')) or '')[:100],
            })
        time.sleep(0.15)
    return events, latest_close, lhb, td_dates, (len(td_dates), ok)


# --------------------------------------------------------------- 排除清单
def load_info():
    rows = _call('stock_basic', {'exchange': '', 'list_status': 'L',
                                 'fields': 'ts_code,symbol,name,industry'})
    return {str(r['ts_code'])[:6]: {'name': str(r.get('name') or ''),
                                    'industry': str(r.get('industry') or '')}
            for r in rows}


def load_blocklist():
    POOL_DIR.mkdir(parents=True, exist_ok=True)
    if not BLOCK_FILE.exists():
        BLOCK_FILE.write_text(json.dumps(
            {'_note': '人工黑名单：基本面暴雷/大额减持/立案调查等，填6位代码', 'codes': []},
            ensure_ascii=False, indent=1), encoding='utf-8')
        return set()
    try:
        return set(json.loads(BLOCK_FILE.read_text(encoding='utf-8')).get('codes', []))
    except Exception:  # noqa: BLE001
        return set()


def exclude_reason(code, info, blocklist):
    if code in blocklist:
        return '人工黑名单'
    if code.startswith(EXCL_PREFIX):
        return '创业板/科创板/北交所'
    it = info.get(code)
    if it is None:
        return '不在当前A股列表'
    name, ind = it['name'], it['industry']
    if 'ST' in name.upper():
        return 'ST/*ST'
    if '退' in name:
        return '退市风险'
    for k in EXCL_INDUSTRIES:
        if k in ind:
            return f'{ind}板块剔除'
    return None


# --------------------------------------------------------------- 主线快照
def load_snap():
    files = sorted(SNAP_DIR.glob('hot_mainline_*.json'))
    if not files:
        return {}
    try:
        d = json.loads(files[-1].read_text(encoding='utf-8'))
    except Exception:  # noqa: BLE001
        return {}
    plates = (d.get('xu_plates') or []) + (d.get('em_plates') or [])
    gold = sum(1 for p in plates if isinstance(p, dict)
               and float(p.get('strength') or 0) >= GOLD_LINE)
    mc = d.get('mainline_count')
    if isinstance(mc, int):
        gold = max(gold, mc)
    return {'file': files[-1].name, 'date': d.get('date', ''),
            'mainline_of': d.get('stock_mainline') or {}, 'gold': gold,
            'gaps': d.get('data_gaps') or []}


# --------------------------------------------------------------- 建池
def count_lianban(limit_dates, td_dates):
    if not limit_dates:
        return 0
    s = set(limit_dates)
    n, i = 0, len(td_dates) - 1
    while i >= 0 and td_dates[i] not in s:
        i -= 1
    while i >= 0 and td_dates[i] in s:
        n += 1
        i -= 1
    return n


def build_pool(events, latest_close, lhb, info, snap, td_dates, blocklist):
    old = {}
    if POOL_FILE.exists():
        try:
            old = json.loads(POOL_FILE.read_text(encoding='utf-8')).get('stocks', {})
        except Exception:  # noqa: BLE001
            old = {}
    pool = {}
    for ev in sorted(events, key=lambda e: (e['date'], e['code'])):
        code = ev['code']
        if exclude_reason(code, info, blocklist):
            continue
        if not (PRICE_MIN <= ev['close'] <= PRICE_MAX):
            continue  # R1：入池按事件日收盘价
        p = pool.get(code)
        if p is None:
            o = old.get(code, {})
            p = {'code': code,
                 'name': info.get(code, {}).get('name') or o.get('name', ''),
                 'first_pool_date': (o.get('first_pool_date') or ev['date']),
                 'limit_dates': [], 'zha_dates': [], 'events': [],
                 'last_event_date': '', 'last_type': ''}
            pool[code] = p
        p['events'].append(ev)
        key = 'limit_dates' if ev['type'] == '涨停' else 'zha_dates'
        if ev['date'] not in p[key]:
            p[key].append(ev['date'])
        if ev['date'] > p['last_event_date']:
            p['last_event_date'] = ev['date']
            p['last_type'] = ev['type']
    for code, p in pool.items():
        if code not in old or not old[code].get('first_pool_date'):
            p['first_pool_date'] = p['events'][0]['date']
        p['lianban'] = count_lianban(p['limit_dates'], td_dates)
        zt, zb = bool(p['limit_dates']), bool(p['zha_dates'])
        p['type_label'] = ('成功涨停' if zt and not zb else
                           '炸板试盘' if zb and not zt else '涨停+炸板')
        p['sector'] = info.get(code, {}).get('industry', '')
        ml = snap.get('mainline_of', {}).get(code) or {}
        p['mainline'] = ({'boards': ml.get('boards', []),
                          'best_strength': ml.get('best_strength'),
                          'best_rating': ml.get('best_rating', ''),
                          'mainline': bool(ml.get('mainline'))} if ml else None)
        lhb_list = lhb.get(code) or []
        p['lhb'] = lhb_list[-1] if lhb_list else None
        p['limit_reason'] = (p['lhb'] or {}).get('explain') or ''
        p['main_fund'] = None  # 盘中主力净额数据源待接入（见 README）
        p['price_latest'] = latest_close.get(code, p['events'][-1]['close'])
    return pool


def write_profiles(pool):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    for code, p in pool.items():
        prof = {'code': code, 'name': p['name'],
                '首次入池日期': p['first_pool_date'],
                '涨停日期': p['limit_dates'],
                '炸板日期': p['zha_dates'],
                '涨停原因': p['limit_reason'] or '数据源不可用(选股宝离线)，龙虎榜解释仅当日报',
                '主力资金': p['main_fund'],
                '主力资金说明': 'TDX F10接口已下线；以龙虎榜净买额代理，见 lhb 字段',
                '龙虎榜': p['lhb'],
                '板块': p['sector'],
                '主线归属': p['mainline'],
                '类型': p['type_label'],
                '连板数': p['lianban'],
                '最新价': p['price_latest'],
                '事件明细': p['events']}
        (PROFILE_DIR / f'{code}.json').write_text(
            json.dumps(prof, ensure_ascii=False, indent=1), encoding='utf-8')
    seen = set(pool)
    for f in PROFILE_DIR.glob('*.json'):  # R4：出池档案归档
        if f.stem not in seen:
            f.rename(ARCHIVE_DIR / f.name)


def cmd_update():
    today = dt.date.today().strftime('%Y%m%d')
    print(f'== 活股池更新（截至 {today}，回看 {LOOKBACK_DAYS} 自然日） ==')
    t0 = time.time()
    events, latest_close, lhb, td_dates, cov = fetch_all(today)
    info = load_info()
    snap = load_snap()
    pool = build_pool(events, latest_close, lhb, info, snap, td_dates, load_blocklist())
    write_profiles(pool)
    stats = {'总数': len(pool)}
    for p in pool.values():
        stats[p['type_label']] = stats.get(p['type_label'], 0) + 1
    out = {'updated': today, 'window_days': LOOKBACK_DAYS,
           'td_dates': td_dates,
           'coverage': {'dates': cov[0], 'ok': cov[1]},
           'snap_file': snap.get('file', ''), 'gold_mainline': snap.get('gold'),
           'stats': stats, 'stocks': pool}
    POOL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = POOL_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(POOL_FILE)
    print(f'交易日 {cov[1]}/{cov[0]} 成功 | 涨停/炸板事件 {len(events)} 起 | 池 {len(pool)} 只')
    print(f'类型分布: {stats}')
    print(f'主线快照: {snap.get("file", "无")} 金主线 {snap.get("gold")} 个')
    print(f'耗时 {time.time() - t0:.0f}s → {POOL_FILE}')


# --------------------------------------------------------------- TDX 实时价 / 分钟承接
def _tdx():
    sys.path.insert(0, r'G:\qlong-xzh\src\data')
    from tdx_client import TDXClient
    return TDXClient()


def live_prices(codes):
    out = {}
    try:
        cli = _tdx()
    except Exception as e:  # noqa: BLE001
        print(f'  [warn] TDXClient 不可用，用池内价格: {e}')
        return out
    for i, code in enumerate(codes):
        try:
            r = cli.quotes(code) or {}
            now = float((r.get('HQInfo') or {}).get('Now') or 0)
            if now > 0:
                out[code] = now
        except Exception:  # noqa: BLE001
            pass
        if i % 20 == 19:
            time.sleep(0.3)
    return out


def minute_chengjie(pool, td_dates):
    """当日炸板票的分钟级承接修复度 = (收盘-触板后最低)/(涨停价-触板后最低)"""
    today = td_dates[-1] if td_dates else ''
    targets = [p for p in pool.values()
               if p['zha_dates'] and p['zha_dates'][-1] == today
               and PRICE_MIN <= (p.get('price_latest') or 0) <= PRICE_MAX]
    out = {}
    if not targets:
        return out
    try:
        cli = _tdx()
    except Exception as e:  # noqa: BLE001
        print(f'  [warn] 分钟承接数据不可用: {e}')
        return out
    for p in targets[:12]:
        code = p['code']
        ul = None
        for ev in reversed(p['events']):
            if ev['date'] == today and ev['type'] == '炸板':
                ul = ev.get('up_limit')
                break
        if not ul:
            continue
        try:
            df = cli.minute(code)
            if df is None or df.empty:
                continue
            touched = df[df['high'] >= ul - TOL]
            if touched.empty:
                continue
            after = df.loc[touched.index[0]:]
            low_a = float(after['low'].min())
            close = float(df['close'].iloc[-1])
            rec = (close - low_a) / max(ul - low_a, 0.01)
            out[code] = round(max(0.0, min(1.0, rec)), 2)
        except Exception as e:  # noqa: BLE001
            print(f'  [warn] {code} 分钟数据失败: {e}')
        time.sleep(0.15)
    return out


# --------------------------------------------------------------- 打分（R6 双轨）
def score_stock(p, snap, td_dates, cz_map):
    s, reasons, risks = 0, [], []
    today = td_dates[-1] if td_dates else ''
    label = p['type_label']

    if label in ('成功涨停', '涨停+炸板'):
        s += 40
        reasons.append('近期成功涨停封板(+40)')
        last_zt = max(p['limit_dates'])
        dd = (dt.datetime.strptime(today, '%Y%m%d')
              - dt.datetime.strptime(last_zt, '%Y%m%d')).days
        if dd <= 3:
            s += 20
            reasons.append(f'{dd}日内涨停，动能新鲜(+20)')
        elif dd <= 5:
            s += 12
            reasons.append(f'{dd}日内涨停(+12)')
        elif dd <= 10:
            s += 6
            reasons.append(f'{dd}日内涨停(+6)')
        else:
            risks.append(f'涨停距今{dd}天，动能衰减')
        if p['lianban'] == 2:
            s += 12
            reasons.append('二板动能(+12)')
        elif p['lianban'] >= 3:
            s += 6
            reasons.append(f"{p['lianban']}连板(+6)")
            risks.append(f"{p['lianban']}连板高位，隔日大幅波动风险")
    else:
        s += 20
        reasons.append('炸板试盘票，基础分低于成功涨停(+20)')
        cz = cz_map.get(p['code'])
        if cz is not None:
            if cz >= 0.6:
                s += 20
                reasons.append(f'炸板后承接强（修复度{cz:.0%}）(+20)')
            elif cz >= 0.3:
                s += 10
                reasons.append(f'承接中等（修复度{cz:.0%}）(+10)')
            else:
                risks.append(f'炸板后承接弱（修复度{cz:.0%}），警惕续跌')
        else:
            ev = next((e for e in reversed(p['events']) if e['type'] == '炸板'), None)
            if ev and ev['high'] > ev['low']:
                pos = (ev['close'] - ev['low']) / (ev['high'] - ev['low'])
                if pos >= 0.6:
                    s += 12
                    reasons.append(f'炸板日收在上半区(位置{pos:.0%})，承接尚可(+12)')
                elif pos >= 0.35:
                    s += 6
                    reasons.append(f'炸板日收在中部(位置{pos:.0%})(+6)')
                else:
                    risks.append(f'炸板日收在低位(位置{pos:.0%})，承接差')
        risks.append('炸板票需次日竞价确认，不追高')

    ml = p.get('mainline') or {}
    strength = float(ml.get('best_strength') or 0)
    boards = '/'.join(ml.get('boards') or [])
    if ml and (ml.get('mainline') or strength >= GOLD_LINE):
        s += 25
        reasons.append(f'金主线板块[{boards}] 强度{strength:.0f}(+25)')
    elif strength >= 40:
        s += 12
        reasons.append(f'强势板块[{boards}] {strength:.0f}分(+12)')
    else:
        risks.append('无主线归属或主线强度低')

    px = p.get('price_latest') or 0
    if 4 <= px <= 10:
        s += 8
        reasons.append(f'{px}元处4~10甜区(+8)')
    elif px > 13:
        risks.append(f'{px}元接近区间上沿，空间受限')

    if p.get('lhb'):
        s += 5
        reasons.append('近期登龙虎榜(+5)')

    risks.append('盘中主力净额数据源待接入（当前以龙虎榜/量能代理）')
    if not snap.get('gold'):
        risks.append('全市场今日无金主线，情绪弱，建议低仓位')
    return s, reasons, risks


# --------------------------------------------------------------- 尾盘候选
def cmd_candidates():
    if not POOL_FILE.exists():
        print('池不存在，请先运行: python LocModel\\live_pool.py update')
        return
    data = json.loads(POOL_FILE.read_text(encoding='utf-8'))
    pool = data['stocks']
    td_dates = data.get('td_dates') or []
    snap = load_snap()

    near = [c for c, p in pool.items()
            if LIVE_PRICE_BAND[0] <= (p.get('price_latest') or 0) <= LIVE_PRICE_BAND[1]]
    near.sort(key=lambda c: pool[c]['last_event_date'], reverse=True)
    live = live_prices(near[:LIVE_PRICE_CAP])
    for code, px in live.items():
        pool[code]['price_snapshot'] = pool[code].get('price_latest')
        pool[code]['price_latest'] = px

    cz_map = minute_chengjie(pool, td_dates)

    cands = []
    for p in pool.values():
        px = p.get('price_latest') or 0
        if not (PRICE_MIN <= px <= PRICE_MAX):  # R1 复核
            continue
        s, reasons, risks = score_stock(p, snap, td_dates, cz_map)
        cands.append({'code': p['code'], 'name': p['name'], 'type': p['type_label'],
                      'price': round(px, 2), 'score': s, 'lianban': p['lianban'],
                      'sector': p['sector'],
                      'mainline': (p.get('mainline') or {}).get('boards'),
                      'limit_dates': p['limit_dates'][-3:],
                      'zha_dates': p['zha_dates'][-3:],
                      'reasons': reasons, 'risks': risks})
    cands.sort(key=lambda x: -x['score'])

    day = dt.date.today()
    stamp = day.strftime('%Y%m%d')
    stats = data.get('stats', {})
    lines = [f'# 尾盘候选清单 {day}（仅短线活股基础池）', '']
    lines.append(f"池规模: {stats.get('总数', len(pool))} 只 ｜ 成功涨停 {stats.get('成功涨停', 0)}"
                 f" / 炸板试盘 {stats.get('炸板试盘', 0)} / 涨停+炸板 {stats.get('涨停+炸板', 0)}")
    lines.append(f"实时价更新 {len(live)} 只 ｜ 承接分析 {len(cz_map)} 只 ｜"
                 f" 主线快照: {snap.get('file', '无')}（金主线 {snap.get('gold')} 个）")
    lines.append(f"合格候选（4~15元）: {len(cands)} 只")
    lines.append('')
    lines.append('## 尾盘推荐 TOP3')
    lines.append('')
    if cands:
        lines.append('| 排名 | 代码 | 名称 | 类型 | 价格 | 评分 | 连板 | 核心逻辑 | 风险点 |')
        lines.append('|---|---|---|---|---|---|---|---|---|')
        for i, c in enumerate(cands[:3], 1):
            lines.append(f"| {i} | {c['code']} | {c['name']} | {c['type']} | {c['price']} "
                         f"| {c['score']} | {c['lianban']} | {'；'.join(c['reasons'])} "
                         f"| {'；'.join(c['risks'])} |")
    else:
        lines.append('（无合格候选——空仓也是策略，不硬凑）')
    lines.append('')
    lines.append('## 全部合格标的')
    lines.append('')
    if cands:
        lines.append('| 代码 | 名称 | 类型 | 价格 | 评分 | 板块 | 主线 | 涨停日 | 炸板日 |')
        lines.append('|---|---|---|---|---|---|---|---|---|')
        for c in cands:
            lines.append(f"| {c['code']} | {c['name']} | {c['type']} | {c['price']} | {c['score']}"
                         f" | {c['sector']} | {'/'.join(c['mainline'] or []) or '—'}"
                         f" | {'、'.join(c['limit_dates']) or '—'} | {'、'.join(c['zha_dates']) or '—'} |")
    lines.append('')
    lines.append('## 纪律提醒')
    lines.append('- 尾盘选股只允许在本池内，不跑池外')
    lines.append('- 炸板试盘票不是强势涨停，重点看承接，次日竞价不低开破位才可参与')
    lines.append('- 无金主线时建议仓位≤3成；0 候选不硬凑，空仓也是策略')
    md_path = POOL_DIR / f'candidates_{stamp}.md'
    md_path.write_text('\n'.join(lines), encoding='utf-8')
    js = {'date': str(day),
          'generated_at': dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
          'pool_stats': stats, 'candidates': cands}
    (POOL_DIR / f'candidates_{stamp}.json').write_text(
        json.dumps(js, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f"池 {stats.get('总数', len(pool))} 只 | 合格 {len(cands)} 只"
          f" | 实时价更新 {len(live)} | 承接分析 {len(cz_map)}")
    for c in cands[:3]:
        print(f"  TOP: {c['code']} {c['name']} [{c['type']}] {c['price']}元 评分{c['score']}")
    print(f'→ {md_path.name} / candidates_{stamp}.json')


def cmd_status():
    if not POOL_FILE.exists():
        print('池不存在')
        return
    data = json.loads(POOL_FILE.read_text(encoding='utf-8'))
    print(f"更新: {data.get('updated')} | 覆盖率 {data.get('coverage')}"
          f" | 金主线 {data.get('gold_mainline')}")
    print(f"统计: {data.get('stats')}")
    rows = sorted(data['stocks'].values(), key=lambda p: p['last_event_date'], reverse=True)
    for p in rows[:10]:
        print(f"  {p['code']} {p['name']:<6} {p['type_label']:<6} 连板{p['lianban']}"
              f" 最新事件{p['last_event_date']} 价{p['price_latest']}")


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'update'
    if cmd == 'update':
        cmd_update()
    elif cmd == 'candidates':
        cmd_candidates()
    elif cmd == 'status':
        cmd_status()
    else:
        print(__doc__)