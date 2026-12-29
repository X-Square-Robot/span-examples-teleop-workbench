import json
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory


@unittest.skipUnless(find_spec("numpy") and find_spec("PIL"), "Requires NumPy and Pillow")
class ExportAlignmentTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        from backend.datasets.lerobot_export import Episode

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "episode.json").write_text("{}", encoding="utf-8")
        Image.new("RGB", (2, 2)).save(folder / "frame.jpg")
        rows = []
        for t in range(6):
            rows.extend([
                {"stream": "wrist_camera", "t": t, "frame": "frame.jpg"},
                {"stream": "arm_joints", "t": t, "position": [t] * 6},
                {"stream": "gripper", "t": t, "position": t},
            ])
        for t in (1, 4):
            rows.append({"stream": "session", "t": t,
                         "action": {"kind": "cartesian", "targets": {"arm": [t] * 8}}})
        (folder / "samples.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        self.episode = Episode(folder)

    def with_vr_inputs(self, meta, rows):
        from backend.datasets.lerobot_export import Episode

        folder = self.episode.folder
        (folder / "episode.json").write_text(json.dumps(meta), encoding="utf-8")
        with (folder / "samples.jsonl").open("a", encoding="utf-8") as samples:
            for row in rows:
                print(json.dumps(row), file=samples)
        return Episode(folder)

    def test_single_grip_uses_selected_hand_and_does_not_anticipate_presses(self):
        episode = self.with_vr_inputs(
            {"control_mode": "vr", "vr_mapping": {"arm": "left"}, "vr_operation_hand": "right"},
            [{"stream": "vr_left", "t": 1.01, "grip": False, "trigger": 1.0},
             {"stream": "vr_right", "t": 1.01, "grip": True},
             {"stream": "vr_left", "t": 1.06, "grip": True, "trigger": 0.0},
             {"stream": "vr_left", "t": 1.1, "grip": False}])
        self.assertEqual(episode.features["observation.grip"],
                         {"dtype": "float32", "shape": (1,), "names": ["arm_grip"]})
        for t, value in ((1, 0), (1.05, 0), (1.06, 1), (1.1, 0)):
            frame = episode.sample(t, 0.15)
            self.assertEqual(frame["observation.grip"].tolist(), [value])
            self.assertEqual(frame["action"].tolist(), [1] * 8)
        self.assertIsNone(episode.sample(2, 0.15))  # Don't carry stale input across a gap.

    def test_missing_grip_is_not_exported_as_released(self):
        self.assertNotIn("observation.grip", self.episode.features)
        rows = [{"stream": "vr_right", "t": 1, "trigger": 0.0}]
        episode = self.with_vr_inputs({"control_mode": "vr", "vr_operation_hand": "right"}, rows)
        self.assertNotIn("observation.grip", episode.sample(1, 0.15))
        episode = self.with_vr_inputs(
            {"control_mode": "vr", "execution_arms": ["left", "right"], "capture_settings": {"version": 3}},
            [{"stream": "vr_left", "t": 1, "grip": True}])
        self.assertNotIn("observation.grip", episode.features)

    def test_grip_only_recording_uses_the_available_hand_and_its_timeline(self):
        (self.episode.folder / "samples.jsonl").write_text("", encoding="utf-8")
        episode = self.with_vr_inputs(
            {"control_mode": "vr"},
            [{"stream": "vr_right", "t": 0.05, "grip": False},
             {"stream": "vr_right", "t": 0.10, "grip": True}])
        self.assertEqual(episode.aligned_frame_times(20, 0.15), [0.05, 0.10])
        self.assertEqual(episode.sample(0.10, 0.15)["observation.grip"].tolist(), [1])

    def test_single_vr_uses_one_input_sample_for_pose_buttons_and_tracking(self):
        first = {"stream": "vr_left", "t": 1.01, "position": [1, 2, 3],
                 "rotation_xyzw": [0, 1, 0, 0], "grip": True, "trigger": 0.25,
                 "primary": False, "secondary": True, "tracking_valid": True}
        lost = {**first, "t": 1.06, "position": [0, 0, 0], "rotation_xyzw": [0, 0, 0, 1],
                "tracking_valid": False, "trigger": 0, "grip": False, "secondary": False}
        episode = self.with_vr_inputs(
            {"control_mode": "vr", "vr_mapping": {"arm": "left"}},
            [lost, {**first, "stream": "vr_right", "primary": True}, first])
        self.assertEqual(list(episode.vr_times), ["left"])
        frame = episode.sample(1.05, 0.15)
        for key, expected in (("position", [1, 2, 3]), ("rotation_xyzw", [0, 1, 0, 0]),
                              ("trigger", [0.25]), ("primary", [0]), ("secondary", [1]),
                              ("tracking_valid", [1])):
            self.assertEqual(frame[f"observation.vr.{key}"].tolist(), expected)
        self.assertEqual(frame["observation.grip"].tolist(), [1])
        self.assertEqual(frame["action"].tolist(), [1] * 8)
        invalid = episode.sample(1.06, 0.15)
        self.assertEqual(invalid["observation.vr.tracking_valid"].tolist(), [0])
        self.assertEqual(invalid["observation.vr.position"].tolist(), [0, 0, 0])
        self.assertEqual(invalid["observation.vr.secondary"].tolist(), [0])

    def test_dual_vr_fields_follow_left_then_right_and_independent_timestamps(self):
        (self.episode.folder / "samples.jsonl").write_text("", encoding="utf-8")
        left = {"stream": "vr_left", "t": 1.0, "position": [1, 2, 3],
                "rotation_xyzw": [1, 0, 0, 0], "grip": True, "trigger": 0.25,
                "primary": True, "secondary": False, "tracking_valid": True}
        right = {"stream": "vr_right", "t": 1.0, "position": [4, 5, 6],
                 "rotation_xyzw": [0, 0, 1, 0], "grip": False, "trigger": 0.75,
                 "primary": False, "secondary": True, "tracking_valid": True}
        episode = self.with_vr_inputs(
            {"execution_arms": ["left", "right"], "capture_settings": {"version": 3}, "control_mode": "vr"},
            [right, left, {**left, "t": 1.04, "position": [7, 8, 9]},
             {**right, "t": 1.06, "trigger": 0.5, "tracking_valid": False}])
        frame = episode.sample(1.05, 0.15)
        self.assertEqual(episode.features["observation.vr.position"]["names"],
                         ["left_x", "left_y", "left_z", "right_x", "right_y", "right_z"])
        self.assertEqual(frame["observation.vr.position"].tolist(), [7, 8, 9, 4, 5, 6])
        self.assertEqual(frame["observation.vr.rotation_xyzw"].tolist(), [1, 0, 0, 0, 0, 0, 1, 0])
        self.assertEqual(frame["observation.vr.trigger"].tolist(), [0.25, 0.75])
        self.assertEqual(frame["observation.vr.primary"].tolist(), [1, 0])
        self.assertEqual(frame["observation.vr.secondary"].tolist(), [0, 1])
        self.assertEqual(episode.sample(1.06, 0.15)["observation.vr.tracking_valid"].tolist(), [1, 0])

    def test_vr_fields_are_optional_and_independent(self):
        rows = [{"stream": "vr_right", "t": 1, "position": [1, 2, 3], "primary": True},
                {"stream": "vr_right", "t": 1.1, "position": [2, 3, 4]}]
        episode = self.with_vr_inputs({"control_mode": "vr", "vr_operation_hand": "right"}, rows)
        self.assertEqual(set(episode.features) - set(self.episode.features), {"observation.vr.position"})
        self.assertEqual(episode.sample(1, 0.15)["observation.vr.position"].tolist(), [1, 2, 3])
        drag = self.with_vr_inputs({"control_mode": "drag"}, [])
        self.assertEqual(drag.features, self.episode.features)

    def test_cartesian_gaps_keep_observations_through_final_home(self):
        times = self.episode.aligned_frame_times(1, 0.15)
        self.assertEqual(times, [1, 2, 3, 4, 5])
        self.assertEqual(self.episode.action_padding_start_frame(times), 4)
        for t, command in ((2, 1), (3, 4), (5, 4)):
            frame = self.episode.sample(t, 0.15)
            self.assertEqual(frame["action"].tolist(), [command] * 8)
            self.assertEqual(frame["observation.state"].tolist(), [t] * 7)

    def test_shortest_observation_still_limits_tail(self):
        for name in ("wrist_camera", "arm_joints", "gripper"):
            with self.subTest(stream=name):
                self.episode.times[name][-1] = 4.95
                times = self.episode.aligned_frame_times(1, 0.15)
                self.assertEqual(times, [1, 2, 3, 4])
                self.assertIsNone(self.episode.action_padding_start_frame(times))
                self.episode.times[name][-1] = 5

    def test_commands_alone_and_disjoint_streams(self):
        self.episode.times = {"action": [1, 4]}
        self.assertEqual(self.episode.aligned_frame_times(1, 0.15), [1, 2, 3, 4])
        self.episode.times["arm_joints"] = [5, 6]
        with self.assertRaisesRegex(ValueError, "no common time range"):
            self.episode.aligned_frame_times(1, 0.15)

    def test_joint_commands_keep_original_window(self):
        self.episode.action_kind = "joint"
        times = self.episode.aligned_frame_times(1, 0.15)
        self.assertEqual(times, [1, 2, 3, 4])
        self.assertIsNone(self.episode.action_padding_start_frame(times))

    def test_last_command_at_frame_boundary_is_not_padding(self):
        self.episode.times["action"] = [0.1, 0.3]
        times = self.episode.aligned_frame_times(10, 0.15)
        self.assertEqual(self.episode.action_padding_start_frame(times), 3)

    def test_dual_home_preserves_three_seconds_of_feedback_at_20_fps(self):
        from backend.datasets.lerobot_export import Episode

        folder = self.episode.folder
        arms = ["left", "right"]
        meta = {"execution_arms": arms, "capture_settings": {"version": 3}, "control_mode": "vr",
                "vr_operation_hand": "right", "vr_mapping": {"left": "left", "right": "right"}}
        (folder / "episode.json").write_text(json.dumps(meta), encoding="utf-8")
        with (folder / "samples.jsonl").open("w", encoding="utf-8") as samples:
            for i in range(81):
                t = i / 20
                for side in ("right", "left"):
                    print(json.dumps({"stream": f"vr_{side}", "t": t,
                                      "grip": i <= 20 if side == "left" else i == 21}), file=samples)
                for arm in arms:
                    for stream, position in (("arm_joints", [4 - t] * 6), ("gripper", 4 - t)):
                        print(json.dumps({"stream": f"{stream}_{arm}", "t": t, "position": position}), file=samples)
                if i <= 20:
                    action = {"kind": "cartesian", "targets": {arm: [t] * 8 for arm in arms}}
                    print(json.dumps({"stream": "session", "t": t, "action": action}), file=samples)
        episode = Episode(folder)
        times = episode.aligned_frame_times(20, 0.15)
        self.assertEqual(len(times), 81)
        self.assertEqual(episode.action_padding_start_frame(times), 21)
        self.assertEqual(episode.features["observation.grip"]["names"], ["left_grip", "right_grip"])
        self.assertEqual(episode.sample(times[20], 0.15)["observation.grip"].tolist(), [1, 0])
        self.assertEqual(episode.sample(times[21], 0.15)["observation.grip"].tolist(), [0, 1])
        last = episode.sample(times[-1], 0.15)
        self.assertEqual(last["observation.grip"].tolist(), [0, 0])
        self.assertEqual(last["observation.state"].tolist(), [0] * 14)
        self.assertEqual(last["action"].tolist(), [1] * 16)
        # A feedback outage during homing must still fail alignment.
        episode.times["gripper_left"] = [0, 1, 4]
        self.assertIsNone(episode.sample(2, 0.15))

    def test_observation_gaps_still_reject_frame(self):
        for name in ("wrist_camera", "arm_joints", "gripper"):
            with self.subTest(stream=name):
                times = self.episode.times[name]
                times[2] = 1.849
                self.assertIsNone(self.episode.sample(2, 0.15))
                times[2] = 1.85
                self.assertIsNotNone(self.episode.sample(2, 0.15))
                times[2] = 2
