# -*- coding: utf-8 -*-
"""华为云 IoTDA AMQP 推送客户端（参考第 8 章）。

职责：只负责从 AMQP 队列接收云端推送消息，并交给回调函数处理。
HTTP 命令/属性接口仍由 utils/huawei_client.py 通过应用侧 SDK 完成。
"""

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Tuple

logger = logging.getLogger(__name__)

try:  # python-qpid-proton 为可选依赖；缺失时 Web 仍可使用影子轮询
    from proton import SSLDomain
    from proton.handlers import MessagingHandler
    from proton.reactor import Container
    _PROTON_IMPORT_ERROR = ""
except Exception as _exc:  # noqa: BLE001
    SSLDomain = None
    MessagingHandler = None
    Container = None
    _PROTON_IMPORT_ERROR = str(_exc)


def _pick(value: Any, env_names: Tuple[str, ...]) -> str:
    """配置优先，空值/占位符回退到环境变量。"""
    text = str(value or "").strip()
    if text and not text.upper().startswith("YOUR_"):
        return text
    for name in env_names:
        env_value = str(os.environ.get(name) or "").strip()
        if env_value:
            return env_value
    return ""


def _now_millis() -> str:
    return str(int(round(time.time() * 1000)))


if MessagingHandler is not None:
    class _AmqpHandler(MessagingHandler):
        """单次 AMQP 连接的事件处理器；断线后由外层循环负责重连。"""

        def __init__(self, listener: "HuaweiAmqpListener") -> None:
            super().__init__()
            self.listener = listener

        def on_start(self, event) -> None:
            url = "amqps://%s:%s" % (self.listener.host, self.listener.port)
            user_name = "accessKey=%s|timestamp=%s|instanceId=%s" % (
                self.listener.access_key, _now_millis(), self.listener.instance_id)
            ssl_domain = SSLDomain(SSLDomain.MODE_CLIENT)
            ssl_domain.set_peer_authentication(SSLDomain.ANONYMOUS_PEER)
            conn = event.container.connect(
                url,
                user=user_name,
                password=self.listener.access_code,
                heartbeat=60,
                ssl_domain=ssl_domain,
                reconnect=False,
            )
            event.container.create_receiver(conn, source=self.listener.queue_name)

        def on_connection_opened(self, event) -> None:
            self.listener._set_connected(True)
            logger.info("AMQP 连接成功：%s（队列：%s）",
                        event.connection.hostname, self.listener.queue_name)

        def on_connection_closed(self, event) -> None:
            self.listener._set_connected(False)
            try:
                event.container.stop()
            except Exception:  # noqa: BLE001
                pass

        def on_connection_error(self, event) -> None:
            self.listener._set_connection_error(event.connection.condition)
            self.listener._set_connected(False)
            try:
                event.container.stop()
            except Exception:  # noqa: BLE001
                pass

        def on_transport_error(self, event) -> None:
            self.listener._set_connection_error(event.transport.condition)
            self.listener._set_connected(False)
            try:
                event.container.stop()
            except Exception:  # noqa: BLE001
                pass

        def on_disconnected(self, event) -> None:
            self.listener._set_connected(False)
            try:
                event.container.stop()
            except Exception:  # noqa: BLE001
                pass

        def on_message(self, event) -> None:
            self.listener._on_message(event.message.body)


