"""SPAN hardware SDK baseline and platform device validation."""
from importlib import import_module
import json
from pathlib import Path
import re
import sys
from xml.etree import ElementTree


SDK_TAG = "v0.3.0"
MAC_CAN_CHANNELS = ("can1", "can2", "can3", "can4")
ARM_RENAMES = {"HyV1": "SpanV1", "HyV2": "SpanV2"}
GRIPPER_RENAMES = {"Rm001G1Dvt1": "ArtiXonGGripperV1"}
GRIPPER_FRAME = "gripper_base_link"


class SdkConfigError(ValueError):
    """Keep the Web API message stable and provide an English CLI diagnostic."""

    def __init__(self, message, diagnostic):
        super().__init__(message)
        self.diagnostic = diagnostic


def supports_cartesian_targets(sdk):
    controller = getattr(sdk, "ArmController", None)
    mode = getattr(sdk, "Mode", None)
    return (hasattr(sdk, "SDKResult") and callable(getattr(sdk, "error_info", None))
            and callable(getattr(sdk, "Pose", None)) and hasattr(mode, "SERVO_CARTESIAN")
            and all(callable(getattr(controller, method, None))
                    for method in ("get_end_pose", "set_cartesian_pose")))


def load_sdk():
    try:
        sdk = import_module("span_sdk")
    except (ImportError, OSError) as exc:
        raise SdkConfigError(f"无法加载 SPAN SDK 的 Python 绑定或动态库：{exc}",
                             f"Could not load the SPAN SDK Python binding or shared libraries: {exc}") from exc
    version = getattr(sdk, "__version__", None)
    if not supports_cartesian_targets(sdk):
        raise SdkConfigError(
            f"需要支持 SERVO_CARTESIAN 的 span_sdk Python 包，当前版本：{version or '未知'}。",
            f"span_sdk must support SERVO_CARTESIAN. Installed version: {version or 'unknown'}.")
    if not hasattr(getattr(sdk, "SDKError", None), "SERVO_CARTESIAN_UPDATE_FAILED"):
        raise SdkConfigError(
            f"需安装 Set 接口返回 MoveFuture 的 span_sdk。当前版本：{version or '未知'}。",
            f"span_sdk Set methods must return MoveFuture. Installed version: {version or 'unknown'}.")
    return sdk


def default_camera(platform=None):
    return "" if (platform or sys.platform) == "darwin" else "/dev/video0"


def validate_can(name, platform=None):
    platform = platform or sys.platform
    if platform == "darwin":
        if name not in MAC_CAN_CHANNELS:
            raise ValueError("macOS CAN 通道应使用 SDK 的 gs_usb 映射：can1、can2、can3 或 can4。")
    elif platform == "linux":
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", name):
            raise ValueError("Linux CAN 通道应填写 SocketCAN 接口名。")
    else:
        raise ValueError("真机 SDK 支持 Ubuntu 和 macOS。")


