# -*- coding: utf-8 -*-
"""
路线 C · Jetson 单进程双模型停车场终端
=======================================

一个进程、一个 CSI 摄像头，同时完成四件事：

  1. 采集：唯一的 ``cv2.VideoCapture``（GStreamer 管道），持续读帧
  2. 车牌：HyperLPR 识别，连续 N 帧一致才确认
  3. 违停：YOLOv5(ONNX) 检测 ``car_parked`` / ``car_illegal``
  4. 上报：TCP JSON ``:8086`` → 树莓派网关 → 华为云 / Web 大屏

为什么必须单进程
----------------
Linux 下 CSI 摄像头（``nvarguscamerasrc``）**只能被打开一次**。两个进程同时
打开会失败或抢帧撕裂，因此采集、识别、推流全部放在同一进程的不同线程里，
通过加锁的 ``latest_frame`` 共享画面。

设备身份
--------
Jetson 端在日志和 HTTP /health 中使用 ``jetson_gate`` 作为身份标识；
树莓派网关按 TCP 连接 IP 维护职责表，终端报文不携带 ``device`` 字段。

关键业务约定
------------
* 车牌**稳定出现** → 上报进场事件（``plateNumber`` + 新 ``eventTime``）
* 车牌**持续消失** ``plate_leave_reset_sec`` 秒 → 判定离场，重发同一车牌
  配新时间戳；规则引擎靠去重键 ``(plate, eventTime)`` 自然走"出场结算"分支
* 车位占用数 = YOLO 检测框数量（不超过 ``total_spots``），空闲数 = 总数 - 占用数；
  **无框即 0 占用**，不需要"无车"这个类别
* 违停 = 检测到 ``car_illegal`` 类

用法
----
在项目根目录执行::

    python3 jetson_ai/lot_usb_py36/jetson_Iot.py --config config/config.yaml

不接摄像头也能验证网络和上报逻辑::

    python3 jetson_ai/lot_usb_py36/jetson_Iot.py --config config/config.yaml --no-camera

只跑状态机自测::

    python3 jetson_ai/lot_usb_py36/jetson_Iot.py --selftest

通信层实现见 ``gateway_communication/``。
"""
import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

# 允许以脚本方式运行（把 smart_parking_project 加入 sys.path）
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gateway_communication import (                           # noqa: E402
    jetson_nano_gateway_close,
    jetson_nano_gateway_connect,
    jetson_nano_property_post_to_gateway,
)

# YOLO 类别顺序（必须与训练时 data.yaml 的 names 顺序一致）
CLS_PARKED = 0
CLS_ILLEGAL = 1
CLASS_NAMES = {CLS_PARKED: "car_parked", CLS_ILLEGAL: "car_illegal"}
SNAPSHOT_NAME = re.compile(r"illegal_(\d{8})_(\d{6})\.jpg\Z")
PLATE_PREVIEW_FRESH_SEC = 2.0


# ---------------------------------------------------------------------------
# CSI 摄像头（课程第 3 章标准写法）
# ---------------------------------------------------------------------------
def gstreamer_pipeline(capture_width: int = 640, capture_height: int = 480,
                       display_width: int = 640, display_height: int = 480,
                       framerate: int = 30, flip_method: int = 0) -> str:
    """Jetson CSI 摄像头 GStreamer 管道。

    CSI 摄像头**不能**用 ``cv2.VideoCapture(0)``，必须走
    ``nvarguscamerasrc``。``flip_method``: 0=正常, 2=旋转 180°（摄像头装反时用）。
    """
    return (
        "nvarguscamerasrc ! "
        "video/x-raw(memory:NVMM), "
        "width=(int)%d, height=(int)%d, "
        "format=(string)NV12, framerate=(fraction)%d/1 ! "
        "nvvidconv flip-method=%d ! "
        "video/x-raw, width=(int)%d, height=(int)%d, format=(string)BGRx ! "
        "videoconvert ! "
        "video/x-raw, format=(string)BGR ! appsink drop=1 max-buffers=1"
        % (capture_width, capture_height, framerate,
           flip_method, display_width, display_height)
    )


def open_csi_camera(width: int, height: int, flip_method: int):
    """打开 CSI 摄像头；失败返回 None。"""
    import cv2
    pipe = gstreamer_pipeline(capture_width=width, capture_height=height,
                              display_width=width, display_height=height,
                              flip_method=flip_method)
    cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
    if not cap.isOpened():
        cap.release()
        return None
    return cap


