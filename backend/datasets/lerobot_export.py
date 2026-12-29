"""Convert finalized SPAN episodes using the official LeRobot v3 writer."""
import argparse
from bisect import bisect_left, bisect_right
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

import numpy as np
from PIL import Image

from backend.metadata import atomic_json, read_json


TIME_EPSILON_S = 1e-9

# Preserve the existing Grip column. Other controller inputs are distinct from
# the robot's measured state and the targets in action, including the trigger.
VR_FEATURES = {
    "position": ("observation.vr.position", ("x", "y", "z")),
    "rotation_xyzw": ("observation.vr.rotation_xyzw", ("qx", "qy", "qz", "qw")),
    "grip": ("observation.grip", ("grip",)),
    "trigger": ("observation.vr.trigger", ("trigger",)),
    "primary": ("observation.vr.primary", ("primary",)),
    "secondary": ("observation.vr.secondary", ("secondary",)),
    "tracking_valid": ("observation.vr.tracking_valid", ("tracking_valid",)),
}


def valid_vr_value(field, value):
    if field == "trigger":
        return type(value) in (int, float) and 0 <= value <= 1
    if field in ("position", "rotation_xyzw"):
        return (isinstance(value, list) and len(value) == len(VR_FEATURES[field][1])
                and all(type(x) in (int, float) and math.isfinite(x) for x in value))
    return isinstance(value, bool)


