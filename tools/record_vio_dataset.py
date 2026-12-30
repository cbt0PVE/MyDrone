#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采集 VIO 数据集：原始双目 MJPG（不重编码）+ Pixhawk IMU。

为什么存原始 MJPG：
- 香橙派实测，3840x1080 MJPG 在 Python 里解码一帧约 29 ms，加上 resize/编码
  会把采集拖到 23 FPS，并周期性地每 3 帧丢 1 帧；
- 改成 V4L2 原始压缩帧（CAP_PROP_CONVERT_RGB=0）后，只 grab/retrieve 不解码，
  实测稳定 30.0 FPS，完整分辨率保留，30 s 约 300-400 MB；
- 因此录制阶段只落盘 raw/*.jpg，左右目切分、下采样交给
  tools/extract_vio_frames.py 离线完成。

香橙派实测（2026-12-30）：
- 相机 SPCA2650 UVC，/dev/video0，3840x1080 MJPG，约 27-30 FPS；
- 飞控 IMU：MAVSDK `telemetry.imu()`（HIGHRES_IMU）默认约 194 Hz；
  `raw_imu` 收不到，`scaled_imu` 只有 25 Hz，所以固定用 `imu`；
- 用 grab() 后再读 CAP_PROP_POS_MSEC，可拿到 V4L2 的 CLOCK_MONOTONIC 毫秒
  时间戳（比主机 retrieve 返回早约 140 ms）；raw 模式下必须先 grab 再 get，
  直接 read() 时该属性为 0；
- IMU 的飞控时间戳是飞控开机后的微秒数，不是 Unix 时间；同时保留主机接收时间。

数据布局：
    <out>/
      raw/000000.jpg, ...        3840x1080 MJPG（左右拼接，相机原始数据）
      frames.csv                 frame_id,img_ts_us,ts_source,pos_msec,...,raw_bytes
      imu.csv                    seq,host_mono_ns,fc_ts_us,ax..gz..m..,temp_c
      stereo_calib.json          原标定副本（若找到）
      meta.json                  配置、实际帧率、计数

采集后切左右目：
    python3 tools/extract_vio_frames.py --dataset <out> --eye-width 960 --eye-height 540

采集前确认 ARMED False；本脚本遇到已解锁或无法确认未解锁会直接退出。
"""

import argparse
import asyncio
import contextlib
import csv
import json
import os
import queue
import shutil
import signal
import socket
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
from mavsdk import System

PORT = "serial:///dev/ttyACM0:115200"
DEFAULT_CALIB = "~/calib/stereo_calib.json"


# --------------------------------------------------------------------------- #
# 相机：只抓原始压缩帧
# --------------------------------------------------------------------------- #

def _fourcc_str(value):
    value = int(value)
    return "".join(chr((value >> (8 * i)) & 0xFF) for i in range(4))


class CameraRecorder:
    """一个线程 grab/retrieve 原始 MJPG，另一个线程直接写文件，不解码。"""

    def __init__(self, args, outdir, stop):
        self.args = args
        self.outdir = Path(outdir)
        self.stop = stop
        self.queue = queue.Queue(maxsize=args.queue)

        self.thread = None
        self.writer_thread = None
        self.cap = None
        self._frames_file = None
        self._frames_writer = None

        self.actual = {}
        self.capture_count = 0     # 成功 retrieve 的帧（含队列满丢掉的）
        self.saved_count = 0       # 真正写盘的帧
        self.dropped = 0           # 队列满丢掉的帧
        self.stale_dropped = 0     # 相机 open 后缓冲里积压的旧帧
        self.write_dropped = 0     # 写盘失败的帧
        self.read_errors = 0
        self.total_raw_bytes = 0
        self.first_img_ts_us = None
        self.last_img_ts_us = None
        self.error = None
        self._error_recorded = False

    def open(self):
        """打开相机。这个调用会阻塞约 1s，必须在 IMU 流开始前做完。"""
        cap = cv2.VideoCapture(self.args.device, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise RuntimeError(f"打不开相机 /dev/video{self.args.device}")
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.args.height)
        cap.set(cv2.CAP_PROP_FPS, self.args.fps)
        # 关闭解码：retrieve() 返回相机原始 MJPG 字节。
        cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
        self.cap = cap
        self.actual = {
            "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            "fps": float(cap.get(cv2.CAP_PROP_FPS)),
            "fourcc": _fourcc_str(cap.get(cv2.CAP_PROP_FOURCC)),
            "convert_rgb": 0,
        }
        print(
            f"[CAM] {self.actual['width']}x{self.actual['height']} "
            f"{self.actual['fourcc']} @ {self.actual['fps']:.1f} fps（原始压缩帧，不解码）",
            flush=True,
        )

        # 丢掉上电后的头几帧，让自动曝光/缓冲稳定。
        for _ in range(max(0, self.args.warmup)):
            cap.grab()
            cap.retrieve()

    def start(self):
        """建立文件并启动采集/写盘线程。要求先 open()，且不要阻塞事件循环。"""
        if self.cap is None:
            raise RuntimeError("CameraRecorder.open() 还没调用")
        (self.outdir / "raw").mkdir(parents=True, exist_ok=True)

        self._frames_file = open(self.outdir / "frames.csv", "w", newline="", encoding="utf-8")
        self._frames_writer = csv.writer(self._frames_file)
        self._frames_writer.writerow(
            [
                "frame_id",
                "img_ts_us",
                "ts_source",
                "pos_msec",
                "host_mono_ns",
                "host_unix_ns",
                "grab_ms",
                "retrieve_ms",
                "raw_bytes",
            ]
        )
        self._frames_file.flush()

        self.writer_thread = threading.Thread(target=self._writer_loop, name="cam-writer")
        self.thread = threading.Thread(target=self._capture_loop, name="cam-capture")
        self.writer_thread.start()
        self.thread.start()

    def _capture_loop(self):
        cap = self.cap
        try:
            while not self.stop.is_set():
                t0 = time.perf_counter()
                ok = cap.grab()
                grab_ms = (time.perf_counter() - t0) * 1000.0
                if not ok:
                    self.read_errors += 1
                    if self.read_errors >= 30:
                        print("[CAM] 连续读帧失败，停止采集", flush=True)
                        self.error = "camera read failed"
                        self.stop.set()
                        break
                    time.sleep(0.005)
                    continue

                # 必须在 grab() 之后、retrieve() 之前读；raw 模式下 retrieve 之后
                # CAP_PROP_POS_MSEC 可能为 0。这里拿到的是 V4L2 缓冲区时间戳。
                pos_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC))
                host_ns = time.monotonic_ns()
                host_unix = time.time_ns()

                t1 = time.perf_counter()
                ok, raw = cap.retrieve()
                retrieve_ms = (time.perf_counter() - t1) * 1000.0
                if not ok or raw is None or raw.size == 0:
                    self.read_errors += 1
                    if self.read_errors >= 30:
                        print("[CAM] 连续 retrieve 失败，停止采集", flush=True)
                        self.error = "camera retrieve failed"
                        self.stop.set()
                        break
                    continue
                self.read_errors = 0

                pos_us = int(round(pos_ms * 1000.0))
                host_us = host_ns // 1000
                lag_us = host_us - pos_us
                # V4L2 的 POS_MSEC 和 CLOCK_MONOTONIC 是同一时钟，正常滞后约 33ms
                # （相机缓冲一帧）。相机 open 后如果闲置一段时间再开始抓，缓冲里
                # 会积压几帧旧图，它们的 POS 时间戳会老好几秒——这些必须丢掉，
                # 不能拿主机时间冒充拍摄时间。
                if pos_ms > 0:
                    if lag_us > self.args.max_frame_lag_ms * 1000:
                        self.stale_dropped += 1
                        continue
                    img_ts_us = pos_us
                    ts_source = "v4l2"
                else:
                    # 极少数驱动不提供 POS_MSEC：退回主机 grab 时间。
                    img_ts_us = host_us
                    ts_source = "host"

                frame_id = self.capture_count
                self.capture_count += 1
                item = (
                    frame_id,
                    img_ts_us,
                    ts_source,
                    pos_ms,
                    host_ns,
                    host_unix,
                    grab_ms,
                    retrieve_ms,
                    raw.copy(),
                )
                try:
                    self.queue.put_nowait(item)
                except queue.Full:
                    self.dropped += 1
        except Exception as exc:  # noqa: BLE001 - 线程里必须兜住
            self.error = repr(exc)
            print(f"[CAM] 采集线程异常：{exc}", flush=True)
            self.stop.set()
        finally:
            try:
                cap.release()
            except Exception:
                pass
            # 通知 writer 结束；writer 还在跑，这里正常不会阻塞。
            while True:
                try:
                    self.queue.put(None, timeout=1.0)
                    break
                except queue.Full:
                    if self.writer_thread is not None and not self.writer_thread.is_alive():
                        break

    def _writer_loop(self):
        try:
            while True:
                item = self.queue.get()
                if item is None:
                    break
                if self.error is not None:
                    continue  # 已失败，把队列排空即可
                (
                    frame_id,
                    img_ts_us,
                    ts_source,
                    pos_ms,
                    host_ns,
                    host_unix,
                    grab_ms,
                    retrieve_ms,
                    raw,
                ) = item
                try:
                    data = raw.tobytes()
                    (self.outdir / "raw" / f"{frame_id:06d}.jpg").write_bytes(data)
                    self._frames_writer.writerow(
                        [
                            frame_id,
                            img_ts_us,
                            ts_source,
                            f"{pos_ms:.3f}",
                            host_ns,
                            host_unix,
                            f"{grab_ms:.3f}",
                            f"{retrieve_ms:.3f}",
                            len(data),
                        ]
                    )
                    self.saved_count += 1
                    self.total_raw_bytes += len(data)
                    if self.first_img_ts_us is None:
                        self.first_img_ts_us = img_ts_us
                    self.last_img_ts_us = img_ts_us
                    if self.saved_count % 30 == 0:
                        self._frames_file.flush()
                except Exception as exc:  # noqa: BLE001
                    self.write_dropped += 1
                    if not self._error_recorded:
                        self._error_recorded = True
                        self.error = repr(exc)
                        print(f"[CAM] 写盘线程异常：{exc}", flush=True)
                        self.stop.set()
        finally:
            if self._frames_file is not None:
                try:
                    self._frames_file.flush()
                except Exception:
                    pass
                try:
                    self._frames_file.close()
                except Exception:
                    pass

    def stop_and_join(self, timeout=15.0):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout)
        if self.writer_thread is not None:
            self.writer_thread.join(timeout)
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# IMU / MAVSDK
# --------------------------------------------------------------------------- #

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


async def read_armed(drone, timeout=5.0):
    try:
        return await asyncio.wait_for(anext(drone.telemetry.armed()), timeout)
    except Exception:  # noqa: BLE001
        return None


class ImuRecorder:
    """把 HIGHRES_IMU 逐条写 CSV；飞控时间戳和主机接收时间都保留。"""

    def __init__(self, drone, path, stop):
        self.drone = drone
        self.stop = stop
        self.path = Path(path)
        self.first_sample = asyncio.Event()
        self.count = 0
        self.error = None
        self.first_fc_ts_us = None
        self.last_fc_ts_us = None
        self.first_host_mono_ns = None
        self.last_host_mono_ns = None
        self._file = open(self.path, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._file)
        self._writer.writerow(
            [
                "seq",
                "host_mono_ns",
                "host_unix_ns",
                "fc_ts_us",
                "ax",
                "ay",
                "az",
                "gx",
                "gy",
                "gz",
                "mx",
                "my",
                "mz",
                "temp_c",
            ]
        )
        self._file.flush()

    async def run(self):
        try:
            async with contextlib.aclosing(self.drone.telemetry.imu()) as gen:
                while not self.stop.is_set():
                    try:
                        imu = await asyncio.wait_for(anext(gen), 0.2)
                    except asyncio.TimeoutError:
                        continue
                    except StopAsyncIteration:
                        break
                    host_ns = time.monotonic_ns()
                    host_unix_ns = time.time_ns()
                    a = imu.acceleration_frd
                    g = imu.angular_velocity_frd
                    m = imu.magnetic_field_frd
                    self._writer.writerow(
                        [
                            self.count,
                            host_ns,
                            host_unix_ns,
                            imu.timestamp_us,
                            a.forward_m_s2,
                            a.right_m_s2,
                            a.down_m_s2,
                            g.forward_rad_s,
                            g.right_rad_s,
                            g.down_rad_s,
                            m.forward_gauss,
                            m.right_gauss,
                            m.down_gauss,
                            imu.temperature_degc,
                        ]
                    )
                    if self.first_fc_ts_us is None:
                        self.first_fc_ts_us = imu.timestamp_us
                        self.first_host_mono_ns = host_ns
                    self.last_fc_ts_us = imu.timestamp_us
                    self.last_host_mono_ns = host_ns
                    self.count += 1
                    self.first_sample.set()
                    if self.count % 50 == 0:
                        self._file.flush()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            print(f"[IMU] 采集失败：{exc}", flush=True)
            self.stop.set()
        finally:
            try:
                self._file.flush()
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def write_meta(outdir, meta):
    tmp = Path(outdir) / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(Path(outdir) / "meta.json")


def copy_calib(outdir, calib_path):
    calib_path = Path(os.path.expanduser(str(calib_path)))
    if not calib_path.is_file():
        print(f"[CALIB] 没找到 {calib_path}，数据集里不带标定副本", flush=True)
        return None
    dst = Path(outdir) / "stereo_calib.json"
    shutil.copy2(calib_path, dst)
    print(f"[CALIB] 已复制 -> {dst}", flush=True)
    return dst


async def main_async(args):
    stop = threading.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"vio_{ts}" + (f"_{args.tag}" if args.tag else "")
    outdir = Path(os.path.expanduser(args.out)) / name
    outdir.mkdir(parents=True, exist_ok=True)

    meta = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "host": socket.gethostname(),
        "argv": args.argv,
        "outdir": str(outdir),
        "duration_s": args.duration,
        "port": args.port,
        "camera": {
            "device": f"/dev/video{args.device}",
            "requested": [args.width, args.height],
            "requested_fps": args.fps,
            "format": "raw MJPG (no decode)",
            "warmup_frames": args.warmup,
        },
        "imu": {"stream": "imu", "requested_rate_hz": args.imu_rate},
    }
    write_meta(outdir, meta)
    print(f"[OUT] {outdir}", flush=True)
    print(
        f"[CFG] 相机 {args.width}x{args.height} MJPG 原始帧；IMU 用 MAVSDK telemetry.imu()",
        flush=True,
    )

    cam = None
    imu = None
    imu_task = None
    drone = None
    start_mono = None
    exit_code = 0
    try:
        # 相机 open 会同步阻塞约 1s。先开相机，再订阅 IMU，否则这段阻塞会让
        # MAVSDK 的 IMU 流在恢复后补发 1s 数据，和相机时间对不上。
        if not args.no_camera:
            cam = CameraRecorder(args, outdir, stop)
            cam.open()

        if not args.no_imu:
            drone = await connect(args.port)
            armed = await read_armed(drone)
            if armed is not False:
                print(
                    f"[ABORT] 无法确认 ARMED=False（armed={armed}）；采集阶段不上桨，先检查飞控。",
                    flush=True,
                )
                return 2
            print(f"[OK] ARMED={armed}", flush=True)
            if args.imu_rate > 0:
                try:
                    await asyncio.wait_for(
                        drone.telemetry.set_rate_imu(args.imu_rate), 5.0
                    )
                    print(f"[IMU] 已请求 {args.imu_rate} Hz", flush=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"[IMU] 请求 {args.imu_rate} Hz 失败，用默认频率：{exc}", flush=True)
            imu = ImuRecorder(drone, outdir / "imu.csv", stop)
            imu_task = asyncio.create_task(imu.run())
            try:
                await asyncio.wait_for(imu.first_sample.wait(), 5.0)
            except asyncio.TimeoutError:
                print("[ABORT] 5s 内没收到 IMU 消息（检查串口/飞控）", flush=True)
                stop.set()
                await asyncio.wait_for(imu_task, 5.0)
                exit_code = 3
                return exit_code
            # MAVSDK 的 IMU 流刚订阅时会补发约 1s 的历史数据（主机接收时间被压缩）；
            # 等它排空再开相机，保证相机时段内 IMU 是实时的。imu.csv 开头的补发
            # 数据仍在，按时间戳过滤即可。
            if not args.no_camera and args.imu_settle > 0:
                print(f"[IMU] 等流补发排空 {args.imu_settle:.1f}s 再开相机", flush=True)
                await asyncio.sleep(args.imu_settle)

        if not args.no_camera:
            cam.start()
            calib = copy_calib(outdir, args.calib)
            if calib is not None:
                meta["calib"] = "stereo_calib.json"

        start_mono = time.monotonic()
        deadline = (start_mono + args.duration) if args.duration > 0 else None
        last_report = time.monotonic()
        while not stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
            now = time.monotonic()
            if now - last_report >= 5.0:
                last_report = now
                frames = cam.saved_count if cam is not None else "-"
                dropped = cam.dropped if cam is not None else "-"
                imu_n = imu.count if imu is not None else "-"
                print(
                    f"[RUN] {now - start_mono:5.1f}s frames={frames} dropped={dropped} imu={imu_n}",
                    flush=True,
                )
    finally:
        stop.set()
        if imu_task is not None:
            try:
                await asyncio.wait_for(imu_task, 5.0)
            except asyncio.TimeoutError:
                imu_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await imu_task
        if cam is not None:
            await asyncio.to_thread(cam.stop_and_join)

        elapsed = (time.monotonic() - start_mono) if start_mono is not None else 0.0
        if imu is not None:
            span_s = (
                (imu.last_host_mono_ns - imu.first_host_mono_ns) / 1e9
                if imu.last_host_mono_ns is not None and imu.first_host_mono_ns is not None
                else 0.0
            )
            hz = (imu.count - 1) / span_s if span_s > 0 and imu.count > 1 else 0.0
            meta["imu"].update(
                {
                    "count": imu.count,
                    "hz": round(hz, 2),
                    "first_fc_ts_us": imu.first_fc_ts_us,
                    "last_fc_ts_us": imu.last_fc_ts_us,
                    "first_host_mono_ns": imu.first_host_mono_ns,
                    "last_host_mono_ns": imu.last_host_mono_ns,
                }
            )
            if imu.error:
                meta["imu"]["error"] = imu.error
        if cam is not None:
            span_s = (
                (cam.last_img_ts_us - cam.first_img_ts_us) / 1e6
                if cam.last_img_ts_us is not None and cam.first_img_ts_us is not None
                else 0.0
            )
            fps = (cam.saved_count - 1) / span_s if span_s > 0 and cam.saved_count > 1 else 0.0
            meta["camera"].update(
                {
                    "actual": cam.actual,
                    "captured": cam.capture_count,
                    "saved": cam.saved_count,
                    "fps": round(fps, 2),
                    "dropped_queue_full": cam.dropped,
                    "dropped_stale": cam.stale_dropped,
                    "dropped_write": cam.write_dropped,
                    "read_errors": cam.read_errors,
                    "first_img_ts_us": cam.first_img_ts_us,
                    "last_img_ts_us": cam.last_img_ts_us,
                    "raw_bytes": cam.total_raw_bytes,
                }
            )
            if cam.error:
                meta["camera"]["error"] = cam.error
        meta["elapsed_s"] = round(elapsed, 2)
        meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
        write_meta(outdir, meta)

        imu_bad = imu is not None and (imu.count == 0 or bool(imu.error))
        cam_bad = cam is not None and (bool(cam.error) or cam.saved_count == 0)
        if (imu_bad or cam_bad) and exit_code == 0:
            exit_code = 1

        print(
            f"[DONE] {elapsed:.1f}s | 原始帧 {meta.get('camera', {}).get('saved', 0)} 帧 "
            f"({meta.get('camera', {}).get('fps', 0)} FPS, 丢 {meta.get('camera', {}).get('dropped_queue_full', 0)}) "
            f"| IMU {meta.get('imu', {}).get('count', 0)} 条 ({meta.get('imu', {}).get('hz', 0)} Hz) "
            f"| 输出 {outdir}",
            flush=True,
        )
        return exit_code


def main():
    ap = argparse.ArgumentParser(description="采集原始双目 MJPG + Pixhawk IMU 的 VIO 数据集")
    ap.add_argument("--port", default=PORT, help=f"MAVSDK 连接串，默认 {PORT}")
    ap.add_argument("--duration", type=float, default=30.0, help="采集秒数；0=一直录到 Ctrl+C")
    ap.add_argument("--out", default="~/vio_data", help="输出根目录，默认 ~/vio_data")
    ap.add_argument("--tag", default="", help="输出目录后缀，如 static / handheld")
    ap.add_argument("--no-camera", action="store_true", help="只录 IMU")
    ap.add_argument("--no-imu", action="store_true", help="只录相机")
    ap.add_argument("--device", type=int, default=0, help="/dev/videoN 的 N，默认 0")
    ap.add_argument("--width", type=int, default=3840, help="相机输出总宽")
    ap.add_argument("--height", type=int, default=1080, help="相机输出总高")
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--queue", type=int, default=60, help="原始帧写盘队列长度")
    ap.add_argument("--warmup", type=int, default=3, help="开始前丢弃的帧数")
    ap.add_argument(
        "--max-frame-lag-ms",
        type=float,
        default=200.0,
        help="V4L2 时间戳比主机 grab 时间老超过这么多毫秒就当作缓冲旧帧丢掉",
    )
    ap.add_argument("--imu-rate", type=float, default=0.0, help="请求的 IMU 频率；0=不改默认")
    ap.add_argument(
        "--imu-settle",
        type=float,
        default=1.5,
        help="首条 IMU 后等待流补发排空的秒数（默认 1.5）",
    )
    ap.add_argument("--calib", default=DEFAULT_CALIB, help="双目标定 JSON 路径")
    args = ap.parse_args()
    args.argv = os.sys.argv[:]
    if args.no_camera and args.no_imu:
        ap.error("--no-camera 和 --no-imu 不能同时给")
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - 命令行入口给一行可读错误
        print(f"[ERROR] {exc}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
