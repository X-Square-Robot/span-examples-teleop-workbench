"""Asynchronous capture writer and Episode lifecycle."""
import json
import math
import os
import queue
import re
import threading
import time

from backend.metadata import atomic_json, marker_note, now, read_json
from .settings import DUAL_CAMERAS, DUAL_FEEDBACK


class Recording:
    """Only completed folders become visible. Interrupted writes stay in .partial."""
    def __init__(self, folder, task, mode, capture_settings):
        numbers = [int(m.group(1)) for p in folder.iterdir()
                   for m in [re.fullmatch(r"\.?episode_(\d+)(?:\.partial)?", p.name)] if m]
        manifest = read_json(folder / "task.json")
        sequence = max(max(numbers, default=0)+1, manifest.get("next_episode", 1))
        manifest["next_episode"] = sequence + 1
        atomic_json(folder / "task.json", manifest)
        self.id = f"episode_{sequence:04d}"
        self.path = folder / ("." + self.id + ".partial")
        self.final = folder / self.id
        self.path.mkdir()
        self.start = time.monotonic()
        self.paused_at = None
        self.paused_seconds = 0.0
        self.capture_settings = capture_settings
        self.active = {key: item for key, item in capture_settings["channels"].items() if item["enabled"] and "hz" in item}
        self.deadlines = {key: self.start for key in self.active}
        self.stats = {key: {"samples": 0, "first": None, "last": None} for key in self.active}
        if "wrist_camera" in self.active or DUAL_CAMERAS.keys() & self.active.keys():
            (self.path / "frames").mkdir()
        self.meta = {"schema": 2, "capture_settings": capture_settings, "id": self.id, "markers": [],
                     "task_id": task, "source": mode, "task_name": manifest["name"],
                     "task_description": manifest.get("description", ""), "started": now(),
                     "time_base": "host monotonic seconds from recording start, excluding pauses",
                     "joints": [f"arm_joint{i}" for i in range(1,7)] + ["gripper"],
                     "position_unit": "rad", "velocity_unit": "rad/s", "torque_unit": "N m"}
        self.extra_frames = {}
        self.camera_timeout_streaks = {}
        self.file = (self.path / "samples.jsonl").open("x", encoding="utf-8")
        self.writes = queue.Queue(maxsize=128)
        self.write_error = None
        self.writer = threading.Thread(target=self._write_loop, name="episode-writer", daemon=True)
        self.writer.start()

    def _write_loop(self):
        while True:
            operation = self.writes.get()
            if operation is None:
                return
            if self.write_error is None:
                try:
                    method, args = operation
                    method(*args)
                except Exception as exc:
                    self.write_error = exc

    def check(self):
        if self.write_error is not None:
            raise OSError(f"Episode 写盘失败：{self.write_error}") from self.write_error

    def _submit(self, method, *args):
        self.check()
        try:
            self.writes.put_nowait((method, args))
        except queue.Full as exc:
            raise OSError("Episode 写盘队列已满。") from exc

    def _join_writer(self):
        if self.writer.is_alive():
            self.writes.put(None)
            self.writer.join()

    def abort(self):
        try:
            self._join_writer()
        finally:
            self.file.close()


    def elapsed(self, when):
        end = self.paused_at if self.paused_at is not None else when
        return max(0, end - self.start - self.paused_seconds)

    def mark(self, *, continuous=False, note=""):
        if self.paused_at is not None:
            raise ValueError("录制已暂停，请先继续录制。")
        when = time.monotonic()
        markers = self.meta["markers"]
        marker = {"id": len(markers) + 1, "t": round(self.elapsed(when), 6), "note": marker_note(note)}
        markers.append(marker)
        if not continuous and self.capture_settings.get("pause_on_marker", False):
            self.paused_at = when
        return marker

    def resume_marker(self, marker_id, note):
        if self.paused_at is None:
            raise ValueError("当前录制没有暂停。")
        marker = self.meta["markers"][-1]
        if type(marker_id) is not int or marker_id != marker["id"]:
            raise ValueError("标记点已变更，请刷新后重试。")
        marker["note"] = marker_note(note)
        pause = time.monotonic() - self.paused_at
        self.paused_seconds += pause
        self.paused_at = None
        for key in self.deadlines:
            self.deadlines[key] += pause
        return marker

    def due(self, channel, now):
        return self.paused_at is None and channel in self.active and now >= self.deadlines[channel]

    def advance(self, channel, now):
        # Skip missed slots instead of generating samples retrospectively.
        hz = self.active[channel]["hz"]
        slot = math.floor(self.elapsed(now) * hz) + 1
        self.deadlines[channel] = self.start + self.paused_seconds + slot / hz

    def write(self, channel, when, payload):
        self._submit(self._write_channel, channel, round(self.elapsed(when), 6), payload)

    def note_camera_timeout(self, role, channel, when):
        count = self.camera_timeout_streaks.get(role, 0) + 1
        self.camera_timeout_streaks[role] = count
        self.meta.setdefault("camera_timeouts", []).append({
            "role": role, "channel": channel, "t": round(self.elapsed(when), 6),
            "error": "CAMERA_TIMEOUT",
        })
        return count

    def _write_channel(self, channel, t, payload):
        stats = self.stats[channel]
        row = {"stream": channel, "t": t}
        if channel == "wrist_camera" or channel in DUAL_CAMERAS:
            directory = "frames" if channel == "wrist_camera" else f"frames/{channel[7:]}"
            (self.path / directory).mkdir(exist_ok=True)
            frame = f"{directory}/{stats['samples']:06d}.jpg"
            (self.path / frame).write_bytes(payload)
            row["frame"] = frame
        else:
            for field in self.active[channel]["fields"]:
                if field == "endpose":
                    if field in payload:
                        row[field] = payload[field]
                else:
                    kind = DUAL_FEEDBACK.get(channel, (None, channel))[1]
                    row[field] = payload[field][:6] if kind == "arm_joints" else payload[field][6]
        self.file.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")
        if stats["samples"] == 0:
            stats["first"] = t
        stats["last"] = t
        stats["samples"] += 1

    def write_input(self, channel, when, payload):
        if self.paused_at is None and when >= self.start:
            self._submit(self._write_input, channel, round(self.elapsed(when), 6), payload)

    def _write_input(self, channel, t, payload):
        self._write_json({"stream": channel, "t": t, **payload})
        stats = self.stats.setdefault(channel, {"samples": 0, "first": t, "last": t})
        stats["last"] = t
        stats["samples"] += 1

    def write_session(self, when, states, action):
        if self.capture_settings["version"] == 3:
            if action:
                self._submit(self._write_json, {"stream": "session", "t": round(self.elapsed(when), 6),
                                               "arms": {}, "action": action})
            return
        selected = {}
        for name, state in states.items():
            joints = self.active.get("arm_joints", {}).get("fields", ())
            gripper = self.active.get("gripper", {}).get("fields", ())
            selected[name] = {
                "t": round(self.elapsed(state["t"]), 6),
                "arm_joints": state["position"][:6] if "position" in joints else None,
                "gripper": state["position"][6] if "position" in gripper else None,
                "feedback": {
                    "arm_joints": {field: state[field][:6] for field in joints},
                    "gripper": {field: state[field][6] for field in gripper},
                },
            }
        row = {"stream": "session", "t": round(self.elapsed(when), 6), "arms": selected, "action": action}
        self._submit(self._write_json, row)

    def _write_json(self, row):
        self.file.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")

    def write_camera(self, name, when, payload):
        self._submit(self._write_camera, name, round(self.elapsed(when), 6), payload)

    def _write_camera(self, name, t, payload):
        folder = self.path / "frames" / name
        folder.mkdir(exist_ok=True)
        number = self.extra_frames.get(name, 0)
        self.extra_frames[name] = number + 1
        filename = f"{number:06d}.jpg"
        (folder / filename).write_bytes(payload)
        row = {"stream": f"camera_{name}", "t": t,
               "frame": f"frames/{name}/{filename}"}
        self.file.write(json.dumps(row, separators=(",", ":")) + "\n")

    def finish(self, reason="user"):
        try:
            self._join_writer()
            self.check()
            self.file.flush()
            os.fsync(self.file.fileno())
            self.file.close()
            total = sum(stats["samples"] for stats in self.stats.values())
            if not total:
                raise ValueError("这条录制未收到有效数据。")
            for stats in self.stats.values():
                span = stats["last"] - stats["first"] if stats["samples"] else 0
                stats["measured_hz"] = round((stats["samples"] - 1) / span, 2) if span > 0 else None
            self.meta.update(duration=round(self.elapsed(time.monotonic()), 6), samples=total,
                             additional_camera_samples=self.extra_frames,
                             stream_stats=self.stats, ended=now(), end_reason=reason)
            atomic_json(self.path / "episode.json", self.meta)
            self.path.rename(self.final)
        finally:
            self.file.close()
        return self.meta
