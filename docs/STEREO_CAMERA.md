# 双目相机（SPCA2650 UVC）现状与接入路线

> 2026-12-26 在香橙派 5 Pro 上实测。

## 硬件识别

```text
lsusb: 1bcf:0b15 Sunplus Innovation Technology Inc. SPCA2650 PC Camera
V4L2: /dev/video0  (video1 是元数据节点)
```

- 插在 USB3 口，但 `lsusb -t` 显示设备协商在 **USB2.0 480M**，不是 USB3；
- 一个 UVC 设备，输出**左右目水平拼接图**；
- 支持的拼接分辨率包括 `3840x1080`、`2560x720`、`1600x600`、`1280x480`；
- 没有硬件深度输出，也没有相机内置 IMU；只是普通 UVC 图像；
- 不是 OAK-D / RealSense 这类带 SDK 的深度相机。

## 实测

```text
3840x1080 MJPG，30fps 模式
OpenCV 实读 30 帧：27.4 FPS
```

`tools/stereo_probe.py` 可重复验证，并保存 `full/left/right.jpg`。

## 使用限制

- 需要自己做**双目标定**：内参、畸变、左右目外参、基线；
- 没有标定就不能把视差换算成米；
- 水平位置还需要 **VIO / 光流**，或者把双目 VIO 结果通过 PX4 外部视觉接入；
- 不能直接把左右拼图整张喂给 YOLO，先按左右半幅切开；
- 夜间/逆光要调曝光；当前实测画面偏暗，先确认镜头安装方向和曝光。

## 下一步

1. 打印棋盘格，采集 15–30 对同步左右图；
2. `cv2.stereoCalibrate` 得到内参、畸变、R/T、基线，保存 `calib.json`；
3. 先用 `StereoSGBM` 做视差/深度可视化，检查标定；
4. 再接 VIO（或光流）输出位置/速度，给 PX4 做水平位置反馈；
5. 只有水平位置和高度都稳定后，才把 YOLO/RKNN 接到飞行闭环。
