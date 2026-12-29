import math
from concurrent.futures import Future
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend.control.cartesian_vr import CartesianFollow
from backend.control.session import ControlSession
from backend.devices.arms import CartesianQueueFull, Hardware
from backend.runtime import Runtime


IDENTITY = [0, 0, 0, 1]
POSE = [0.3, 0, 0.2, *IDENTITY]


def sample(position, *, hand="right", rotation=IDENTITY):
    return SimpleNamespace(hand=hand, position=position, rotation_xyzw=rotation,
                           grip=True, received_monotonic=1.0)


class CartesianVrTests(unittest.TestCase):
    def test_record_home_completes_as_soon_as_all_sdk_results_succeed(self):
        for names in (("arm",), ("left", "right")):
            with self.subTest(arms=names):
                control = ControlSession(None)
                control.targets = names
                control.vr_hold = {}
                control.cartesian_follow = {name: Mock() for name in names}
                control.controllers = Mock(return_value=({name: {"grip": True} for name in names}, {}))
                arms = {name: Mock(home_future=None) for name in names}
                kit = SimpleNamespace(arms=arms, home=Mock())
                control.begin_vr_home(kit)
                kit.home.assert_called_once()
                for arm in arms.values():
                    arm.end_commands.assert_called_once()
                last = names[-1]
                arms[last].home_future = object()
                control.advance_vr_home(kit, {}, 1)
                self.assertTrue(control.homing)
                arms[last].home_future = None
                # No position threshold, velocity check or extra stable ticks.
                states = {name: {"position": [.2] * 7, "velocity": [.1] * 7} for name in names}
                control.advance_vr_home(kit, states, 3)
                self.assertFalse(control.homing)
                self.assertEqual(control.rearm, set(names))

                control.begin_vr_home(kit)
                arms[last].home_future = object()
                with self.assertRaisesRegex(RuntimeError, f"SDK.*{last}"):
                    control.advance_vr_home(kit, {}, control.home_deadline)

    def test_sdk_home_failure_is_reported_for_immediate_and_deferred_results(self):
        for immediate in (True, False):
            with self.subTest(immediate=immediate):
                arm = Hardware.__new__(Hardware)
                arm.sdk = Mock()
                arm.sdk.error_info.return_value = "TRAJECTORY_FAILED"
                arm.arm = Mock()
                arm.arm_commands = []
                arm.home_future = None
                result = SimpleNamespace(is_success=False)
                future = Future()
                arm.arm.homing.return_value = future
                if immediate:
                    future.set_result(result)
                    with self.assertRaisesRegex(ValueError, "TRAJECTORY_FAILED"):
                        arm.home()
                else:
                    arm.home()
                    future.set_result(result)
                    with self.assertRaisesRegex(ValueError, "TRAJECTORY_FAILED"):
                        arm.read_state()

    def test_gripper_maps_trigger_directly_to_travel(self):
        arm = Hardware.__new__(Hardware)
        arm.vr_config = {"gripper_range": [0.0, 1.526]}
        self.assertEqual(arm.cartesian_gripper_target(0.0), 0.0)
        self.assertEqual(arm.cartesian_gripper_target(0.5), 0.763)
        self.assertEqual(arm.cartesian_gripper_target(1.0), 1.526)
        self.assertEqual(arm.cartesian_gripper_target(1.1), 1.526)

    def test_mapping_returns_unfiltered_target(self):
        c = math.sqrt(0.5)
        follow = CartesianFollow({"controller_to_base_xyzw": [0, 0, c, c]})
        follow.set_reference([*POSE[:3], c, 0, 0, c])
        follow.target(sample([1, 2, 3]))
        with self.assertRaises(ValueError):
            follow.target(sample([1, 2, 3], rotation=[0] * 4))
        target = follow.target(sample([1, 2, 3.1]))
        self.assertAlmostEqual(target[0], 0.3)
        self.assertAlmostEqual(target[1], 0.1)

    def test_desktop_mapping_uses_grab_heading_and_keeps_z_up(self):
        c = math.sqrt(0.5)
        follow = CartesianFollow({"controller_to_base_xyzw": IDENTITY})
        follow.set_reference(POSE)
        # PICO -90 degrees around Y becomes ROS +90 degrees around Z.
        follow.target(sample([0, 0, 0], rotation=[0, -c, 0, c]))
        target = follow.target(sample([0, 0.1, 0.2]))
        for actual, expected in zip(target, [0.3, -0.2, 0.3, 0, 0, -c, c]):
            self.assertAlmostEqual(actual, expected)

    def test_dual_session_regrips_and_rejects_full_queue(self):
        configuration = {"controller_to_base_xyzw": IDENTITY}
        devices = {
            name: Mock(cartesian_vr=True, vr_config=configuration, read_endpose=Mock(return_value=POSE),
                       read_state=Mock(return_value={"position": [0.0] * 7, "status": ["Enabled"] * 7}),
                       cartesian_gripper_target=Mock(return_value=0.0))
            for name in ("left", "right")
        }
        kit = SimpleNamespace(mode="hardware", profile=SimpleNamespace(name="dual", arms=("left", "right")),
                              arms=devices, drag=False, states=lambda: {name: dev.read_state()
                                                                       for name, dev in devices.items()},
                              require_ready=Mock())
        control = ControlSession(None)
        control.controllers = Mock(return_value=(
            {name: {"grip": False, "trigger": 0.0} for name in devices}, {"generation": 1}))
        control.start(kit, "vr", {})
        with patch("backend.control.session.time.monotonic", return_value=1.0):
            control.begin_cartesian_follow(kit)
        for device in devices.values():
            device.prepare_cartesian.assert_called_once()
            device.apply_cartesian_target.assert_called_once_with(POSE)
        control.accept_cartesian_input(kit, sample([0, 0, 2]))
        control.accept_cartesian_input(kit, sample([0, 0, 2.1]))
        follow = control.cartesian_follow["right"]
        right = devices["right"]
        self.assertAlmostEqual(follow.output[0], 0.4)
        control.tick(kit, {}, 1.1)
        control.tick(kit, {}, 1.2)
        self.assertEqual(right.apply_cartesian_target.call_count, 3)
        right.apply_cartesian_target.side_effect = CartesianQueueFull("full")
        control.accept_cartesian_input(kit, sample([0, 0, 2.2]))
        control.tick(kit, {}, 1.3)
        self.assertIn("full", control.error)
        self.assertAlmostEqual(follow.output[0], 0.4)
        right.apply_cartesian_target.side_effect = None
        control.accept_cartesian_input(kit, sample([0, 0, 2.3]))
        control.tick(kit, {}, 1.4)
        self.assertAlmostEqual(follow.output[0], 0.6)
        self.assertIsNone(control.error)
        devices["left"].apply_cartesian_target.assert_called_once()
        control.grip_released(kit, "right")
        right.apply_cartesian_target.assert_called_with(POSE)
        self.assertIsNone(follow.origin)
        submissions = right.apply_cartesian_target.call_count
        control.grip_released(kit, "right")
        self.assertEqual(right.apply_cartesian_target.call_count, submissions)
        new_pose = [.35, *POSE[1:]]
        right.read_endpose.return_value = new_pose
        control.accept_cartesian_input(kit, sample([7, 0, 0]))
        right.apply_cartesian_target.assert_called_with(new_pose)


    def test_runtime_uses_ordered_release_to_resume_before_regrip(self):
        runtime = Runtime.__new__(Runtime)
        runtime.args = SimpleNamespace(lan_demo=False)
        release, regrip = sample([0, 0, 2]), sample([0, 0, 2])
        release.grip = False
        release.trigger = 0.0
        for frame in (release, regrip):
            frame.tracking_valid = True
        runtime.vr = Mock(freshness=0.5)
        runtime.vr.drain.return_value = [(1, release), (1, regrip)]
        runtime.vr.status.return_value = {"generation": 1, "controllers": {"right": regrip}}
        runtime.vr_generation = 1
        runtime.vr_disconnect_error = ""
        runtime.vr_previous = {}
        runtime.vr_side = lambda: "right"
        runtime.vr_mapping = lambda: {"arm": "right"}
        runtime.vr_profile = lambda: False
        runtime.control = Mock(mode="vr", vr_generation=1, vr_suspended=True,
                               cartesian_follow={"arm": object()}, targets=("arm",))
        runtime.device = object()
        runtime.record = None
        with patch("backend.runtime.time.monotonic", return_value=1.1):
            runtime.consume_vr()
        self.assertEqual([entry[0] for entry in runtime.control.method_calls],
                         ["grip_released", "resume_vr", "accept_cartesian_input"])
