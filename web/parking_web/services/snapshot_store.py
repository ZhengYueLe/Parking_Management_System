# -*- coding: utf-8 -*-
"""违规抓拍图片本地存储：Web 主机 data/snapshots 目录。"""

import os
import re
import threading
import urllib.request
from typing import Optional

from config.settings import BASE_DIR

_SNAPSHOT_NAME = re.compile(r"illegal_\d{8}_\d{6}\.jpg\Z")


class SnapshotStore:
    """把 Jetson 的抓拍图缓存到 Web 本地，Jetson 离线时仍可查看历史图片。"""

    def __init__(self, config: dict) -> None:
        cfg = config.get("snapshots") or {}
        local_dir = str(cfg.get("local_dir") or "./data/snapshots")
        if not os.path.isabs(local_dir):
            local_dir = os.path.join(BASE_DIR, local_dir)
        self.local_dir = os.path.normpath(local_dir)
        os.makedirs(self.local_dir, exist_ok=True)
        self.sync_interval = max(1.0, float(cfg.get("sync_interval_sec") or 5.0))
        self.fetch_timeout = max(0.5, float(cfg.get("fetch_timeout_sec") or 3.0))
        self._lock = threading.Lock()
        jetson = config.get("jetson") or {}
        self.host = str(jetson.get("ip") or "127.0.0.1")
        try:
            self.port = int(jetson.get("stream_port") or 5002)
        except (TypeError, ValueError):
            self.port = 5002

    @staticmethod
    def valid_name(name: str) -> bool:
        return bool(_SNAPSHOT_NAME.match(name or ""))

    def path(self, name: str) -> str:
        return os.path.join(self.local_dir, os.path.basename(name))

    def exists(self, name: str) -> bool:
        if not self.valid_name(name):
            return False
        path = self.path(name)
        try:
            return os.path.isfile(path) and os.path.getsize(path) > 0
        except OSError:
            return False

    def read(self, name: str) -> Optional[bytes]:
        if not self.exists(name):
            return None
        try:
            with open(self.path(name), "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def _write(self, name: str, data: bytes) -> bool:
        if not self.valid_name(name) or not data:
            return False
        tmp = self.path(name) + ".tmp"
        try:
            with self._lock:
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, self.path(name))
            return True
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False

    def _fetch_remote(self, name: str) -> Optional[bytes]:
        url = "http://%s:%d/snapshots/%s" % (self.host, self.port, name)
        try:
            with urllib.request.urlopen(url, timeout=self.fetch_timeout) as resp:
                return resp.read()
        except Exception:  # noqa: BLE001 - Jetson 离线、文件不存在都视为暂不可取
            return None

    def download(self, name: str) -> bool:
        if not self.valid_name(name):
            return False
        if self.exists(name):
            return True
        data = self._fetch_remote(name)
        if data:
            return self._write(name, data)
        return False

    def read_or_download(self, name: str) -> Optional[bytes]:
        data = self.read(name)
        if data is not None:
            return data
        if self.download(name):
            return self.read(name)
        return None
