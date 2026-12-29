from collections import deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from backend.devices.arms import CartesianQueueFull, Hardware, KinematicDemo
from backend.devices.kit import DeviceCleanupError, Kit
from backend.devices.sdk import (
    SdkConfigError, camera_identity, check_sdk, default_camera, load_motion_config, load_sdk,
    resolve_ee_frame, validate_can,
)


PROJECT = Path(__file__).resolve().parents[1]


class MotionConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sdk = sdk = Mock(RESOURCE_DIR=self.root, __version__="test", __file__="span_sdk")
        for kind, name in (("arm", "HyV2"), ("arm", "JqlHyV2"), ("gripper", "Rm001G1Dvt1")):
            folder = self.root / kind / name
            folder.mkdir(parents=True)
            (folder / "params.yaml").touch()
            (folder / f"{name}.urdf").touch()
            if name != "JqlHyV2":
                getattr(sdk, f"default_{kind}_config").return_value = folder / "params.yaml"
                getattr(sdk, f"default_{kind}_urdf").return_value = folder / f"{name}.urdf"
        self.config = config = sdk.Config.return_value
        config.arm.arm = sdk.ArmType.HyV2
        config.arm.gripper = sdk.GripperType.Rm001G1Dvt1
        config.arm.frequency_hz = 200
        config.arm.urdf_xml = '<robot name="arm"><link name="gripper_base_link"/><joint name="gripper"/></robot>'
        config.load_from_yaml.return_value.is_success = True
        config.combine_urdf.return_value.is_success = True

    def test_hardware_keeps_yaml_parameters_and_applies_bench_settings(self):
        config = self.config
        config.arm_params.kp = [123.] * 6
        config.gripper_params.kd = .17
        config.arm.enable_protection = [True] * 7
        args = SimpleNamespace(arm_type="HyV2", gripper="Rm001G1Dvt1", urdf="", gripper_urdf=None,
                               can="can3", camera=None, vr_config={"ee_frame": "gripper"},
                               joint_bounds=None, max_joint_step=None)
        with patch("backend.devices.arms.load_sdk", return_value=self.sdk):
            Hardware(args, self.root)
        config.load_from_yaml.assert_called_once_with(self.sdk.default_arm_config(),
                                                     self.sdk.default_gripper_config(), 200)
        self.sdk.ArmController.assert_called_once_with(config)
        self.assertEqual(config.arm.interface_name, "can3")
        self.assertEqual(config.arm.log_path, str(self.root))
        self.assertEqual(config.arm_params.kp, [123.] * 6)
        self.assertEqual(config.gripper_params.kd, .17)
        self.assertEqual(config.arm.enable_protection, [True] * 7)
        for params in (config.cartesian_params, config.cartesian_line_params, config.cartesian_qp_params):
            self.assertEqual(params.ee_link, "gripper_base_link")
        self.assertEqual(args.vr_config["ee_frame"], "gripper")

    def test_model_specific_yaml_with_custom_urdf(self):
        self.config.arm.arm = self.sdk.ArmType.JqlHyV2
        custom = self.root / "custom.urdf"
        custom.touch()
        config, paths = load_motion_config(self.sdk, "JqlHyV2", "Rm001G1Dvt1", urdf=custom)
        self.assertEqual(paths["arm_yaml"], self.root / "arm/JqlHyV2/params.yaml")
        config.combine_urdf.assert_called_once_with(self.sdk.ArmType.JqlHyV2, custom,
                                                    self.sdk.GripperType.Rm001G1Dvt1,
                                                    self.sdk.default_gripper_urdf())

    def test_gripper_setting_migrates_to_the_new_link_in_hardware_and_demo(self):
        for requested in ("gripper", "gripper_base_link"):
            with self.subTest(requested=requested):
                config, _ = load_motion_config(self.sdk, "HyV2", "Rm001G1Dvt1", ee_frame=requested)
                for params in (config.cartesian_params, config.cartesian_line_params, config.cartesian_qp_params):
                    self.assertEqual(params.ee_link, "gripper_base_link")

                item = json.loads((PROJECT / "config/arms-linux.example.json").read_text())["single"]["arm"]
                item["vr_config"]["ee_frame"] = requested
                args = Kit._arm_config(SimpleNamespace(gripper="Rm001G1Dvt1"), item)
                demo = KinematicDemo(PROJECT, args)
                self.sdk.load_urdf_xml.return_value = self.config.arm.urdf_xml
                with patch("backend.devices.arms.load_sdk", return_value=self.sdk), patch(
                    "backend.devices.vr_kinematics.VrKinematics"
                ) as kinematics:
                    demo.prepare_vr()
                self.assertEqual(kinematics.call_args.args[2]["ee_frame"], "gripper_base_link")
                self.assertEqual(demo.vr_config["ee_frame"], requested)
                self.assertEqual(args.vr_config["ee_frame"], requested)

    def test_old_sdk_model_does_not_pass_the_frame_check(self):
        self.config.arm.urdf_xml = '<robot name="arm"><link name="gripper"/><joint name="gripper_base_link"/></robot>'
        for requested in ("gripper", "gripper_base_link"):
            with self.subTest(requested=requested), self.assertRaises(SdkConfigError) as error:
                load_motion_config(self.sdk, "HyV2", "Rm001G1Dvt1", ee_frame=requested)
            self.assertIn("gripper_base_link", error.exception.diagnostic)
        with patch("backend.devices.sdk.load_sdk", return_value=self.sdk), self.assertRaises(SdkConfigError):
            check_sdk()
        self.sdk.ArmController.assert_not_called()

    def test_explicit_links_win_and_other_frames_are_not_remapped(self):
        xml = '<robot name="arm"><link name="gripper_base_link"/><link name="tcp"/></robot>'
        self.assertEqual(resolve_ee_frame(xml, "tcp", "ArtiXonGGripperV1"), "tcp")
        for frame, model in (("gripper", "CustomGripper"), ("typo", "Rm001G1Dvt1")):
            with self.subTest(frame=frame), self.assertRaises(SdkConfigError) as error:
                resolve_ee_frame(xml, frame, model)
            self.assertIn(frame, error.exception.diagnostic)
        with self.assertRaises(SdkConfigError):
            resolve_ee_frame("<robot>", "gripper", "Rm001G1Dvt1")

    def test_check_sdk_checks_device_frames_and_reports_the_failing_role(self):
        path = self.root / "devices.json"
        with patch("backend.devices.sdk.load_sdk", return_value=self.sdk):
            for platform in ("linux", "mac"):
                template = PROJECT / f"config/arms-{platform}.example.json"
                data = json.loads(template.read_text())
                for sku, role in (("single", "arm"), ("dual", "left"), ("dual", "right")):
                    self.assertEqual(data[sku][role]["vr_config"]["ee_frame"], "gripper_base_link")
                    data[sku][role]["vr_config"]["ee_frame"] = "gripper"
                saved = json.dumps(data)
                path.write_text(saved)
                for source in (template, path):
                    with self.subTest(platform=platform, source=source):
                        report = check_sdk(source)
                        self.assertEqual(report["ee_frame"], "gripper_base_link")
                        self.assertEqual(report["device_frames"], dict.fromkeys(
                            ("single.arm", "dual.left", "dual.right"), "gripper_base_link"))
                self.assertEqual(path.read_text(), saved)
            data["dual"]["right"]["vr_config"]["ee_frame"] = "bad_tcp"
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, r"devices.json: dual.right: .*bad_tcp"):
                check_sdk(path)
        self.sdk.ArmController.assert_not_called()

    def test_invalid_yaml_does_not_fall_back_to_defaults(self):
        self.config.load_from_yaml.return_value.is_success = False
        self.sdk.error_info.return_value = "INVALID_CONFIG"
        with self.assertRaisesRegex(ValueError, "INVALID_CONFIG"):
            load_motion_config(self.sdk, "HyV2", "Rm001G1Dvt1")
        self.config.load_from_yaml.return_value.is_success = True
        with self.assertRaisesRegex(ValueError, "型号与设备配置不符"):
            load_motion_config(self.sdk, "JqlHyV2", "Rm001G1Dvt1")
        self.sdk.default_gripper_config().unlink()
        with self.assertRaisesRegex(ValueError, "params.yaml"):
            load_motion_config(self.sdk, "HyV2", "Rm001G1Dvt1")
        self.config.combine_urdf.assert_not_called()

    def test_check_sdk_loads_yaml_without_controller_and_rejects_old_sdk(self):
        with patch("backend.devices.sdk.load_sdk", return_value=self.sdk):
            result = check_sdk()
            self.assertFalse(result["hardware_opened"])
            self.assertEqual(result["arm_yaml"], str(self.sdk.default_arm_config()))
            self.config.load_from_yaml.assert_called_once()
            self.sdk.ArmController.assert_not_called()
            del self.config.load_from_yaml
            del self.config.load_arm_control_from_yaml
            with self.assertRaisesRegex(ValueError, "load_from_yaml"):
                check_sdk()

    def test_split_config_maps_existing_bench_models_and_combines_first(self):
        sdk, config = self.sdk, self.config
        del config.load_from_yaml
        for kind, name in (("arm", "SpanV2"), ("gripper", "ArtiXonGGripperV1")):
            folder = self.root / kind / name
            folder.mkdir(parents=True)
            yaml, urdf = folder / "params.yaml", folder / f"{name}.urdf"
            yaml.touch()
            urdf.touch()
            getattr(sdk, f"default_{kind}_config").return_value = yaml
            getattr(sdk, f"default_{kind}_urdf").return_value = urdf
        sdk.ArmType = SimpleNamespace(SpanV2="SpanV2")
        sdk.GripperType = SimpleNamespace(ArtiXonGGripperV1="ArtiXonGGripperV1")
        config.arm.arm = sdk.ArmType.SpanV2
        config.arm.gripper = sdk.GripperType.ArtiXonGGripperV1
        config.arm.urdf_xml = '<robot name="arm"><link name="gripper_base_link"/></robot>'
        config.load_arm_control_from_yaml.return_value.is_success = True
        with patch("backend.devices.sdk.load_sdk", return_value=sdk):
            result = check_sdk()
        self.assertFalse(result["hardware_opened"])
        self.assertEqual(result["ee_frame"], "gripper_base_link")
        self.assertEqual(config.method_calls, [
            call.combine_urdf("SpanV2", sdk.default_arm_urdf(),
                              "ArtiXonGGripperV1", sdk.default_gripper_urdf()),
            call.load_arm_control_from_yaml(sdk.default_arm_config(), sdk.default_gripper_config(), 200),
        ])
        sdk.ArmController.assert_not_called()
        with self.assertRaisesRegex(ValueError, "SDK 不支持"):
            load_motion_config(sdk, "HyV2", "Rm001G1Sf1")