def camera_identity(value, platform=None):
    """Return a collision-check key. None disables a role; macOS empty selects automatically."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("相机配置必须为设备标识、空字符串或 null。")
    platform = platform or sys.platform
    if platform == "darwin":
        if value.startswith("/dev/"):
            raise ValueError("macOS 相机须填写 AVFoundation uniqueID，或用空字符串自动选取外接相机。")
        return value
    candidate = Path(value or "/dev/video0")
    if not candidate.is_absolute() or not candidate.is_relative_to("/dev"):
        raise ValueError("Linux 相机须填写 /dev 下的 V4L2 设备路径。")
    resolved = candidate.resolve()
    if not resolved.is_relative_to("/dev") or resolved == Path("/dev"):
        raise ValueError("Linux 相机路径应解析到 /dev 下的设备。")
    return str(resolved)


def sdk_arm_model(sdk, arm_type, configured_path):
    if configured_path:
        return Path(configured_path)
    if arm_type in ("HyV2", "SpanV2"):
        return sdk.default_arm_urdf()
    if arm_type == "HyV1" and not hasattr(sdk.ArmType, arm_type):
        arm_type = ARM_RENAMES[arm_type]
    if arm_type in ("JqlHyV2", "SpanV1"):
        return sdk.RESOURCE_DIR / "arm" / arm_type / f"{arm_type}.urdf"
    raise ValueError(f"臂型 {arm_type} 须显式配置匹配的 URDF。")


def model_paths(sdk, arm_type, gripper, urdf, gripper_urdf):
    arm_path = sdk_arm_model(sdk, arm_type, urdf)
    if gripper not in ("Rm001G1Dvt1", "ArtiXonGGripperV1") and not gripper_urdf:
        raise ValueError("非默认夹爪型号需要提供匹配的 gripper_urdf。")
    return arm_path, Path(gripper_urdf or sdk.default_gripper_urdf())


def resolve_ee_frame(xml, frame, gripper):
    """Migrate old device settings in memory, then validate the target link."""
    if frame == "gripper" and gripper in ("Rm001G1Dvt1", "ArtiXonGGripperV1"):
        frame = GRIPPER_FRAME
    try:
        robot = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise SdkConfigError("组合后的 URDF 模型格式无效。",
                             f"Invalid combined URDF: {exc}") from exc
    # A joint named "gripper" can still exist after the link has been renamed.
    if frame and any(link.get("name") == frame for link in robot.findall("link")):
        return frame
    raise SdkConfigError("VR 配置的末端坐标系不存在。",
                         f"VR ee_frame {frame!r} is not a link in the combined URDF.")


def load_motion_config(sdk, arm_type, gripper, urdf="", gripper_urdf=None, ee_frame=None):
    """Share model parameters between hardware and SDK checks. The demo only needs URDF."""
    config = sdk.Config()
    loader = getattr(config, "load_from_yaml", None)
    split_config = not callable(loader)
    if split_config:
        loader = getattr(config, "load_arm_control_from_yaml", None)
        if not callable(loader):
            raise SdkConfigError(
                f"真机需要 SDK 支持 Config.load_from_yaml 或 Config.load_arm_control_from_yaml，当前版本：{sdk.__version__}。",
                "The SDK must support Config.load_from_yaml or Config.load_arm_control_from_yaml. "
                f"Installed version: {sdk.__version__}.")
        arm_type = ARM_RENAMES.get(arm_type, arm_type)
        gripper = GRIPPER_RENAMES.get(gripper, gripper)
    arm_kind = getattr(sdk.ArmType, arm_type, None)
    gripper_kind = getattr(sdk.GripperType, gripper, None)
    if arm_kind is None or gripper_kind is None:
        raise SdkConfigError(f"SDK 不支持该机械臂或夹爪型号：{arm_type} / {gripper}。",
                             f"Unsupported arm or gripper model: {arm_type} / {gripper}.")
    arm_model, gripper_model = model_paths(sdk, arm_type, gripper, urdf, gripper_urdf)
    arm_yaml = (sdk.default_arm_config() if arm_type in ("HyV2", "SpanV2")
                else sdk.RESOURCE_DIR / "arm" / arm_type / "params.yaml")
    gripper_yaml = (sdk.default_gripper_config() if gripper in ("Rm001G1Dvt1", "ArtiXonGGripperV1")
                    else sdk.RESOURCE_DIR / "gripper" / gripper / "params.yaml")
    paths = {"arm_yaml": arm_yaml, "gripper_yaml": gripper_yaml,
             "arm_urdf": arm_model, "gripper_urdf": gripper_model}
    for path in paths.values():
        if not Path(path).is_file():
            raise SdkConfigError(f"缺少型号配置或模型文件：{path}", f"Missing model configuration or resource: {path}")

    def combine_models():
        result = config.combine_urdf(arm_kind, arm_model, gripper_kind, gripper_model)
        if not result.is_success:
            detail = sdk.error_info(result)
            raise SdkConfigError(f"拼接 URDF 失败：{detail}（{arm_model}，{gripper_model}）",
                                 f"Failed to combine URDFs: {detail} ({arm_model}, {gripper_model})")

    if split_config:
        combine_models()
    result = loader(arm_yaml, gripper_yaml, 200)
    if not result.is_success:
        detail = sdk.error_info(result)
        raise SdkConfigError(f"加载运控 YAML 失败：{detail}（{arm_yaml}，{gripper_yaml}）",
                             f"Failed to load motion YAML: {detail} ({arm_yaml}, {gripper_yaml})")
    if config.arm.arm != arm_kind or config.arm.gripper != gripper_kind:
        actual = f"{config.arm.arm.name} / {config.arm.gripper.name}"
        raise SdkConfigError(f"运控 YAML 型号与设备配置不符：预期 {arm_type} / {gripper}，实际 {actual}。",
                             f"Motion YAML model mismatch. Expected {arm_type} / {gripper}, got {actual}.")
    if not split_config:
        combine_models()
    if ee_frame is not None:
        ee_frame = resolve_ee_frame(config.arm.urdf_xml, ee_frame, gripper)
        for params in (config.cartesian_params, config.cartesian_line_params, config.cartesian_qp_params):
            params.ee_link = ee_frame
    return config, paths


def check_sdk(device_config=None):
    sdk = load_sdk()
    config, paths = load_motion_config(sdk, "HyV2", "Rm001G1Dvt1", ee_frame=GRIPPER_FRAME)
    report = {"platform": sys.platform, "sdk": sdk.__version__, "module": sdk.__file__,
              **{name: str(path) for name, path in paths.items()}, "frequency_hz": config.arm.frequency_hz,
              "ee_frame": config.cartesian_qp_params.ee_link,
              "cartesian_targets": True, "cartesian_qp": True, "hardware_opened": False}
    if device_config:
        report["device_frames"] = check_device_frames(sdk, Path(device_config))
    return report


def check_device_frames(sdk, path):
    """Check configured arms without opening CAN, cameras or the VR input."""
    data = json.loads(path.read_text(encoding="utf-8"))
    frames = {}
    for sku, role in (("single", "arm"), ("dual", "left"), ("dual", "right")):
        key = f"{sku}.{role}"
        if not isinstance(data, dict) or not isinstance(data.get(sku, {}), dict):
            raise ValueError(f"{path}: invalid device configuration for {sku}")
        if sku not in data:
            continue
        arm = data[sku].get(role)
        if not isinstance(arm, dict):
            raise ValueError(f"{path}: missing or invalid {key}")
        vr, demo = arm.get("vr_config") or {}, arm.get("demo_vr") or {}
        if not isinstance(vr, dict) or not isinstance(demo, dict):
            raise ValueError(f"{path}: invalid VR configuration for {key}")
        gripper = arm.get("gripper", "Rm001G1Dvt1")
        try:
            config, _ = load_motion_config(
                sdk, arm.get("arm_type", "JqlHyV2"), gripper, arm.get("urdf"), arm.get("gripper_urdf"),
                ee_frame=vr.get("ee_frame"))
            frames[key] = config.cartesian_qp_params.ee_link
            if "ee_frame" in demo:
                frames[key + ".demo"] = resolve_ee_frame(config.arm.urdf_xml, demo["ee_frame"], gripper)
        except SdkConfigError as exc:
            raise ValueError(f"{path}: {key}: {exc.diagnostic}") from exc
    if not frames:
        raise ValueError(f"{path}: no single or dual arm configuration found")
    return frames
