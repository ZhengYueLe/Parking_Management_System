from train import run
data = r"E:\learning\Major\IOT\AIOT\AIOT_PROJECT\Final\illegal_parking\dataset_yolov5_v3\data.yaml"
weights = r"E:\learning\Major\IOT\AIOT\AIOT_PROJECT\Final\illegal_parking\ultralytics_yolov5_master\yolov5n.pt"
if __name__ == "__main__":
    run(
        data=data,
        weights=weights,
        epochs=200,
        batch_size=16,
        imgsz=640,
        device="0",
        workers=4,
        patience=50,
        project=r"runs/train",
        name="parking_v3",
    )