class SdkTests(unittest.TestCase):
    def test_load_requires_qp_python_api(self):
        sdk = SimpleNamespace(
            __version__="0.2.2.dev1",
            Mode=SimpleNamespace(SERVO_CARTESIAN=5),
            SDKResult=object,
            SDKError=SimpleNamespace(SERVO_CARTESIAN_UPDATE_FAILED=1),
            Pose=object,
            error_info=str,
            ArmController=SimpleNamespace(get_end_pose=lambda: None, set_cartesian_pose=lambda: None),
        )
        with patch("backend.devices.sdk.import_module", return_value=sdk) as importer:
            self.assertIs(load_sdk(), sdk)
            importer.assert_called_once_with("span_sdk")
            del sdk.ArmController.set_cartesian_pose
            with self.assertRaisesRegex(ValueError, "SERVO_CARTESIAN"):
                load_sdk()

    def test_streaming_future_is_checked_only_after_completion(self):
        arm = Hardware.__new__(Hardware)
        arm.sdk = SimpleNamespace(error_info=lambda result: result.error,
                                  SDKError=SimpleNamespace(QUEUE_FULL="QUEUE_FULL"))
        arm.arm_commands = deque()
        future = Mock()
        future.done.return_value = False
        future.result.return_value = SimpleNamespace(is_success=False, error="WRITE_FAILED")
        arm.arm = SimpleNamespace(set_joint_position=Mock(return_value=future))
        arm.apply_arm_target([0.0] * 7)
        arm.arm.set_joint_position.assert_called_once_with([0.0] * 6)
        arm.poll_commands(arm.arm_commands)
        future.result.assert_not_called()
        future.done.return_value = True
        with self.assertRaisesRegex(ValueError, "WRITE_FAILED"):
            arm.poll_commands(arm.arm_commands)
        self.assertFalse(arm.arm_commands)

        future.result.return_value = SimpleNamespace(is_success=False, error="QUEUE_FULL")
        with self.assertRaises(CartesianQueueFull):
            arm.submit_command(arm.arm_commands, Mock(return_value=future), object(), "提交末端目标")
        self.assertFalse(arm.arm_commands)

    def test_mode_waits_for_execution_result_with_timeout(self):
        arm = Hardware.__new__(Hardware)
        arm.sdk = SimpleNamespace(error_info=lambda result: result.error)
        future = Mock()
        future.done.side_effect = [False, True]
        future.result.return_value = SimpleNamespace(is_success=False, error="WRITE_FAILED")
        arm.arm = SimpleNamespace(set_mode=Mock(return_value=future))
        with patch("backend.devices.arms.time.sleep"), self.assertRaisesRegex(ValueError, "WRITE_FAILED"):
            arm.set_mode("SERVO_CARTESIAN")
        future.result.assert_called_once()
        future.reset_mock()
        future.done.side_effect = None
        future.done.return_value = False
        with patch("backend.devices.arms.time.monotonic", side_effect=[0.0, 1.1]):
            with self.assertRaisesRegex(ValueError, "尚未收到模式切换确认"):
                arm.set_mode("IDLE")
        future.result.assert_not_called()

    def test_platform_bindings(self):
        self.assertEqual(default_camera("darwin"), "")
        self.assertEqual(default_camera("linux"), "/dev/video0")
        self.assertEqual(camera_identity("abc-id", "darwin"), "abc-id")
        self.assertEqual(camera_identity("", "linux"), "/dev/video0")
        self.assertIsNone(camera_identity(None, "darwin"))
        with self.assertRaises(ValueError):
            camera_identity("/dev/video1", "darwin")
        with self.assertRaises(ValueError):
            validate_can("can5", "darwin")
        Kit.validate_bindings(["can1", "can2"], ["one", "two"], "darwin")
        with self.assertRaisesRegex(ValueError, "uniqueID"):
            Kit.validate_bindings(["can1", "can2"], ["", "two"], "darwin")
        with self.assertRaisesRegex(ValueError, "只能"):
            Kit.validate_bindings(["can1", "can1"], [], "linux")

    def test_second_arm_failure_closes_all_adapters(self):
        for fail_on_close in (False, True):
            with self.subTest(fail_on_close=fail_on_close):
                events = []

                class HardwareStub:
                    def __init__(self, config, log):
                        self.name = config
                        events.append(("configure", config))

                    def start(self):
                        events.append(("start", self.name))
                        if self.name == "right":
                            raise ValueError("device unavailable")

                    def close(self):
                        events.append(("close", self.name))
                        if self.name == "right" and fail_on_close:
                            raise RuntimeError("device close failed")

                with TemporaryDirectory() as tmp, patch("backend.devices.kit.Hardware", HardwareStub), patch.object(
                    Kit, "_devices", return_value={"left": "left", "right": "right"},
                ):
                    expected = DeviceCleanupError if fail_on_close else RuntimeError
                    with self.assertRaisesRegex(expected, "right 启动失败"):
                        Kit(Path(tmp), None, Path(tmp), "dual", "hardware")
                self.assertEqual(events, [
                    ("configure", "left"), ("configure", "right"),
                    ("start", "left"), ("start", "right"),
                    ("close", "right"), ("close", "left"),
                ])

    def test_stopping_drag_attempts_both_sides_even_if_left_fails(self):
        kit = Kit.__new__(Kit)
        kit.profile = SimpleNamespace(arms=("left", "right"))
        kit._drag = True
        kit.fault = None
        called = []

        def fail(_):
            raise RuntimeError("left failed")

        kit.arms = {"left": SimpleNamespace(set_drag=fail),
                   "right": SimpleNamespace(set_drag=called.append)}
        with self.assertRaisesRegex(RuntimeError, "left failed"):
            kit.set_drag(False)
        self.assertEqual(called, [False])
        with self.assertRaisesRegex(ValueError, "设备已锁定"):
            kit.require_ready()


if __name__ == "__main__":
    unittest.main()
