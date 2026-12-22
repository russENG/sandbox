"""小さなデータ（リマインド・メールの下書き・送る画像）の置き場所。

Cloud Run はインスタンスが入れ替わるとメモリの中身が消えるので、本番では Cloud Storage のバケットに置く。
テストやローカルでは MemoryStore を使う。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Protocol


class Store(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...
    def get_bytes(self, key: str) -> bytes | None: ...
    def list_keys(self, prefix: str) -> list[str]: ...
    def claim(self, key: str) -> bool:
        """キーを消す。自分が消せたときだけ True（同時に2か所で処理しても、片方だけが True になる）。"""
        ...


def put_json(store: Store, key: str, obj: Any) -> None:
    store.put_bytes(key, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json")


def get_json(store: Store, key: str) -> Any | None:
    data = store.get_bytes(key)
    return None if data is None else json.loads(data)


class MemoryStore:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        with self._lock:
            self.data[key] = data

    def get_bytes(self, key: str) -> bytes | None:
        return self.data.get(key)

    def list_keys(self, prefix: str) -> list[str]:
        return sorted(k for k in list(self.data) if k.startswith(prefix))

    def claim(self, key: str) -> bool:
        with self._lock:
            return self.data.pop(key, None) is not None


class GcsStore:
    def __init__(self, bucket: str) -> None:
        from google.cloud import storage

        self._bucket = storage.Client().bucket(bucket)

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self._bucket.blob(key).upload_from_string(data, content_type=content_type)

    def get_bytes(self, key: str) -> bytes | None:
        from google.api_core.exceptions import NotFound

        try:
            return self._bucket.blob(key).download_as_bytes()
        except NotFound:
            return None

    def list_keys(self, prefix: str) -> list[str]:
        return sorted(b.name for b in self._bucket.list_blobs(prefix=prefix))

    def claim(self, key: str) -> bool:
        from google.api_core.exceptions import NotFound, PreconditionFailed

        blob = self._bucket.get_blob(key)
        if blob is None:
            return False
        try:
            blob.delete(if_generation_match=blob.generation)
            return True
        except (NotFound, PreconditionFailed):
            return False
