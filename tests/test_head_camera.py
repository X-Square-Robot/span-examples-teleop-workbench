import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend.runtime import Runtime
from tools import configure_devices


ROOT = Path(__file__).resolve().parents[1]


class HeadCameraTests(unittest.TestCase):
    def test_linux_prefers_usb_port_paths_for_same_id_cameras(self):
        with TemporaryDirectory() as tmp:
            dev = Path(tmp)
            by_id = dev / "v4l/by-id"
            by_path = dev / "v4l/by-path"
            by_id.mkdir(parents=True)
            by_path.mkdir()
            for index in range(6):
                (dev / f"video{index}").touch()
            left = by_path / "usb-0:1.3.1:1.0-video-index0"
            right = by_path / "usb-0:1.3.2:1.0-video-index0"
            left.symlink_to(dev / "video2")
            right.symlink_to(dev / "video0")
            (by_path / "usb-0:1.3.2:1.0-video-index1").symlink_to(dev / "video1")
            (by_id / "usb-SPCA2650-shared-id-video-index0").symlink_to(dev / "video0")
            head = by_path / "usb-0:1.3.3:1.0-video-index0"
            head.symlink_to(dev / "video4")
            (by_id / "usb-Orbbec_DaBai_RGB-video-index0").symlink_to(dev / "video4")

            def probe(command, *args):
                if command == "ip":
                    return SimpleNamespace(returncode=0, stdout='[{"ifname":"can2"},{"ifname":"can3"}]')
                target = Path(args[-1]).resolve().name
                caps = "Metadata Capture" if target == "video1" else "Video Capture"
                return SimpleNamespace(returncode=0, stdout=f"Card type : Camera\nDevice Caps :\n  {caps}\n")

            with patch.object(configure_devices, "probe", side_effect=probe):
                _, cameras = configure_devices.linux_devices(dev)
            self.assertEqual([path for _, path in cameras], list(map(str, (left, right, head, dev / "video3", dev / "video5"))))
            with patch("builtins.print"), patch("builtins.input", return_value=""):
                self.assertEqual(configure_devices.select_head_camera(cameras, None), str(head))

    def configure_dual(self, system, cameras):
        platform = "linux" if system == "Linux" else "mac"
        if system == "Linux":
            cameras = [(path, path) for path in cameras]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "config", root / "config")
            with patch.object(configure_devices, f"{platform}_devices", return_value=(["can2", "can3"], cameras)), \
                    patch("shutil.which", return_value="v4l2-ctl"), patch("builtins.print"), \
                    patch("builtins.input", side_effect=["2", "", "", "1", "", "1", "", "y"]):
                configure_devices.configure(root, system)
            return json.loads((root / ".local" / f"arms-local-{platform}.json").read_text())["dual"]

    def test_linux_selects_wrists_and_detects_rgb(self):
        wrists = ["/dev/video2", "/dev/video4"]
        cameras = [*wrists, "/dev/video0", "/dev/Orbbec_Depth", "/dev/Orbbec_RGB"]
        dual = self.configure_dual("Linux", cameras)
        self.assertEqual(dual["external_cameras"]["head"], cameras[-1])
        self.assertEqual([dual[side]["camera"] for side in ("left", "right")], wrists)

    def test_mac_uses_detected_rgb_id(self):
        cameras = [("Wrist Camera", "wrist-a"), ("Wrist Camera", "wrist-b"),
                   ("Orbbec Depth Sensor", "depth"), ("Orbbec DaBai DCW2 RGB Camera", "rgb")]
        dual = self.configure_dual("Darwin", cameras)
        self.assertEqual(dual["external_cameras"]["head"], "rgb")
        self.assertEqual([dual[side]["camera"] for side in ("left", "right")], ["wrist-a", "wrist-b"])

    def test_saved_camera_wins_and_ambiguous_cameras_require_a_choice(self):
        cameras = [("Orbbec RGB", "first"), ("Orbbec RGB", "second")]
        with patch("builtins.print"), patch("builtins.input", side_effect=["", "", "1"]):
            self.assertEqual(configure_devices.select_head_camera(cameras, "second"), "second")
            self.assertEqual(configure_devices.select_head_camera(cameras, None), "first")

    def test_missing_hardware_head_blocks_recording(self):
        runtime = Runtime.__new__(Runtime)
        runtime.device = SimpleNamespace(profile=SimpleNamespace(name="dual"), mode="hardware", drag=False)
        runtime.control = SimpleNamespace(mode="vr", vr_suspended=False, homing=False)
        runtime.settings_path = ROOT / "capture_settings.json"
        runtime.tasks = Mock()
        runtime.task, runtime.record, runtime.sample = "test", None, {}
        runtime.home_until = 0
        runtime.collect_camera = Mock()
        runtime.cameras = {"left": b"left", "right": b"right"}
        with TemporaryDirectory() as tmp:
            runtime.dual_settings_path = Path(tmp) / "capture-dual.json"
            with self.assertRaisesRegex(ValueError, "所选相机不可用：头部相机"):
                runtime.command("record", {"on": True})
