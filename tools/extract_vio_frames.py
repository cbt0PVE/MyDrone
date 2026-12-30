#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 record_vio_dataset.py 录下的 raw/*.jpg 提取成左右目图像。

raw 帧是相机原始 MJPG（左右拼接，3840x1080）；本脚本解码、切左右、按需缩放，
并写出 VIO 常用的输入：

    <dataset>/
      left/000000.jpg
      right/000000.jpg
      frames_extracted.csv       frame_id,img_ts_us,left,right,...
      stereo_timestamps.txt      timestamp_ns left right
      calib_scaled.json          按输出分辨率缩放后的标定

默认输出 960x540/目（原标定 1920x1080 的 1/2）。这个尺寸直接走
cv2.IMREAD_REDUCED_COLOR_2，解码快；要 1280x720 等尺寸会用完整解码再缩放。

用法（香橙派）：
    python3 tools/extract_vio_frames.py --dataset ~/vio_data/vio_...
    python3 tools/extract_vio_frames.py --dataset ... --eye-width 1280 --eye-height 720
    python3 tools/extract_vio_frames.py --dataset ... --limit 50   # 只试前 50 帧
"""

import argparse
import csv
import json
import time
from datetime import datetime
from pathlib import Path

import cv2


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def source_eye_size(dataset, meta, calib):
    """返回相机单目原始分辨率（用于判断能否用 REDUCED 解码）。"""
    if calib and "image_size" in calib:
        w, h = calib["image_size"]
        return int(w), int(h)
    try:
        actual = meta["camera"]["actual"]
        return int(actual["width"]) // 2, int(actual["height"])
    except Exception:  # noqa: BLE001
        return None


def scale_calib(data, eye_w, eye_h):
    src_w, src_h = data["image_size"]
    sx = eye_w / float(src_w)
    sy = eye_h / float(src_h)
    for key in ("K_left", "K_right"):
        k = data[key]
        k[0][0] *= sx
        k[0][1] *= sx
        k[0][2] *= sx
        k[1][0] *= sy
        k[1][1] *= sy
        k[1][2] *= sy
    data["image_size"] = [eye_w, eye_h]
    data["scaled_from_image_size"] = [src_w, src_h]
    data["scale_x"] = sx
    data["scale_y"] = sy
    return data


def decode_one(raw_path, eye_w, eye_h, reduced2):
    flags = cv2.IMREAD_REDUCED_COLOR_2 if reduced2 else cv2.IMREAD_COLOR
    img = cv2.imread(str(raw_path), flags)
    if img is None:
        return None, None
    half = img.shape[1] // 2
    left = img[:, :half]
    right = img[:, half : half * 2]
    if left.shape[1] != eye_w or left.shape[0] != eye_h:
        left = cv2.resize(left, (eye_w, eye_h), interpolation=cv2.INTER_AREA)
        right = cv2.resize(right, (eye_w, eye_h), interpolation=cv2.INTER_AREA)
    return left, right


def main():
    ap = argparse.ArgumentParser(description="从 raw 原始 MJPG 提取双目图像")
    ap.add_argument("--dataset", required=True, help="record_vio_dataset.py 的输出目录")
    ap.add_argument("--eye-width", type=int, default=960, help="单目输出宽度，默认 960")
    ap.add_argument("--eye-height", type=int, default=540, help="单目输出高度，默认 540")
    ap.add_argument("--quality", type=int, default=90, help="JPEG 质量")
    ap.add_argument("--calib", default="", help="标定 JSON；默认 <dataset>/stereo_calib.json")
    ap.add_argument("--limit", type=int, default=0, help="只提取前 N 帧（0=全部）")
    ap.add_argument("--skip-existing", action="store_true", help="已有左右图就跳过")
    args = ap.parse_args()

    dataset = Path(args.dataset).expanduser().resolve()
    raw_dir = dataset / "raw"
    frames_csv = dataset / "frames.csv"
    if not raw_dir.is_dir() or not frames_csv.is_file():
        print(f"[ERROR] {dataset} 下没有 raw/ 或 frames.csv，先跑 record_vio_dataset.py")
        return 1

    meta = load_json(dataset / "meta.json") if (dataset / "meta.json").is_file() else {}
    calib_path = Path(args.calib).expanduser() if args.calib else dataset / "stereo_calib.json"
    calib = load_json(calib_path) if calib_path.is_file() else None
    if calib is None:
        print(f"[WARN] 没找到标定 {calib_path}，不写 calib_scaled.json")
    src_eye = source_eye_size(dataset, meta, calib)
    if src_eye is None:
        print("[ERROR] 无法确定原图分辨率（缺标定和 meta 的 camera.actual）")
        return 1

    reduced2 = (args.eye_width * 2 == src_eye[0] and args.eye_height * 2 == src_eye[1])
    if reduced2:
        print(f"[DECODE] 目标 {args.eye_width}x{args.eye_height} 是原图 1/2，用 REDUCED_COLOR_2", flush=True)
    else:
        print(f"[DECODE] 完整解码 {src_eye[0]}x{src_eye[1]} 再缩放到 {args.eye_width}x{args.eye_height}", flush=True)

    rows = list(csv.DictReader(frames_csv.open(encoding="utf-8")))
    if args.limit > 0:
        rows = rows[: args.limit]
    if not rows:
        print("[ERROR] frames.csv 是空的")
        return 1

    (dataset / "left").mkdir(exist_ok=True)
    (dataset / "right").mkdir(exist_ok=True)
    out_csv = dataset / "frames_extracted.csv"
    ts_file = dataset / "stereo_timestamps.txt"
    start = time.time()
    written = 0
    missing = 0
    with out_csv.open("w", newline="", encoding="utf-8") as fcsv, ts_file.open(
        "w", encoding="utf-8"
    ) as fts:
        writer = csv.writer(fcsv)
        writer.writerow(
            ["frame_id", "img_ts_us", "left", "right", "left_bytes", "right_bytes"]
        )
        fts.write("# timestamp_ns left right\n")
        for n, row in enumerate(rows, 1):
            frame_id = int(row["frame_id"])
            raw_path = raw_dir / f"{frame_id:06d}.jpg"
            left_path = dataset / "left" / f"{frame_id:06d}.jpg"
            right_path = dataset / "right" / f"{frame_id:06d}.jpg"
            if not raw_path.is_file():
                missing += 1
                continue
            if args.skip_existing and left_path.is_file() and right_path.is_file():
                left_bytes = left_path.stat().st_size
                right_bytes = right_path.stat().st_size
            else:
                left, right = decode_one(raw_path, args.eye_width, args.eye_height, reduced2)
                if left is None:
                    missing += 1
                    continue
                ok_l = cv2.imwrite(
                    str(left_path), left, [cv2.IMWRITE_JPEG_QUALITY, args.quality]
                )
                ok_r = cv2.imwrite(
                    str(right_path), right, [cv2.IMWRITE_JPEG_QUALITY, args.quality]
                )
                if not (ok_l and ok_r):
                    missing += 1
                    continue
                left_bytes = left_path.stat().st_size
                right_bytes = right_path.stat().st_size

            img_ts_us = int(row["img_ts_us"])
            writer.writerow(
                [
                    frame_id,
                    img_ts_us,
                    f"left/{frame_id:06d}.jpg",
                    f"right/{frame_id:06d}.jpg",
                    left_bytes,
                    right_bytes,
                ]
            )
            fts.write(
                f"{img_ts_us * 1000} left/{frame_id:06d}.jpg right/{frame_id:06d}.jpg\n"
            )
            written += 1
            if n % 100 == 0 or n == len(rows):
                print(f"[PROGRESS] {n}/{len(rows)} 写出 {written} 帧", flush=True)

    elapsed = time.time() - start
    if calib is not None:
        scaled = scale_calib(
            json.loads(json.dumps(calib)), args.eye_width, args.eye_height
        )
        (dataset / "calib_scaled.json").write_text(
            json.dumps(scaled, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    info = {
        "extracted_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": str(dataset),
        "eye_size": [args.eye_width, args.eye_height],
        "source_eye_size": list(src_eye),
        "reduced_decode": reduced2,
        "frames_written": written,
        "frames_missing": missing,
        "elapsed_s": round(elapsed, 2),
        "jpeg_quality": args.quality,
    }
    (dataset / "extraction.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"[DONE] 写出 {written}/{len(rows)} 帧（缺 {missing}），"
        f"{elapsed:.1f}s，{written / elapsed:.1f} 帧/s；左右目 {args.eye_width}x{args.eye_height}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
