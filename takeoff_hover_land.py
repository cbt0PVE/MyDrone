#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯代码起飞 → 定高悬停 → 降落（Offboard 速度控制）。

适用：
  - SITL（有 GPS / 本地位置）先验证流程；
  - 实机已接 GPS、光流或视觉定位，EKF2 的本地位置可用时。

为什么不再用姿态 + 推力做高度环：
  旧 hover_test.py 在 Python 里以约 10 Hz 发“姿态 + 推力”，高度环只有 P+I，
  没有垂直速度阻尼，而且激光和气压是硬切换。垂直方向是双积分，P 控制本身就
  容易振荡；控制频率低、传感器跳变、基础推力固定，都会让高度上下大幅摆动。
  这里只发“期望垂直速度”，由 PX4 内部的垂直速度环执行，外环只做高度到速度
  的换算，并加垂直速度阻尼。

注意：
  - 室内没有水平位置源时，Offboard 的速度保持也无法定点；脚本会在预检阶段
    检查 is_local_position_ok，不满足就退出，不要硬飞。
  - 正常收尾用 PX4 的 LAND，不使用 kill()。
"""

import argparse
import asyncio
import signal
import sys
import time

from mavsdk import System
from mavsdk.offboard import OffboardError

# Windows 控制台编码兼容
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

from vnav import link
from vnav.config import Config
from vnav.control import OffboardController
from vnav.flightlog import FlightLogger

# 端口写在文件顶部（按项目约定）。
# SITL: udp://:14540；飞控 USB: serial://COM6:115200；数传: serial://COM5:57600
PORT = "udp://:14540"

STOP = False


def _on_sigint(signum, frame):
    global STOP
    if STOP:
        raise KeyboardInterrupt
    STOP = True
    print("\n[!] Ctrl+C：准备降落；再按一次强制退出", flush=True)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def mode_name(mode):
    return getattr(mode, "name", str(mode))


def clamp(value, low, high):
    return max(low, min(high, value))


def altitude_velocity(target_alt, state, kp, kd, vz_max, deadband):
    """高度误差 -> NED 垂直速度（向下为正）。

    err > 0 表示当前低于目标，要上升，因此 vd 为负。
    第二项 -kd * vel_d 是垂直速度阻尼：正在上升（vel_d<0）时给出正向速度，
    把上升速度压下来，避免只靠位置 P 来回过冲。
    """
    err = target_alt - state.height_m
    vel_d = state.vel_d_mps
    if abs(err) <= deadband and abs(vel_d) <= 0.05:
        return 0.0
    vd = -kp * err - kd * vel_d
    return clamp(vd, -vz_max, vz_max)


async def wait_until(predicate, timeout_s, interval=0.1):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return False


async def wait_local_position(drone, timeout_s=30.0):
    """等 EKF2 的本地位置/速度估计可用。室内没有位置源时这里会等到超时。"""
    t0 = time.monotonic()
    last = None
    while time.monotonic() - t0 < timeout_s:
        h = await link.read_health(drone)
        if h is not None:
            last = h
            if h.is_local_position_ok:
                log("本地位置估计可用")
                return True
        await asyncio.sleep(1.0)
    if last is not None:
        log(f"本地位置不可用：local_position_ok={last.is_local_position_ok} "
            f"global_position_ok={last.is_global_position_ok}")
    else:
        log("读不到健康状态（health 超时）")
    return False


async def fly_to_altitude(drone, state, controller, flightlog, target_alt,
                          kp, kd, vz_max, deadband, hold_s, timeout_s=30.0):
    """从当前高度飞到目标高度，并在目标高度保持 hold_s 秒。"""
    t0 = time.monotonic()
    stable_since = None
    while time.monotonic() - t0 < timeout_s and not STOP:
        if not state.armed:
            raise RuntimeError("飞行中已上锁（可能是飞手接管或飞控保护）")
        if not state.offboard:
            raise RuntimeError(f"已离开 OFFBOARD（当前 {mode_name(state.mode)}），交还人工")
        if state.telemetry_age > 1.0:
            raise RuntimeError("遥测断流超过 1 秒")
        if state.height_m > target_alt + 2.0:
            raise RuntimeError(f"高度超过目标太多：{state.height_m:.2f} m")

        err = target_alt - state.height_m
        vd = altitude_velocity(target_alt, state, kp, kd, vz_max, deadband)
        await controller.send(0.0, 0.0, vd, state.yaw_deg)

        flightlog.state(alt=round(state.height_m, 3), alt_src=state.height_source,
                        vel_d=round(state.vel_d_mps, 3), vd_cmd=round(vd, 3),
                        mode=mode_name(state.mode), armed=int(state.armed))
        if abs(err) <= deadband and abs(state.vel_d_mps) <= 0.08:
            if stable_since is None:
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= 1.0:
                log(f"到达并稳定在 {state.height_m:.2f} m（目标 {target_alt:.2f} m）")
                break
        else:
            stable_since = None
        await asyncio.sleep(0.05)

    if STOP:
        return False
    if time.monotonic() - t0 >= timeout_s:
        log(f"[!] 爬升/收敛超时，当前 {state.height_m:.2f} m")
        return False

    # 保持：外环继续工作，不是简单地把速度置零
    t_hold = time.monotonic()
    while time.monotonic() - t_hold < hold_s and not STOP:
        if not state.armed or not state.offboard:
            raise RuntimeError("保持阶段被接管或上锁")
        vd = altitude_velocity(target_alt, state, kp, kd, vz_max, deadband)
        await controller.send(0.0, 0.0, vd, state.yaw_deg)
        flightlog.state(alt=round(state.height_m, 3), alt_src=state.height_source,
                        vel_d=round(state.vel_d_mps, 3), vd_cmd=round(vd, 3),
                        mode=mode_name(state.mode), armed=int(state.armed))
        await asyncio.sleep(0.05)
    return True


async def land_and_wait(drone, state, controller, flightlog, timeout_s=45.0):
    """用 PX4 的 LAND 模式降落，并等到上锁；不在空中强制 disarm。"""
    if not state.armed:
        return True
    flightlog.event("land_request")
    log("请求 PX4 降落 ...")
    try:
        await drone.action.land()
    except Exception as e:
        log(f"land() 发送失败：{e}")

    # 给 PX4 一点时间切到 LAND
    for _ in range(20):
        if mode_name(state.mode) == "LAND" or not state.armed:
            break
        await asyncio.sleep(0.1)

    # 如果还在 OFFBOARD，先退出 Offboard 再发一次 land()
    if state.armed and mode_name(state.mode) != "LAND":
        log("仍在 OFFBOARD，先退出 Offboard 再请求降落")
        try:
            await controller.release()
        except Exception as e:
            log(f"退出 Offboard 未确认：{e}")
        await asyncio.sleep(0.5)
        try:
            await drone.action.land()
        except Exception as e:
            log(f"第二次 land() 发送失败：{e}")

    if await wait_until(lambda: not state.armed, timeout_s, 0.5):
        log("已上锁，降落完成")
        flightlog.event("landed_disarmed")
        return True

    log("[!] 等待上锁超时：可能还在下降，或落地检测未触发；请用遥控器确认，不要强制 disarm")
    flightlog.event("land_timeout", level="WARN", mode=mode_name(state.mode),
                    alt=round(state.height_m, 2))
    return False


async def main(args):
    cfg = Config()
    cfg.control_hz = 20.0
    drone = await link.connect(args.port)
    state = link.TelemetryState()
    tasks = state.start(drone)
    flightlog = FlightLogger(prefix="hover_v2", state_hz=2.0)
    controller = OffboardController(drone, cfg, log=log)

    try:
        # 等遥测和本地位置
        if not await wait_until(lambda: state.last_update > 0, 10.0):
            raise RuntimeError("等不到遥测")
        if state.armed:
            raise RuntimeError("飞控已经解锁，拒绝继续")
        if not await wait_local_position(drone, args.position_timeout):
            raise RuntimeError("没有本地位置估计：SITL 等 GPS；实机需要 GPS/光流/视觉定位")

        # 先发流、再切模式、最后解锁
        await controller.start(state.yaw_deg)
        if not await wait_until(lambda: state.offboard, 5.0):
            raise RuntimeError("切了 OFFBOARD 但遥测里没看到，检查模式/参数")
        log("已进入 OFFBOARD，开始解锁")
        try:
            await asyncio.wait_for(drone.action.arm(), 10)
        except Exception as e:
            raise RuntimeError(f"解锁失败：{e}")
        if not await wait_until(lambda: state.armed, 10.0):
            raise RuntimeError("arm 已发送，但未等到 ARMED")
        log("已解锁，开始爬升")
        flightlog.event("armed")

        ok = await fly_to_altitude(
            drone, state, controller, flightlog, args.alt,
            args.kp, args.kd, args.vz_max, args.deadband, args.hold,
        )
        if ok:
            log("悬停阶段完成，准备降落")
        else:
            log("未完成悬停阶段，进入降落")
        await land_and_wait(drone, state, controller, flightlog)

    except KeyboardInterrupt:
        log("收到中断，准备降落")
        try:
            await land_and_wait(drone, state, controller, flightlog)
        except Exception as e:
            log(f"中断后的降落失败：{e}")
    except Exception as e:
        log(f"[X] {e}")
        flightlog.event("abort", level="ERROR", error=str(e))
        # 只有已经解锁且还没落地时才尝试降落
        if state.armed and state.height_m > 0.2:
            try:
                await land_and_wait(drone, state, controller, flightlog)
            except Exception as e2:
                log(f"异常后的降落失败：{e2}")
        return 1
    finally:
        try:
            await controller.release()
        except Exception:
            pass
        for t in tasks:
            t.cancel()
        await state.stop()
        flightlog.close()
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGINT, _on_sigint)
    ap = argparse.ArgumentParser(description="纯代码起飞 → 定高悬停 → 降落（SITL/有位置源的实机）")
    ap.add_argument("--port", default=PORT, help=f"MAVSDK 连接地址（默认 {PORT}）")
    ap.add_argument("--alt", type=float, default=1.0, help="目标高度 m")
    ap.add_argument("--hold", type=float, default=10.0, help="目标高度保持秒数")
    ap.add_argument("--kp", type=float, default=0.8, help="高度→垂直速度 P")
    ap.add_argument("--kd", type=float, default=0.2, help="垂直速度阻尼")
    ap.add_argument("--vz-max", type=float, default=0.5, help="最大垂直速度 m/s")
    ap.add_argument("--deadband", type=float, default=0.03, help="高度死区 m")
    ap.add_argument("--position-timeout", type=float, default=30.0,
                    help="等本地位置可用的最长时间 s")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args)))
