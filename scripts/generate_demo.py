
"""Generate deterministic demo inputs without reading any external data."""
from __future__ import annotations

import base64
import csv
import io
import math
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = datetime(2030, 1, 1)


def make_sensor_csv(folder):
    # All values are generated from mathematical functions.
    with (folder / "sensors.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("NO", "COMPANY_CD", "FACTORY_CD", "DEVICE_CD", "ITEM_CD",
                         "ITEM_VALUE", "REG_DT", "REG_ID"))
        row_id = 0
        for minute in range(14 * 24 * 60):
            stamp = ORIGIN + timedelta(minutes=minute)
            for site, offset in (("DEMO_A", 0), ("DEMO_B", 2)):
                temperature = 23 + offset + 3 * math.sin(2 * math.pi * minute / 1440)
                temperature += math.sin(minute / 13) / 2
                battery = 24200 + 100 * math.cos(minute / 51)
                for item, value in (("cTempA1", temperature), ("BatteryVoltage", battery)):
                    row_id += 1
                    writer.writerow((row_id, "DEMO", site, f"EF_{site}_001", item,
                                     round(value, 3), stamp.isoformat(sep=" "), "demo"))


def make_camera_csv(folder):
    with (folder / "DEMO_FRAME.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("update_dt", "device", "frame"))
        for index in range(360):
            stamp = ORIGIN + timedelta(seconds=index * 5)
            image = Image.new("RGB", (80, 62), (25, 20, 65))
            draw = ImageDraw.Draw(image)
            warm = round(100 + 30 * math.sin(index / 14) + max(0, index - 250) / 2)
            draw.rectangle((20, 12, 59, 46), fill=(warm, 35, 70))
            with io.BytesIO() as jpeg:
                image.save(jpeg, format="JPEG")
                frame = base64.b64encode(jpeg.getvalue()).decode("ascii")
            writer.writerow((stamp.isoformat(sep=" "), "DEMO_CAMERA", frame))


def run(*arguments):
    subprocess.run([sys.executable, *arguments], cwd=ROOT, check=True)


def main():
    destination = ROOT / "data_out"
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit("data_out already contains data. Use a fresh checkout for the demo.")
    inputs = ROOT / "data_in" / "synthetic_demo"
    inputs.mkdir(parents=True, exist_ok=False)
    camera_inputs = inputs / "camera"
    camera_inputs.mkdir()
    make_sensor_csv(inputs)
    make_camera_csv(camera_inputs)
    run("-m", "pipeline", "run", "--csv-dir", str(inputs), "--mode", "split")
    run("scripts/train_numeric_prediction.py")
    run("scripts/train_thermal_prediction.py", "--source", str(camera_inputs),
        "--train-end", "00:10:00", "--calibration-end", "00:18:00")


if __name__ == "__main__":
    main()
