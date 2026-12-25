"""
个股利好提取器 v1.3 接入：只读解析 exe 生成的 Markdown 报告与历史记录，
把五级利好 / 三级利空 / 代码清单规范化后落地到本系统本地存储。

源目录默认 <项目根>/个股利好提取V1.3/个股利好报告，
可用环境变量 STOCK_NEWS_REPORT_DIR 或函数参数覆盖；本模块绝不改动源报告。
"""
import glob
import json
import os
import re
import subprocess
import threading
from typing import Any, Dict, List, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TOOL_DIR = os.path.join(_PROJECT_ROOT, "个股利好提取V1.3")
DEFAULT_REPORT_DIR = os.path.join(_TOOL_DIR, "个股利好报告")
DEFAULT_STORE_PATH = os.path.join("var", "stock_news.json")
_SOURCE_NAME = "个股利好提取器 v1.3"
_lock = threading.Lock()
_run_lock = threading.Lock()

_SEP = re.compile(r"^\|\s*(?:---|:?-+:?)\s*(?:\|\s*(?:---|:?-+:?)\s*)*\|?\s*$")
_LEVEL_RE = re.compile(r"^([LN])(\d)\s*(.*)$")
_CODE_LIST_RE = re.compile(r"^\*\*(利好·订单落地|利好·概念发酵|利空)（\s*(\d+)\s*只）\*\*")


def resolve_report_dir(report_dir: Optional[str] = None) -> str:
    """确定源报告目录：显式参数 > 环境变量 STOCK_NEWS_REPORT_DIR > 默认安装目录"""
    return report_dir or os.getenv("STOCK_NEWS_REPORT_DIR") or DEFAULT_REPORT_DIR


def resolve_exe_path() -> Optional[str]:
    """定位非 Win7 版提取器 exe（支持 --run 无界面提取）"""
    candidates = sorted(glob.glob(os.path.join(_TOOL_DIR, "*.exe")))
    for path in candidates:
        if "_Win7" not in os.path.basename(path) and "Win7" not in os.path.basename(path):
            return path
    return candidates[0] if candidates else None


