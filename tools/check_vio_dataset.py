#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查 record_vio_dataset.py 产出的数据集：帧率、IMU 频率、时间戳是否对齐。

只读文件，不碰硬件。采集后先跑一遍，确认没有"补发/旧帧/时钟跳变"之类的坑。

用法：
    python3 tools/check_vio_dataset.py --dataset ~/vio_data/vio_...
"""

import argparse
import csv
import json
import statistics
from pathlib import Path


def read_csv(path):
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def stats(values):
    if not values:
        return None
    return min(values), statistics.median(values), max(values)


def main():
    ap = argparse.ArgumentParser(description="检查 VIO 数据集")
    ap.add_argument("--dataset", required=True)
    args = ap.parse_args()
    ds = Path(args.dataset).expanduser().resolve()
    meta = json.loads((ds / "meta.json").read_text(encoding="utf-8"))
    frames = read_csv(ds / "frames.csv")
    imu = read_csv(ds / "imu.csv")
    if not frames or not imu:
        print(f"[ERROR] frames.csv={len(frames)} imu.csv={len(imu)}，数据为空")
        return 1

    img_ts = [int(r["img_ts_us"]) for r in frames]
    host_us = [int(r["host_mono_ns"]) // 1000 for r in frames]
    fc_us = [int(r["fc_ts_us"]) for r in imu]
    imu_host_us = [int(r["host_mono_ns"]) // 1000 for r in imu]
    warnings = []

    span_s = (img_ts[-1] - img_ts[0]) / 1e6
    fps = (len(img_ts) - 1) / span_s if span_s > 0 else 0.0
    dt = [(b - a) / 1000.0 for a, b in zip(img_ts, img_ts[1:])]
    non_mono = sum(1 for d in dt if d <= 0)
    lag = [(h - t) / 1000.0 for h, t in zip(host_us, img_ts)]
    source = {}
    for r in frames:
        source[r["ts_source"]] = source.get(r["ts_source"], 0) + 1

    imu_span_s = (fc_us[-1] - fc_us[0]) / 1e6
    imu_hz = (len(fc_us) - 1) / imu_span_s if imu_span_s > 0 else 0.0
    imu_dt = [(b - a) / 1000.0 for a, b in zip(fc_us, fc_us[1:])]

    # 只统计相机时段内的 IMU，offset = 主机单调时钟 - 飞控开机时间
    inside = [
        (h - f) / 1e6
        for f, h in zip(fc_us, imu_host_us)
        if img_ts[0] <= h <= img_ts[-1]
    ]
    before = sum(1 for h in imu_host_us if h < img_ts[0])
    after = sum(1 for h in imu_host_us if h > img_ts[-1])

    raw_bytes = sum(int(r["raw_bytes"]) for r in frames)
    left_dir = ds / "left"
    right_dir = ds / "right"
    left_count = len(list(left_dir.glob("*.jpg"))) if left_dir.is_dir() else 0
    right_count = len(list(right_dir.glob("*.jpg"))) if right_dir.is_dir() else 0

    print(f"数据集：{ds}")
    print(f"相机：{len(img_ts)} 帧，{span_s:.3f}s，{fps:.2f} FPS；"
          f"dt min/median/max = {stats(dt)[0]:.2f}/{stats(dt)[1]:.2f}/{stats(dt)[2]:.2f} ms")
    print(f"  时间戳：source={source}；非递增={non_mono}；"
          f"host-v4l2 lag min/median/max = {stats(lag)[0]:.1f}/{stats(lag)[1]:.1f}/{stats(lag)[2]:.1f} ms")
    print(f"  原始帧：{raw_bytes / 1e6:.1f} MB；左右目提取：{left_count}/{right_count} 张")
    print(f"IMU：{len(fc_us)} 条，{imu_span_s:.3f}s，{imu_hz:.2f} Hz；"
          f"飞控 dt min/median/max = {stats(imu_dt)[0]:.2f}/{stats(imu_dt)[1]:.2f}/{stats(imu_dt)[2]:.2f} ms")
    if inside:
        print(f"  相机时段内 {len(inside)} 条（窗口前 {before}，窗口后 {after}）；"
              f"offset first/median/last = {inside[0]:.4f}/{statistics.median(inside):.4f}/{inside[-1]:.4f} s")
        print(f"  offset 波动：RMS {statistics.pstdev(inside) * 1000:.2f} ms，"
              f"max-min {(max(inside) - min(inside)) * 1000:.2f} ms")
    else:
        print("  [WARN] 相机时段内没有 IMU 数据")
        warnings.append("相机时段内没有 IMU")

    if non_mono:
        warnings.append(f"图像时间戳非递增 {non_mono} 次")
    if fps < 25:
        warnings.append(f"图像帧率偏低 {fps:.1f} FPS")
    if imu_hz < 150:
        warnings.append(f"IMU 频率偏低 {imu_hz:.1f} Hz")
    if inside and (max(inside) - min(inside)) > 0.05:
        warnings.append("相机时段内 IMU 时钟偏移波动 > 50ms（可能有补发或时钟跳变）")
    if inside and abs(inside[-1] - inside[0]) > 0.05:
        warnings.append("相机时段内 IMU 时钟漂移 > 50ms")
    if not left_count or left_count != len(img_ts):
        warnings.append("左右目图像还没提取完整（先跑 extract_vio_frames.py）")

    print("结论：" + ("[OK] 未发现明显问题" if not warnings else "[WARN] " + "；".join(warnings)))
    return 0 if not warnings else 1


if __name__ == "__main__":
    raise SystemExit(main())
