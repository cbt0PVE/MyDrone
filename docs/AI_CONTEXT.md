# 项目交接上下文（整段复制给新会话的 AI）

> 用法：新开对话，把下面整段贴过去。详细状态以 `docs/STATUS.md` 为准；VIO 数据采集见
> `docs/VIO_DATASET.md`。本文件 2026-12-30 更新。

你接手的是无人机项目，仓库已在本机。**先做三件事**：`git pull`，读 `AGENTS.md`，
读 `docs/STATUS.md`。然后再回答我。

## 项目是什么

**MyDrone**：250 级 FPV 穿越机（Holybro Pixhawk 4 + PX4 1.11.0），机载视觉目标追踪。
同时是一门课程的作业，要求交付**三类场景闭环**：静态目标、匀速移动、部分遮挡。

技术栈：PX4、MAVSDK-Python（gRPC 版，3.15.x）、OpenCV、YOLOv8n；定高用北醒 TFmini-S；
机载电脑是香橙派 5 Pro（RK3588S，NPU 跑 RKNN）。长期目标是在人群/干扰物中追踪特定的人，
再考虑无 GPS 避障；课程交付先做「检测 + 跟踪 + 单目测距 + 速度闭环」。

## 机器与同步

| 机器 | 干什么 | 不干什么 |
| --- | --- | --- |
| **macOS**（Apple Silicon） | 写文档、改代码、跑纯视觉脚本 | 不接飞控、不维护 SITL |
| **Windows 台式机** | 接飞控、调 PX4 参数、跑飞行脚本、GPU 训练 | — |

两边没有共享记忆，全靠仓库文件交接。**收工前更新 `docs/STATUS.md`**，接手时先读它。
唯一远端是 GitHub `cbt0PVE/MyDrone`；只在 `main` 上工作，开工 `git pull`，收工
`commit && push`。大文件不进库：`*.pt / *.onnx / *.mp4 / datasets/ / runs/ / data/`
已在 `.gitignore`。

## 当前状态（2026-12-30 摘要）

### 硬件

- 250 级四轴 + Pixhawk 4 + PX4 1.11.0；
- 香橙派 5 Pro，Ubuntu 22.04，8 核 CPU；
- 飞控 USB 接香橙派，串口/波特率见 `docs/ENV.md`；
- 没有 GPS、光流；目前有 TFmini 激光测距；
- SSH 免密：`ssh orangepi`（WiFi）或 `ssh orangepi-lan`（有线），IP/MAC 见
  `docs/ENV.md`。IP 会变，可用 MAC `8c:cd:fe:10:a0:34` 查 ARP；
- **飞控当前未解锁**；测试前先确认 `ARMED False`。

### 相机与标定

- SPCA2650 UVC 双目，`/dev/video0`；输出左右拼接图，`3840×1080 MJPG`，实测约 27–30 FPS；
- 虽然插在 USB3 口，但实际协商在 **USB2.0 480M**；
- 相机没有硬件深度输出，也没有内置 IMU；
- 物理基线 **65mm**；
- 有效标定 `calib/stereo_calib.json`：24 对 9mm 棋盘格，RMS 左 0.752 / 右 0.435 / 双目
  1.124 px，左 fx 1424.6 / 右 fx 1453.8，基线 64.96mm；
- 视差已验证：SGBM、`numDisparities=256`，0.5m 时中心深度 0.49m；
- 第一次错误标定（基线 138mm）已废弃为 `stereo_calib_bad_20261230.json`，**不要使用**；
- 标定工具：`tools/stereo_probe.py`、`tools/stereo_calibrate.py`、`tools/stereo_disparity.py`。

### 飞行代码

- **旧的 `hover_test.py` 和 `flight_tests/v1`、`v2` 已废弃**：它们把姿态和推力写死、用 P/I 控高
  但没有垂直速度阻尼，传感器切换也会振荡，不要再用；
- 新基线 `takeoff_hover_land.py`：PX4 Offboard 速度控制、高度外环加垂直速度阻尼、
  TFmini 高度、正常 LAND 上锁（不用 kill）；
- 已修：`vnav/link.py` 的 `velocity_ned()` 在 PX4 1.11 + MAVSDK 3.15 上收不到，改用
  `position_velocity_ned()`；Offboard 预热从 1s 改 2s，修掉 `NO_SETPOINT_SET`；
- SITL 已通过（0.8m / 5s，高度 0.77–0.81m，LAND 上锁），**但还没有实机系留验证**，
  不能直接自由飞。

### VIO 数据采集（第 1 步已完成）

- 新增 `tools/imu_probe.py`、`tools/record_vio_dataset.py`、`tools/extract_vio_frames.py`、
  `tools/check_vio_dataset.py`，详见 `docs/VIO_DATASET.md`；
- MAVSDK `telemetry.imu()`（HIGHRES_IMU）默认约 **193 Hz**；`raw_imu` 收不到，
  `scaled_imu` 只有 25 Hz；IMU 时间戳是飞控开机后的微秒数，不是 Unix 时间；
- 相机原始 MJPG 采集 **30.01 FPS / 0 队列丢帧**；30s 静止数据集 902 帧 + 6080 条 IMU；
  存原始帧（不重编码），左右目由离线脚本提取（默认 960×540/目）；
