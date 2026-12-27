"""益盟操盘手（emSuperStock）本地数据解析：代码映射 + 板块成分。

验证结论（2026-12-26 实测，已完全打通）：
- SStockCodes.dat 记录结构：<GoodsID u32><08 00 名称长度><8字节GBK名称><06 00><6位ASCII代码><类型字节...>
- GoodsID 统一公式（A 股 100% 命中）：
    * 沪市（6xxxxx）：GoodsID = 代码数字（600877 -> 600877，600519 -> 600519）
    * 深市/北交所（0/2/3/4/8/9 开头）：GoodsID = 1000000 + 代码数字
      （002077 -> 1002077，300750 -> 1300750，430003 -> 1430003，920000 -> 1920000）
- group/概念板块|二级概念|二级行业|行业板块|地区板块/*.BLK：4 字节 GoodsID 数组，共 1005 个官方板块。
  BLK 中 5xxxxxx 段为基金/指数等非 A 股，已自动排除；A 股成分 100% 可映射。
- 数据文件随程序运行时被锁；解析前应停程序或复制快照（本模块只读，不写原始文件）。

用途：为「次日 4%」选股系统补「板块成分 / 板块共振度」因子（现有系统完全缺失本地板块数据）。
"""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from typing import Dict, List, Tuple

EM_DATA_ROOT = Path(os.getenv("EMSUPERSTOCK_DATA_ROOT", "G:/stock-dragon-system/emSuperStock/data"))
GROUP_DIRS = ["概念板块", "二级概念", "二级行业", "行业板块", "地区板块"]


def code_to_goodsid(code: str) -> int:
    """6 位股票代码 -> 益盟 GoodsID（A 股统一公式，已实测 100% 命中）。"""
    n = int(code)
    if code.startswith("6"):
        return n  # 沪市
    return 1_000_000 + n  # 深市 / 创业板 / 北交所


def goodsid_to_code(gid: int) -> str | None:
    """益盟 GoodsID -> 6 位 A 股代码；非 A 股（如 5xxxxxx 基金/指数）返回 None。"""
    if 600000 <= gid <= 699999:
        return f"{gid:06d}"
    if 1_000_001 <= gid <= 1_999_999:
        return f"{gid - 1_000_000:06d}"
    return None


def parse_code_names() -> Dict[str, str]:
    """从 SStockCodes.dat 解析「6 位代码 -> 中文名称」（按 GoodsID 公式校验，避免误匹配）。"""
    data = (EM_DATA_ROOT / "L2Data" / "SStockCodes.dat").read_bytes()
    code2name: Dict[str, str] = {}
    pat = re.compile(rb'(.{4})\x08\x00(.{8})\x06\x00(\d{6})')
    for m in pat.finditer(data):
        gid = struct.unpack("<I", m.group(1))[0]
        code = m.group(3).decode()
        # 用公式校验，过滤掉跨越误匹配；指数同名记录（如 000001 上证指数）不作为股票名
        if gid != code_to_goodsid(code):
            continue
        try:
            name = m.group(2).decode("gbk").strip("\x00").strip()
        except UnicodeDecodeError:
            continue
        if name and "指数" not in name and name not in code2name:
            code2name[code] = name
    return code2name


def parse_group_members(blk_path: Path) -> List[int]:
    """解析单个 .BLK 板块文件，返回 GoodsID 列表。"""
    raw = blk_path.read_bytes()
    raw = raw[: len(raw) // 4 * 4]
    return list(struct.unpack(f"<{len(raw)//4}I", raw))


def build_concept_membership() -> Dict[str, Dict[str, List[str]]]:
    """构建完整板块成分表：{分类 -> {板块名 -> [6位股票代码列表]}}。"""
    result: Dict[str, Dict[str, List[str]]] = {}
    for cat in GROUP_DIRS:
        cat_dir = EM_DATA_ROOT / "group" / cat
        if not cat_dir.exists():
            continue
        cat_map: Dict[str, List[str]] = {}
        for blk in cat_dir.glob("*.BLK"):
            codes = [c for g in parse_group_members(blk)
                     if (c := goodsid_to_code(g)) is not None]
            if codes:
                cat_map[blk.stem] = sorted(set(codes))
        result[cat] = cat_map
    return result


def concept_resonance(membership: Dict[str, Dict[str, List[str]]],
                      code: str) -> Tuple[int, List[str]]:
    """返回某股票所属板块数 + 板块名列表（跨全部分类）。"""
    hits: List[str] = []
    for cat, cat_map in membership.items():
        for bname, codes in cat_map.items():
            if code in codes:
                hits.append(f"{cat}/{bname}")
    return len(hits), hits


if __name__ == "__main__":
    names = parse_code_names()
    print(f"解析代码->名称 {len(names)} 条（A股）")
    for c in ["000001", "002077", "002733", "300750", "600877", "600519", "603138", "688981"]:
        print(f"  {c} -> {names.get(c, '?')} (GoodsID={code_to_goodsid(c)})")

    mem = build_concept_membership()
    total = sum(len(m) for m in mem.values())
    print(f"\n板块成分表：{len(mem)} 个分类，共 {total} 个板块")
    for c in ["002077", "600877", "002733", "603138", "000985"]:
        n, hits = concept_resonance(mem, c)
        print(f"  {c} {names.get(c,'?')}: 所属 {n} 个板块，如 {hits[:5]}")
