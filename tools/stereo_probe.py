#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测本机 UVC 双目相机：确认左右目拼图、分辨率和实际帧率。

香橙派实测：SPCA2650，/dev/video0，3840x1080 MJPG 左右拼接，
USB2.0 480M 约 27 FPS。注意：这是 USB2 速率，不是 USB3。

用法：
    python3 tools/stereo_probe.py
    python3 tools/stereo_probe.py --out /tmp/stereo
"""

import argparse
import os
import time

import cv2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--width", type=int, default=3840)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--frames", type=int, default=30)
    ap.add_argument("--out", default="/tmp/stereo")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    cap = cv2.VideoCapture(args.device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, 30)

    ok, frame = cap.read()
    if not ok or frame is None:
        print("READ_FAIL")
        return 1
    print("shape", frame.shape)
    left = frame[:, : frame.shape[1] // 2]
    right = frame[:, frame.shape[1] // 2 :]
    cv2.imwrite(os.path.join(args.out, "full.jpg"), frame)
    cv2.imwrite(os.path.join(args.out, "left.jpg"), left)
    cv2.imwrite(os.path.join(args.out, "right.jpg"), right)

    t0 = time.time()
    n = 0
    for _ in range(args.frames):
        ok, _ = cap.read()
        if ok:
            n += 1
    dt = time.time() - t0
    print("frames", n, "fps", round(n / dt, 2))
    cap.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
