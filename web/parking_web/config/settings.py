# -*- coding: utf-8 -*-
"""配置加载：默认内置，可由 config.yaml 覆盖。"""

import os
from typing import Any, Dict, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_CONFIG: Dict[str, Any] = {
    "web": {
        "host": "0.0.0.0",
        "port": 8000,
        "poll_interval_sec": 1.5,
        "sqlite_path": "./data/parking_web.db",
    },
    "huawei_app": {
        # local_mock | gateway_direct | huawei_cloud
        "app_mode": "local_mock",
        "ak": "YOUR_HUAWEI_AK",
        "sk": "YOUR_HUAWEI_SK",
        "project_id": "YOUR_PROJECT_ID",
        "device_id": "parkinglot_controller_1",
        "instance_id": "",
        "app_endpoint": "iotda-app.cn-east-3.myhuaweicloud.com",
    },
    "gateway": {
        "ip": "127.0.0.1",
        "local_api_port": 8087,
    },
    "jetson": {
        "ip": "127.0.0.1",
        "gate_stream_port": 5001,
        "lot_stream_port": 5002,
        "reentry_min_gap_sec": 15,
    },
    "parking_rules": {
        "total_spots": 12,
        "free_duration_sec": 600,
        "billing_unit_sec": 1800,
        "rate_per_unit": 2.0,
        "reject_unknown_plate": False,
        "default_whitelist": [
            {"plate": "浙A88888", "owner": "张同学", "note": "演示白名单"},
            {"plate": "浙A66666", "owner": "李同学", "note": "演示白名单"},
        ],
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """加载 YAML 配置；找不到时回退内置默认值。"""
    candidates = []
    if config_path:
        candidates.append(config_path)
    candidates.append(os.path.join(BASE_DIR, "config", "config.yaml"))
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                import yaml
                with open(path, "r", encoding="utf-8") as fh:
                    data = yaml.safe_load(fh) or {}
                return _deep_merge(DEFAULT_CONFIG, data)
            except Exception as exc:  # noqa: BLE001 - 配置损坏不能导致启动失败
                print("[config] 加载 %s 失败，使用默认配置：%s" % (path, exc))
                break
    return _deep_merge(DEFAULT_CONFIG, {})
