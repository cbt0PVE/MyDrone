#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双目相机标定：采集棋盘格左右图并执行 stereoCalibrate。

相机实测：SPCA2650 UVC，3840x1080 左右拼接，/dev/video0。
棋盘格：默认 9x6 内角点（10x7 个方格），方格 25mm。

用法：
    python3 tools/stereo_calibrate.py --pairs 20
    python3 tools/stereo_calibrate.py --cols 9 --rows 6 --square 0.025

采图时让棋盘格同时完整出现在左右两幅图里，缓慢移动/倾斜，
不同距离、不同位置、不同角度各采几张。脚本会在两目都检测到时保存一对。
"""

import argparse
import json
import os
import time

import cv2
import numpy as np


def make_object_points(cols, rows, square):
    objp = np.zeros((cols * rows, 3), np.float32)
    objp[:, :2] = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2)
    return objp * square


def find_corners(gray, pattern):
    flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE
    ok, corners = cv2.findChessboardCorners(gray, pattern, flags=flags)
    if not ok:
        return False, None
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)
    corners = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
    return True, corners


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
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--width", type=int, default=3840)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--cols", type=int, default=9, help="棋盘格内角点列数")
    ap.add_argument("--rows", type=int, default=6, help="棋盘格内角点行数")
    ap.add_argument("--square", type=float, default=0.025, help="每个方格边长（米）")
    ap.add_argument("--pairs", type=int, default=20, help="需要采集的左右图对数")
    ap.add_argument("--interval", type=float, default=0.8, help="成功采一张后的等待秒数")
    ap.add_argument("--min-move", type=float, default=0.04,
                    help="相邻两张棋盘中心归一化位移小于此值时拒收，防止同一姿态重复")
    ap.add_argument("--baseline-hint", type=float, default=0.0,
                    help="已知物理基线（米），用于标定后合理性检查")
    ap.add_argument("--out", default="calib/stereo_calib.json")
    ap.add_argument("--save-dir", default="calib/captures")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    os.makedirs(args.save_dir, exist_ok=True)

    pattern = (args.cols, args.rows)
    cap = open_camera(args.device, args.width, args.height)
    objp = make_object_points(args.cols, args.rows, args.square)
    objpoints = []
    imgpoints_l = []
    imgpoints_r = []
    image_size = None
    last_pose = None

    print(f"目标：采集 {args.pairs} 对，棋盘格内角点 {args.cols}x{args.rows}，方格 {args.square*1000:.1f} mm")
    print("按 Ctrl+C 结束采集并立即尝试标定。")

    try:
        while len(objpoints) < args.pairs:
            ok, frame = cap.read()
            if not ok or frame is None:
                print("READ_FAIL")
                break
            h, w = frame.shape[:2]
            image_size = (w // 2, h)
            left = frame[:, : w // 2]
            right = frame[:, w // 2 :]
            gray_l = cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
            gray_r = cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)
            ok_l, corners_l = find_corners(gray_l, pattern)
            ok_r, corners_r = find_corners(gray_r, pattern)
            if ok_l and ok_r:
                pts = corners_l.reshape(-1, 2)
                center = pts.mean(axis=0) / np.array([w // 2, h], dtype=np.float32)
                bbox = pts.max(axis=0) - pts.min(axis=0)
                size = float((bbox[0] / (w // 2) + bbox[1] / h) / 2.0)
                moved = (
                    last_pose is None
                    or float(np.linalg.norm(center - last_pose[0])) >= args.min_move
                    or abs(size - last_pose[1]) >= 0.03
                )
                if not moved:
                    time.sleep(0.1)
                    continue
                last_pose = (center, size)
                idx = len(objpoints) + 1
                objpoints.append(objp)
                imgpoints_l.append(corners_l)
                imgpoints_r.append(corners_r)
                if args.save_dir:
                    cv2.imwrite(os.path.join(args.save_dir, f"left_{idx:02d}.jpg"), left)
                    cv2.imwrite(os.path.join(args.save_dir, f"right_{idx:02d}.jpg"), right)
                print(f"[{idx}/{args.pairs}] 采集成功")
                time.sleep(args.interval)
            else:
                time.sleep(0.1)
    except KeyboardInterrupt:
        print("\n采集结束")
    finally:
        cap.release()

    if len(objpoints) < 6:
        print(f"有效图片只有 {len(objpoints)} 对，至少需要 6 对，先不标定。")
        return 1

    print(f"标定中，共 {len(objpoints)} 对，图像 {image_size} ...")
    rms_l, K_l, D_l, _, _ = cv2.calibrateCamera(objpoints, imgpoints_l, image_size, None, None)
    rms_r, K_r, D_r, _, _ = cv2.calibrateCamera(objpoints, imgpoints_r, image_size, None, None)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 100, 1e-5)
    rms, K_l, D_l, K_r, D_r, R, T, E, F = cv2.stereoCalibrate(
        objpoints, imgpoints_l, imgpoints_r, K_l, D_l, K_r, D_r, image_size,
        criteria=criteria, flags=cv2.CALIB_FIX_INTRINSIC,
    )
    baseline = float(np.linalg.norm(T))
    data = {
        "image_size": [int(image_size[0]), int(image_size[1])],
        "cols": args.cols,
        "rows": args.rows,
        "square_m": args.square,
        "pairs": len(objpoints),
        "rms_left": float(rms_l),
        "rms_right": float(rms_r),
        "rms_stereo": float(rms),
        "K_left": K_l.tolist(),
        "dist_left": D_l.tolist(),
        "K_right": K_r.tolist(),
        "dist_right": D_r.tolist(),
        "R": R.tolist(),
        "T": T.tolist(),
        "baseline_m": baseline,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"已保存：{args.out}")
    print(f"重投影 RMS：左 {rms_l:.3f} 右 {rms_r:.3f} 双目 {rms:.3f} px")
    print(f"基线：{baseline*1000:.2f} mm")
    print(f"左目 fx={K_l[0,0]:.1f}  右目 fx={K_r[0,0]:.1f}")
    if args.baseline_hint > 0:
        diff = abs(baseline - args.baseline_hint)
        if diff > max(0.015, args.baseline_hint * 0.3):
            print(f"[!] 基线异常：标定 {baseline*1000:.1f}mm，物理约 {args.baseline_hint*1000:.1f}mm，标定不可用。")
        else:
            print(f"[OK] 基线与物理值 {args.baseline_hint*1000:.1f}mm 基本一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
