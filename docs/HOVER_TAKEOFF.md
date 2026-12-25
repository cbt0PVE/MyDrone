# 纯代码起飞 / 定高 / 降落

> 目标：不用遥控器，脚本完成“解锁 → 起飞 → 定高悬停 → 降落 → 上锁”。
> 先决条件：PX4 的本地位置/速度估计可用（SITL 有 GPS；实机需要 GPS、光流或视觉定位）。

## 一、旧 `hover_test.py` 为什么不稳定

旧脚本在 Python 里用 `set_attitude` 发“姿态 + 推力”：

- 高度环只有 P + I，没有垂直速度阻尼；垂直方向是双积分，容易过冲、来回摆；
- 控制循环约 10 Hz，遥测和控制都有延迟；
- 激光和气压是硬切换，激光一跳动，推力就跟着跳；
- 基础悬停推力写死 0.21，电池压降/重量变化后零点会偏；
- 姿态只保持 0/0，没有水平位置控制，横漂和倾斜也会影响高度；
- 降落是“最小推力慢慢往下压”，不是 PX4 的 LAND，落地和上锁都不可靠。

## 二、新脚本：`takeoff_hover_land.py`

只发“期望垂直速度”，姿态和垂直速度内环交给 PX4：

```text
高度误差 err = target - height
垂直速度 vd = -kp*err - kd*vel_d    （NED 向下为正）
             限制在 ±vz_max
```

- `kp` 把高度误差变成垂直速度，`kd` 用 EKF2 的 `vel_d` 做阻尼；
- 水平速度始终为 0，由 PX4 的 Offboard 速度环保持；
- 控制循环 20 Hz；
- 到达目标后继续用同一个高度外环保持，不是简单把速度置零；
- 降落调用 `action.land()`，等 PX4 进入 LAND 并自动上锁；必要时先退出 Offboard 再发一次 `land()`；
- 全程不使用 `kill()`。

## 三、时序

```text
连接 → 等遥测 → 等本地位置可用 → 发 20 Hz setpoint 流
→ offboard.start() → arm() → 爬升到目标高度 → 保持
→ action.land() → 等上锁 → 退出 Offboard
```

顺序还是“先发流、再切模式、最后解锁”。

## 四、SITL 验证

终端 1 启动 PX4 SITL（WSL）：

```bash
cd ~/src/PX4-Autopilot
HEADLESS=1 make px4_sitl gz_x500
```

终端 2 在同一个 WSL 里跑脚本：

```bash
cd <仓库目录>
python3 takeoff_hover_land.py --port udp://:14540 --alt 1.0 --hold 10
```

先确认 `/dev/tty` 不需要；SITL 只走 UDP。脚本会创建 `logs/hover_v2_*.log` 和 `.jsonl`。

## 五、验收标准

1. 能进入 OFFBOARD 并解锁；
2. 1.0 m 目标高度，稳态在 ±0.10 m 内，10 秒内不持续振荡；
3. 降落进入 LAND，落地后自动上锁；
4. 全程无 `kill()`，异常时先停流再降落/交还；
5. 指令频率 ≥ 2 Hz（实际 20 Hz）。

## 六、限制

- 室内没有水平位置源时，零水平速度也无法定点；脚本会在预检阶段检查 `is_local_position_ok`，不满足直接退出；
- SITL 的 `gz_x500` 用 GPS/真值位置；室内实机要接光流或视觉定位后才能用同一套速度控制；
- 这是“纯代码起飞悬停”的最小基线，视觉追踪在它稳定后再接。
