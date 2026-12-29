"""Install and launch the workbench from a release checkout."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

if __package__:
    from .configure_devices import configure, device_config_paths
    from .setup_i18n import LANGUAGES, configure_language, tr, use_language
else:
    from configure_devices import configure, device_config_paths
    from setup_i18n import LANGUAGES, configure_language, tr, use_language

LINUX_SDK_DEPS = (
    "libtinyxml2-10",
    "libassimp5",
    "libboost-filesystem1.83.0",
    "libboost-serialization1.83.0",
    "liboctomap1.9t64",
    "liburdfdom-model4.0",
    "liburdfdom-world4.0",
)
MACOS_SDK_DEPS = ("boost", "tinyxml2", "assimp", "octomap", "urdfdom", "libusb")


def run(*command):
    subprocess.run(command, cwd=ROOT, check=True)


def python_env(directory):
    interpreter = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not interpreter.is_file():
        run(sys.executable, "-m", "venv", str(directory))
    try:
        run(str(interpreter), "-c", "import sys; sys.exit(sys.version_info[:2] != (3, 12))")
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            tr("A Python 3.12 virtual environment is required.", "需要 Python 3.12 虚拟环境。")
        ) from exc
    return str(interpreter)


def apt(*packages):
    if not shutil.which("sudo"):
        raise ValueError(
            tr(
                "Installing system packages requires sudo. Ask an administrator to install the missing packages and try again.",
                "安装系统包需要 sudo。请由管理员安装缺少的软件包后重试。",
            )
        )
    run("sudo", "apt-get", "update")
    run("sudo", "apt-get", "install", "-y", *packages)


def brew(*args):
    executable = shutil.which("brew")
    if executable is None:
        run("/bin/bash", str(Path(__file__).with_name("ensure-homebrew.sh")), tr("en", "zh"))
        executable = "/opt/homebrew/bin/brew"
    run(executable, "install", *args)


def install_export(system):
    print(tr("Checking FFmpeg and installing LeRobot export dependencies...",
             "正在检查 FFmpeg 并安装 LeRobot 导出依赖…"), flush=True)
    if not shutil.which("ffmpeg"):
        if system == "Linux":
            apt("ffmpeg")
        elif system == "Darwin":
            brew("ffmpeg")
        else:
            raise ValueError(
                tr(
                    "Install FFmpeg and add it to PATH before running --export.",
                    "请先安装 FFmpeg 并加入 PATH，再运行 --export。",
                )
            )
    interpreter = python_env(ROOT / ".local" / "export-venv")
    run(interpreter, "-m", "pip", "install", "-r", "requirements-export.txt")
    run(interpreter, "-c", "from lerobot.datasets import LeRobotDataset; "
        "from backend.datasets.lerobot_export import Episode")
    print(tr("The LeRobot export environment is ready.", "LeRobot 导出环境已准备好。"))


def install_demo_vr(interpreter):
    # The unrelated PyPI package named pinocchio shadows the robotics binding.
    run(interpreter, "-m", "pip", "uninstall", "-y", "pinocchio")
    run(interpreter, "-m", "pip", "install", "--only-binary=:all:", "pin==4.1.0", "numpy")
    run(
        interpreter,
        "-c",
        "import span_sdk, numpy, pinocchio; "
        'pinocchio.buildModelFromXML(\'<robot name="check"><link name="base"/></robot>\')',
    )


def verified_wheel(path):
    wheel = path.expanduser().resolve()
    if not re.fullmatch(r"span_sdk-.+-cp312-cp312-.+[.]whl", wheel.name):
        raise ValueError(
            tr("Expected a SPAN SDK cp312 wheel: ", "需要 SPAN SDK 的 cp312 wheel：") + wheel.name
        )
    checksum = wheel.with_name(wheel.name + ".sha256")
    for file in (wheel, checksum):
        if not file.is_file():
            raise ValueError(tr("Missing SDK file: ", "缺少 SDK 文件：") + str(file))
    match = re.match(r"([0-9a-fA-F]{64})(?:\s|$)", checksum.read_text(encoding="utf-8"))
    with wheel.open("rb") as data:
        digest = hashlib.file_digest(data, "sha256").hexdigest()
    if not match or match[1].lower() != digest:
        raise ValueError(tr("SHA-256 verification failed: ", "SHA-256 校验失败：") + wheel.name)
    return wheel


class SetupHelp(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, prefix or tr("usage: ", "用法："))


def main():
    global ROOT
    # Resolve the language before argparse renders help, even for --help --lang zh.
    early = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    early.add_argument("--lang", choices=LANGUAGES)
    early.add_argument("--workbench", type=Path, default=Path.cwd())
    options, _ = early.parse_known_args()
    ROOT = options.workbench.resolve()
    use_language(ROOT, options.lang)
    parser = argparse.ArgumentParser(
        description=tr(__doc__, "安装并启动 SPAN VR 遥操数采工作台。"),
        formatter_class=SetupHelp,
        allow_abbrev=False,
        add_help=False,
    )
    flags = parser.add_argument_group(tr("Options", "选项"))
    flags.add_argument("-h", "--help", action="help", help=tr("Show this help and exit", "显示帮助并退出"))
    flags.add_argument(
        "--lang",
        choices=LANGUAGES,
        help=tr("Setup language (saved with --configure)", "部署语言（使用 --configure 时保存）"),
    )
    modes = flags.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help=tr("Start the demo (default)", "启动基础演示（默认）"))
    modes.add_argument(
        "--hardware",
        action="store_true",
        help=tr("Install and check the SDK and offline VR dependencies", "安装 SDK 和离线 VR 依赖并自检"),
    )
    modes.add_argument(
        "--configure",
        action="store_true",
        help=tr("Detect devices and configure a single or dual arm setup", "查询设备并配置单臂或双臂 SKU"),
    )
    modes.add_argument("--export", action="store_true", help=tr("Set up LeRobot export", "配置 LeRobot 导出环境"))
    flags.add_argument(
        "--wheel",
        type=Path,
        help=tr("Required for --hardware: local SDK wheel with matching .whl.sha256",
                "--hardware 必填，本地 SDK wheel 及同目录下的同名 .whl.sha256"),
    )
    flags.add_argument("--port", type=int, default=8736, help=tr("Local demo port", "基础 Demo 的本地端口"))
    flags.add_argument(
        "--workbench",
        type=Path,
        default=Path.cwd(),
        help=tr("Workbench source directory (default: current directory)", "工作台源码目录，默认当前目录"),
    )
    args = parser.parse_args()
    if not (ROOT / "app.py").is_file() or not (ROOT / "backend").is_dir():
        parser.error(
            tr(
                "Use --workbench to specify the workbench source directory.",
                "请用 --workbench 指定工作台源码目录。",
            )
        )
    if args.wheel is not None and not args.hardware:
        parser.error(tr("--wheel requires --hardware", "--wheel 需与 --hardware 一起使用"))
    if sys.version_info[:2] != (3, 12):
        parser.error(tr("Use CPython 3.12.", "请使用 CPython 3.12"))
    system = platform.system()
    arch = platform.machine().lower()
    if system == "Linux":
        target = f"linux-{arch}"
    elif system == "Darwin" and arch == "arm64":
        target = "macos-arm64"
    elif system == "Windows" and arch in {"amd64", "x86_64"}:
        target = "windows-x86_64"
    else:
        parser.error(tr("Unsupported platform: ", "当前平台尚未纳入部署范围：") + f"{system}/{arch}")
    if target not in {"linux-x86_64", "linux-aarch64", "macos-arm64", "windows-x86_64"}:
        parser.error(tr("Unsupported platform: ", "当前平台尚未纳入部署范围：") + target)
    if args.hardware and system == "Windows":
        parser.error(
            tr(
                "Windows supports the demo only. Hardware support is not available yet.",
                "Windows 真机 SDK 和设备后端尚未接入，当前可体验基础 Demo。",
            )
        )
    if args.hardware and args.wheel is None:
        parser.error(tr("--hardware requires --wheel and a matching .whl.sha256 file.",
                        "--hardware 需要使用 --wheel 指定本地安装包，并在同目录放置同名 .whl.sha256 文件。"))
    if args.configure and system == "Windows":
        parser.error(
            tr(
                "Device configuration is available on Linux and macOS only.",
                "设备配置目前用于 Linux 和 macOS 真机。",
            )
        )
    try:
        # Only the device wizard persists an explicit --lang override.
        if args.configure or ((args.hardware or args.export) and args.lang is None):
            configure_language(ROOT, args.lang)
        if args.configure:
            configure(ROOT, system)
            return
        if args.export:
            install_export(system)
            return

        if args.hardware:
            wheel = verified_wheel(args.wheel)
        interpreter = python_env(ROOT / ".venv")
        if args.hardware:
            print(tr("Installing system dependencies and ADB...", "正在安装系统依赖和 ADB…"), flush=True)
            if system == "Linux":
                apt("adb", "v4l-utils", *LINUX_SDK_DEPS)
            else:
                brew("--formula", *MACOS_SDK_DEPS)
                if not shutil.which("adb"):
                    brew("--cask", "android-platform-tools")
            print(tr("Installing the SPAN SDK...", "正在安装 SPAN SDK…"), flush=True)
            run(interpreter, "-m", "pip", "install", "--force-reinstall", str(wheel))
            print(tr("Checking the SDK without opening hardware...", "正在进行 SDK 自检，不会连接真机…"), flush=True)
            try:
                _, _, source = device_config_paths(ROOT, system)
                run(interpreter, "app.py", "--check-sdk", "--device-config", str(source))
            except subprocess.CalledProcessError as exc:
                raise ValueError(
                    tr("SDK check failed. See the diagnostic above.", "SDK 自检失败，请查看上方诊断信息。")
                ) from exc
            print(tr("Installing and checking offline VR dependencies...", "正在安装并检查离线 VR 依赖…"), flush=True)
            install_demo_vr(interpreter)
            script = "start-workbench-linux.sh" if system == "Linux" else "start-workbench-mac.sh"
            print(
                tr(
                    f"SDK and offline VR are ready. Run ./{script} after configuring your devices.",
                    f"SDK 和离线 VR 环境已就绪。确认设备配置后运行 ./{script}。",
                )
            )
            return
        run(interpreter, "app.py", "--no-browser", "--port", str(args.port))
    except EOFError:
        parser.exit(1, tr("Input closed. Setup cancelled.\n", "输入已关闭，部署已取消。\n"))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, tr("Setup failed: ", "部署失败：") + f"{exc}\n")
    except KeyboardInterrupt:
        parser.exit(130)


if __name__ == "__main__":
    main()
