"""
多盘快照：把数据分块后轮流分配到多个"磁盘"，合并时按行号还原为原始数据

分块按磁盘编号轮流分配（第 k 块存到第 k mod 磁盘数 个磁盘），磁盘数量和分块数量都不设上限。
"""
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from src.core.plugin_manager import PluginBase

logger = logging.getLogger(__name__)


@dataclass
class DiskSnapshot:
    disk_id: str
    snapshot_key: str
    chunks: List[pd.DataFrame]
    row_count: int


class MultiDiskSnapshotPlugin(PluginBase):
    name = "multi_disk_snapshot"
    version = "1.0.0"

    def __init__(self):
        self._snapshots: Dict[str, DiskSnapshot] = {}       # (snapshot_key, disk_id) -> 快照
        self._disk_count: Dict[str, int] = {}                 # snapshot_key -> 磁盘数
        self._row_count: Dict[str, int] = {}
        self._blocks: Dict[str, Dict[str, List[int]]] = {}   # snapshot_key -> disk_id -> 分块编号列表

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> List[str]:
        return []

    async def create_multi_disk_snapshot(
        self,
        data: pd.DataFrame,
        source: str,
        version: str = "",
        disk_count: int = 3,
        chunk_size: int = 10_000,
        as_of: Optional[datetime] = None,
    ) -> List[DiskSnapshot]:
        if not isinstance(data, pd.DataFrame) or data.empty:
            raise ValueError("data 必须是非空 DataFrame")
        if as_of is None:
            raise ValueError("as_of is required")
        if disk_count < 1:
            raise ValueError("disk_count 必须 ≥ 1")
        if chunk_size < 1:
            raise ValueError("chunk_size 必须 ≥ 1")
        key = self._generate_key(source, version, as_of)
        if key in self._row_count:
            raise ValueError(f"相同配置的快照已存在: {key}")

        buckets: List[List[pd.DataFrame]] = [[] for _ in range(disk_count)]
        blocks = {f"disk_{d}": [] for d in range(disk_count)}  # 各磁盘持有的分块编号，合并时据此排序
        n_chunks = (len(data) + chunk_size - 1) // chunk_size
        for k in range(n_chunks):
            d = k % disk_count
            buckets[d].append(data.iloc[k * chunk_size:(k + 1) * chunk_size].reset_index(drop=True))
            blocks[f"disk_{d}"].append(k)
        self._blocks[key] = blocks

        snapshots = []
        for d in range(disk_count):
            snapshot = DiskSnapshot(
                disk_id=f"disk_{d}", snapshot_key=key, chunks=buckets[d],
                row_count=sum(len(c) for c in buckets[d]))
            self._snapshots[(key, snapshot.disk_id)] = snapshot
            snapshots.append(snapshot)
        self._disk_count[key] = disk_count
        self._row_count[key] = len(data)
        return snapshots

    async def get_disk_snapshot(self, snapshot_key: str, disk_id: str) -> pd.DataFrame:
        snapshot = self._snapshots.get((snapshot_key, disk_id))
        if snapshot is None:
            raise KeyError(f"没有快照 {snapshot_key} 的磁盘 {disk_id}")
        if not snapshot.chunks:
            return pd.DataFrame()
        return pd.concat(snapshot.chunks, ignore_index=True)

    async def merge_disk_snapshots(self, snapshot_key: str, disk_ids: Optional[List[str]] = None) -> pd.DataFrame:
        disk_ids = disk_ids or [f"disk_{d}" for d in range(self._disk_count[snapshot_key])]
        parts = []
        for disk_id in disk_ids:
            blocks = self._blocks[snapshot_key][disk_id]
            for chunk_no, chunk in zip(blocks, self._snapshots[(snapshot_key, disk_id)].chunks):
                parts.append((chunk_no, chunk))
        if not parts:
            raise KeyError(f"快照 {snapshot_key} 没有数据")
        parts.sort(key=lambda x: x[0])
        merged = pd.concat([c for _, c in parts], ignore_index=True)
        if len(merged) != self._row_count[snapshot_key]:
            raise RuntimeError("合并后的行数与原始行数不一致")
        return merged

    def get_snapshot_summary(self, snapshot_key: str) -> Dict[str, object]:
        if snapshot_key not in self._row_count:
            raise KeyError(f"没有快照 {snapshot_key}")
        disk_ids = [f"disk_{d}" for d in range(self._disk_count[snapshot_key])]
        return {
            "snapshot_count": len(disk_ids),
            "disk_ids": disk_ids,
            "total_rows": self._row_count[snapshot_key],
            "rows_per_disk": {d: self._snapshots[(snapshot_key, d)].row_count for d in disk_ids},
        }

    @staticmethod
    def _generate_key(source: str, version: str, as_of: datetime) -> str:
        raw = f"{source}|{version}|{pd.Timestamp(as_of).isoformat()}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()


async def create_multi_disk_snapshot(data, source, **kwargs) -> List[DiskSnapshot]:
    """便捷函数"""
    return await MultiDiskSnapshotPlugin().create_multi_disk_snapshot(data, source, **kwargs)
