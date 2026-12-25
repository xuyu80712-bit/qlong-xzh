"""简单的 JSON 文件存储（列表），供持仓、提醒等用户数据持久化"""
import json
import os
import threading
from typing import Any, Dict, List


class JsonStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _write(self, data: List[Dict[str, Any]]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def all(self) -> List[Dict[str, Any]]:
        with self._lock:
            return self._read()

    def upsert(self, item: Dict[str, Any], key: str) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            for i, d in enumerate(data):
                if d.get(key) == item[key]:
                    data[i] = item
                    self._write(data)
                    return item
            data.append(item)
            self._write(data)
            return item

    def delete(self, key: str, value: Any) -> int:
        """删除匹配项，返回实际删除的条数。"""
        with self._lock:
            data = self._read()
            kept = [d for d in data if d.get(key) != value]
            removed = len(data) - len(kept)
            if removed:
                self._write(kept)
            return removed
