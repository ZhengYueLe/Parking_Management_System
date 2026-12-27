# -*- coding: utf-8 -*-
"""智慧停车场监控系统 —— Web 监控大屏（Stage 2）包。

模块：
- `huawei_app_client.py` —— 三模式数据门面（huawei_cloud / gateway_direct / local_mock）
- `rule_engine.py`       —— 白名单抬杆、自动计费、告警跳变、SQLite 持久化
- `app.py`               —— FastAPI 全部 REST + WS 端点
- `static/`              —— 零构建工具的纯静态前端（index.html / style.css / main.js）
"""
