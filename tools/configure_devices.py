"""Discover camera inputs and configure the selected workbench SKU."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import NamedTemporaryFile

if __package__:
    from .setup_i18n import tr
else:
    from setup_i18n import tr

NO_DEFAULT = object()


def probe(*command):
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=20,
        env={**os.environ, "LC_ALL": "C"},
    )


def linux_devices(dev=Path("/dev")):
    result = probe("ip", "-json", "link", "show", "type", "can")
    if result.returncode:
        raise ValueError(
            tr("Cannot list SocketCAN interfaces: ", "无法查询 SocketCAN 接口：") + result.stderr.strip()
        )
    # iproute2 can emit empty objects for interfaces excluded by the type filter.
    interfaces = [item["ifname"] for item in json.loads(result.stdout) if item.get("ifname")]
    cameras = {}
    by_id = sorted((dev / "v4l/by-id").glob("*"))
    device_names = {path.resolve(): path.name for path in by_id if path.exists()}
    paths = sorted((dev / "v4l/by-path").glob("*")) + by_id + sorted(dev.glob("video[0-9]*"))
    for path in paths:
        target = path.resolve()
        if not path.exists() or target in cameras:
            continue
        result = probe("v4l2-ctl", "-D", "-d", str(path))
        caps = result.stdout.partition("Device Caps")[2]
        if result.returncode == 0 and re.search(r"^\s+Video Capture(?: Multiplanar)?$", caps, re.M):
            card = re.search(r"^\s*Card type\s*:\s*(.+)$", result.stdout, re.M)
            name = device_names.get(target) or (card[1].strip() if card else "")
            label = f"{name} · {path}" if name and name != path.name else str(path)
            cameras[target] = (label, str(path))
    return interfaces, list(cameras.values())


def mac_devices():
    result = probe("system_profiler", "SPCameraDataType")
    if result.returncode:
        raise ValueError(tr("Could not list macOS cameras.", "无法读取 macOS 相机列表。"))
    cameras = []
    name = ""
    for line in result.stdout.splitlines():
        if line.endswith(":"):
            name = line.strip()[:-1]
        elif "Unique ID:" in line:
            identifier = line.split("Unique ID:", 1)[1].strip()
            if identifier:
                cameras.append((name, identifier))
    print(
        tr(
            "On macOS, check the SDK CAN channel against the physical port on the board.",
            "macOS CAN 使用板载端口对应的 SDK 逻辑编号，请核对实际插口。",
        )
    )
    return ["can1", "can2", "can3", "can4"], cameras


def select(prompt, options, default=NO_DEFAULT):
    print(prompt)
    for index, (label, _) in enumerate(options, 1):
        print(f"  {index}. {label}")
    defaults = [i for i, (_, value) in enumerate(options, 1) if value == default]
    suffix = tr(f" [default {defaults[0]}]", f" [默认 {defaults[0]}]") if defaults else ""
    while True:
        choice = input(tr(f"Enter your choice{suffix}: ", f"请输入选项编号{suffix}：")).strip()
        if not choice and defaults:
            print()
            return default
        if choice.isascii() and choice.isdecimal() and len(choice) <= 6:
            index = int(choice)
            if 1 <= index <= len(options):
                print()
                return options[index - 1][1]
        print(tr("Enter a number from the list.", "请输入列表中的编号。"))


def select_head_camera(cameras, saved):
    # macOS USB camera IDs can end in the DaBai RGB vendor/product pair 2bc5:0561.
    if not any(value == saved for _, value in cameras):
        matches = []
        for name, value in cameras:
            label = name.lower()
            rgb = ("orbbec" in label or "dabai" in label) and "rgb" in label
            if rgb or value.lower().endswith("2bc50561"):
                matches.append(value)
        saved = matches[0] if len(matches) == 1 else NO_DEFAULT
    return select(
        tr("Select the head camera (RGB)", "选择头部相机（RGB）"),
        [*cameras, (tr("Skip the head camera", "暂不配置头部相机"), None)],
        saved,
    )


def device_config_paths(root, system):
    """Use the same local, legacy and template order as the launchers."""
    platform = "mac" if system == "Darwin" else "linux"
    path = root / ".local" / f"arms-local-{platform}.json"
    legacy = root / path.name
    existing = path if path.is_file() else legacy if legacy.is_file() else None
    return path, existing, existing or root / "config" / f"arms-{platform}.example.json"


def configure(root, system):
    sku = select(
        tr("Select the robot configuration", "选择要配置的 SKU"),
        [(tr("Single arm", "单臂"), "single"), (tr("Dual arm", "双臂"), "dual")],
        "single",
    )
    if system == "Linux":
        if not shutil.which("v4l2-ctl"):
            raise ValueError(
                tr("Run --hardware to install v4l-utils first.", "请先运行 --hardware 安装 v4l-utils。")
            )
        interfaces, cameras = linux_devices()
        if not interfaces:
            raise ValueError(
                tr(
                    "No SocketCAN interfaces found. Connect and configure a CAN adapter for hardware use. You can start the workbench directly for a demo.",
                    "未找到 SocketCAN 接口。连接真机前请接入并配置 CAN 适配器；体验演示可直接启动工作台。",
                )
            )
    else:
        interfaces, cameras = mac_devices()
    path, existing, source = device_config_paths(root, system)
    data = json.loads(source.read_text(encoding="utf-8"))
    roles = (
        [("arm", tr("Single arm", "单臂"))]
        if sku == "single"
        else [("left", tr("Left arm", "左臂")), ("right", tr("Right arm", "右臂"))]
    )
    selected_can = set()
    selected_cameras = set()
    if len(interfaces) < len(roles):
        raise ValueError(tr("Not enough CAN interfaces are available.", "可用 CAN 接口数量不足。"))
    for role, label in roles:
        arm = data[sku][role]
        options = [port for port in interfaces if port not in selected_can]
        if system == "Darwin" and selected_can:
            groups = ({"can1", "can2"}, {"can3", "can4"})
            options = [
                port for port in options if any(port in group and not group & selected_can for group in groups)
            ]
        arm["can"] = select(
            tr(f"{label} — select the CAN interface", f"选择{label} CAN"),
            [(port, port) for port in options],
            arm["can"],
        )
        selected_can.add(arm["can"])
        options = [entry for entry in cameras if entry[1] not in selected_cameras]
        options.append((tr("Skip this camera", "暂不配置相机"), None))
        default = arm.get("camera")
        if len(options) == 1:
            default = None
        elif default is None or not any(value == default for _, value in options):
            # Never silently skip a connected wrist camera or guess its side.
            default = NO_DEFAULT
        arm["camera"] = select(tr(f"{label} — select the wrist camera", f"选择{label}相机"), options, default)
        if arm["camera"]:
            selected_cameras.add(arm["camera"])
    if sku == "dual":
        options = [entry for entry in cameras if entry[1] not in selected_cameras]
        external = data[sku].setdefault("external_cameras", {})
        head = select_head_camera(options, external.get("head"))
        external["head"] = head
    print(tr("Review your configuration", "配置确认"))
    print(
        json.dumps(
            {role: {k: data[sku][role][k] for k in ("can", "camera")} for role, _ in roles},
            ensure_ascii=False,
            indent=2,
        )
    )
    if sku == "dual":
        missing = tr(
            "Not configured. Uncheck the head camera before recording on hardware.",
            "未配置，请在真机录制前取消勾选头部相机。",
        )
        print(tr("Head camera", "头部相机"), head or missing)
    if input(tr("Save configuration? Enter y to confirm: ", "写入配置？输入 y 确认：")).strip().lower() != "y":
        print(tr("Cancelled.", "已取消。"))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if existing is not None:
        backup = path.with_suffix(".json.bak")
        shutil.copy2(existing, backup)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(json.dumps(data, ensure_ascii=False, indent=4) + "\n")
            out.flush()
            if existing is not None:
                temporary.chmod(stat.S_IMODE(existing.stat().st_mode))
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    print(tr("Configuration saved to", "配置已写入"), path.relative_to(root))
    if existing is not None:
        print(tr("Previous configuration backed up to", "前一份配置已备份为"), backup.relative_to(root))
