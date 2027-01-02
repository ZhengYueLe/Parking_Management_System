#!/usr/bin/env bash
# 在 Jetson 上把 HyperLPR3 安装到独立目录，避免覆盖系统 OpenCV。
# 用法: bash tools/install_hyperlpr3.sh [runtime_dir]
set -eu
RUNTIME="${1:-/home/jetson/hyperlpr3_runtime}"
PY=/usr/bin/python3

echo "[1/3] install runtime into $RUNTIME"
mkdir -p "$RUNTIME"
"$PY" -m pip install --no-deps --upgrade --target "$RUNTIME" \
  hyperlpr3==0.1.3 onnxruntime==1.16.3 tqdm==4.66.5

echo "[2/3] verify import and download models"
PYTHONPATH="$RUNTIME" "$PY" - <<'PY'
import hyperlpr3 as lpr
catcher = lpr.LicensePlateCatcher()
print("[OK] HyperLPR3 ready")
PY

echo "[3/3] done; set hyperlpr3_runtime: $RUNTIME in config/config.yaml if different"