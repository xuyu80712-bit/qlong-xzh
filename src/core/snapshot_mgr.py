"""
快照管理：按 as_of 时点筛选数据后分块存储，加载时只取属于该快照的分块并核对校验和

KNOWN 语义：创建快照时只保留索引（交易日）不晚于 as_of 的行；加载时逐块核对校验和，
数据被改动则抛出 SnapshotChecksumError。
"""
import hashlib
import io
import json
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

logger = logging.getLogger(__name__)


class SnapshotError(RuntimeError):
    pass


class SnapshotNotFoundError(SnapshotError):
    pass


class SnapshotChecksumError(SnapshotError):
    pass


@dataclass(frozen=True)
class SnapshotConfig:
    source: str
    as_of: datetime
    version: str = ""
    disk_id: Optional[str] = None

    def key(self) -> str:
        raw = f"{self.source}|{self.version}|{self.disk_id or ''}|{self.as_of.isoformat()}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()


@dataclass
class SnapshotMetadata:
    key: str
    config: SnapshotConfig
    checksum: str
    row_count: int
    size_bytes: int
    chunk_ids: List[str]
    created_at: datetime = field(default_factory=datetime.now)


@dataclass
class SnapshotChunk:
    chunk_id: str
    start_row: int
    end_row: int
    data: pd.DataFrame
    checksum: str


def _payload(df: pd.DataFrame) -> str:
    return df.to_json(orient="split", date_format="iso", double_precision=15)


def _checksum(payload: str) -> str:
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _make_chunk(chunk_id: str, start_row: int, df: pd.DataFrame) -> SnapshotChunk:
    return SnapshotChunk(chunk_id, start_row, start_row + len(df), df, _checksum(_payload(df)))


def _parse_payload(payload: str) -> pd.DataFrame:
    """手动解析 to_json(orient="split") 的 JSON。
    不用 pd.read_json：它会对全数字字符串列做类型推理，"000001" 这类前导零代码
    会被转成整数（值永久损坏 → 回读校验和必然失败）。
    手动解析保留 JSON 原生类型，精确 dtype 还原由 _deserialize 按存储的 dtypes 负责。
    与旧格式文件完全兼容（split JSON 结构不变）。"""
    obj = json.loads(payload)
    df = pd.DataFrame(obj["data"], columns=obj["columns"])
    idx = obj.get("index")
    if idx is not None:
        df.index = pd.Index(idx)
    df.index.name = None
    return df


def _serialize(chunk: SnapshotChunk) -> str:
    """分块的落盘内容：数据（JSON）+ 各列类型 + 校验和"""
    return json.dumps({
        "start_row": chunk.start_row, "end_row": chunk.end_row,
        "checksum": chunk.checksum, "payload": _payload(chunk.data),
        "dtypes": {c: str(t) for c, t in chunk.data.dtypes.items()},
    })


def _deserialize(chunk_id: str, raw: str) -> SnapshotChunk:
    stored = json.loads(raw)
    obj = _parse_payload(stored["payload"])
    # 读回时按写入的列类型还原（整数值的浮点列读回后会变成整数，导致校验和对不上）
    obj = obj.astype({c: pd.api.types.pandas_dtype(d) for c, d in stored["dtypes"].items()})
    return SnapshotChunk(chunk_id, stored["start_row"], stored["end_row"], obj, stored["checksum"])


class SnapshotStore(ABC):
    @abstractmethod
    def read_chunk(self, chunk_id: str) -> Optional[SnapshotChunk]:
        ...

    @abstractmethod
    def write_chunk(self, chunk: SnapshotChunk) -> None:
        ...

    @abstractmethod
    def list_chunks(self) -> List[str]:
        ...

    @abstractmethod
    def delete_chunk(self, chunk_id: str) -> None:
        ...


class InMemorySnapshotStore(SnapshotStore):
    def __init__(self):
        self._chunks: Dict[str, str] = {}

    def read_chunk(self, chunk_id):
        raw = self._chunks.get(chunk_id)
        return _deserialize(chunk_id, raw) if raw is not None else None

    def write_chunk(self, chunk):
        self._chunks[chunk.chunk_id] = _serialize(chunk)

    def list_chunks(self):
        return list(self._chunks)

    def delete_chunk(self, chunk_id):
        self._chunks.pop(chunk_id, None)


