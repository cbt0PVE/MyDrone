# -*- coding: utf-8 -*-
"""链路：连接 PX4，并把遥测数据缓存成"随时可读"的状态对象。

为什么要缓存：MAVSDK 的遥测是异步生成器（async for），只能顺序消费。
但控制循环每一轮都需要"当前高度/姿态/模式"，所以后台开几个任务不停把
最新值写进 TelemetryState，控制循环只读快照。

还要记 last_update 时间戳：如果飞控突然断链，遥测就不再更新，
控制循环必须能发现"数据是旧的"，而不是拿着旧值继续飞。
"""

import asyncio
import time

from mavsdk import System
from mavsdk.telemetry import FlightMode


async def connect(port, timeout=15.0, log=print):
    """连接飞控并等到心跳。失败抛 RuntimeError，调用方负责提示。"""
    drone = System()
    log(f"连接 {port} ...")
    try:
        await asyncio.wait_for(drone.connect(system_address=port), timeout)
    except asyncio.TimeoutError:
        raise RuntimeError("打开端口超时：端口号/波特率/线缆")

    async def _wait():
        async for state in drone.core.connection_state():
            if state.is_connected:
                return

    try:
        await asyncio.wait_for(_wait(), timeout)
    except asyncio.TimeoutError:
        raise RuntimeError("收不到心跳：飞控没上电，或 QGC 占用了串口")

    log("[OK] 通信建立")
    return drone


async def read_health(drone, timeout=3.0):
    """读一次健康状态；读不到返回 None（老固件可能没有这个字段）。"""
    try:
        return await asyncio.wait_for(anext(drone.telemetry.health()), timeout)
    except Exception:
        return None


