#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测飞控 IMU 遥测流：哪条可用、实际频率多少、时间戳是什么基准。

只订阅遥测，不发送 arm / offboard / 参数写入，不会改变飞控状态。
飞控已解锁时拒绝运行（VIO 采集阶段不上桨）。

香橙派实测入口：
    python3 tools/imu_probe.py
    python3 tools/imu_probe.py --rate 200 --duration 5
    python3 tools/imu_probe.py --stream imu --rate 0

注意：
- MAVSDK 3.15 有 imu / raw_imu / scaled_imu 三个流，都是同一组字段；
- imu 走 HIGHRES_IMU，SI 单位；raw_imu 是 RAW_IMU（单位不一定是 SI）；
- Imu.timestamp_us 来自飞控消息，不是主机接收时间；本脚本同时记录两者，
  用 offset = host_monotonic_us - timestamp_us 观察时钟关系。
"""

import argparse
import asyncio
import contextlib
import statistics
import time

from mavsdk import System

PORT = "serial:///dev/ttyACM0:115200"
STREAMS = ("imu", "raw_imu", "scaled_imu")
RATE_SETTER = {
    "imu": "set_rate_imu",
    "raw_imu": "set_rate_raw_imu",
    "scaled_imu": "set_rate_scaled_imu",
}


async def connect(port, timeout=15.0):
    drone = System()
    print(f"连接 {port} ...", flush=True)
    await asyncio.wait_for(drone.connect(system_address=port), timeout)

    async def _wait():
        async for state in drone.core.connection_state():
            if state.is_connected:
                return

    await asyncio.wait_for(_wait(), timeout)
    print("[OK] 通信建立", flush=True)
    return drone


async def is_armed(drone, timeout=5.0):
    try:
        return await asyncio.wait_for(anext(drone.telemetry.armed()), timeout)
    except Exception as exc:  # noqa: BLE001 - 探测脚本，读不到就报错退出
        print(f"[WARN] 读不到 armed 状态：{exc}", flush=True)
        return None


async def sample_stream(drone, name, duration):
    """订阅一条流 duration 秒，返回 [(host_monotonic_us, imu), ...]。"""
    getter = getattr(drone.telemetry, name)
    rows = []
    t0 = time.monotonic()
    async with contextlib.aclosing(getter()) as gen:
        while True:
            remaining = duration - (time.monotonic() - t0)
            if remaining <= 0:
                break
            try:
                imu = await asyncio.wait_for(anext(gen), remaining)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                break
            rows.append((time.monotonic_ns() // 1000, imu))
    return rows


def stats(values):
    if not values:
        return None
    return {
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
    }


def summarize(name, rows, duration):
    if not rows:
        print(f"[{name}] 没有收到任何消息（{duration:.0f}s）", flush=True)
        return

    hosts = [r[0] for r in rows]
    stamps = [r[1].timestamp_us for r in rows]
    host_dt = [b - a for a, b in zip(hosts, hosts[1:])]
    stamp_dt = [b - a for a, b in zip(stamps, stamps[1:])]
    offsets = [h - s for h, s in zip(hosts, stamps)]

    first = rows[0][1]
    print(f"[{name}] {len(rows)} 条 / {duration:.1f}s = {len(rows) / duration:.1f} Hz", flush=True)
    print(
        f"  首条 timestamp_us={first.timestamp_us} "
        f"（约 {first.timestamp_us / 1e9:.1f}s / {first.timestamp_us / 1e6 / 3600:.2f}h）",
        flush=True,
    )
    print(
        f"  加速度 FRD={first.acceleration_frd.forward_m_s2:.3f},"
        f"{first.acceleration_frd.right_m_s2:.3f},{first.acceleration_frd.down_m_s2:.3f} m/s^2  "
        f"角速度 FRD={first.angular_velocity_frd.forward_rad_s:.3f},"
        f"{first.angular_velocity_frd.right_rad_s:.3f},"
        f"{first.angular_velocity_frd.down_rad_s:.3f} rad/s  "
        f"温度={first.temperature_degc:.1f}C",
        flush=True,
    )
    if stamp_dt:
        s = stats(stamp_dt)
        print(
            f"  飞控时间戳间隔(us): min={s['min']} median={s['median']:.0f} max={s['max']}  "
            f"回退次数={sum(1 for d in stamp_dt if d < 0)}",
            flush=True,
        )
        print(
            f"  主机收包间隔(us): min={min(host_dt)} median={statistics.median(host_dt):.0f} "
            f"max={max(host_dt)}",
            flush=True,
        )
    off = stats(offsets)
    print(
        f"  offset(host_mono_us - fc_ts_us): first={offsets[0]} last={offsets[-1]} "
        f"min={off['min']} median={off['median']:.0f} max={off['max']} "
        f"漂移={offsets[-1] - offsets[0]}us",
        flush=True,
    )


async def main_async(args):
    drone = await connect(args.port)
    armed = await is_armed(drone)
    if armed:
        print("[ABORT] 飞控当前已解锁；探测/采集阶段不上桨，先上锁。", flush=True)
        return 2
    print(f"[OK] ARMED={armed}", flush=True)

    names = STREAMS if args.stream == "all" else (args.stream,)
    for name in names:
        if args.rate > 0:
            setter = getattr(drone.telemetry, RATE_SETTER[name])
            try:
                await asyncio.wait_for(setter(args.rate), 5.0)
                print(f"[{name}] 请求 {args.rate} Hz 成功", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[{name}] 请求 {args.rate} Hz 失败：{exc}", flush=True)
        rows = await sample_stream(drone, name, args.duration)
        summarize(name, rows, args.duration)
        await asyncio.sleep(0.5)
    return 0


def main():
    ap = argparse.ArgumentParser(description="探测飞控 IMU 遥测流")
    ap.add_argument("--port", default=PORT, help=f"MAVSDK 连接串，默认 {PORT}")
    ap.add_argument("--stream", choices=("all",) + STREAMS, default="all")
    ap.add_argument(
        "--rate",
        type=float,
        default=0,
        help="先请求的频率(Hz)；0=不改飞控的默认发送频率。imu 最大值通常在 200Hz 左右",
    )
    ap.add_argument("--duration", type=float, default=3.0, help="每条流采样秒数")
    args = ap.parse_args()
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