class FileSnapshotStore(SnapshotStore):
    """每个分块一个 JSON 文件：{base_path}/{chunk_id}.json"""

    def __init__(self, base_path: str):
        self.base_dir = Path(base_path)

    def _path(self, chunk_id: str) -> Path:
        return self.base_dir / f"{chunk_id}.json"

    def read_chunk(self, chunk_id):
        path = self._path(chunk_id)
        return _deserialize(chunk_id, path.read_text(encoding="utf-8")) if path.exists() else None

    def write_chunk(self, chunk):
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._path(chunk.chunk_id).write_text(_serialize(chunk), encoding="utf-8")

    def list_chunks(self):
        if not self.base_dir.exists():
            return []
        # 跳过元数据索引等 "_" 前缀文件（分块 id 为 md5 十六进制，不会以 "_" 开头）
        return sorted(p.stem for p in self.base_dir.glob("*.json") if not p.stem.startswith("_"))

    def delete_chunk(self, chunk_id):
        self._path(chunk_id).unlink(missing_ok=True)


class SnapshotManager:
    def __init__(self, store: Optional[SnapshotStore] = None, persist_path: Optional[str] = None):
        self.store = store or InMemorySnapshotStore()
        # FileSnapshotStore 场景下默认把元数据索引落盘到 <base>/_snapshots.json，实现跨进程恢复
        self.persist_path = persist_path or (
            str(store.base_dir / "_snapshots.json") if isinstance(store, FileSnapshotStore) else None)
        self._snapshots: Dict[str, SnapshotMetadata] = {}
        self._load_index()

    def _register(self, meta: SnapshotMetadata) -> None:
        self._snapshots[meta.key] = meta

    # ------------------------------------------------------------ 元数据持久化
    def _serialize_meta(self, meta: SnapshotMetadata) -> Dict:
        cfg = meta.config
        return {
            "key": meta.key,
            "config": {"source": cfg.source, "version": cfg.version,
                       "disk_id": cfg.disk_id, "as_of": cfg.as_of.isoformat()},
            "checksum": meta.checksum, "row_count": meta.row_count,
            "size_bytes": meta.size_bytes, "chunk_ids": meta.chunk_ids,
            "created_at": meta.created_at.isoformat(),
        }

    def _save_index(self) -> None:
        if not self.persist_path:
            return
        payload = {k: self._serialize_meta(m) for k, m in self._snapshots.items()}
        os.makedirs(os.path.dirname(os.path.abspath(self.persist_path)), exist_ok=True)
        with open(self.persist_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    def _load_index(self) -> None:
        if not self.persist_path or not os.path.isfile(self.persist_path):
            return
        try:
            with open(self.persist_path, encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        for key, d in payload.items():
            cfg = d.get("config") or {}
            config = SnapshotConfig(
                cfg.get("source", ""), datetime.fromisoformat(cfg["as_of"]),
                cfg.get("version", ""), cfg.get("disk_id"))
            self._snapshots[key] = SnapshotMetadata(
                key=key, config=config, checksum=d["checksum"],
                row_count=d["row_count"], size_bytes=d["size_bytes"],
                chunk_ids=d["chunk_ids"],
                created_at=datetime.fromisoformat(d["created_at"]))

    def _load(self, meta: SnapshotMetadata) -> pd.DataFrame:
        frames = []
        for cid in sorted(meta.chunk_ids):
            chunk = self.store.read_chunk(cid)
            if chunk is None:
                raise SnapshotNotFoundError(f"快照 {meta.key} 的分块 {cid} 不存在")
            actual = _checksum(_payload(chunk.data))
            if actual != chunk.checksum:
                raise SnapshotChecksumError(f"分块 {cid} 的内容与写入时不一致")
            frames.append(chunk.data)
        return pd.concat(frames, ignore_index=True)

    def create_snapshot(
        self,
        data: pd.DataFrame,
        source: str,
        as_of: datetime,
        version: str = "",
        disk_id: Optional[str] = None,
        chunk_size: int = 10_000,
    ) -> SnapshotMetadata:
        """只保留索引不晚于 as_of 的行，分块写入存储并登记元数据；同一配置的快照已存在时抛出异常"""
        if not isinstance(data, pd.DataFrame) or data.empty:
            raise ValueError("data 必须是非空 DataFrame")
        if not isinstance(data.index, pd.DatetimeIndex):
            raise ValueError("快照要求 DataFrame 的索引是 DatetimeIndex，才能按 as_of 筛选")
        as_of = pd.Timestamp(as_of)
        for col in data.columns:
            if not (pd.api.types.is_numeric_dtype(data[col]) or pd.api.types.is_bool_dtype(data[col])
                    or pd.api.types.is_string_dtype(data[col])):
                raise ValueError(f"列 {col!r} 的类型是 {data[col].dtype}，快照只支持数值、布尔、字符串列；时间请放在索引里")
        kept = data.loc[data.index <= as_of]
        if kept.empty:
            raise ValueError(f"没有不晚于 as_of（{as_of}）的数据")
        if chunk_size < 1:
            raise ValueError("chunk_size 必须 ≥ 1")
        config = SnapshotConfig(source, as_of, version, disk_id)
        key = config.key()
        if key in self._snapshots:
            raise SnapshotError(f"相同配置的快照已存在：{key}")
        kept = kept.reset_index(drop=True)
        chunks, start = [], 0
        while start < len(kept):
            part = kept.iloc[start:start + chunk_size]
            chunk = _make_chunk(f"{key}_{start // chunk_size:05d}", start, part)
            self.store.write_chunk(chunk)
            chunks.append(chunk)
            start += chunk_size
        meta = SnapshotMetadata(
            key=key, config=config, checksum=_checksum("".join(c.checksum for c in chunks)),
            row_count=len(kept), size_bytes=int(sum(c.data.memory_usage(deep=True).sum() for c in chunks)),
            chunk_ids=[c.chunk_id for c in chunks])
        self._register(meta)
        self._save_index()
        return meta

    def get_snapshot_at(
        self,
        source: str,
        as_of: datetime,
        version: str = "",
        disk_id: Optional[str] = None,
    ) -> SnapshotMetadata:
        """按配置取已创建的快照；不存在时抛出 SnapshotNotFoundError"""
        key = SnapshotConfig(source, pd.Timestamp(as_of), version, disk_id).key()
        meta = self._snapshots.get(key)
        if meta is None:
            raise SnapshotNotFoundError(f"没有 source={source!r}、version={version!r}、as_of={as_of} 的快照")
        return meta

    def get_snapshot(self, as_of) -> Optional[pd.DataFrame]:
        """按日期取最近一个不晚于 as_of 的快照数据（execute_pick 主链路入口）。
        找不到返回 None（调用方按 no_snapshot 分支处理）。"""
        ts = pd.Timestamp(as_of)
        cands = [m for m in self._snapshots.values() if m.config.as_of <= ts]
        if not cands:
            return None
        latest = max(cands, key=lambda m: (m.config.as_of, m.created_at))
        return self._load(latest)

    def get_snapshot_by_key(self, key: str) -> SnapshotMetadata:
        meta = self._snapshots.get(key)
        if meta is None:
            raise SnapshotNotFoundError(f"没有键为 {key} 的快照")
        return meta

    def load_snapshot(self, key: str) -> pd.DataFrame:
        """加载该快照的全部数据（只读取属于它的分块）"""
        return self._load(self.get_snapshot_by_key(key))

    def delete_snapshot(self, key: str) -> None:
        meta = self._snapshots.pop(key, None)
        if meta is None:
            raise SnapshotNotFoundError(f"没有键为 {key} 的快照")
        for cid in meta.chunk_ids:
            self.store.delete_chunk(cid)
        self._save_index()

    def list_snapshots(self, source: Optional[str] = None) -> List[SnapshotMetadata]:
        return [m for m in self._snapshots.values() if source is None or m.config.source == source]

    @staticmethod
    def _generate_snapshot_key(source, version, disk_id, as_of) -> str:
        return SnapshotConfig(source, pd.Timestamp(as_of), version, disk_id).key()
