#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 stereo_calib.json 做立体校正 + SGBM 视差/深度可视化。

用法：
    python3 tools/stereo_disparity.py --calib calib/stereo_calib.json
    python3 tools/stereo_disparity.py --calib calib/stereo_calib.json --device 0
"""

import argparse
import json
import os
import time

import cv2
import numpy as np


def open_camera(device, width, height):
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, 30)
    if not cap.isOpened():
        raise RuntimeError(f"打不开相机 {device}")
    return cap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calib", default="calib/stereo_calib.json")
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--frames", type=int, default=10)
    ap.add_argument("--out", default="/tmp/stereo_disparity")
    ap.add_argument("--scale", type=float, default=1.0, help="处理时缩小比例，1.0=原始 1920x1080/目")
    ap.add_argument("--num-disparities", type=int, default=256)
    ap.add_argument("--roi-frac", type=float, default=0.25, help="中心区域边长占比")
    args = ap.parse_args()

    with open(args.calib, encoding="utf-8") as f:
        c = json.load(f)
    w, h = c["image_size"]
    K1 = np.array(c["K_left"], np.float64)
    D1 = np.array(c["dist_left"], np.float64)
    K2 = np.array(c["K_right"], np.float64)
    D2 = np.array(c["dist_right"], np.float64)
    R = np.array(c["R"], np.float64)
    T = np.array(c["T"], np.float64)
    baseline = float(c["baseline_m"])

    R1, R2, P1, P2, Q, _, _ = cv2.stereoRectify(
        K1, D1, K2, D2, (w, h), R, T, flags=cv2.CALIB_ZERO_DISPARITY, alpha=0
    )
    map1x, map1y = cv2.initUndistortRectifyMap(K1, D1, R1, P1, (w, h), cv2.CV_32FC1)
    map2x, map2y = cv2.initUndistortRectifyMap(K2, D2, R2, P2, (w, h), cv2.CV_32FC1)
    fx = float(P1[0, 0])

    cap = open_camera(args.device, w * 2, h)
    sgbm = cv2.StereoSGBM_create(
        minDisparity=0,
        numDisparities=args.num_disparities,
        blockSize=5,
        P1=8 * 3 * 5 * 5,
        P2=32 * 3 * 5 * 5,
        disp12MaxDiff=1,
        uniquenessRatio=10,
        speckleWindowSize=100,
        speckleRange=2,
        preFilterCap=63,
        mode=cv2.STEREO_SGBM_MODE_SGBM_3WAY,
    )

    os.makedirs(args.out, exist_ok=True)
    last = None
    for i in range(args.frames):
        ok, frame = cap.read()
        if not ok or frame is None:
            print("READ_FAIL")
            break
        left = frame[:, : w]
        right = frame[:, w:]
        rect_l = cv2.remap(left, map1x, map1y, cv2.INTER_LINEAR)
        rect_r = cv2.remap(right, map2x, map2y, cv2.INTER_LINEAR)
        if args.scale != 1.0:
            sw, sh = int(w * args.scale), int(h * args.scale)
            rect_l = cv2.resize(rect_l, (sw, sh))
            rect_r = cv2.resize(rect_r, (sw, sh))
        gray_l = cv2.cvtColor(rect_l, cv2.COLOR_BGR2GRAY)
        gray_r = cv2.cvtColor(rect_r, cv2.COLOR_BGR2GRAY)
        disp = sgbm.compute(gray_l, gray_r).astype(np.float32) / 16.0
        valid = disp > 0.5
        if valid.any():
            d = float(np.median(disp[valid]))
            z = fx * baseline / max(d, 1e-6)
            hh, ww = disp.shape[:2]
            rx = int(ww * (0.5 - args.roi_frac / 2))
            ry = int(hh * (0.5 - args.roi_frac / 2))
            rw = int(ww * args.roi_frac)
            rh = int(hh * args.roi_frac)
            rd = disp[ry:ry + rh, rx:rx + rw]
            rv = rd > 0.5
            center = None
            if rv.any():
                dc = float(np.median(rd[rv]))
                center = fx * baseline / max(dc, 1e-6)
            print(f"frame {i}: all_median={d:.2f}px depth~{z:.2f}m valid={valid.mean()*100:.1f}% center={center if center is None else round(center,2)}m")
        else:
            print(f"frame {i}: no valid disparity")
        vis = cv2.normalize(disp, None, 0, 255, cv2.NORM_MINMAX, cv2.CV_8U)
        color = cv2.applyColorMap(vis, cv2.COLORMAP_JET)
        cv2.imwrite(os.path.join(args.out, f"rect_left_{i:02d}.jpg"), rect_l)
        cv2.imwrite(os.path.join(args.out, f"rect_right_{i:02d}.jpg"), rect_r)
        cv2.imwrite(os.path.join(args.out, f"disparity_{i:02d}.jpg"), color)
        last = color
        time.sleep(0.1)
    cap.release()
    if last is None:
        return 1
    print("输出目录：", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