def _split_row(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table_rows(lines: List[str], start: int) -> tuple[List[List[str]], int]:
    """解析从 start 开始的 Markdown 表格，返回 (数据行, 下一行索引)"""
    if start >= len(lines) or not lines[start].strip().startswith("|"):
        return [], start
    if start + 1 >= len(lines) or not _SEP.match(lines[start + 1].strip()):
        return [], start
    rows: List[List[str]] = []
    i = start + 2
    while i < len(lines) and lines[i].strip().startswith("|"):
        rows.append(_split_row(lines[i]))
        i += 1
    return rows, i


def _sections(text: str) -> Dict[str, List[str]]:
    """按 '## 一、xxx' 切分章节，键为中文序号（一/二/...）"""
    out: Dict[str, List[str]] = {}
    cur = ""
    num_map = "一二三四五六七八九十"
    for line in text.splitlines():
        m = re.match(r"^##\s+([一二三四五六七八九十])、", line)
        if m:
            cur = m.group(1)
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return out


def _level_of(label: str) -> tuple[Optional[int], str]:
    m = _LEVEL_RE.match(label.strip())
    if not m:
        return None, label.strip()
    return int(m.group(2)), m.group(3).strip()


def _meta_value(lines: List[str], key: str) -> str:
    for line in lines:
        m = re.search(r"-\s*\*\*" + re.escape(key) + r"\*\*[：:]\s*(.+)$", line)
        if m:
            return m.group(1).strip()
    return ""


def _parse_overview(lines: List[str]) -> Dict[str, Any]:
    """解析统计分布表：利好评级 / 利空等级 / 利好类别 / 利空类别"""
    result: Dict[str, Any] = {
        "level_counts": {}, "neg_level_counts": {},
        "positive_categories": {}, "negative_categories": {},
    }
    mode = "level"
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "利好事件类别分布" in line:
            mode = "pos_cat"
        elif "利空事件类别分布" in line:
            mode = "neg_cat"
        rows, nxt = _table_rows(lines, i)
        if rows:
            for row in rows:
                if len(row) < 2:
                    continue
                num = re.search(r"(\d+)", row[1])
                if not num:
                    continue
                key = row[0].strip()
                if mode == "level" and key.startswith("L"):
                    result["level_counts"][key.split()[0]] = int(num.group(1))
                elif mode == "level" and key.startswith("N"):
                    result["neg_level_counts"][key.split()[0]] = int(num.group(1))
                elif mode == "pos_cat":
                    result["positive_categories"][key] = int(num.group(1))
                elif mode == "neg_cat":
                    result["negative_categories"][key] = int(num.group(1))
            i = nxt
            if mode == "level" and result["neg_level_counts"]:
                mode = "pos_cat"
            continue
        i += 1
    return result


def _parse_positives(lines: List[str]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    category = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        h = re.match(r"^###\s+(.+)$", line)
        if h:
            category = h.group(1).strip()
            i += 1
            continue
        rows, nxt = _table_rows(lines, i)
        if rows:
            for row in rows:
                if len(row) < 6:
                    continue
                level, label = _level_of(row[0])
                items.append({
                    "level": level,
                    "level_label": row[0],
                    "tier": row[1],
                    "name": row[2],
                    "code": row[3],
                    "summary": row[4],
                    "source": row[5],
                    "category": category,
                })
            i = nxt
            continue
        i += 1
    return items


def _parse_negatives(lines: List[str]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    level = None
    level_label = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        h = re.match(r"^###\s+(N\d)\s+(.+?)（", line)
        if h:
            level, level_label = int(h.group(1)[1]), h.group(2).strip()
            i += 1
            continue
        rows, nxt = _table_rows(lines, i)
        if rows:
            for row in rows:
                if len(row) < 6:
                    continue
                items.append({
                    "level": level,
                    "level_label": f"N{level} {level_label}" if level else "",
                    "name": row[0],
                    "code": row[1],
                    "category": row[2],
                    "summary": row[3],
                    "keywords": row[4],
                    "source": row[5],
                })
            i = nxt
            continue
        i += 1
    return items


def _parse_code_lists(lines: List[str]) -> tuple[Dict[str, List[str]], List[Dict[str, str]]]:
    lists: Dict[str, List[str]] = {"landed": [], "concept": [], "negative": []}
    names: List[Dict[str, str]] = []
    key = ""
    in_names = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("```"):
            if key and i + 1 < len(lines):
                block: List[str] = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    v = lines[i].strip()
                    if re.fullmatch(r"\d{6}", v):
                        block.append(v)
                    i += 1
                lists[key] = block
            i += 1
            continue
        m = _CODE_LIST_RE.match(line)
        if m:
            key = {"利好·订单落地": "landed", "利好·概念发酵": "concept", "利空": "negative"}[m.group(1)]
            in_names = False
            i += 1
            continue
        if "代码+名称对照表" in line:
            in_names = True
            i += 1
            continue
        if in_names:
            rows, nxt = _table_rows(lines, i)
            for row in rows:
                if len(row) >= 3:
                    names.append({"code": row[0], "name": row[1], "type": row[2]})
            i = nxt if rows else i + 1
            continue
        i += 1
    return lists, names


def parse_markdown(text: str) -> Dict[str, Any]:
    """把 v1.3 细化报告 Markdown 解析为结构化数据"""
    lines = text.splitlines()
    secs = _sections(text)
    overview = _parse_overview(secs.get("一", []))
    positives = _parse_positives(secs.get("二", []))
    negatives = _parse_negatives(secs.get("五", []))
    code_lists, code_names = _parse_code_lists(secs.get("八", []))

    themes: List[Dict[str, Any]] = []
    for line in secs.get("四", []):
        for name, cnt in re.findall(r"\*\*([^*]+)\*\*（\s*(\d+)\s*条）", line):
            themes.append({"name": name, "count": int(cnt)})

    risks = [re.sub(r"^\s*[-*]\s+", "", l).strip()
             for l in secs.get("六", []) if re.match(r"^\s*[-*]\s+", l)]
    conclusion = " ".join(l.strip() for l in secs.get("七", []) if l.strip() and not l.strip().startswith("---"))

    sources_line = _meta_value(lines[:12], "抓取来源")
    ok_sources = [s.strip() for s in sources_line.split("；失败源：")[0].split("、") if s.strip()]
    fail_sources = []
    if "失败源：" in sources_line:
        fail_sources = [s.strip() for s in sources_line.split("失败源：", 1)[1].split("、") if s.strip()]

    stats_line = _meta_value(lines[:12], "统计")

    def _num(pattern: str) -> Optional[int]:
        m = re.search(pattern, stats_line)
        return int(m.group(1)) if m else None

    stats = {
        "news_count": _num(r"消息\s*(\d+)\s*条"),
        "positive_count": _num(r"个股利好\s*(\d+)\s*条") or len(positives),
        "landed": _num(r"订单落地\s*(\d+)"),
        "concept": _num(r"概念发酵\s*(\d+)"),
        "negative_count": _num(r"个股利空\s*(\d+)\s*条") or len(negatives),
        "n3": _num(r"N3\s*重大\s*(\d+)"),
    }

    return {
        "title": lines[0].lstrip("# ").strip() if lines else "",
        "date": _meta_value(lines[:12], "数据日期"),
        "window": _meta_value(lines[:12], "数据窗口"),
        "generated_method": _meta_value(lines[:12], "生成方式"),
        "recognition_scope": _meta_value(lines[:12], "识别范围"),
        "sources_ok": ok_sources,
        "sources_fail": fail_sources,
        "stats": stats,
        "level_counts": overview["level_counts"],
        "neg_level_counts": overview["neg_level_counts"],
        "positive_categories": overview["positive_categories"],
        "negative_categories": overview["negative_categories"],
        "positives": positives,
        "negatives": negatives,
        "themes": themes,
        "risk_tips": risks,
        "conclusion": conclusion,
        "code_lists": code_lists,
        "code_names": code_names,
        "markdown_report": text,
        "source": _SOURCE_NAME,
    }


def _read_history(history_path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(history_path):
        return []
    items: List[Dict[str, Any]] = []
    with open(history_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
            except json.JSONDecodeError:
                continue
    return items


def read_reports(report_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """只读解析源目录全部细化报告；同一交易日保留最新，按日期倒序"""
    d = resolve_report_dir(report_dir)
    if not os.path.isdir(d):
        return []
    history = _read_history(os.path.join(d, "历史提取记录.jsonl"))
    by_date: Dict[str, Dict[str, Any]] = {}

    # 先按历史记录精确匹配报告文件，再兜底扫描目录里所有细化报告
    candidates: List[tuple[str, str]] = []
    for h in history:
        fname = h.get("report_file")
        rdate = h.get("report_date")
        if fname and rdate:
            candidates.append((rdate, os.path.join(d, fname)))
    for path in sorted(glob.glob(os.path.join(d, "*_个股利好细化报告.md"))):
        stem = os.path.basename(path)[:8]
        if re.fullmatch(r"\d{8}", stem):
            candidates.append((f"{stem[:4]}-{stem[4:6]}-{stem[6:]}", path))

    for rdate, path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                item = parse_markdown(f.read())
        except OSError:
            continue
        if not item["date"]:
            item["date"] = rdate
        hist = next((h for h in reversed(history) if h.get("report_file") == os.path.basename(path)), None)
        item["generated_at"] = (hist or {}).get("ts") or ""
        item["mode"] = (hist or {}).get("mode") or ""
        item["report_file"] = os.path.basename(path)
        item["report_html"] = (hist or {}).get("report_html") or ""
        item["report_path"] = path
        old = by_date.get(item["date"])
        if old is None or (item["generated_at"], item["report_file"]) >= (old["generated_at"], old["report_file"]):
            by_date[item["date"]] = item
    return sorted(by_date.values(), key=lambda x: x["date"], reverse=True)


def _read_store(store_path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(store_path):
        return []
    try:
        with open(store_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write_store(store_path: str, data: List[Dict[str, Any]]) -> None:
    parent = os.path.dirname(os.path.abspath(store_path))
    os.makedirs(parent, exist_ok=True)
    tmp = store_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, store_path)


def sync_stock_news(store_path: str = DEFAULT_STORE_PATH,
                    report_dir: Optional[str] = None) -> Dict[str, Any]:
    """把源报告同步进系统本地存储（按日期新增/更新，不删除已有历史）"""
    d = resolve_report_dir(report_dir)
    incoming = read_reports(d)
    with _lock:
        existing = _read_store(store_path)
        merged = {it["date"]: it for it in existing if isinstance(it, dict) and it.get("date")}
        added = updated = 0
        for it in incoming:
            old = merged.get(it["date"])
            if old is None:
                added += 1
            elif old != it:
                updated += 1
            merged[it["date"]] = it
        ordered = sorted(merged.values(), key=lambda x: x["date"], reverse=True)
        if incoming or not os.path.isfile(store_path):
            _write_store(store_path, ordered)
    return {
        "added": added,
        "updated": updated,
        "total": len(ordered),
        "latest_date": ordered[0]["date"] if ordered else None,
        "source": _SOURCE_NAME,
        "report_dir": d,
        "available": bool(incoming),
    }


def load_reports(store_path: str = DEFAULT_STORE_PATH,
                 report_dir: Optional[str] = None,
                 auto_sync: bool = True) -> List[Dict[str, Any]]:
    data = _read_store(store_path)
    if not data and auto_sync:
        sync_stock_news(store_path, report_dir)
        data = _read_store(store_path)
    return sorted(data, key=lambda x: x.get("date", ""), reverse=True)


def get_report(date: Optional[str] = None,
               store_path: str = DEFAULT_STORE_PATH,
               report_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """取指定日期（YYYY-MM-DD）个股利好报告，不传日期则取最新"""
    items = load_reports(store_path, report_dir)
    if date:
        return next((it for it in items if it.get("date") == date), None)
    return items[0] if items else None


def run_extractor(timeout: int = 180,
                  store_path: str = DEFAULT_STORE_PATH,
                  report_dir: Optional[str] = None) -> Dict[str, Any]:
    """调用提取器 exe --run 无界面抓取一次，再同步最新报告到系统"""
    exe = resolve_exe_path()
    if not exe:
        raise RuntimeError("未找到个股利好提取器 exe")
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError("提取任务正在运行中，请稍后再试")
    try:
        proc = subprocess.run([exe, "--run"], cwd=os.path.dirname(exe),
                              capture_output=True, timeout=timeout)
        stdout = proc.stdout.decode("utf-8", "replace").strip()
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        if proc.returncode != 0:
            raise RuntimeError(f"提取器执行失败（exit {proc.returncode}）：{stderr or stdout or '无输出'}")
        synced = sync_stock_news(store_path, report_dir)
        synced["extractor_output"] = stdout.splitlines()[-4:] if stdout else []
        return synced
    finally:
        _run_lock.release()