# ---------------------------------------------------------------------------
# YOLOv5 ONNX 推理（cv2.dnn，与 HyperLPR 同一套引擎）
# ---------------------------------------------------------------------------
class YoloOnnxDetector:
    """YOLOv5 ONNX 检测器。

    用 ``cv2.dnn`` 而不是 PyTorch，原因：
      * Jetson Nano 4GB 装 torch 版本坑多、易 OOM
      * HyperLPR 本身就用 cv2.dnn，两个模型统一引擎，依赖最少

    ONNX 输出约定（ultralytics/yolov5 export.py 的默认导出）：
      形状 ``(1, 25200, 5 + num_classes)``，每行
      ``[cx, cy, w, h, obj_conf, cls0_conf, cls1_conf, ...]``，
      坐标为**输入尺寸（640×640）下的像素值**。
    """

    def __init__(self, onnx_path: str, input_size: int = 640,
                 conf_thres: float = 0.45, iou_thres: float = 0.45) -> None:
        import cv2
        if not os.path.isfile(onnx_path):
            raise FileNotFoundError("YOLO ONNX 模型不存在: %s" % onnx_path)
        self._cv2 = cv2
        self.net = cv2.dnn.readNetFromONNX(onnx_path)
        # Jetson 上可用 CUDA 后端；失败自动回落 CPU
        try:
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA)
        except Exception:
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        self.input_size = int(input_size)
        self.conf_thres = float(conf_thres)
        self.iou_thres = float(iou_thres)
        self._lock = threading.Lock()

    # -- 预处理：letterbox 到 (input_size, input_size)，灰边 114 -------------
    def _letterbox(self, img):
        cv2 = self._cv2
        h, w = img.shape[:2]
        s = min(self.input_size / float(h), self.input_size / float(w))
        nh, nw = int(round(h * s)), int(round(w * s))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        top = (self.input_size - nh) // 2
        bottom = self.input_size - nh - top
        left = (self.input_size - nw) // 2
        right = self.input_size - nw - left
        padded = cv2.copyMakeBorder(resized, top, bottom, left, right,
                                    cv2.BORDER_CONSTANT, value=(114, 114, 114))
        return padded, s, (left, top)

    def detect(self, frame_bgr) -> List[Tuple[float, float, float, float, float, int]]:
        """返回 ``[(x1, y1, x2, y2, conf, cls_id), ...]``（原图坐标）。

        兼容两种常见 ONNX 导出形状：
          * YOLOv5: ``(1, 25200, 5 + nc)``（第 5 列为 obj_conf，其后为类别分）
          * Ultralytics YOLOv8 / YOLOv5u: ``(1, 4 + nc, 8400)``（无 obj_conf）
        """
        import numpy as np

        cv2 = self._cv2
        blob_img, scale, (pad_x, pad_y) = self._letterbox(frame_bgr)
        blob = cv2.dnn.blobFromImage(blob_img, 1.0 / 255.0,
                                     (self.input_size, self.input_size),
                                     swapRB=True, crop=False)
        with self._lock:
            self.net.setInput(blob)
            out = self.net.forward()

        pred = out[0] if out.ndim == 3 else out
        transposed = pred.shape[0] < pred.shape[1]
        if transposed:
            pred = pred.T          # (N, C)
        has_obj = not transposed
        min_cols = 6 if has_obj else 5
        if pred.ndim != 2 or pred.shape[1] < min_cols:
            return []

        if has_obj:
            obj = pred[:, 4:5]
            cls_scores = pred[:, 5:]
            cls_ids = np.argmax(cls_scores, axis=1)
            confs = obj[:, 0] * cls_scores[np.arange(len(pred)), cls_ids]
        else:
            cls_scores = pred[:, 4:]
            cls_ids = np.argmax(cls_scores, axis=1)
            confs = cls_scores[np.arange(len(pred)), cls_ids]

        mask = confs >= self.conf_thres
        if not np.any(mask):
            return []

        filtered = pred[mask]
        f_confs = confs[mask]
        f_cls = cls_ids[mask]

        boxes, scores, class_ids = [], [], []
        h, w = frame_bgr.shape[:2]
        for row, conf, cls_id in zip(filtered, f_confs, f_cls):
            cx, cy, bw, bh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            x1 = max(0.0, min((cx - bw / 2.0 - pad_x) / scale, w - 1.0))
            y1 = max(0.0, min((cy - bh / 2.0 - pad_y) / scale, h - 1.0))
            x2 = max(0.0, min((cx + bw / 2.0 - pad_x) / scale, w - 1.0))
            y2 = max(0.0, min((cy + bh / 2.0 - pad_y) / scale, h - 1.0))
            if x2 <= x1 or y2 <= y1:
                continue
            boxes.append([int(x1), int(y1), int(x2 - x1), int(y2 - y1)])
            scores.append(float(conf))
            class_ids.append(int(cls_id))

        if not boxes:
            return []

        idxs = cv2.dnn.NMSBoxes(boxes, scores, self.conf_thres, self.iou_thres)
        if len(idxs) == 0:
            return []
        results: List[Tuple[float, float, float, float, float, int]] = []
        for i in _flatten(idxs):
            x, y, bw2, bh2 = boxes[i]
            results.append((float(x), float(y), float(x + bw2), float(y + bh2),
                            float(scores[i]), int(class_ids[i])))
        return results


def _flatten(idxs) -> List[int]:
    """兼容不同 OpenCV 版本 NMSBoxes 的返回形状。"""
    out: List[int] = []
    for item in idxs:
        if isinstance(item, (list, tuple)):
            out.extend(int(v) for v in item)
        else:
            out.append(int(item))
    return out


