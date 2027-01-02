from pathlib import Path

from train import run

ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "dataset_yolov5_v4" / "data.yaml"
WEIGHTS = ROOT / "yolov5n.pt"
# To fine-tune from the v3 run instead, use:
# WEIGHTS = ROOT / "runs/train/parking_v3/weights/best.pt"


if __name__ == "__main__":
    run(
        data=str(DATA),
        weights=str(WEIGHTS),
        epochs=200,
        batch_size=16,
        imgsz=640,
        device="0",
        workers=4,
        patience=50,
        project=str(ROOT / "runs/train"),
        name="parking_v4",
    )