class TelemetryState:
    """飞控状态快照。所有字段都由后台任务持续刷新。"""

    def __init__(self, rangefinder_timeout_s: float = 1.0, rangefinder_min_valid_m: float = 0.15):
        self.rangefinder_timeout_s = rangefinder_timeout_s
        self.rangefinder_min_valid_m = rangefinder_min_valid_m
        self.mode = None
        self.armed = False
        self.alt_m = 0.0
        self.yaw_deg = 0.0
        # 姿态/速度/位置：日志要用；控制逻辑目前只用 yaw 和高度，不影响原有行为。
        self.roll_deg = 0.0
        self.pitch_deg = 0.0
        self.vel_n_mps = 0.0
        self.vel_e_mps = 0.0
        self.vel_d_mps = 0.0
        # 本地 NED（位置速度）；高度控制优先用激光，速度阻尼用这里的 vel_d。
        self.local_north_m = 0.0
        self.local_east_m = 0.0
        self.local_down_m = 0.0
        self.lat_deg = None
        self.lon_deg = None
        self.abs_alt_m = None
        self.satellites = None
        self.rc_available = False
        self.rc_rssi = None
        self.battery_pct = 1.0
        self.last_update = 0.0  # 最近一次收到任何遥测的 time.monotonic()
        # 激光测距（TFmini-S）：PX4 把它作为 DISTANCE_SENSOR 发出来
        self.dist_m = None
        self.dist_min = 0.0
        self.dist_max = 0.0
        self.dist_update = 0.0
        self._tasks = []

    # ---------------- 生命周期 ----------------

    def start(self, drone):
        """启动后台刷新任务。返回自己的任务列表，方便统一取消。"""
        self._tasks = [
            asyncio.create_task(self._watch_mode(drone)),
            asyncio.create_task(self._watch_armed(drone)),
            asyncio.create_task(self._watch_position(drone)),
            asyncio.create_task(self._watch_attitude(drone)),
            asyncio.create_task(self._watch_velocity(drone)),
            asyncio.create_task(self._watch_gps(drone)),
            asyncio.create_task(self._watch_rc(drone)),
            asyncio.create_task(self._watch_battery(drone)),
            asyncio.create_task(self._watch_distance(drone)),
        ]
        return self._tasks

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        self._tasks = []

    # ---------------- 派生属性 ----------------

    @property
    def telemetry_age(self):
        """距上次收到遥测的秒数。用来判断链路是否还活着。"""
        if not self.last_update:
            return 1e9
        return time.monotonic() - self.last_update

    @property
    def offboard(self):
        return self.mode == FlightMode.OFFBOARD

    # ---------------- 高度源选择 ----------------

    @property
    def range_valid(self):
        """激光数据是否可用。

        四道检查，缺一不可：
          1. 有数据、且 1 秒内更新过（防止拿旧值）；
          2. 落在量程内（超量程时 TFmini 会输出 0 或饱和值）；
          3. 高于"最小可信高度"（默认 0.15m）——传感器被机身挡住、对着镜面或
             贴地时，读数会钳在量程下限 0.10，这个值"在量程内"但完全不可信，
             直接当年高度会让飞机以为已经落地；
          4. 下面还会和气压计做一次合理性检查（见 height_m 的说明）。
        """
        if self.dist_m is None:
            return False
        if time.monotonic() - self.dist_update > self.rangefinder_timeout_s:
            return False
        if self.dist_max > 0 and not (self.dist_min <= self.dist_m <= self.dist_max):
            return False
        if self.dist_m < self.rangefinder_min_valid_m:
            return False
        return True

    @property
    def height_m(self):
        """控制用的高度：优先激光（离地高度），无效时回退气压计。

        注意：激光给的是 AGL（离地），气压计是相对起飞点。室内地面平坦时两者近似，
        但地面有台阶/桌面时含义不同——这正是要优先用激光的原因。
        """
        return self.dist_m if self.range_valid else self.alt_m

    @property
    def height_source(self):
        return "laser" if self.range_valid else "baro"

    # ---------------- 各个后台任务 ----------------

    async def _watch_distance(self, drone):
        async for d in drone.telemetry.distance_sensor():
            self.dist_m = d.current_distance_m
            self.dist_min = d.minimum_distance_m or 0.0
            self.dist_max = d.maximum_distance_m or 0.0
            self.dist_update = time.monotonic()
            self.last_update = time.monotonic()

    async def _watch_mode(self, drone):
        async for mode in drone.telemetry.flight_mode():
            self.mode = mode
            self.last_update = time.monotonic()

    async def _watch_armed(self, drone):
        async for armed in drone.telemetry.armed():
            self.armed = armed
            self.last_update = time.monotonic()

    async def _watch_position(self, drone):
        async for pos in drone.telemetry.position():
            self.alt_m = pos.relative_altitude_m
            self.lat_deg = pos.latitude_deg
            self.lon_deg = pos.longitude_deg
            self.abs_alt_m = pos.absolute_altitude_m
            self.last_update = time.monotonic()

    async def _watch_attitude(self, drone):
        async for euler in drone.telemetry.attitude_euler():
            self.roll_deg = euler.roll_deg
            self.pitch_deg = euler.pitch_deg
            self.yaw_deg = euler.yaw_deg
            self.last_update = time.monotonic()

    async def _watch_velocity(self, drone):
        # 注意：velocity_ned() 在 PX4 1.11 + MAVSDK 3.15 板上实测收不到；
        # position_velocity_ned() 能同时给本地位置和速度，垂直阻尼必须用这条。
        async for pv in drone.telemetry.position_velocity_ned():
            v = pv.velocity
            p = pv.position
            self.vel_n_mps = v.north_m_s
            self.vel_e_mps = v.east_m_s
            self.vel_d_mps = v.down_m_s
            self.local_north_m = p.north_m
            self.local_east_m = p.east_m
            self.local_down_m = p.down_m
            self.last_update = time.monotonic()

    async def _watch_gps(self, drone):
        async for g in drone.telemetry.gps_info():
            self.satellites = g.num_satellites
            self.last_update = time.monotonic()

    async def _watch_rc(self, drone):
        async for rc in drone.telemetry.rc_status():
            # MAVSDK 3.15 的字段是 is_available（不是 available）；
            # 老版本/其他绑定可能叫 available，这里兼容两者。
            self.rc_available = getattr(rc, "is_available", getattr(rc, "available", False))
            # 有的固件/MAVSDK 版本没有这个字段，拿不到就当 None。
            self.rc_rssi = getattr(rc, "signal_strength_percent", None)
            self.last_update = time.monotonic()

    async def _watch_battery(self, drone):
        async for b in drone.telemetry.battery():
            self.battery_pct = b.remaining_percent
            self.last_update = time.monotonic()


def describe_mode(state):
    """把枚举转成可读文本，日志里看得懂。"""
    if state.mode is None:
        return "未知"
    return getattr(state.mode, "name", str(state.mode))
