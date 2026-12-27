#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
独立演示：CSI 摄像头 + YOLOv5 ONNX + cv2.dnn，不连网关。

用于单独验证 YOLO 模型的实际检测效果：不启动 TCP 客户端，不需要网关在线，
浏览器直接看带检测框的实时画面。

用法:
  python3 demo_yolo.py                          # 默认 CUDA FP16（最快）
  python3 demo_yolo.py --backend cuda           # CUDA FP32
  python3 demo_yolo.py --backend cpu            # CPU（很慢，用于对比）
  python3 demo_yolo.py --onnx ../models/best.onnx
  python3 demo_yolo.py --save-dir snaps --save-interval 3
  python3 demo_yolo.py --duration 30            # 30 秒后自动退出

然后浏览器打开 http://<jetson-ip>:5002/
"""
import argparse
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

# 以脚本方式运行时，把本目录与项目根目录加入 sys.path，
# 这样无论仓库放在哪都能 import jetson_Iot 和 gateway_communication。
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jetson_Iot as jl


class DemoDetector(jl.YoloOnnxDetector):
    # 复用 jetson_Iot 的 letterbox / NMS 逻辑，只切换计算后端
    def __init__(self, onnx_path, backend="cuda-fp16", **kw):
        super(DemoDetector, self).__init__(onnx_path, **kw)
        if backend == "cpu":
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        elif backend == "cuda":
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA)
        else:
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA_FP16)
        self.backend = backend


def annotate(frame, dets, backend, infer_ms, det_fps):
    out = frame.copy()
    for (x1, y1, x2, y2, conf, cls_id) in dets:
        name = jl.CLASS_NAMES.get(int(cls_id), "cls%d" % int(cls_id))
        if int(cls_id) == jl.CLS_ILLEGAL:
            color = (0, 0, 255)
        else:
            color = (0, 200, 0)
        cv2.rectangle(out, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)
        label = "%s %.2f" % (name, conf)
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        cv2.rectangle(out, (int(x1), int(y1) - th - 6),
                      (int(x1) + tw + 4, int(y1)), color, -1)
        cv2.putText(out, label, (int(x1) + 2, int(y1) - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)

    hdr = "backend=%s  infer=%.1fms  det_fps=%.1f  objs=%d" % (
        backend, infer_ms, det_fps, len(dets))
    cv2.rectangle(out, (0, 0), (out.shape[1], 24), (0, 0, 0), -1)
    cv2.putText(out, hdr, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (0, 255, 255), 1, cv2.LINE_AA)
    return out


class App(object):
    def __init__(self, args):
        self.args = args
        self.detector = None
        self.cap = None
        self._frame = None
        self._lock = threading.Lock()
        self._jpeg = None
        self._stop = threading.Event()
        self.infer_ms = 0.0
        self.det_fps = 0.0
        self.n_frames = 0

    def latest_jpeg(self):
        with self._lock:
            return self._jpeg

    def _capture_loop(self):
        while not self._stop.is_set():
            ok, frame = self.cap.read()
            if not ok or frame is None:
                time.sleep(0.02)
                continue
            with self._lock:
                self._frame = frame

    def _infer_loop(self):
        last_t = time.time()
        n = 0
        while not self._stop.is_set():
            with self._lock:
                frame = None if self._frame is None else self._frame.copy()
            if frame is None:
                time.sleep(0.02)
                continue
            t0 = time.time()
            try:
                dets = self.detector.detect(frame)
            except Exception as exc:
                print("[warn] detect failed: %s" % exc)
                dets = []
            dt = time.time() - t0
            self.infer_ms = dt * 1000.0
            n += 1
            self.n_frames += 1
            if time.time() - last_t >= 1.0:
                self.det_fps = n / (time.time() - last_t)
                n = 0
                last_t = time.time()
            vis = annotate(frame, dets, self.args.backend, self.infer_ms, self.det_fps)
            ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                with self._lock:
                    self._jpeg = buf.tobytes()
            if self.args.save_dir:
                self._maybe_save(vis, dets)

    def _maybe_save(self, vis, dets):
        now = time.time()
        if now - getattr(self, "_last_save", 0) < self.args.save_interval:
            return
        self._last_save = now
        try:
            os.makedirs(self.args.save_dir, exist_ok=True)
            name = "demo_%s.jpg" % time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(self.args.save_dir, name)
            cv2.imwrite(path, vis)
            print("[save] %s  objs=%d" % (path, len(dets)))
        except Exception as exc:
            print("[warn] save failed: %s" % exc)

    def run(self):
        # 依次尝试：仓库内的 config.yaml / config.example.yaml
        jcfg = {}
        try:
            import yaml
            for cfg_path in (os.path.join(_ROOT, "config", "config.yaml"),
                             os.path.join(_ROOT, "config", "config.example.yaml")):
                if os.path.isfile(cfg_path):
                    jcfg = (yaml.safe_load(open(cfg_path, encoding="utf-8")) or {}).get("jetson") or {}
                    break
        except Exception:
            pass

        onnx_path = self.args.onnx or jcfg.get("yolo_onnx_path") or "models/best.onnx"
        if not os.path.isabs(onnx_path):
            # 相对路径依次在仓库根、jetson_ai/、脚本目录下找
            for base in (_ROOT, os.path.join(_ROOT, "jetson_ai"), _HERE):
                cand = os.path.join(base, onnx_path)
                if os.path.isfile(cand):
                    onnx_path = cand
                    break
        if not os.path.isfile(onnx_path):
            raise SystemExit(
                "ONNX 模型不存在: %s\n"
                "请用 --onnx 指定，或按 jetson_ai/models/README.md 导出到 "
                "jetson_ai/models/best.onnx" % onnx_path)

        print("=" * 60)
        print("YOLO demo | onnx=%s" % onnx_path)
        print("backend=%s  conf=%.2f  iou=%.2f" % (
            self.args.backend, self.args.conf, self.args.iou))
        print("=" * 60)

        self.detector = DemoDetector(
            onnx_path,
            backend=self.args.backend,
            input_size=self.args.imgsz,
            conf_thres=self.args.conf,
            iou_thres=self.args.iou,
        )
        print("[init] model loaded, warming up ...")
        warm = np.zeros((480, 640, 3), dtype=np.uint8)
        self.detector.detect(warm)
        print("[init] warmup done")

        w = self.args.width
        h = self.args.height
        pipe = jl.gstreamer_pipeline(capture_width=w, capture_height=h,
                                     display_width=w, display_height=h,
                                     framerate=30, flip_method=self.args.flip)
        self.cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
        if not self.cap.isOpened():
            raise SystemExit("CSI camera open failed")
        print("[init] CSI opened %dx%d flip=%d" % (w, h, self.args.flip))

        httpd = ThreadingHTTPServer(("0.0.0.0", self.args.port), _Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
        print("[init] http://<jetson-ip>:%d/  (MJPEG)" % self.args.port)

        threading.Thread(target=self._capture_loop, name="cap", daemon=True).start()
        threading.Thread(target=self._infer_loop, name="infer", daemon=True).start()

        t_end = time.time() + self.args.duration if self.args.duration > 0 else None
        try:
            while not self._stop.is_set():
                time.sleep(0.5)
                if t_end and time.time() > t_end:
                    print("[exit] duration reached")
                    break
                if int(time.time()) % 5 == 0:
                    pass
        except KeyboardInterrupt:
            print("\n[exit] Ctrl+C")
        finally:
            self._stop.set()
            time.sleep(0.2)
            try:
                self.cap.release()
            except Exception:
                pass
            try:
                httpd.shutdown()
            except Exception:
                pass
            print("[exit] frames=%d" % self.n_frames)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = (b"<html><head><meta charset='utf-8'><title>YOLO demo</title></head>"
                    b"<body style='margin:0;background:#111'>"
                    b"<img src='/video_feed' style='width:100%;max-width:960px'>"
                    b"</body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/video_feed":
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            while True:
                jpg = APP.latest_jpeg()
                if jpg is None:
                    time.sleep(0.05)
                    continue
                try:
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(("Content-Length: %d\r\n\r\n" % len(jpg)).encode())
                    self.wfile.write(jpg)
                    self.wfile.write(b"\r\n")
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
                time.sleep(0.02)
        else:
            self.send_error(404)

    def log_message(self, *a):
        pass


APP = None


def main():
    global APP
    ap = argparse.ArgumentParser()
    ap.add_argument("--onnx", default=None)
    ap.add_argument("--backend", default="cuda-fp16",
                    choices=["cuda-fp16", "cuda", "cpu"])
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--conf", type=float, default=0.45)
    ap.add_argument("--iou", type=float, default=0.45)
    ap.add_argument("--port", type=int, default=5002)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--flip", type=int, default=0)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--save-dir", default=None)
    ap.add_argument("--save-interval", type=float, default=2.0)
    args = ap.parse_args()
    APP = App(args)
    APP.run()


if __name__ == "__main__":
    main()
