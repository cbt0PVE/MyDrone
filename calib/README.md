# 双目标定（9x6 内角点，25mm 方格）

## 文件

- `checkerboard_9x6_25mm.svg`：10×7 个方格，内角点 9×6，每个方格 25mm；打印尺寸 270×195mm，A4 可放。

## 打印

1. 用浏览器打开 SVG，打印时选 **100%/实际大小**，不要“适合页面”缩放；
2. 用尺子量一个黑格，必须是 **25mm**；如果不准，把实际值记下来，采集时用 `--square <米>`；
3. 贴在硬纸板上，保持平整，不要反光。

## 采集

相机已经固定在机架上时，保持相机不动，移动棋盘格：

- 左右两幅画面都要完整看到整个棋盘；
- 距离 0.4–1.5m；
- 上下左右、左右倾斜、前后倾斜都采一些；
- 至少 12–20 对，越多越好。

香橙派上：

```bash
cd ~
python3 tools/stereo_calibrate.py --pairs 20 --cols 9 --rows 6 --square 0.025
```

采集过程中看终端 `[n/20] 采集成功`。完成后会生成：

```text
calib/stereo_calib.json
```

检查 RMS 和基线：

```text
重投影 RMS：左 ... 右 ... 双目 ... px
基线：... mm
```

- RMS 通常应小于 1.0–2.0 px；
- 基线应接近你的相机左右目实际间距。

## 视差

标定完成后运行：

```bash
python3 tools/stereo_disparity.py --calib calib/stereo_calib.json --frames 10
```

输出在 `/tmp/stereo_disparity/`：

- `rect_left_*.jpg` / `rect_right_*.jpg`：校正后的左右图；
- `disparity_*.jpg`：视差图；
- 终端会打印视差中位数和估算深度。

注意：这一步只是验证标定和视差；没有做 PX4 外部视觉接入，不代表已经能水平定点。