# ---------------------------------------------------------------------------
# 车牌识别（HyperLPR）
# ---------------------------------------------------------------------------
class PlateRecognizer:
    """车牌识别封装：默认 HyperLPR3，加载失败时回退旧版 HyperLPR。

    HyperLPR3 返回 ``[plate_code, rec_confidence, plate_type, det_box]``；
    旧版返回 ``[(plate_code, rec_confidence, ...), ...]``。
    本类统一做候选筛选、滑动窗口投票，并保存最近一次车牌框供预览绘制。
    """

    def __init__(self, conf_thres: float = 0.7, vote_frames: int = 3,
                 backend: str = "hyperlpr3", runtime: str = "",
                 detect_level: str = "low") -> None:
        self.conf_thres = float(conf_thres)
        self.vote_frames = max(1, int(vote_frames))
        self._recent = deque(maxlen=max(5, self.vote_frames * 2))
        self._last_error_log = 0.0
        self._backend = (backend or "hyperlpr3").strip().lower()
        if self._backend in ("v3", "3", "lpr3", "hyperlpr"):
            self._backend = "hyperlpr3"
        if self._backend not in ("hyperlpr3", "legacy"):
            self._backend = "hyperlpr3"
        self._runtime = os.path.expanduser(os.path.expandvars(str(runtime or ""))).strip()
        self._detect_level = str(detect_level or "low").strip().lower()
        self._catcher = None
        self._recognize = None
        self.last_box: Optional[Tuple[int, int, int, int]] = None
        self.last_conf = 0.0
        self.last_plate_type: Optional[int] = None

    def _log_error(self, label: str, exc: Exception) -> None:
        now = time.time()
        if now - self._last_error_log >= 5.0:
            print("[车牌] %s: %s" % (label, exc))
            self._last_error_log = now

    def _ensure_loaded(self) -> None:
        if self._backend == "hyperlpr3":
            if self._catcher is not None:
                return
            try:
                if self._runtime and os.path.isdir(self._runtime) and self._runtime not in sys.path:
                    sys.path.insert(0, self._runtime)
                import hyperlpr3 as lpr3
                level = 1 if self._detect_level in ("high", "1", "true", "yes") else 0
                self._catcher = lpr3.LicensePlateCatcher(detect_level=level)
                print("[车牌] 后端: HyperLPR3 (detect_level=%s)" % self._detect_level)
                return
            except Exception as exc:
                print("[车牌] HyperLPR3 加载失败: %s；回退旧版 HyperLPR" % exc)
                self._backend = "legacy"

        if self._backend == "legacy" and self._recognize is None:
            from hyperlpr import HyperLPR_plate_recognition
            self._recognize = HyperLPR_plate_recognition
            print("[车牌] 后端: 旧版 HyperLPR")

    @staticmethod
    def _to_result_items(result) -> list:
        items = []
        for item in result or []:
            if hasattr(item, "to_result"):
                item = item.to_result()
            if item:
                items.append(item)
        return items

    def _save_box(self, box) -> None:
        self.last_box = None
        if box is None:
            return
        try:
            vals = list(box)
            if len(vals) == 4 and all(not isinstance(v, (list, tuple)) for v in vals):
                self.last_box = (int(round(float(vals[0]))), int(round(float(vals[1]))),
                                 int(round(float(vals[2]))), int(round(float(vals[3]))))
            elif len(vals) == 4 and all(isinstance(v, (list, tuple)) and len(v) == 2 for v in vals):
                xs = [float(v[0]) for v in vals]
                ys = [float(v[1]) for v in vals]
                self.last_box = (int(round(min(xs))), int(round(min(ys))),
                                 int(round(max(xs))), int(round(max(ys))))
        except (TypeError, ValueError, IndexError):
            self.last_box = None

    def _select_result(self, result, use_box: bool):
        best = None
        for item in self._to_result_items(result):
            cand = str(item[0]).strip()
            conf = float(item[1]) if len(item) > 1 else 0.0
            if not cand or conf < self.conf_thres:
                continue
            plate_type = item[2] if len(item) > 2 else None
            box = item[3] if (use_box and len(item) > 3) else None
            if best is None or conf > best[0]:
                best = (conf, cand, plate_type, box)
        if best is None:
            return None
        conf, cand, plate_type, box = best
        self.last_conf = conf
        self.last_plate_type = plate_type
        if use_box:
            self._save_box(box)
        return cand, conf

    def feed(self, frame_bgr) -> Optional[str]:
        """喂一帧，返回"已确认"的车牌号；未确认返回 None。"""
        plate, _ = self.feed_with_presence(frame_bgr)
        return plate

    def feed_with_presence(self, frame_bgr) -> Tuple[Optional[str], bool]:
        """喂一帧，返回 ``(confirmed_plate, plate_detected_in_frame)``。"""
        confirmed, candidate = self.observe(frame_bgr)
        return confirmed, bool(candidate)

    def observe(self, frame_bgr) -> Tuple[Optional[str], str]:
        """返回已确认的车牌和本帧识别出的候选车牌。"""
        self._ensure_loaded()
        self.last_box = None
        self.last_conf = 0.0
        self.last_plate_type = None

        try:
            if self._backend == "hyperlpr3":
                result = self._catcher(frame_bgr)
                found = self._select_result(result, use_box=True)
            else:
                import cv2
                frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
                result = self._recognize(frame_rgb)
                found = self._select_result(result, use_box=False)
        except Exception as exc:
            self._log_error("车牌识别异常", exc)
            self._recent.append("")
            return None, ""

        if found is None:
            self._recent.append("")
            return None, ""

        plate = found[0]
        # 滑动窗口投票：允许中间偶尔漏一帧或 OCR 抖动，不再要求严格连续。
        self._recent.append(plate)
        if self._recent.count(plate) >= self.vote_frames:
            self._recent.clear()      # 确认后清零，避免同一次停留反复触发
            return plate, plate
        return None, plate

    def reset(self) -> None:
        self._recent.clear()
        self.last_box = None
        self.last_conf = 0.0
        self.last_plate_type = None