class Episode:
    def __init__(self, folder):
        self.folder = folder
        self.meta = read_json(folder / "episode.json")
        self.streams = {}
        with (folder / "samples.jsonl").open(encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                if "stream" in row:
                    self.add(row["stream"], row)
                else:
                    position = row.get("position")
                    if isinstance(position, list) and len(position) == 7:
                        self.add("arm_joints", {"t": row["t"], "position": position[:6]})
                        self.add("gripper", {"t": row["t"], "position": position[6]})
                    if row.get("frame"):
                        self.add("wrist_camera", {"t": row.get("frame_t") or row["t"], "frame": row["frame"]})
        for rows in self.streams.values():
            rows.sort(key=lambda row: row["t"])
        self.arms = self.meta.get("execution_arms", ["arm"])
        self.channels = {}
        self.features = {}
        self.state_fields = []
        primary = self.arms[0]
        for name in ("wrist_camera", *sorted(key for key in self.streams if key.startswith("camera_"))):
            if name in self.streams:
                key = f"observation.images.{primary if name == 'wrist_camera' else name[7:]}"
                self.channels[key] = name
                with self.image(self.streams[name][0]) as image:
                    self.features[key] = {"dtype": "video", "shape": (*image.size[::-1], 3),
                                          "names": ["height", "width", "channels"]}
        mapping = {"arm_joints": tuple(f"joint_{i + 1}" for i in range(6)), "gripper": ("gripper",)}
        sample = next(iter(self.streams.get("session", [])), None)
        for name, labels in mapping.items():
            rows = self.streams.get(name, [])
            if rows and all("position" in row for row in rows):
                self.state_fields.append((name, primary, labels))
            if self.meta.get("capture_settings", {}).get("version") == 3:
                for arm in self.arms:
                    stream = f"{name}_{arm}"
                    rows = self.streams.get(stream, [])
                    if rows and all("position" in row for row in rows):
                        self.state_fields.append((stream, arm, labels))
            elif sample:
                for arm in self.arms[1:]:
                    if sample["arms"][arm].get(name) is not None:
                        self.state_fields.append(("session", arm, labels))
        if self.state_fields:
            names = [f"{arm}_{label}" for _, arm, labels in self.state_fields for label in labels]
            self.features["observation.state"] = {"dtype": "float32", "shape": (len(names),), "names": names}
        self.vr_fields = {}
        self.vr_times = self._configure_vr()
        actions = [row for row in self.streams.get("session", []) if row.get("action")]
        self.action_kind = None
        if actions:
            kinds = {row["action"]["kind"] for row in actions}
            if len(kinds) != 1:
                raise ValueError(f"{folder.name} has incompatible action types")
            self.action_kind = kinds.pop()
            self.streams["action"] = actions
            labels = (
                ["x", "y", "z", "qx", "qy", "qz", "qw", "trigger"] if self.action_kind == "cartesian"
                else [f"joint_{i + 1}" for i in range(6)] + ["gripper"]
            )
            names = [f"{arm}_{label}" for arm in self.arms for label in labels]
            self.features["action"] = {"dtype": "float32", "shape": (len(names),), "names": names}
        if not self.features:
            raise ValueError(f"{folder.name} has no camera images, joint positions, VR inputs, or actions")
        self.required = set(self.channels.values()) | {entry[0] for entry in self.state_fields}
        if self.action_kind:
            self.required.add("action")
        self.times = {name: [row["t"] for row in self.streams[name]] for name in self.required}

    def _configure_vr(self):
        """Select the recorded hands and index their input streams independently of actions."""
        if self.meta.get("control_mode", "vr") != "vr":
            return {}
        hands = ("left", "right")
        if len(self.arms) == 1:
            hand = self.meta.get("vr_mapping", {}).get(self.arms[0]) or self.meta.get("vr_operation_hand")
            if not hand:
                available = [side for side in hands if f"vr_{side}" in self.streams]
                if len(available) != 1:
                    return {}
                hand = available[0]
            hands = (hand,)
        inputs = {hand: self.streams.get(f"vr_{hand}", []) for hand in hands}
        if not all(inputs.values()):
            return {}
        prefixes = ("arm",) if len(hands) == 1 else hands
        for field, (key, labels) in VR_FEATURES.items():
            # Capture settings can omit individual fields. Never synthesize a
            # missing hand, a released button or a valid pose from an action.
            if not all(valid_vr_value(field, row.get(field)) for rows in inputs.values() for row in rows):
                continue
            names = [f"{prefix}_{label}" for prefix in prefixes for label in labels]
            self.features[key] = {"dtype": "float32", "shape": (len(names),), "names": names}
            self.vr_fields[field] = key
        if not self.vr_fields:
            return {}
        return {hand: [row["t"] for row in rows] for hand, rows in inputs.items()}

    def add(self, name, row):
        if not np.isfinite(row["t"]) or row["t"] < 0:
            raise ValueError("Episode contains an invalid time")
        self.streams.setdefault(name, []).append(row)

    def image(self, row):
        path = (self.folder / row["frame"]).resolve()
        if not path.is_relative_to(self.folder.resolve()):
            raise ValueError("Camera frame path is outside the episode")
        return Image.open(path)

    def sample(self, t, tolerance):
        matched = {}
        for name, times in self.times.items():
            i = bisect_left(times, t)
            selected = min((j for j in (i - 1, i) if 0 <= j < len(times)),
                           key=lambda j: abs(times[j] - t))
            # SDK homing can leave gaps in commands. Only observations must be fresh.
            if name != "action":
                hz = self.meta.get("capture_settings", {}).get("channels", {}).get(name, {}).get("hz")
                limit = max(tolerance, 0.5 / hz + 0.03) if hz else tolerance
                if abs(times[selected] - t) > limit + TIME_EPSILON_S:
                    return None
            matched[name] = self.streams[name][selected]
        out = {"task": self.meta.get("instruction") or self.meta.get("task_name") or "SPAN"}
        if self.vr_times:
            controllers = []
            for hand, times in self.vr_times.items():
                # Use one coherent sample per hand. At the start only, the
                # first input can arrive just after the first camera frame.
                index = max(0, bisect_right(times, t + TIME_EPSILON_S) - 1)
                if abs(times[index] - t) > tolerance + TIME_EPSILON_S:
                    return None
                controllers.append(self.streams[f"vr_{hand}"][index])
            for field, key in self.vr_fields.items():
                out[key] = np.asarray([row[field] for row in controllers], dtype=np.float32).reshape(-1)
        for key, name in self.channels.items():
            with self.image(matched[name]) as image:
                out[key] = np.asarray(image.convert("RGB"))
        if self.state_fields:
            positions = []
            for name, arm, labels in self.state_fields:
                row = matched[name]
                values = (row["arms"][arm]["arm_joints" if len(labels) == 6 else "gripper"]
                          if name == "session" else row["position"])
                positions.extend(values if isinstance(values, list) else [values])
            out["observation.state"] = np.asarray(positions, dtype=np.float32)
        if self.action_kind:
            actions = matched["action"]["action"]["targets"]
            out["action"] = np.asarray([x for arm in self.arms for x in actions[arm]], dtype=np.float32)
        return out

    def aligned_frame_times(self, fps, tolerance):
        # Adding VR inputs must not shift existing camera, state or action frame times.
        timeline = self.times or self.vr_times
        start = max(times[0] for times in timeline.values())
        end = min(times[-1] for times in timeline.values())
        if start > end + tolerance:
            raise ValueError(f"{self.folder.name}: enabled streams have no common time range")
        # During SDK homing the Cartesian command stream stops, but the cameras
        # and measured state keep recording. Keep their common tail for replay.
        if self.action_kind == "cartesian":
            end = min((times[-1] for name, times in self.times.items() if name != "action"), default=end)
        count = max(1, int((end - start + TIME_EPSILON_S) * fps) + 1)
        return [start + i / fps for i in range(count)]

    def action_padding_start_frame(self, frame_times):
        """First episode-local index holding the last command beyond its recorded range."""
        if not self.action_kind:
            return None
        index = bisect_right(frame_times, self.times["action"][-1] + TIME_EPSILON_S)
        return index if index < len(frame_times) else None


def export(sources, destination, fps, tolerance, progress_path=None):
    from lerobot.datasets import LeRobotDataset

    def report(stage, **details):
        if progress_path is not None:
            try:
                atomic_json(progress_path, {"stage": stage, **details})
            except OSError:
                # Progress is optional and must never interrupt the export.
                pass

    episodes = [Episode(path) for path in sources]
    if any((episode.features, episode.action_kind) != (episodes[0].features, episodes[0].action_kind)
           for episode in episodes[1:]):
        raise ValueError("The selected episodes have different fields, action formats or camera sizes. "
                         "Export episodes with matching configurations together.")
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".span-export-", dir=destination.parent))
    output = staging / "dataset"
    additional = []
    try:
        dataset = LeRobotDataset.create("local/span", fps, episodes[0].features, root=output,
                                        robot_type="span", use_videos=bool(episodes[0].channels))
        try:
            for index, episode in enumerate(episodes):
                frame_times = episode.aligned_frame_times(fps, tolerance)
                current = {"episode": episode.folder.name, "episode_number": index + 1,
                           "episode_count": len(episodes)}
                report("frames", **current, frames_done=0, frames_total=len(frame_times))
                next_update = time.monotonic() + 0.3
                for count, timestamp in enumerate(frame_times, 1):
                    frame = episode.sample(timestamp, tolerance)
                    if frame is None:
                        raise ValueError(f"{episode.folder.name}: could not align the sample at {timestamp:.3f}s within {tolerance:g}s.")
                    dataset.add_frame(frame)
                    if count < len(frame_times) and time.monotonic() >= next_update:
                        report("frames", **current, frames_done=count, frames_total=len(frame_times))
                        next_update = time.monotonic() + 0.3
                report("encoding" if episode.channels else "saving", **current)
                dataset.save_episode(parallel_encoding=False)
                first = frame_times[0]
                last = frame_times[-1]
                additional.append({
                    "episode_index": index, "source_episode": episode.meta["id"],
                    "sku": episode.meta.get("sku", "single"), "source_times_s": frame_times,
                    "control_mode": episode.meta.get("control_mode", "drag"),
                    "vr_hands": list(episode.vr_times),
                    "model": episode.meta.get("model"), "instruction": episode.meta.get("instruction"),
                    "action_kind": episode.action_kind,
                    "action_padding_start_frame": episode.action_padding_start_frame(frame_times),
                    "markers": [{**marker, "time_in_export_s": min(last, max(first, marker["t"])) - first
                                 if first - TIME_EPSILON_S <= marker["t"] <= last + TIME_EPSILON_S else None}
                                for marker in episode.meta.get("markers", [])],
                })
            report("finalizing")
        finally:
            dataset.finalize()
        (output / "span_episodes.json").write_text(json.dumps(additional, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
        output.rename(destination)
        # Polling pauses while the dialog is closed. Record when the dataset was actually ready.
        report("finalizing", finished_at=time.monotonic())
    finally:
        shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fps", type=int, default=20, choices=range(1, 31), metavar="1-30")
    parser.add_argument("--progress", type=Path, help="Optional path for export progress updates")
    parser.add_argument("--tolerance", type=float, default=0.15)
    parser.add_argument("episodes", type=Path, nargs="+")
    args = parser.parse_args()
    if not 0 < args.tolerance <= 1:
        parser.error("--tolerance must be in (0, 1] seconds")
    export(args.episodes, args.output, args.fps, args.tolerance, args.progress)