- 相机与 IMU 的时钟/补发问题已处理：先开相机再订阅 IMU，等待流排空，丢弃相机旧缓冲帧；
- **还没录手持 1m 数据，VIO 框架未选，VIO 还没跑**。

### ROS2 / VIO 环境

- 2026-12-30 已装 **ROS2 Humble**（`ros-humble-desktop` + colcon/rosdep/vcstool）；
  apt 源用清华镜像（官方 `packages.ros.org` 在本板 SSL 校验失败）；
- Eigen 3.4.0 / OpenGL/GLEW dev 已随桌面版装上；Ceres / Pangolin 还没装；
- VIO 框架未选。

### 仍未完成的关键问题

1. **没有水平位置源**：`is_local_position_ok=True` 但主要是高度/本地估计，水平 x/y 没有可靠
   外部定位；IMU 加速度计不能长期积分出位置。
2. **双目 VIO 尚未做**：需要左右目连续图像、Pixhawk IMU、时间戳同步、相机→IMU 外参、
   VIO 位姿输出、发给 PX4 EKF2 的外部视觉。
3. **ROS2 Humble 已装，但 VIO 开发依赖还没补齐**：`/opt/ros/humble` 已有，colcon/rosdep
   已装；Eigen 3.4.0 和 OpenGL/GLEW dev 已随桌面版装上，但 Ceres 和 Pangolin 还没装
   （系统已有 libopencv-dev 4.5.4）。OpenVINS/VINS-Fusion 用 ROS2 且要 Ceres；
   ORB-SLAM3 stereo-inertial 可尽量不依赖 ROS，但要 Pangolin。两条路都还要补系统依赖
   （需要 sudo）。
4. **VIO 计算在 CPU 上**：RKNN NPU 不负责 VIO；8 核 CPU 可以跑，但要降分辨率、测帧率。
   USB2 带宽和 UVC 时间戳也是限制。
5. **PX4 外部视觉接入未做**：VIO 输出需要通过 `VISION_POSITION_ESTIMATE` 或 `ODOMETRY`
   发给 PX4，配置 `EKF2_EV_CTRL`、`EKF2_HGT_REF`、`EKF2_EV_DELAY` 等；可能需要
   `mavlink_direct`/`pymavlink` 或第二条 MAVLink 链路。

## 下一步（按顺序）

1. **录手持 1m 数据**：`python3 ~/tools/record_vio_dataset.py --duration 60 --tag handheld`，
   然后 `extract_vio_frames.py` + `check_vio_dataset.py`；
2. **选 VIO 框架**：ROS2 Humble 已装；OpenVINS / VINS-Fusion（精度好）vs ORB-SLAM3
   stereo-inertial（尽量不依赖 ROS，但要 Pangolin/OpenGL）；短期也可以先用双目光流给 PX4，
   但长期目标是 VIO；
3. **离线跑通 VIO**：先用采集数据在香橙派离线跑；静止时不漂、移动方向和位移正确，再谈接飞控；
4. **接 PX4 外部视觉**：VIO 位姿转 NED/机体坐标后发 `VISION_POSITION_ESTIMATE` / `ODOMETRY`；
   配 EKF2，先拆桨/`--no-arm` 验证，再系留；
5. **最后才恢复飞行测试**：先新基线 `takeoff_hover_land.py` 拆桨/系留；高度稳定后再接 VIO
   水平位置；最后才是视觉跟踪。

## 安全红线

1. 不拆桨不飞；推进/姿态改动：拆桨 → 地面 → 低高度系留 → 才真飞。
2. 禁止 `action.kill()` 当正常收尾，正常用 `land()`。
3. 改参数必须记：参数名 / 旧值 / 新值 / 依据 / 回退。
4. 脚本异常必须收敛到可预期安全状态（悬停或降落）。
5. Offboard 必须 ≥2Hz 持续发 setpoint。
6. **SITL 里能跑 ≠ 实机能飞**；仿真没有 PPM、磁罗盘干扰和电池压降。

## 常用命令

```bash
# SSH（当前用 WiFi 别名；热点别名 IP 会变）
ssh orangepi

# VIO 数据
python3 ~/tools/imu_probe.py --duration 3
python3 ~/tools/record_vio_dataset.py --duration 30 --tag static
python3 ~/tools/extract_vio_frames.py --dataset ~/vio_data/vio_...
python3 ~/tools/check_vio_dataset.py --dataset ~/vio_data/vio_...

# 双目相机检查 / 视差
python3 ~/tools/stereo_probe.py --frames 5
python3 ~/tools/stereo_disparity.py --calib ~/calib/stereo_calib.json \
  --frames 10 --num-disparities 256

# 新飞行基线（先拆桨/系留，不要直接飞）
python3 ~/takeoff_hover_land.py --alt 0.8 --hold 5
```

SITL（WSL 里）：`bash sim/run_hover.sh`。

## 一句话交接

> 双目标定和 0.5m 深度已经验证；定高新基线只在 SITL 通过，还没实机验证；VIO 第 1 步
> （IMU 频率/时间戳 + 双目数据集采集）已完成；接下来先录手持 1m 数据，再用
> OpenVINS/VINS-Fusion 或 ORB-SLAM3 做 VIO，最后通过 PX4 外部视觉接水平位置。不要再用旧
> `hover_test.py`/`v1/v2`，不要直接自由飞。
