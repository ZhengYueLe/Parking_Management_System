import os

FILE_PATH = "./images/set3"

def rename(bit, num, file_path):
    for file in os.listdir(file_path):
        s = f"{num:0{bit}d}" # %06d
        old_name = os.path.join(file_path, file)
        new_name = os.path.join(file_path, str(s) + ".jpg")
        os.rename(old_name, new_name)
        num += 1

if __name__ == "__main__":
    # bit 几位, 从 num 开始命名
    rename(4, 233, FILE_PATH)
