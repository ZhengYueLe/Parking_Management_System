# Jetson 运行模型

现场视觉入口 [jetson_Iot.py](../lot_usb_py36/jetson_Iot.py) 使用本目录的 `best.onnx`。配置模板的 `jetson.yolo_onnx_path` 指向 `jetson_ai/models/best.onnx`。部署时也可以填写模型的绝对路径。

| 项目 | 仓库内模型 |
| --- | --- |
| 输入 | `images`，`[1, 3, 640, 640]` |
| 输出 | `output`，`[1, 25200, 7]` |
| 输出行 | `[cx, cy, w, h, obj_conf, cls0, cls1]` |
| 类别 | `0 = car_parked`、`1 = car_illegal` |
| ONNX opset | 12 |
| SHA-256 | `bf44b1a339a2446ebca365922659cc6ced36c1120f0d35bafcbd2f0d43ec6fbc` |

更换模型时，需保持类别顺序和坐标定义。解析器支持 YOLOv5 带对象置信度的输出，也支持转置布局的 YOLOv8/v5u 类别得分输出。程序执行 letterbox、置信度筛选与 OpenCV NMS，然后把框坐标映射回原画面。

## 校验与运行

从 `smart_parking_project` 根目录运行：

```bash
python3 -c "import onnx; m=onnx.load('jetson_ai/models/best.onnx'); print([(t.name,[d.dim_value for d in t.type.tensor_type.shape.dim]) for t in (m.graph.input[0],m.graph.output[0])]); print([(o.domain,o.version) for o in m.opset_import])"
python3 jetson_ai/lot_usb_py36/jetson_Iot.py --selftest
```

OpenCV DNN 代码选择 CUDA 后端与 `DNN_TARGET_CUDA`，设置失败时配置 CPU 后端。现场推理频率由 `jetson.yolo_max_fps` 与实机推理耗时共同决定。实际视频、车位和抓拍的验证见 [Jetson 运行与验收](../../../docs/05_Jetson实机调优与实验记录.md)。

