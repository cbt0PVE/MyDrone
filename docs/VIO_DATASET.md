# VIO 数据采集：双目图像 + Pixhawk IMU

> 2026-12-30 在香橙派 5 Pro 上实测。目标：先把数据采齐、把时间戳关系搞清楚，
> 再决定用 OpenVINS / VINS-Fusion / ORB-SLAM3 哪一套，不急着装框架。

## 结论（已验证）

| 项目 | 实测结果 |
| --- | --- |
| IMU 流 | MAVSDK `telemetry.imu()`（HIGHRES_IMU），默认 **192.6–194.0 Hz** |
| `raw_imu` | 收不到任何消息 |
| `scaled_imu` | 约 25 Hz，且温度字段为 0；不用 |
| 飞控 IMU 时间戳 | `timestamp_us` 是**飞控开机后的微秒数**，不是 Unix 时间 |
| IMU 采样间隔 | 标称 5 ms；偶尔 10–15 ms（约 3–4% 消息丢失） |
| 相机原始帧 | 3840×1080 MJPG，**30.01 FPS**，30 s 内 0 队列丢帧 |
| 相机解码开销 | 3840×1080 全解码约 29 ms/帧，会把保存拖到 23 FPS 并周期性丢帧 |
| 相机时间戳 | `grab()` 后、`retrieve()` 前读 `CAP_PROP_POS_MSEC`，与主机 `CLOCK_MONOTONIC` 同源，正常比 `grab` 晚约 33 ms |
| 30 s 数据量 | 原始 MJPG 355.7 MB；再提取 960×540 左右目后约 535 MB |
| 30 s 实测数据 | 902 帧 / 6080 条 IMU，约 30.0 FPS / 192.6 Hz |

**关键坑（都已修）**：

1. `CONVERT_RGB=0` 时直接 `read()` 能让 `CAP_PROP_POS_MSEC` 变成 0；必须
   `grab()` → 读时间戳 → `retrieve()`。
2. 相机 `open()` 会同步阻塞约 1 s。如果先订阅 IMU 再开相机，IMU 流会堆着
   1 s 数据在恢复后一次性补发，主机接收时间会被压缩。现在顺序是
   **先开相机 → 连飞控 → 订阅 IMU → 等 1.5 s → 再启动采集线程**。
3. 相机开着但没读帧时，V4L2 缓冲会积压几帧旧图；这些帧的 `POS_MSEC`
   会老好几秒。采集线程按 `--max-frame-lag-ms`（默认 200 ms）丢弃旧帧。
4. 不要每帧解码再存图。录制阶段存原始 MJPG，左右目切分/缩放交给离线脚本。

### 时钟关系（30 s 静态数据）

```text
offset = host_mono_us - fc_ts_us
相机时段内中位数：-2.3235 s
30 s 漂移：约 -1.8 ms
30 s 内 offset 波动（RMS）：1.4 ms，最大-最小 15.5 ms
```

offset 是负数只说明飞控开机时间比主机 monotonic 早约 2.32 s；真正要紧的是
它在相机时段内基本不动。**用图像时间戳和 IMU 主机接收时间可以对齐；也可以把
飞控时间戳加一个固定 offset 映射到主机时钟。** 选 VIO 框架时再定；优先让框架
估算 `td`，不要手写死 offset。

## 工具

| 文件 | 作用 |
| --- | --- |
| `tools/imu_probe.py` | 只读探测 imu / raw_imu / scaled_imu 可用性、频率、时间戳 |
| `tools/record_vio_dataset.py` | 录原始双目 MJPG + IMU；不发送 arm/offboard |
| `tools/extract_vio_frames.py` | 从 raw 提取左右目（默认 960×540/目）并写缩放标定 |
| `tools/check_vio_dataset.py` | 检查帧率、IMU 频率、时间戳、offset 是否正常 |

### 香橙派上的命令

```bash
# 1) 确认 IMU 流
python3 ~/tools/imu_probe.py --duration 3

# 2) 静态 30 秒
python3 ~/tools/record_vio_dataset.py --duration 30 --tag static

# 3) 提取左右目
python3 ~/tools/extract_vio_frames.py \
  --dataset ~/vio_data/vio_YYYYMMDD_HHMMSS_static

# 4) 检查数据
python3 ~/tools/check_vio_dataset.py \
  --dataset ~/vio_data/vio_YYYYMMDD_HHMMSS_static
```

手持移动（人在旁边走 1 m 左右）用：

```bash
python3 ~/tools/record_vio_dataset.py --duration 60 --tag handheld
```

建议先对着有纹理的场景（书架/桌椅/纸箱），避免纯白墙、强逆光和快速晃动。
脚本会检查 `ARMED=False`；已解锁或读不到 ARM 状态会直接退出。

## 数据格式

```text
<out>/
  raw/000000.jpg, ...        相机原始 3840×1080 MJPG（左右拼接，不重编码）
  frames.csv                 frame_id, img_ts_us, ts_source, pos_msec,
                             host_mono_ns, host_unix_ns, grab_ms, retrieve_ms, raw_bytes
  imu.csv                    seq, host_mono_ns, host_unix_ns, fc_ts_us,
                             ax, ay, az, gx, gy, gz, mx, my, mz, temp_c
  stereo_calib.json          原标定副本
  meta.json                  配置、实际帧率、丢帧计数
  left/000000.jpg            提取后的左目（默认 960×540）
  right/000000.jpg           提取后的右目
  frames_extracted.csv       frame_id, img_ts_us, left, right, 字节数
  stereo_timestamps.txt      timestamp_ns left right
  calib_scaled.json          按提取分辨率缩放后的标定
  extraction.json            提取参数
```

- `raw` 帧只含相机原始数据；`left/right` 是离线提取的 VIO 输入。
- `calib_scaled.json` 的 `K_left/K_right` 已按输出分辨率缩放，畸变系数和
  基线不变的；不要把原标定直接配 960×540 图用。
- `imu.csv` 的加速度/角速度是 FRD（前-右-下），单位 SI。
- 原始帧和提取图都不进 Git；`datasets/` 已在 `.gitignore` 里。

## 本次实测数据集

香橙派上：

```text
~/vio_data/vio_20261230_212738_static30_final
```

902 帧、6080 条 IMU、30 s，`check_vio_dataset.py` 通过。该数据是静态场景
（相机对着椅子/人腿），只适合验证"静止不漂"和格式/时间戳，做运动验证前应
重新录 handheld。

## 下一步

1. 录 60 s 手持 1 m 数据（`--tag handheld`），再 `extract` + `check`；
2. 选 VIO 框架：**ROS2 Humble 已装**（见 `docs/ORANGEPI_BUILD_LOG.md`）；Eigen 3.4.0 和
   OpenGL/GLEW dev 已随桌面版装上；Ceres 和 Pangolin 还没装。OpenVINS/VINS-Fusion 用 ROS2
   且要 Ceres；ORB-SLAM3 stereo-inertial 可尽量不依赖 ROS，但要 Pangolin。两条路都还要补
   系统依赖（需要 sudo）；
3. 离线跑通 VIO（静止不漂、移动方向/位移正确）后，才接 PX4 外部视觉。
