"""SKU layouts and device ownership. Only the runtime thread submits SDK commands."""
from dataclasses import dataclass
import json
import re
from pathlib import Path
import time
from types import SimpleNamespace

from .arms import Demo, Hardware, KinematicDemo
from .sdk import camera_identity, validate_can


@dataclass(frozen=True)
class Profile:
    name: str
    arms: tuple
    leader: str = ""


PROFILES = {
    "single": Profile("single", ("arm",)),
    "single_leader": Profile("single_leader", ("arm",), "leader"),
    "dual": Profile("dual", ("left", "right")),
    "dual_leader": Profile("dual_leader", ("right",), "left"),
    "desktop": Profile("desktop", ("follower",), "leader"),
}


class DeviceCleanupError(RuntimeError):
    pass


class Kit:
    def __init__(self, project, args, logs, profile="single", mode="demo"):
        self.profile = PROFILES[profile]
        self.mode = mode
        self.logs = logs
        self.arms = {}
        self.cameras = {}
        self.open_cameras = set()
        self.external_config = {}
        # JPEG counterpart of the workbench's static dual-demo-head.webp preview.
        self.demo_head = None
        if mode == "demo" and profile == "dual":
            self.demo_head = (project / "demo_frames" / "head.jpg").read_bytes()
        self._drag = False
        self.fault = None
        config = self._devices(args, mode)
        vr_configs = (getattr(config.get(name), "vr_config", None) for name in self.profile.arms)
        self.vr_configured = all(isinstance(item, dict) and item for item in vr_configs)
        try:
            for name in (*self.profile.arms, *((self.profile.leader,) if self.profile.leader else ())):
                if mode == "demo":
                    self.arms[name] = KinematicDemo(project, config[name]) if name in config else Demo(project)
                else:
                    self.arms[name] = Hardware(config[name], logs / name)
            if mode == "hardware":
                for name, device in self.arms.items():
                    try:
                        device.start()
                    except Exception as exc:
                        raise RuntimeError(f"{name} 启动失败：{exc}") from exc
        except Exception as exc:
            try:
                self.close()
            except Exception as close_error:
                raise DeviceCleanupError(f"{exc}。{close_error}") from exc
            raise

    @staticmethod
    def _arm_config(args, item):
        return SimpleNamespace(**(dict(arm_type="JqlHyV2", gripper=args.gripper, urdf="",
                                       camera=None, joint_bounds=None, max_joint_step=None, vr_config=None,
                                       gripper_urdf=None, demo_vr=None) | item))

    def _devices(self, args, mode):
        if not args.device_config and mode == "demo":
            return {}
        if args.device_config:
            path = Path(args.device_config)
            if mode == "demo" and (args.lan_demo or not path.is_file()):
                return {}
            raw = json.loads(path.read_text(encoding="utf-8"))
            devices = raw.get(self.profile.name)
            if mode == "demo":
                if devices is None:
                    return {}
                if not isinstance(devices, dict):
                    raise ValueError("当前 SKU 的设备配置须为对象。")
                roles = {name: devices.get(name) for name in self.profile.arms}
                if not any(isinstance(item, dict) and ("demo_vr" in item or "vr_config" in item)
                           for item in roles.values()):
                    return {}
                if not all(isinstance(item, dict) for item in roles.values()):
                    raise ValueError("离线 VR 配置须列出当前 SKU 的所有执行臂。")
                return {name: self._arm_config(args, item) for name, item in roles.items()}
            expected = set(self.profile.arms) | ({self.profile.leader} if self.profile.leader else set())
            if not isinstance(devices, dict):
                raise ValueError("设备配置须列出当前 SKU 的所有主臂和执行臂。")
            devices = dict(devices)
            self.external_config = devices.pop("external_cameras", {})
            if not isinstance(self.external_config, dict) or any(
                not re.fullmatch(r"[a-z][a-z_]{0,31}", key) or key in expected or
                (value is not None and (not isinstance(value, str) or not value)) for key, value in self.external_config.items()
            ):
                raise ValueError("外部相机名称和设备路径无效。")
            if devices.keys() != expected:
                raise ValueError("设备配置须列出当前 SKU 的所有主臂和执行臂。")
            if any(not isinstance(item, dict) or not item.get("can") for item in devices.values()):
                raise ValueError("每台机械臂必须绑定 CAN 接口。")
            self.external_config = {key: value for key, value in self.external_config.items() if value is not None}
            interfaces = [item["can"] for item in devices.values()]
            self.validate_bindings(interfaces, [item.get("camera") for item in devices.values()]
                                   + list(self.external_config.values()))
            return {name: self._arm_config(args, item) for name, item in devices.items()}
        if self.profile.name != "single":
            raise ValueError("该 SKU 连接真机前需要 --device-config。")
        self.validate_bindings([args.can], [args.camera])
        return {"arm": args}

    @staticmethod
    def validate_bindings(interfaces, cameras, platform=None):
        for name in interfaces:
            validate_can(name, platform)
        keys = [camera_identity(value, platform) for value in cameras if value is not None]
        if "" in keys and len(keys) > 1:
            raise ValueError("macOS 多相机必须分别填写 AVFoundation uniqueID。")
        if len(set(interfaces)) != len(interfaces) or len(set(keys)) != len(keys):
            raise ValueError("一个 CAN 或相机设备只能由一个角色持有。")

    def require_ready(self):
        if self.fault is not None:
            raise ValueError(f"设备已锁定，请检查并重新连接：{self.fault}")

    @property
    def primary(self):
        return self.arms[self.profile.arms[0]]

    @property
    def drag(self):
        return self._drag

    def states(self, errors=None):
        states = {}
        for name, device in self.arms.items():
            try:
                states[name] = device.read_state()
            except Exception as exc:
                if errors is None:
                    raise RuntimeError(f"{name}：{exc}") from exc
                errors[name] = str(exc)
        return states

    def read_state(self):
        return self.primary.read_state()

    def read_camera(self):
        return self.primary.read_camera()

    def camera_roles(self):
        external = ("head",) if self.demo_head is not None else tuple(self.external_config)
        return tuple(name for name in self.profile.arms if self.arms[name].has_camera) + external

    def read_camera_role(self, name):
        if name in self.arms:
            return self.arms[name].read_camera()
        if name == "head" and self.demo_head is not None:
            return time.monotonic(), self.demo_head
        if name not in self.cameras:
            sdk = self.primary.sdk
            self.cameras[name] = sdk.Camera(
                sdk.CameraParam(device=self.external_config[name], log_dir=str(self.logs)))
        camera = self.cameras[name]
        if name not in self.open_cameras:
            self.primary.check(camera.open(), f"打开相机 {name}")
            self.open_cameras.add(name)
        return self.primary.read_camera_frame(camera, f"读取相机 {name}", self.external_config[name])

    def set_drag(self, enabled):
        if enabled:
            self.require_ready()
        errors = []
        for name in self.profile.arms:
            try:
                self.arms[name].set_drag(enabled)
            except Exception as exc:
                errors.append(f"{name}：{exc}")
                if enabled:
                    break
        if not errors:
            self._drag = enabled
            return
        if enabled:
            for name in self.profile.arms:
                try:
                    self.arms[name].set_drag(False)
                except Exception as exc:
                    errors.append(f"{name}退出拖拽失败：{exc}")
        self._drag = False
        self.fault = "；".join(errors)
        raise RuntimeError(self.fault)

    def scrub(self, delta):
        for name in self.profile.arms:
            self.arms[name].scrub(delta)

    def home(self):
        self.require_ready()
        # Check feedback for all execution arms before any SDK home submission.
        for name in self.profile.arms:
            self.arms[name].read_state()
        for name in self.profile.arms:
            try:
                self.arms[name].home()
            except Exception as exc:
                self.fault = f"{name} 复位提交失败，请检查所有执行臂当前状态：{exc}"
                raise RuntimeError(self.fault) from exc

    def close(self):
        errors = []
        for name in self.open_cameras:
            try:
                self.primary.check(self.cameras[name].close(), f"关闭相机 {name}")
            except Exception as exc:
                errors.append(str(exc))
        for device in reversed(tuple(self.arms.values())):
            try:
                device.close()
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError("关闭设备失败：" + "；".join(errors))
