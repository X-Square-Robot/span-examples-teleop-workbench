"""Exercise the setup CLI in temporary workspaces without opening hardware."""

import hashlib
import json
import os
import shutil
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from backend.api.http import Handler
from tools import configure_devices, setup_i18n, setup_workbench


class SetupLanguageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "app.py").touch()
        (self.root / "backend").mkdir()
        shutil.copytree(Path(__file__).resolve().parents[1] / "config", self.root / "config")
        self.addCleanup(setup_i18n.use_language, self.root, "en")
        self.enterContext(patch.dict(os.environ, {"LANG": "en_US.UTF-8", "LC_ALL": "", "LC_MESSAGES": ""}))

    def cli(self, *args, answers=(), tty=True, code=0):
        output = StringIO()
        argv = ["setup_workbench.py", "--workbench", str(self.root), *args]
        with (
            patch.object(sys, "argv", argv),
            patch("sys.stdin.isatty", return_value=tty),
            patch("builtins.input", side_effect=answers) as read,
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            try:
                setup_workbench.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, code, output.getvalue())
            else:
                self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(read.call_count, len(answers))
        return output.getvalue()

    def test_locale_precedence_fallback_and_help(self):
        os.environ["LANG"] = "zh_CN.UTF-8"
        self.assertIn("部署语言", self.cli("--help"))
        os.environ["LC_MESSAGES"] = "fr_FR.UTF-8"
        self.assertIn("Setup language", self.cli("--help"))
        os.environ["LC_ALL"] = "zh-Hans"
        self.assertIn("部署语言", self.cli("--help"))
        self.assertIn("Setup language", self.cli("--help", "--lang", "en"))
        self.assertFalse((self.root / ".local").exists())

    def test_interactive_menu_only_asks_once(self):
        with patch.object(setup_workbench, "configure"):
            output = self.cli("--configure", answers=["0", "2"])
            self.assertIn("Select language / 选择语言", output)
            self.assertIn("请输入 1 或 2", output)
            self.assertNotIn("Select language", self.cli("--configure"))
            self.assertIn("部署语言", self.cli("--help"))
            self.assertIn("Setup language", self.cli("--lang=en", "--help"))
            self.assertEqual(setup_i18n.saved_language(self.root), "zh")

    def test_explicit_language_skips_menu_and_updates_preference(self):
        with patch.object(setup_workbench, "configure"):
            for language in ("zh", "en"):
                output = self.cli("--configure", "--lang", language)
                self.assertNotIn("Select language", output)
                self.assertEqual(setup_i18n.saved_language(self.root), language)

    def test_only_saving_the_setup_language_refreshes_the_browser_default(self):
        with patch.object(setup_workbench, "configure"), patch.object(setup_workbench, "install_export"):
            self.cli("--configure", "--lang", "en")
            path = self.root / ".local/setup-language"
            os.utime(path, (1, 1))
            original = setup_i18n.saved_language_with_revision(self.root)
            self.cli("--configure")
            self.cli("--export", "--lang", "zh")
            self.assertEqual(setup_i18n.saved_language_with_revision(self.root), original)
            self.cli("--configure", "--lang", "en")
            language, revision = setup_i18n.saved_language_with_revision(self.root)
            self.assertEqual(language, "en")
            self.assertNotEqual(revision, original[1])

    def test_invalid_preference_uses_locale_default(self):
        (self.root / ".local").mkdir()
        (self.root / ".local/setup-language").write_bytes(b"\xff")
        os.environ["LANG"] = "zh_CN.UTF-8"
        with patch.object(setup_workbench, "configure"):
            self.cli("--configure", answers=[""])
        self.assertEqual(setup_i18n.saved_language(self.root), "zh")

    def test_web_page_uses_only_valid_saved_languages_on_each_request(self):
        web = self.root / "web"
        web.mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / "web/index.html", web)
        handler = SimpleNamespace(server=SimpleNamespace(project=self.root), reply=Mock())
        path = self.root / ".local/setup-language"
        path.parent.mkdir()
        for value, expected in [(None, ""), ("en", "en"), ("zh", "zh"), ('en" invalid', "")]:
            if value is not None:
                path.write_text(value + "\n", encoding="utf-8")
            for url in ("/", "/index.html"):
                Handler.get(handler, url)
                html, mime = handler.reply.call_args.args
                self.assertEqual(mime, "text/html")
                self.assertIn(f'data-setup-language="{expected}"'.encode(), html)
                if expected:
                    self.assertIn(f'data-setup-revision="{path.stat().st_mtime_ns}"'.encode(), html)
                else:
                    self.assertNotIn(b'data-setup-revision', html)

    def test_piped_answers_still_start_with_sku(self):
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="x86_64"),
            patch("shutil.which", return_value="v4l2-ctl"),
            patch.object(configure_devices, "linux_devices", return_value=(["can3"], [])),
        ):
            output = self.cli("--configure", answers=["1", "", "", "y"], tty=False)
        self.assertIn("Select the robot configuration", output)
        self.assertIn("Configuration saved", output)
        self.assertIsNone(setup_i18n.saved_language(self.root))
        saved = json.loads((self.root / ".local/arms-local-linux.json").read_text())
        self.assertEqual(saved["single"]["arm"]["can"], "can3")
        self.assertIsNone(saved["single"]["arm"]["camera"])

    def test_mac_configuration_uses_same_keys_in_both_languages(self):
        with (
            patch("platform.system", return_value="Darwin"),
            patch("platform.machine", return_value="arm64"),
            patch.object(configure_devices, "mac_devices", return_value=(["can2", "can3"], [])),
        ):
            answers = ["2", "", "", "", "", "1", "y"]
            output = self.cli("--configure", "--lang", "zh", answers=answers)
            self.assertIn("选择左臂 CAN", output)
            self.assertIn("选择头部相机", output)
            path = self.root / ".local/arms-local-mac.json"
            original = path.read_bytes()
            output = self.cli("--configure", "--lang", "en", answers=answers)
            self.assertIn("Left arm", output)
            self.assertIn("Select the head camera", output)
            self.assertEqual(original, path.read_bytes())
            self.assertEqual(original, path.with_suffix(".json.bak").read_bytes())

    def test_installers_share_first_interactive_choice(self):
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="x86_64"),
            patch("shutil.which", return_value="ffmpeg"),
            patch.object(setup_workbench, "verified_wheel"),
            patch.object(setup_workbench, "apt"),
            patch.object(setup_workbench, "run"),
        ):
            hardware = ("--hardware", "--wheel", "test.whl")
            export = ("--export",)
            for first, second in ((hardware, export), (export, hardware)):
                with self.subTest(first=first):
                    output = self.cli(*first, answers=["2"])
                    self.assertEqual(output.count("Select language / 选择语言"), 1)
                    self.assertIn("已就绪" if first == hardware else "已准备好", output)
                    self.assertIn("已就绪" if second == hardware else "已准备好", self.cli(*second))
                    with patch.object(setup_workbench, "configure") as configure:
                        self.assertNotIn("Select language", self.cli("--configure"))
                        configure.assert_called_once_with(self.root.resolve(), "Linux")
                    self.assertNotIn("Select language", self.cli(*first, "--lang", "en"))
                    self.assertEqual(setup_i18n.saved_language(self.root), "zh")
                    (self.root / ".local/setup-language").unlink()

    def test_noninteractive_export_uses_locale_without_saving(self):
        os.environ["LANG"] = "zh_CN.UTF-8"
        with patch("shutil.which", return_value="ffmpeg"), patch.object(setup_workbench, "run"):
            self.assertIn("导出环境已准备好", self.cli("--export", tty=False))
        self.assertIsNone(setup_i18n.saved_language(self.root))

    def test_validation_and_explicit_export_language_skip_menu(self):
        self.assertIn("--wheel 需与", self.cli("--wheel", "test.whl", "--lang", "zh", code=2))
        self.assertIn("--wheel requires", self.cli("--wheel", "test.whl", "--lang", "en", code=2))
        with patch("shutil.which", return_value="ffmpeg"), patch.object(setup_workbench, "run"):
            self.assertIn("导出环境已准备好", self.cli("--export", "--lang", "zh"))
            self.assertIn("export environment is ready", self.cli("--export", "--lang", "en"))
        self.assertIsNone(setup_i18n.saved_language(self.root))

    def test_hardware_rejects_missing_or_invalid_files_before_installing(self):
        wheel = self.root / "span_sdk-1.0.0-cp312-cp312-macosx_14_0_arm64.whl"
        with (
            patch("platform.system", return_value="Darwin"),
            patch("platform.machine", return_value="arm64"),
            patch.object(setup_workbench, "run") as run,
            patch.object(setup_workbench, "brew") as brew,
        ):
            self.assertIn("--wheel", self.cli("--hardware", code=2))
            self.assertIn("cp312", self.cli("--hardware", "--wheel", "bad.whl", answers=[""], code=1))
            self.assertIn("Missing SDK file", self.cli("--hardware", "--wheel", str(wheel), code=1))
            wheel.write_bytes(b"test")
            self.assertIn(".whl.sha256", self.cli("--hardware", "--wheel", str(wheel), code=1))
            Path(str(wheel) + ".sha256").write_text("invalid")
            self.assertIn("SHA-256", self.cli("--hardware", "--wheel", str(wheel), code=1))
            run.assert_not_called()
            brew.assert_not_called()

    def test_hardware_install_messages_and_checksum(self):
        wheel = self.root / "span_sdk-0.0.0-cp312-cp312-linux_x86_64.whl"
        wheel.write_bytes(b"test")
        checksum = Path(str(wheel) + ".sha256")
        checksum.write_text(hashlib.sha256(wheel.read_bytes()).hexdigest())
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="x86_64"),
            patch.object(setup_workbench, "apt"),
            patch.object(setup_workbench, "run") as run,
        ):
            args = ["--hardware", "--wheel", str(wheel), "--lang"]
            self.assertIn("SDK 和离线 VR 环境已就绪", self.cli(*args, "zh"))
            run.assert_any_call(ANY, "app.py", "--check-sdk", "--device-config",
                                str(self.root / "config/arms-linux.example.json"))
            local = self.root / ".local/arms-local-linux.json"
            local.parent.mkdir(exist_ok=True)
            local.touch()
            self.assertIn("SDK and offline VR are ready", self.cli(*args, "en"))
            run.assert_any_call(ANY, "app.py", "--check-sdk", "--device-config", str(local))
            wheel.write_bytes(b"invalid")
            self.assertIn("SHA-256 校验失败", self.cli(*args, "zh", code=1))
            self.assertIn("SHA-256 verification failed", self.cli(*args, "en", code=1))
        self.assertIsNone(setup_i18n.saved_language(self.root))