# ---------------------------------------------------------------------------
# 业务状态机（纯逻辑，可单测）
# ---------------------------------------------------------------------------
class LotStateMachine:
    """车牌进出场 + 车位占用 + 违停 的判定核心。

    与摄像头/网络解耦，线程安全，便于单测。所有时间单位均为秒。
    """

    def __init__(self, leave_reset_sec: float = 5.0,
                 illegal_dwell_sec: float = 3.0,
                 illegal_cooldown_sec: float = 30.0,
                 spot_debounce_frames: int = 3,
                 spot_min_report_sec: float = 2.0) -> None:
        self._lock = threading.RLock()
        self.leave_reset_sec = float(leave_reset_sec)
        self.illegal_dwell_sec = float(illegal_dwell_sec)
        self.illegal_cooldown_sec = float(illegal_cooldown_sec)

        # 车位去抖：连续 N 帧占用数一致才认定变化，且两次上报至少间隔若干秒。
        # 摄像头对着非停车场景时 YOLO 会偶发误检/丢失，框数在 0/1 之间抖动，
        # 若不做去抖会每秒上报多次，导致云端刷屏、STM32 LCD 闪烁。
        self.spot_debounce_frames = max(1, int(spot_debounce_frames))
        self.spot_min_report_sec = max(0.0, float(spot_min_report_sec))

        self.last_plate = ""
        self.last_event_time = ""
        self._last_seen_ts = 0.0
        self._plate_active = False       # 车牌当前是否在画面中

        self.occupied_count = 0
        self.spot_occupied = False
        self.parking_regular = True
        self.illegal_plate = ""
        self.illegal_snapshot = ""

        self._illegal_since = 0.0
        self._last_illegal_report = 0.0

        # 车位去抖内部状态
        self._spot_candidate = 0         # 当前候选占用数
        self._spot_hits = 0              # 候选值已连续出现次数
        self._last_spot_report = 0.0     # 上次车位上报时刻

    # -- 车牌 -----------------------------------------------------------
    def on_plate(self, plate: str, now: float) -> Optional[Dict[str, Any]]:
        """收到"已确认"的车牌。

        * 首次出现 → 返回进场事件
        * 同一车牌再次出现（仍在画面中）→ None（不重复上报）
        * 车牌变了 → 返回新进场事件
        """
        if not plate:
            return None
        with self._lock:
            self._last_seen_ts = now

            if self._plate_active and plate == self.last_plate:
                return None                  # 同一辆车还在画面里，不重复报

            self._plate_active = True
            self.last_plate = plate
            self.last_event_time = _fmt_time(now)
            self.occupied_count += 1
            self.spot_occupied = self.occupied_count > 0
            return {"type": "entry", "plate": plate, "event_time": self.last_event_time}

    def tick(self, now: float) -> Optional[Dict[str, Any]]:
        """每轮调用；判定车牌是否已离开画面。"""
        with self._lock:
            if not self._plate_active or not self.last_plate:
                return None
            if (now - self._last_seen_ts) < self.leave_reset_sec:
                return None
            # 连续 N 秒没再识别到 → 判定离场
            plate = self.last_plate
            self._plate_active = False
            self._last_seen_ts = 0.0
            self.last_event_time = _fmt_time(now)
            if self.occupied_count > 0:
                self.occupied_count -= 1
            self.spot_occupied = self.occupied_count > 0
            return {"type": "exit", "plate": plate, "event_time": self.last_event_time}

    def mark_plate_seen(self, plate: str, now: float) -> None:
        """只有同一个车牌再次出现时才延长该车牌的有效期。"""
        with self._lock:
            if self._plate_active and plate == self.last_plate:
                self._last_seen_ts = now

    def plate_preview(self, now: float) -> Dict[str, str]:
        with self._lock:
            if self._plate_active and now - self._last_seen_ts < PLATE_PREVIEW_FRESH_SEC:
                return {"plateNumber": self.last_plate, "lastSeen": _fmt_time(self._last_seen_ts)}
        return {"plateNumber": "", "lastSeen": ""}

    # -- 车位 -----------------------------------------------------------
    def on_detections(self, detections, now: float, total_spots: int = 3) -> Dict[str, Any]:
        """根据 YOLO 结果检测违停；车位空闲数由车牌进出场事件维护。

        车来了在 on_plate() 中 occupied_count += 1，车走了在 tick() 中
        occupied_count -= 1；freeSpots = totalSpots - occupied_count。
        不再用 YOLO 车辆框数覆盖这个计数，否则会与进出场记录不一致。
        """
        with self._lock:
            events: Dict[str, Any] = {"spot_changed": False, "illegal_changed": False, "illegal_plate_changed": False}
            self.spot_occupied = self.occupied_count > 0
            has_illegal = any(int(d[5]) == CLS_ILLEGAL for d in detections)

            # 违停判定：持续 dwell 秒才报，且受 cooldown 限制
            if has_illegal:
                if self._illegal_since == 0.0:
                    self._illegal_since = now
                dwelled = (now - self._illegal_since) >= self.illegal_dwell_sec
                cooled = (now - self._last_illegal_report) >= self.illegal_cooldown_sec
                if dwelled and cooled and self.parking_regular:
                    self.parking_regular = False
                    self.illegal_plate = self.plate_preview(now)["plateNumber"] if len(detections) == 1 else ""
                    self._last_illegal_report = now
                    events["illegal_changed"] = True
                elif not self.parking_regular and not self.illegal_plate and len(detections) == 1:
                    self.illegal_plate = self.plate_preview(now)["plateNumber"]
                    events["illegal_plate_changed"] = bool(self.illegal_plate)
            else:
                self._illegal_since = 0.0
                if not self.parking_regular:
                    self.parking_regular = True
                    self.illegal_plate = ""
                    events["illegal_changed"] = True

            events["occupied"] = self.spot_occupied
            events["occupied_count"] = self.occupied_count
            events["parking_regular"] = self.parking_regular
            events["illegal_plate"] = self.illegal_plate
            return events

    # -- 上报载荷 -------------------------------------------------------
    def env_properties(self, total_spots: int = 3) -> Dict[str, Any]:
        """EnvParkingMonitor 上报载荷（按车牌进出场事件扣减空闲车位）。"""
        with self._lock:
            cap = max(1, int(total_spots))
            occ = min(cap, self.occupied_count)
            return {
                "totalSpots": cap,
                "freeSpots": max(0, cap - occ),
            }

    def vehicle_properties(self, plate: str, event_time: str) -> Dict[str, Any]:
        """VehicleAccessMonitorControl 车牌事件载荷。"""
        return {"plateNumber": plate, "eventTime": event_time}

    def illegal_properties(self, snapshot: Optional[str] = None) -> Dict[str, Any]:
        """VehicleMonitorControl 违停上报；eventTime 留给车牌进出场。"""
        with self._lock:
            if snapshot is not None:
                self.illegal_snapshot = snapshot
            return {
                "parkingRegular": self.parking_regular,
                "illegalPlate": self.illegal_plate,
                "snapshot": self.illegal_snapshot,
            }

    def vehicle_access_query_state(self) -> Dict[str, Any]:
        """VehicleAccessMonitorControl 的 prop_get 应答。"""
        with self._lock:
            return {
                "plateNumber": self.last_plate,
                "eventTime": self.last_event_time,
            }

    def vehicle_monitor_query_state(self) -> Dict[str, Any]:
        """VehicleMonitorControl 的 prop_get 应答。"""
        with self._lock:
            return {
                "parkingRegular": self.parking_regular,
                "illegalPlate": self.illegal_plate,
                "snapshot": self.illegal_snapshot,
            }


