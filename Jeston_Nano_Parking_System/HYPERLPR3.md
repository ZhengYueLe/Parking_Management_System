# HyperLPR3 部署说明

项目默认使用 **HyperLPR3** 做车牌检测和识别；旧版 `hyperlpr 0.0.2` 保留为回退后端。

## 1. 在 Jetson 上安装

在 Jetson 项目根目录执行：

```bash
bash tools/install_hyperlpr3.sh
```

脚本会：

- 把 `hyperlpr3==0.1.3`、`onnxruntime==1.16.3`、`tqdm==4.66.5` 安装到 `/home/jetson/hyperlpr3_runtime`；
- 使用 `--no-deps`，避免覆盖 Jetson 自带的 OpenCV；
- 首次运行会自动下载约 18 MB 模型到 `~/.hyperlpr3`。

> 不要把 hyperlpr3 直接用普通 `pip install hyperlpr3` 装进系统环境，因为它会额外拉取 `opencv-python` 等依赖，可能覆盖板端 OpenCV。

## 2. 配置

`config/config.yaml`：

```yaml
jetson:
  plate_backend: "hyperlpr3"
  hyperlpr3_runtime: "/home/jetson/hyperlpr3_runtime"
  hyperlpr3_detect_level: "low"
  plate_conf_thres: 0.55
  plate_vote_frames: 3
```

- `plate_backend: hyperlpr3`：优先使用 HyperLPR3；
- `plate_backend: legacy`：强制使用旧版 hyperlpr；
- `hyperlpr3_detect_level: low`：320 检测模型，速度较快；`high` 使用 640 检测模型，小目标更好但更慢；
- 如果 HyperLPR3 加载失败，程序会自动回退旧版，并在日志中打印原因。

## 3. 运行

```bash
cd /home/jetson/Jeston_Nano_Parking_System
/usr/bin/python3 -u jetson_ai/lot_usb_py36/jetson_Iot.py \
  --config config/config.yaml
```

启动日志会显示：

```text
[车牌] 后端: HyperLPR3 (detect_level=low)
```

## 4. 车牌框显示

HyperLPR3 返回的检测框会显示在摄像头预览画面上，标签为 `LPR xx%`。
旧版 HyperLPR 没有统一车牌框，回退时不会显示车牌框。

## 5. 离线验证

Jetson 上可用不接摄像头的状态机自测：

```bash
/usr/bin/python3 jetson_ai/lot_usb_py36/jetson_Iot.py --selftest
```

HyperLPR3 推理结果格式：

```text
[plate_code, rec_confidence, plate_type, [x1, y1, x2, y2]]
```
