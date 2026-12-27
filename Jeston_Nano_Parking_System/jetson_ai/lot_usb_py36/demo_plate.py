#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
独立演示：CSI 摄像头 + 车牌识别（HyperLPR），不连网关。

用于单独验证车牌识别的实际效果：实时画面叠加识别到的车牌号与置信度，
浏览器直接看 MJPEG 流。

用法:
  python3 demo_plate.py                      # 默认 CPU 后端
  python3 demo_plate.py --backend cuda       # CUDA FP32
  python3 demo_plate.py --backend cuda-fp16  # CUDA FP16（本机实测更慢）
  python3 demo_plate.py --conf 0.8           # 降低确认阈值，多识别一些
  python3 demo_plate.py --save-dir snaps     # 存图
  python3 demo_plate.py --duration 30        # 30 秒后自动退出

然后浏览器打开 http://<jetson-ip>:5002/

后端选择说明（Jetson Nano 实测，640x480）:
  CPU        111 ms    ← 推荐
  CUDA FP32  109 ms    持平，无收益
  CUDA FP16  218 ms    明显更慢
HyperLPR 的三个 Caffe 网络都很小，SSD 输入还是全分辨率，
GPU 的数据搬移开销抵消了计算收益，所以默认用 CPU。
"""
import argparse
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jetson_Iot as jl


BACKENDS = {
    "cpu": (cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU),
    "cuda": (cv2.dnn.DNN_BACKEND_CUDA, cv2.dnn.DNN_TARGET_CUDA),
    "cuda-fp16": (cv2.dnn.DNN_BACKEND_CUDA, cv2.dnn.DNN_TARGET_CUDA_FP16),
}


def load_lpr(backend):
    """导入 HyperLPR 并设置三个 Caffe 网络的计算后端。

    HyperLPR 在 __init__.py 里创建了模块级单例 ``PR``，import 时即完成建网，
    因此必须在 import 之后通过 ``PR`` 的三个 net 属性设置后端。
    """
    import hyperlpr
    from hyperlpr import PR

    be, tg = BACKENDS[backend]
    for net in (PR.modelRecognition, PR.ssd_detection, PR.refine_net):
        try:
            net.setPreferableBackend(be)
            net.setPreferableTarget(tg)
        except Exception as exc:
            print("[warn] 设置后端失败 %s: %s" % (backend, exc))
    return hyperlpr.HyperLPR_plate_recognition


def _find_cjk_font():
    """找一个可用的中文字体，用于在画面上绘制车牌省份汉字。"""
    for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
              "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
              "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
              "/usr/share/fonts/truetype/arphic/uming.ttc"):
        if os.path.isfile(p):
            return p
    return None


_CJK_FONT_PATH = None
_CJK_FONT = None


def _draw_text(img, text, org, scale, color, thickness=1):
    """优先用 PIL 画（支持中文），失败则回退到 cv2.putText。"""
    global _CJK_FONT_PATH, _CJK_FONT
    if _CJK_FONT_PATH is None:
        _CJK_FONT_PATH = _find_cjk_font() or ""
    if not _CJK_FONT_PATH:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX,
                    scale, color, thickness, cv2.LINE_AA)
        return img
    try:
        from PIL import Image, ImageDraw, ImageFont
        size = max(12, int(round(scale * 34)))
        if _CJK_FONT is None or getattr(_CJK_FONT, "size", None) != size:
            _CJK_FONT = ImageFont.truetype(_CJK_FONT_PATH, size)
        # cv2 是 BGR，PIL 要 RGB
        pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(pil)
        draw.text((org[0], org[1] - size), text,
                  font=_CJK_FONT, fill=(color[2], color[1], color[0]))
        return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
    except Exception:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX,
                    scale, color, thickness, cv2.LINE_AA)
        return img


def annotate(frame, plates, backend, infer_ms, fps, thr):
    out = frame.copy()
    for (text, conf, box) in plates:
        x1, y1, x2, y2 = [int(v) for v in box]
        ok = conf >= thr
        color = (0, 200, 0) if ok else (0, 165, 255)   # 绿=达标 橙=低于阈值
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
        label = "%s %.2f" % (text, conf)
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 1)
        # 标签画在框上方；贴近顶边时改画到框内，避免出界
        ly = y1 if y1 - th - 10 < 26 else y1 - th - 10
        cv2.rectangle(out, (x1, ly), (x1 + max(tw + 10, 90), ly + th + 10), color, -1)
        out = _draw_text(out, label, (x1 + 4, ly + th + 6), 0.6, (255, 255, 255))

    hdr = "backend=%s  lpr=%.0fms  fps=%.1f  plates=%d" % (
        backend, infer_ms, fps, len(plates))
    cv2.rectangle(out, (0, 0), (out.shape[1], 24), (0, 0, 0), -1)
    cv2.putText(out, hdr, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (0, 255, 255), 1, cv2.LINE_AA)
    return out


class App(object):
    def __init__(self, args):
        self.args = args
        self.recognize = None
        self.cap = None
        self._frame = None
        self._jpeg = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.infer_ms = 0.0
        self.fps = 0.0
        self.n_frames = 0
        self.last_plates = []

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

            # HyperLPR 内部 detect_ssd 会建全分辨率 float64 张量，
            # 大图会导致内存暴涨被 OOM 杀掉，这里先限制最长边。
            h, w = frame.shape[:2]
            scale = 1.0
            if max(h, w) > self.args.max_side:
                scale = self.args.max_side / float(max(h, w))
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)),
                                   interpolation=cv2.INTER_AREA)

            t0 = time.time()
            try:
                # 必须转 RGB：HyperLPR 期望 RGB，传 BGR 识别率明显下降
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                raw = self.recognize(rgb)
            except Exception as exc:
                print("[warn] 识别失败: %s" % exc)
                raw = []
            dt = (time.time() - t0) * 1000.0
            self.infer_ms = dt

            plates = []
            for item in (raw or []):
                if not item:
                    continue
                text = str(item[0]).strip()
                conf = float(item[1]) if len(item) > 1 else 0.0
                box = item[2] if len(item) > 2 else None
                if text and box is not None:
                    plates.append((text, conf, box))
            self.last_plates = plates

            n += 1
            self.n_frames += 1
            if time.time() - last_t >= 1.0:
                self.fps = n / (time.time() - last_t)
                n = 0
                last_t = time.time()

            vis = annotate(frame, plates, self.args.backend,
                           self.infer_ms, self.fps, self.args.conf)
            ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                with self._lock:
                    self._jpeg = buf.tobytes()

            if self.args.save_dir:
                self._maybe_save(vis, plates)

            if self.args.print_every and plates:
                now = time.time()
                if now - getattr(self, "_last_print", 0) >= self.args.print_every:
                    self._last_print = now
                    for text, conf, _ in plates:
                        print("[%s] %s  conf=%.2f  (%.0fms)" % (
                            time.strftime("%H:%M:%S"), text, conf, self.infer_ms))

    def _maybe_save(self, vis, plates):
        now = time.time()
        if now - getattr(self, "_last_save", 0) < self.args.save_interval:
            return
        self._last_save = now
        try:
            os.makedirs(self.args.save_dir, exist_ok=True)
            name = "plate_%s.jpg" % time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(self.args.save_dir, name)
            cv2.imwrite(path, vis)
            print("[save] %s  plates=%d" % (path, len(plates)))
        except Exception as exc:
            print("[warn] 存图失败: %s" % exc)

    def run(self):
        print("=" * 60)
        print("HyperLPR 车牌识别演示")
        print("backend=%s  conf=%.2f  max_side=%d" % (
            self.args.backend, self.args.conf, self.args.max_side))
        print("=" * 60)

        print("[init] 加载 HyperLPR ...")
        t0 = time.time()
        self.recognize = load_lpr(self.args.backend)
        print("[init] 加载完成 %.1fs" % (time.time() - t0))

        warm = cv2.cvtColor(np.zeros((480, 640, 3), np.uint8), cv2.COLOR_BGR2RGB)
        t0 = time.time()
        self.recognize(warm)
        print("[init] 预热完成 %.1fs" % (time.time() - t0))

        w = self.args.width
        h = self.args.height
        pipe = jl.gstreamer_pipeline(capture_width=w, capture_height=h,
                                     display_width=w, display_height=h,
                                     framerate=30, flip_method=self.args.flip)
        self.cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
        if not self.cap.isOpened():
            raise SystemExit("CSI 摄像头打开失败，检查排线与 nvargus-daemon")
        print("[init] CSI 已打开 %dx%d flip=%d" % (w, h, self.args.flip))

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
                    print("[exit] 到达指定时长")
                    break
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
            print("[exit] 处理帧数=%d" % self.n_frames)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = (b"<html><head><meta charset='utf-8'><title>Plate demo</title>"
                    b"</head><body style='margin:0;background:#111'>"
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
    ap = argparse.ArgumentParser(description="HyperLPR 车牌识别摄像头演示")
    ap.add_argument("--backend", default="cpu", choices=sorted(BACKENDS.keys()))
    ap.add_argument("--conf", type=float, default=0.7,
                    help="达标阈值，只影响显示颜色，不过滤结果")
    ap.add_argument("--max-side", type=int, default=1280,
                    help="喂给 HyperLPR 的最长边，防止大图 OOM")
    ap.add_argument("--port", type=int, default=5002)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--flip", type=int, default=0)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--save-dir", default=None)
    ap.add_argument("--save-interval", type=float, default=3.0)
    ap.add_argument("--print-every", type=float, default=2.0,
                    help="终端打印识别结果的间隔秒数，0 表示不打印")
    args = ap.parse_args()
    APP = App(args)
    APP.run()


if __name__ == "__main__":
    main()