def _fmt_time(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts else None))


# ---------------------------------------------------------------------------
# 轻量 MJPEG 推流与违停抓拍 HTTP 服务（标准库零依赖）
# ---------------------------------------------------------------------------
class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_stream_server(app: "JetsonLotApp", port: int) -> Optional[_ReusableHTTPServer]:
    snapshot_dir = app.snapshot_dir

    class StreamHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_body(self, body: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                body = json.dumps({"status": "ok", "device": "jetson_gate"}).encode("utf-8")
                self._send_body(body, "application/json; charset=utf-8")
                return

            if path == "/plate":
                body = json.dumps(app.state.plate_preview(time.time())).encode("utf-8")
                self._send_body(body, "application/json")
                return

            if path == "/video_feed":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while not app._stop.is_set():
                        jpg = app._get_jpeg()
                        if jpg:
                            header = (
                                b"--frame\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                + ("Content-Length: %d\r\n\r\n" % len(jpg)).encode("ascii")
                            )
                            self.wfile.write(header + jpg + b"\r\n")
                        time.sleep(0.08)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            if path == "/snapshots":
                try:
                    with os.scandir(snapshot_dir) as files:
                        names = sorted((entry.name for entry in files
                                        if SNAPSHOT_NAME.fullmatch(entry.name)
                                        and entry.is_file(follow_symlinks=False)), reverse=True)
                except FileNotFoundError:
                    names = []
                self._send_body(json.dumps(names[:20]).encode("utf-8"), "application/json")
                return

            if path.startswith("/snapshots/"):
                name = os.path.basename(path[len("/snapshots/"):])
                fpath = os.path.join(snapshot_dir, name) if name else ""
                if not name or not os.path.isfile(fpath):
                    self.send_response(404)
                    self.end_headers()
                    return
                with open(fpath, "rb") as fh:
                    data = fh.read()
                self._send_body(data, "image/jpeg")
                return

            self.send_response(404)
            self.end_headers()

    try:
        httpd = _ReusableHTTPServer(("0.0.0.0", int(port)), StreamHandler)
    except OSError as exc:
        print("[警告] 视频推流 HTTP 服务启动失败 (:%d): %s" % (port, exc))
        return None
    t = threading.Thread(target=httpd.serve_forever, name="mjpeg-http", daemon=True)
    t.start()
    return httpd


def _resolve_model_path(raw_path: str) -> str:
    if not raw_path or os.path.isabs(raw_path) or os.path.isfile(raw_path):
        return raw_path
    for base in (_HERE, _ROOT):
        cand = os.path.join(base, raw_path)
        if os.path.isfile(cand):
            return cand
    return raw_path


# ---------------------------------------------------------------------------
# 主程序
# ---------------------------------------------------------------------------
class JetsonLotApp:
    def __init__(self, cfg: Dict[str, Any], no_camera: bool = False) -> None:
        self.cfg = cfg
        jcfg = cfg.get("jetson") or {}
        pcfg = cfg.get("parking_rules") or {}

        self.host = str(jcfg.get("gateway_ip", "127.0.0.1"))
        self.port = int(jcfg.get("gateway_port", 8086))
        self.stream_port = int(jcfg.get("lot_stream_port", 5002))
        self.total_spots = int(pcfg.get("total_spots", 3))
        self.report_interval = max(0.2, float(jcfg.get("property_report_interval_sec", 2.0)))

        self.cam_w = int(jcfg.get("camera_width", 640))
        self.cam_h = int(jcfg.get("camera_height", 480))
        self.flip = int(jcfg.get("camera_flip_method", 0))

        self.snapshot_dir = os.path.join(_HERE, "snapshots")
        self.no_camera = no_camera
        self._frame: Optional[Any] = None
        self._frame_lock = threading.Lock()
        self._frame_seq = 0
        self._preview_jpeg: Optional[bytes] = None
        self._preview_at = 0.0
        self._plate_box: Optional[Tuple[int, int, int, int]] = None
        self._plate_box_at = 0.0
        self._plate_box_label = ""
        self._plate_box_conf = 0.0
        self._plate_font = None
        self._plate_font_checked = False
        self._stop = threading.Event()
        self._httpd: Optional[_ReusableHTTPServer] = None

        self.state = LotStateMachine(
            leave_reset_sec=float(jcfg.get("plate_leave_reset_sec", 5)),
            illegal_dwell_sec=float(jcfg.get("illegal_dwell_sec", 3.0)),
            illegal_cooldown_sec=float(jcfg.get("illegal_cooldown_sec", 30)),
            spot_debounce_frames=int(jcfg.get("spot_debounce_frames", 3)),
            spot_min_report_sec=float(jcfg.get("spot_min_report_sec", 2.0)),
        )
        self.plate_max_fps = max(0.2, float(jcfg.get("plate_max_fps", 2.0)))
        self.plate_rec = PlateRecognizer(
            conf_thres=float(jcfg.get("plate_conf_thres", 0.7)),
            vote_frames=int(jcfg.get("plate_vote_frames", 3)),
            backend=str(jcfg.get("plate_backend", "hyperlpr3")),
            runtime=str(jcfg.get("hyperlpr3_runtime", "/home/jetson/hyperlpr3_runtime")),
            detect_level=str(jcfg.get("hyperlpr3_detect_level", "low")),
        )
        self.detector: Optional[YoloOnnxDetector] = None
        self._yolo_cfg = {
            "onnx_path": _resolve_model_path(str(jcfg.get("yolo_onnx_path", "models/best.onnx"))),
            "input_size": int(jcfg.get("yolo_input_size", 640)),
            "conf_thres": float(jcfg.get("yolo_conf_thres", 0.45)),
            "iou_thres": float(jcfg.get("yolo_iou_thres", 0.45)),
            "max_fps": float(jcfg.get("yolo_max_fps", 2.5)),
        }

    # -- 网络 -----------------------------------------------------------
    def _service_properties(self, service_id: str) -> Dict[str, Any]:
        """供 gateway_communication 的 prop_get 处理函数读取当前属性状态。"""
        if service_id == "EnvironmentMonitorControl":
            return self.state.env_properties(self.total_spots)
        if service_id == "VehicleAccessMonitorControl":
            return self.state.vehicle_access_query_state()
        if service_id == "VehicleMonitorControl":
            return self.state.vehicle_monitor_query_state()
        return {}

    # -- 线程：采集 & 编码 ----------------------------------------------
    def _capture_loop(self, cap) -> None:
        while not self._stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue
            with self._frame_lock:
                self._frame = frame
                self._frame_seq += 1

    def _get_frame(self):
        with self._frame_lock:
            return None if self._frame is None else self._frame.copy()

    @staticmethod
    def _encode_jpeg(frame) -> Optional[bytes]:
        if frame is None:
            return None
        try:
            import cv2
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            return buf.tobytes() if ok else None
        except Exception:
            return None

    def _get_jpeg(self) -> Optional[bytes]:
        with self._frame_lock:
            if self._preview_jpeg is not None and time.monotonic() - self._preview_at < 2.0:
                return self._preview_jpeg
        return self._encode_jpeg(self._get_frame())

    def _draw_plate_text(self, img, text: str, x: int, y: int,
                         color=(255, 170, 0)) -> None:
        """只绘制白色车牌号文字；不加任何标签背景框。"""
        import cv2
        if not text:
            return
        if not self._plate_font_checked:
            self._plate_font_checked = True
            for font_path in (
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
            ):
                if not os.path.exists(font_path):
                    continue
                try:
                    ft = cv2.freetype.createFreeType2()
                    ft.loadFontData(fontFileName=font_path, id=0)
                    self._plate_font = ft
                    break
                except Exception:
                    self._plate_font = None
        if self._plate_font is None:
            (tw, th), _base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            x = max(0, min(int(x), img.shape[1] - tw))
            y = max(0, min(int(y), img.shape[0] - th))
            cv2.putText(img, text, (x, y + th), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(img, text, (x, y + th), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (255, 255, 255), 1, cv2.LINE_AA)
            return
        try:
            (tw, th), _base = self._plate_font.getTextSize(text, 16, 1)
            x = max(0, min(int(x), img.shape[1] - tw))
            y = max(0, min(int(y), img.shape[0] - th))
            # 黑色细描边只用于保证白字在浅色车身上可见，不是矩形背景。
            self._plate_font.putText(img, text, (x, y + th), 16,
                                     (0, 0, 0), 3, cv2.LINE_AA, False)
            self._plate_font.putText(img, text, (x, y + th), 16,
                                     (255, 255, 255), 1, cv2.LINE_AA, False)
        except Exception:
            self._plate_font = None

    def _update_preview(self, frame, detections) -> None:
        import cv2

        preview = frame.copy()
        for x1, y1, x2, y2, confidence, class_id in detections:
            label = "%s %.0f%%" % (CLASS_NAMES.get(class_id, "vehicle"), confidence * 100)
            color = (0, 60, 255) if class_id == CLS_ILLEGAL else (40, 220, 40)
            x, y = int(x1), int(y1)
            cv2.rectangle(preview, (x, y), (int(x2), int(y2)), color, 2)
            (width, height), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            top = max(0, y - height - baseline - 6)
            left = max(0, min(x, preview.shape[1] - width - 6))
            cv2.rectangle(preview, (left, top), (left + width + 6, top + height + baseline + 6), color, -1)
            cv2.putText(preview, label, (left + 3, top + height + 3), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (0, 0, 0), 1, cv2.LINE_AA)
        now = time.time()
        with self._frame_lock:
            pbox = self._plate_box
            pbox_at = self._plate_box_at
            pbox_label = self._plate_box_label
        if pbox is not None and now - pbox_at <= 1.0:
            h, w = preview.shape[:2]
            px1 = max(0, min(w - 1, int(pbox[0])))
            py1 = max(0, min(h - 1, int(pbox[1])))
            px2 = max(0, min(w - 1, int(pbox[2])))
            py2 = max(0, min(h - 1, int(pbox[3])))
            plate_label = str(pbox_label or "").strip()
            pcolor = (255, 170, 0)
            if plate_label:
                ptop = max(0, py1 - 20)
                pleft = max(0, min(px1, w - 100))
                self._draw_plate_text(preview, plate_label, pleft, ptop, pcolor)
        jpeg = self._encode_jpeg(preview)
        if jpeg is not None:
            with self._frame_lock:
                self._preview_jpeg = jpeg
                self._preview_at = time.monotonic()

    def _save_snapshot(self, frame) -> str:
        try:
            import cv2
            os.makedirs(self.snapshot_dir, exist_ok=True)
            name = "illegal_%s.jpg" % time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(self.snapshot_dir, name)
            if cv2.imwrite(path, frame):
                return name
        except Exception as exc:
            print("[警告] 保存违停抓拍失败: %s" % exc)
        return ""

    # -- 线程：车牌 -----------------------------------------------------
    def _plate_loop(self) -> None:
        last_seq = -1
        interval = 1.0 / max(0.2, self.plate_max_fps)
        next_allowed = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now < next_allowed:
                time.sleep(min(0.05, next_allowed - now))
                continue
            with self._frame_lock:
                frame = None if self._frame is None else self._frame.copy()
                seq = self._frame_seq
            if frame is None or seq == last_seq:
                time.sleep(0.05)
                continue
            last_seq = seq
            next_allowed = now + interval
            try:
                plate, candidate = self.plate_rec.observe(frame)
            except Exception as exc:
                print("[车牌] 识别异常: %s" % exc)
                time.sleep(0.2)
                continue
            now = time.time()
            box = self.plate_rec.last_box
            conf = self.plate_rec.last_conf
            if box is not None:
                with self._frame_lock:
                    self._plate_box = box
                    self._plate_box_at = now
                    self._plate_box_label = plate or candidate
                    self._plate_box_conf = conf
            else:
                with self._frame_lock:
                    self._plate_box = None
                    self._plate_box_at = 0.0
                    self._plate_box_label = ""
                    self._plate_box_conf = 0.0
            if plate:
                ev = self.state.on_plate(plate, now)
                if ev:
                    print("[%s] 车牌确认: %s" % (_fmt_time(), plate))
                    jetson_nano_property_post_to_gateway("VehicleAccessMonitorControl",
                               self.state.vehicle_properties(ev["plate"], ev["event_time"]))
                    # 车位状态随车牌进场一起刷新（让大屏立刻有反馈）
                    jetson_nano_property_post_to_gateway("EnvironmentMonitorControl",
                               self.state.env_properties(self.total_spots))
            elif candidate:
                self.state.mark_plate_seen(candidate, now)

    # -- 线程：YOLO -----------------------------------------------------
    def _yolo_loop(self) -> None:
        if self.detector is None:  
            return
        interval = 1.0 / max(0.1, self._yolo_cfg["max_fps"])
        last_seq = -1
        while not self._stop.is_set():
            start = time.time()
            with self._frame_lock:
                frame = None if self._frame is None else self._frame.copy()
                seq = self._frame_seq
            if frame is None or seq == last_seq:
                time.sleep(0.05)
                continue
            last_seq = seq
            try:
                dets = self.detector.detect(frame)
            except Exception as exc:
                print("[YOLO] 推理异常: %s" % exc)
                time.sleep(0.2)
                continue

            now = time.time()
            ev = self.state.on_detections(dets, now, total_spots=self.total_spots)
            if ev.get("spot_changed"):
                jetson_nano_property_post_to_gateway("EnvironmentMonitorControl",
                           self.state.env_properties(self.total_spots))
            if ev.get("illegal_changed"):
                snap = self._save_snapshot(frame) if not ev["parking_regular"] else ""
                jetson_nano_property_post_to_gateway("VehicleMonitorControl",
                           self.state.illegal_properties(snapshot=snap))
                print("[%s] 违停状态变化: regular=%s illegalPlate=%s snapshot=%s" % (
                    _fmt_time(now), ev["parking_regular"], ev["illegal_plate"] or "-", snap or "-"))
            elif ev.get("illegal_plate_changed"):
                jetson_nano_property_post_to_gateway("VehicleMonitorControl", {"illegalPlate": ev["illegal_plate"]})

            self._update_preview(frame, dets)
            elapsed = time.time() - start
            if elapsed < interval:
                time.sleep(interval - elapsed)

    # -- 线程：离场检测 -------------------------------------------------
    def _tick_loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.5)
            ev = self.state.tick(time.time())
            if ev:
                print("[%s] 车牌离开画面 %s，判定出场" % (
                    _fmt_time(), ev["plate"]))
                # 同一车牌 + 新 eventTime → 规则引擎走"出场结算"分支
                jetson_nano_property_post_to_gateway("VehicleAccessMonitorControl",
                           self.state.vehicle_properties(ev["plate"], ev["event_time"]))
                jetson_nano_property_post_to_gateway("EnvironmentMonitorControl",
                           self.state.env_properties(self.total_spots))

    # -- 线程：定时会上报本机全部属性 --------------------------------
    def _property_report_loop(self) -> None:
        while not self._stop.is_set():
            jetson_nano_property_post_to_gateway(
                "VehicleAccessMonitorControl",
                self.state.vehicle_access_query_state())
            jetson_nano_property_post_to_gateway(
                "VehicleMonitorControl",
                self.state.illegal_properties())
            jetson_nano_property_post_to_gateway(
                "EnvironmentMonitorControl",
                self.state.env_properties(self.total_spots))
            self._stop.wait(self.report_interval)

    # -- 运行 -----------------------------------------------------------
    def run(self) -> None:
        print("=" * 62)
        print("路线 C · Jetson 单进程双模型停车场终端")
        print("  网关      : %s:%d" % (self.host, self.port))
        print("  设备身份  : jetson_gate")
        print("  车位总数  : %d" % self.total_spots)
        print("  视频与抓拍: %d (/video_feed, /snapshots)" % self.stream_port)
        print("  摄像头    : %s" % ("禁用（--no-camera）" if self.no_camera else "CSI"))
        print("=" * 62)

        # YOLO 模型（缺失时降级为"无违停检测"，车牌仍可用）
        if not self.no_camera:
            try:
                yolo_init = {k: v for k, v in self._yolo_cfg.items() if k != "max_fps"}
                self.detector = YoloOnnxDetector(**yolo_init)
                print("[启动] YOLO ONNX 已加载: %s" % self._yolo_cfg["onnx_path"])
            except Exception as exc:
                print("[警告] YOLO 模型加载失败，违停检测将不可用: %s" % exc)
                self.detector = None

        jetson_nano_gateway_connect(
            self.host,
            self.port,
            self._service_properties,
        )
        print("[启动] 已连接网关，dev_duties 已发送")

        self._httpd = _start_stream_server(self, self.stream_port)
        if self._httpd is not None:
            print("[启动] HTTP 推流/抓拍服务已监听 :%d" % self.stream_port)

        # 初始车位状态上报一次
        jetson_nano_property_post_to_gateway("EnvironmentMonitorControl", self.state.env_properties(self.total_spots))

        cap = None
        threads: List[threading.Thread] = []
        if not self.no_camera:
            cap = open_csi_camera(self.cam_w, self.cam_h, self.flip)
            if cap is None:
                print("[错误] CSI 摄像头打开失败。")
                print("       检查：① 排线金手指朝下并插到底 ② 是否 Jetson 原厂镜像")
                print("       临时无摄像头调试可加 --no-camera")
                if self._httpd is not None:
                    self._httpd.shutdown()
                    self._httpd.server_close()
                jetson_nano_gateway_close()
                return
            print("[启动] CSI 摄像头已打开 %dx%d flip=%d" % (self.cam_w, self.cam_h, self.flip))
            threads.append(threading.Thread(target=self._capture_loop, args=(cap,),
                                            name="capture", daemon=True))
            threads.append(threading.Thread(target=self._plate_loop,
                                            name="plate", daemon=True))
            threads.append(threading.Thread(target=self._yolo_loop,
                                            name="yolo", daemon=True))
        threads.append(threading.Thread(target=self._tick_loop, name="tick", daemon=True))
        threads.append(threading.Thread(target=self._property_report_loop,
                                        name="property-report", daemon=True))

        for t in threads:
            t.start()
        print("[启动] 运行中，Ctrl+C 退出")

        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("\n[退出] 收到 Ctrl+C")
        finally:
            self._stop.set()
            if self._httpd is not None:
                try:
                    self._httpd.shutdown()
                    self._httpd.server_close()
                except Exception:
                    pass
            jetson_nano_gateway_close()
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
def load_config(path: Optional[str]) -> Dict[str, Any]:
    import yaml
    if path is None:
        candidates = (
            "config/config.yaml",
            "config/config.example.yaml",
            os.path.join(_ROOT, "config", "config.yaml"),
            os.path.join(_ROOT, "config", "config.example.yaml"),
        )
        for cand in candidates:
            if os.path.isfile(cand):
                path = cand
                break
        else:
            raise SystemExit("找不到配置文件，请用 --config 指定")
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def main() -> None:
    ap = argparse.ArgumentParser(description="路线 C Jetson 单进程双模型终端")
    ap.add_argument("--config", default=None, help="配置文件路径")
    ap.add_argument("--no-camera", action="store_true",
                    help="不打开摄像头（仅验证网络与上报逻辑）")
    ap.add_argument("--selftest", action="store_true",
                    help="只跑状态机自测，不连网关")
    args = ap.parse_args()

    if args.selftest:
        _selftest()
        return

    cfg = load_config(args.config)
    JetsonLotApp(cfg, no_camera=args.no_camera).run()


def _selftest() -> None:
    """状态机自测：无需摄像头/网络，验证进出场与违停判定。"""
    print("=== LotStateMachine 自测 ===")
    sm = LotStateMachine(leave_reset_sec=5.0, illegal_dwell_sec=3.0)

    t = 1000.0
    ev = sm.on_plate("浙A88888", t)
    assert ev and ev["type"] == "entry", "首次识别应产生进场事件"
    assert sm.env_properties(total_spots=3)["freeSpots"] == 2, "进场后空闲车位应减 1"
    print("[OK] 进场事件:", ev)

    assert sm.on_plate("浙A88888", t + 1) is None, "同一车牌不应重复进场"
    print("[OK] 同车牌不重复上报")

    assert sm.tick(t + 3) is None, "未到离场阈值不应出场"
    print("[OK] 未超时不出场")

    ev = sm.tick(t + 7)
    assert ev and ev["type"] == "exit", "超过 5s 应判定出场"
    assert sm.env_properties(total_spots=3)["freeSpots"] == 3, "出场后空闲车位应加 1"
    print("[OK] 出场事件:", ev)

    # 车位：以车辆进出场事件计数为准，不再由 YOLO 框数覆盖。
    env = sm.env_properties(total_spots=3)
    assert env == {"totalSpots": 3, "freeSpots": 3}, "无在停车辆应为 3/3 空闲"
    print("[OK] 无在停车辆=3/3 空闲")

    sm.on_plate("浙A66666", t + 10)
    env = sm.env_properties(total_spots=3)
    assert env == {"totalSpots": 3, "freeSpots": 2}, "入场后应为 2/3 空闲"
    print("[OK] 入场后 freeSpots-1")
    sm.tick(t + 20)
    env = sm.env_properties(total_spots=3)
    assert env == {"totalSpots": 3, "freeSpots": 3}, "出场后应恢复 3/3 空闲"
    print("[OK] 出场后 freeSpots+1")

    # 违停：需持续 dwell 秒
    r = sm.on_detections([(10, 10, 100, 100, 0.9, CLS_ILLEGAL)], t + 13, total_spots=3)
    assert r["parking_regular"] is True, "刚检测到违停不应立即报警（需 dwell）"
    print("[OK] 违停未达 dwell 不报警")

    r = sm.on_detections([(10, 10, 100, 100, 0.9, CLS_ILLEGAL)], t + 17, total_spots=3)
    assert r["parking_regular"] is False, "持续违停应报警"
    print("[OK] 违停达 dwell 报警")

    sm.illegal_properties(snapshot="illegal_20261226_170000.jpg")
    assert sm.vehicle_monitor_query_state()["snapshot"] == "illegal_20261226_170000.jpg", "snapshot 属性应可查询"
    print("[OK] snapshot 属性可查询")

    # 恢复
    r = sm.on_detections([(10, 10, 100, 100, 0.9, CLS_PARKED)], t + 21, total_spots=3)
    assert r["parking_regular"] is True, "回到正常应清除违停"
    sm.illegal_properties(snapshot="")
    assert sm.vehicle_monitor_query_state()["snapshot"] == "", "恢复正常后 snapshot 应清空"
    print("[OK] 恢复正常清除违停与 snapshot")

    print("\n全部自测通过 [OK]")


if __name__ == "__main__":
    main()