class HuaweiAmqpListener:
    """在后台线程运行 AMQP 客户端，收到消息后调用 callback(payload)。"""

    RECONNECT_WAIT_SEC = 5.0

    def __init__(self, config: Dict[str, Any],
                 callback: Callable[[Dict[str, Any]], Any]) -> None:
        cfg = dict((config or {}).get("amqp") or {})
        cloud = dict((config or {}).get("huawei_app") or {})
        self._config = cfg
        self._callback = callback
        self._stop = threading.Event()
        self._thread = None
        self._container = None
        self._state_lock = threading.Lock()

        self._enabled = bool(cfg.get("enabled", False))
        self._host = str(cfg.get("host") or cloud.get("app_endpoint") or "").strip()
        self._port = int(cfg.get("port") or 5671)
        self._queue_name = str(cfg.get("queue_name") or "").strip()
        self._access_key = _pick(cfg.get("access_key"), ("HW_CLOUD_AMQPS_SDK_AK",))
        self._access_code = _pick(cfg.get("access_code"), ("HW_CLOUD_AMQPS_SDK_AC",))
        self._instance_id = str(cfg.get("instance_id")
                                or cloud.get("instance_id") or "").strip()

        self._connected = False
        self._last_message_at = 0.0
        self._message_count = 0
        self._error = ""

        if not _PROTON_IMPORT_ERROR:
            if not self._host:
                self._error = "AMQP 未配置 host"
            elif not self._queue_name:
                self._error = "AMQP 未配置 queue_name"
            elif not self._access_key or not self._access_code:
                self._error = ("缺少 AMQP 接入凭证：请在 config.yaml 填写，或设置环境变量 "
                               "HW_CLOUD_AMQPS_SDK_AK / HW_CLOUD_AMQPS_SDK_AC")
        else:
            self._error = "未安装 python-qpid-proton：%s" % _PROTON_IMPORT_ERROR

    # ---------------------------------------------------------------- 属性
    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def queue_name(self) -> str:
        return self._queue_name

    @property
    def access_key(self) -> str:
        return self._access_key

    @property
    def access_code(self) -> str:
        return self._access_code

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---------------------------------------------------------------- 状态
    def _set_connected(self, connected: bool) -> None:
        with self._state_lock:
            self._connected = connected
            if connected:
                self._error = ""

    def _set_connection_error(self, condition: Any) -> None:
        text = str(condition or "AMQP 连接错误")
        with self._state_lock:
            self._error = text
        logger.warning("AMQP 连接错误：%s", text)

    def status(self) -> Dict[str, Any]:
        with self._state_lock:
            return {
                "enabled": self._enabled,
                "connected": self._connected,
                "queue_name": self._queue_name,
                "last_message_at": self._last_message_at or None,
                "message_count": self._message_count,
                "error": self._error,
            }

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> bool:
        if not self._enabled:
            return False
        if self._error and ("未安装" in self._error or "未配置" in self._error
                            or "缺少" in self._error):
            logger.warning("AMQP 未启动：%s", self._error)
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_forever, name="huawei-amqp", daemon=True)
        self._thread.start()
        logger.info("AMQP 接收线程已启动：%s:%s / %s",
                    self._host, self._port, self._queue_name)
        return True

    def stop(self) -> None:
        self._stop.set()
        container = self._container
        if container is not None:
            try:
                container.stop()
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        with self._state_lock:
            self._connected = False

    def _run_forever(self) -> None:
        while not self._stop.is_set():
            container = Container(_AmqpHandler(self))
            self._container = container
            try:
                container.run()
            except Exception as exc:  # noqa: BLE001
                with self._state_lock:
                    self._error = "AMQP 运行异常：%s" % exc
                logger.exception("AMQP 运行异常")
            finally:
                self._container = None
                with self._state_lock:
                    self._connected = False
            if self._stop.is_set():
                break
            self._stop.wait(self.RECONNECT_WAIT_SEC)

    # ---------------------------------------------------------------- 接收
    def _on_message(self, body: Any) -> None:
        if isinstance(body, (bytes, bytearray)):
            text = bytes(body).decode("utf-8", "replace")
        elif isinstance(body, str):
            text = body
        else:
            try:
                payload = body if isinstance(body, dict) else json.loads(str(body))
                self._dispatch(payload)
                return
            except Exception:  # noqa: BLE001
                text = str(body)
        try:
            payload = json.loads(text)
        except ValueError:
            logger.warning("AMQP 消息不是 JSON：%s", text[:200])
            return
        self._dispatch(payload)

    def _dispatch(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        with self._state_lock:
            self._last_message_at = time.time()
            self._message_count += 1
        try:
            self._callback(payload)
        except Exception:  # noqa: BLE001
            logger.exception("处理 AMQP 消息失败")
