"""Device adapters for the demo and unified SPAN SDK."""
from collections import deque
import json
import math
import time

from .sdk import load_motion_config, load_sdk, model_paths, resolve_ee_frame, supports_cartesian_targets


class CartesianQueueFull(ValueError):
    pass


class CameraFrameTimeout(ValueError):
    def __init__(self, operation, device, timeout_ms, started, finished):
        super().__init__(f"{operation}失败：CAMERA_TIMEOUT")
        self.device = device
        self.timeout_ms = timeout_ms
        self.started = started
        self.finished = finished


class JointVr:
    def load_vr_kinematics(self, xml):
        if not self.vr_config:
            raise ValueError("真机和离线逆解都需要设备配置中的标定和工作空间。")
        if not self.joint_bounds or len(self.joint_bounds) != 7:
            raise ValueError("VR 逆解需要配置七轴目标边界。")
        if self.max_joint_step is None or not (math.isfinite(self.max_joint_step) and 0 < self.max_joint_step <= 0.1):
            raise ValueError("最大单步变化须在 (0, 0.1] 内。")
        from .vr_kinematics import VrKinematics
        frame = resolve_ee_frame(xml, self.vr_config.get("ee_frame"), self.gripper_type)
        self.vr_kinematics = VrKinematics(xml, self.joint_names, self.vr_config | {"ee_frame": frame},
                                         self.joint_bounds)

    def validate_joint(self, target, *, step_tolerance=0.0):
        actual = self.read_state()["position"]
        for index, (value, measured, bounds) in enumerate(zip(target, actual, self.joint_bounds)):
            lower, upper = bounds
            if not all(math.isfinite(v) for v in bounds) or not lower <= value <= upper:
                raise ValueError("关节或夹爪目标超出已配置边界。")
            limit = self.max_joint_step
            if abs(value - measured) > limit + step_tolerance:
                axis = f"J{index + 1}" if index < 6 else "夹爪"
                raise ValueError(
                    f"{axis} 目标 {value:.6f} rad 与反馈 {measured:.6f} rad 的偏差"
                    f"超过单步上限 {limit:g} rad。")

    def vr_reference(self):
        return self.vr_kinematics.preparation(self.read_state()["position"])

    def vr_joint_target(self, origin, current, reference):
        return self.vr_kinematics.target(origin, current, reference, self.read_state()["position"])

    def vr_gripper_target(self, trigger, feedback):
        return self.vr_kinematics.gripper_target(trigger, feedback)

    def vr_home_target(self):
        target = [0.0] * 6 + [float(self.vr_kinematics.gripper[0])]
        if any(not lower <= value <= upper for value, (lower, upper) in zip(target, self.joint_bounds)):
            raise ValueError("VR 回正目标超出关节或夹爪边界。")
        return target

    def vr_home_step(self, feedback, target):
        step = min(0.02, self.max_joint_step * 0.5)
        return [actual + max(-step, min(step, wanted - actual))
                for actual, wanted in zip(feedback, target)]


class Demo:
    mode = "demo"
    has_camera = True
    vr_kinematics = None

    def __init__(self, project):
        self.frames = project / "demo_frames"
        sequence = json.loads((self.frames / "poses.json").read_text())
        self.poses = sequence["poses"]
        self.home_frames = {q[6]: i for i,q in enumerate(self.poses) if all(v == 0 for v in q[:6])}
        self.images = [(self.frames / f"{i:02d}.jpg").read_bytes() for i in range(len(self.poses))]
        self.phase = float(sequence["startup_frame"])
        self.drag = False
        self.last = time.monotonic()
        self.manual_until = 0
        self.commanded = None
        self.pose = [0.30, 0.0, 0.20, 0.0, 0.0, 0.0, 1.0]

    def read_state(self):
        t = time.monotonic()
        if self.drag and t > self.manual_until:
            self.phase = (self.phase + min(.3,t-self.last)*7) % len(self.poses)
        self.last = t
        i = int(self.phase) % len(self.poses)
        pos = self.poses[i] if self.commanded is None else self.commanded
        nxt = self.poses[(i+1) % len(self.poses)]
        velocity = [(b-a)*7 if self.drag and t > self.manual_until else 0 for a,b in zip(pos,nxt)]
        return {"t":t,"position":pos,"velocity":velocity,
                "torque":[0.0]*7,"status":["simulated"]*7}

    def read_camera(self):
        return time.monotonic(), self.images[int(self.phase) % len(self.images)]

    def set_drag(self, enabled):
        self.drag = enabled
        if enabled:
            self.commanded = None

    def scrub(self, delta):
        self.phase = (self.phase + delta) % len(self.poses)
        self.manual_until = time.monotonic()+1.0

    def home(self):
        grip = self.poses[int(self.phase)][6]
        self.phase = self.home_frames[grip]
        self.drag = False
        self.commanded = None

    def prepare_joint(self):
        self.commanded = list(self.read_state()["position"])

    def validate_joint(self, target):
        return

    def apply_joint(self, target):
        self.commanded = list(target)

    def read_pose(self, feedback=None):
        return list(self.pose)

    def apply_pose(self, pose, trigger):
        self.commanded = list(self.read_state()["position"])
        # Apply only the pose delta so an idle controller preserves the current
        # preview joints, including the zero pose after returning home.
        for i in range(3):
            self.commanded[i] += pose[i] - self.pose[i]
        self.pose = list(pose)
        self.commanded[6] = trigger

    def prepare_vr(self):
        self.prepare_joint()

    def vr_reference(self):
        return self.read_pose()

    def vr_home_target(self):
        self.pose = [0.30, 0.0, 0.20, 0.0, 0.0, 0.0, 1.0]
        return [0.0] * 7

    def vr_home_step(self, feedback, target):
        return target

    def end_commands(self):
        return

    def close(self):
        pass


class KinematicDemo(JointVr, Demo):
    def __init__(self, project, args):
        super().__init__(project)
        self.home()
        self.args = args
        self.gripper_type = args.gripper
        self.joint_names = [f"arm_joint{i}" for i in range(1, 7)]
        demo = args.demo_vr or {}
        self.joint_bounds = demo.get("joint_bounds", args.joint_bounds)
        self.max_joint_step = demo.get("max_joint_step", args.max_joint_step)
        legacy_vr = args.vr_config or {}
        self.vr_config = legacy_vr | demo
        if "joint_step" in legacy_vr:
            self.vr_config.setdefault("gripper_step", legacy_vr["joint_step"])
        if ("max_joint_step" not in demo and "joint_step" in demo
                and self.max_joint_step is not None):
            self.max_joint_step = max(self.max_joint_step, demo["joint_step"])

    def prepare_vr(self):
        sdk = load_sdk()
        args = self.args
        paths = model_paths(sdk, args.arm_type, args.gripper, args.urdf, args.gripper_urdf)
        self.load_vr_kinematics(sdk.load_urdf_xml(*paths))
        # Legacy demo poses can start outside the configured model's range.
        self.commanded = self.bounded_position(self.read_state()["position"])

    def read_pose(self, feedback=None):
        if self.vr_kinematics is None:
            return super().read_pose()
        placement = self.vr_kinematics.preparation(
            feedback if feedback is not None else self.read_state()["position"])
        rotation = self.vr_kinematics.pin.Quaternion(placement.rotation).coeffs()
        return [*placement.translation.tolist(), *rotation.tolist()]

    def bounded_position(self, position):
        return [min(upper, max(lower, value))
                for value, (lower, upper) in zip(position, self.joint_bounds)]

    def vr_joint_target(self, origin, current, reference):
        target = super().vr_joint_target(origin, current, reference)
        # Keep the offline preview running when a solver step reaches a joint limit.
        target[6] = self.vr_gripper_target(current["trigger"], target[6])
        return self.bounded_position(target)

    def vr_gripper_target(self, trigger, feedback):
        return self.vr_kinematics.gripper_position(trigger)

    def validate_joint(self, target):
        if self.vr_kinematics is not None:
            lower, upper = self.joint_bounds[6]
            if not lower <= target[6] <= upper:
                raise ValueError("夹爪目标超出已配置边界。")
            super().validate_joint(target[:6], step_tolerance=1e-9)

    def end_commands(self):
        self.vr_kinematics = None


class Hardware(JointVr):
    """Arm commands run serially. An independent reader fetches wrist-camera frames."""
    mode = "hardware"
    command_timeout = 1.0
    def __init__(self, args, log_dir):
        self.sdk = sdk = load_sdk()
        self.arm = self.camera = self.home_future = None
        self.arm_commands = deque()
        self.gripper_commands = deque()
        self.drag = False
        log_dir.mkdir(parents=True, exist_ok=True)
        config, _ = load_motion_config(
            sdk, args.arm_type, args.gripper, args.urdf, args.gripper_urdf,
            ee_frame=(args.vr_config or {}).get("ee_frame"),
        )
        config.arm.interface_name = args.can
        config.arm.log_path = str(log_dir)
        config.log_dir = str(log_dir / "sdk")
        self.camera_device = args.camera
        self.has_camera = args.camera is not None
        self.camera_open = False
        self.joint_bounds = args.joint_bounds
        self.max_joint_step = args.max_joint_step
        self.vr_config = args.vr_config
        self.gripper_type = args.gripper
        self.vr_kinematics = None
        self.urdf_xml = config.arm.urdf_xml
        self.joint_names = config.arm_params.joint_names
        if self.has_camera:
            self.camera = sdk.Camera(sdk.CameraParam(device=args.camera, log_dir=config.log_dir))
        # SDK construction only stores configuration. Kit starts devices after
        # every role has passed configuration and resource checks.
        self.arm = sdk.ArmController(config)

    def start(self):
        self.check(self.arm.start(), "连接并使能机械臂")
        self.read_state()

    def check(self, result, operation):
        if not result.is_success:
            raise ValueError(f"{operation}失败：{self.sdk.error_info(result)}")
        return result.data

    def check_command_result(self, result, operation):
        if (operation == "提交末端目标" and not result.is_success
                and result.error == self.sdk.SDKError.QUEUE_FULL):
            raise CartesianQueueFull("SDK 笛卡尔目标队列已满。")
        self.check(result, operation)

    def poll_commands(self, pending):
        while pending:
            future, operation, deadline = pending[0]
            if not future.done():
                if time.monotonic() >= deadline:
                    raise ValueError(f"{operation}超时，SDK 尚未返回执行结果。")
                return
            pending.popleft()
            self.check_command_result(future.result(), operation)

    def submit_command(self, pending, submit, target, operation):
        self.poll_commands(pending)
        future = submit(target)
        if future.done():
            self.check_command_result(future.result(), operation)
        else:
            pending.append((future, operation, time.monotonic() + self.command_timeout))

    def read_state(self):
        if not self.arm.is_running():
            raise ValueError("SDK 控制线程已停止。")
        self.poll_commands(self.arm_commands)
        if self.home_future is not None and self.home_future.done():
            future, self.home_future = self.home_future, None
            self.check(future.result(), "执行复位动作")
        states = self.check(self.arm.get_joint_states(), "读取关节")
        t = time.monotonic()
        if len(states) != 7 or not all(math.isfinite(x) for j in states for x in (j.position,j.velocity,j.torque)):
            raise ValueError("SDK 返回的关节或夹爪反馈不完整。")
        return {"t":t,"position":[j.position for j in states],
                "velocity":[j.velocity for j in states],"torque":[j.torque for j in states],
                "status":[j.status.name for j in states]}

    def read_camera(self):
        if self.camera is None:
            raise ValueError("未配置相机。")
        if not self.camera_open:
            self.check(self.camera.open(), "打开腕部相机")
            self.camera_open = True
        return self.read_camera_frame(self.camera, "腕部相机取帧", self.camera_device)

    def read_camera_frame(self, camera, operation, device):
        timeout_ms = 180
        started = time.monotonic()
        result = camera.take_frame(timeout_ms)
        finished = time.monotonic()
        if not result.is_success and result.error == self.sdk.SDKError.CAMERA_TIMEOUT:
            raise CameraFrameTimeout(operation, device, timeout_ms, started, finished)
        image = self.check(result, operation)
        return finished, bytes(getattr(image, "bytes", image))

    def set_drag(self, enabled):
        mode = self.sdk.Mode.GRAVITY_COMPENSATION if enabled else self.sdk.Mode.IDLE
        self.set_mode(mode)
        self.drag = enabled

    def set_mode(self, mode):
        future = self.arm.set_mode(mode)
        end = time.monotonic() + self.command_timeout
        while not future.done():
            if time.monotonic() >= end:
                raise ValueError("尚未收到模式切换确认，请检查设备状态。")
            time.sleep(.01)
        self.check(future.result(), "切换控制模式")

    def prepare_joint(self):
        if not self.joint_bounds or not self.max_joint_step or len(self.joint_bounds) != 7:
            raise ValueError("真机关节遥操需要配置七轴目标边界和最大单步变化。")
        if not (math.isfinite(self.max_joint_step) and 0 < self.max_joint_step <= 0.1):
            raise ValueError("最大单步变化须在 (0, 0.1] 内。")
        feedback = self.read_state()["position"]
        target = [min(upper, max(lower, value))
                  for value, (lower, upper) in zip(feedback[:6], self.joint_bounds[:6])]
        self.validate_joint(target)
        self.set_mode(self.sdk.Mode.SERVO_JOINT)
        self.apply_arm_target(target)

    def apply_arm_target(self, target):
        self.submit_command(self.arm_commands, self.arm.set_joint_position, target[:6], "提交关节目标")

    def apply_gripper_target(self, target):
        self.submit_command(self.gripper_commands, self.arm.set_gripper_target, target, "提交夹爪目标")

    def require_cartesian_targets(self):
        if not self.cartesian_vr:
            raise ValueError("当前 SDK 不支持笛卡尔目标，请安装新版 Python 绑定。")

    @property
    def cartesian_vr(self):
        return supports_cartesian_targets(self.sdk)

    def read_endpose(self):
        self.require_cartesian_targets()
        pose = self.check(self.arm.get_end_pose(), "读取末端位姿")
        return [pose.x, pose.y, pose.z, pose.qx, pose.qy, pose.qz, pose.qw]

    def prepare_cartesian(self):
        self.require_cartesian_targets()
        self.set_mode(self.sdk.Mode.SERVO_CARTESIAN)

    def apply_cartesian_target(self, target):
        self.require_cartesian_targets()
        if len(target) != 7 or not all(math.isfinite(value) for value in target):
            raise ValueError("末端目标须包含七个有限值。")
        if self.arm.get_mode() != self.sdk.Mode.SERVO_CARTESIAN:
            raise ValueError("提交末端目标前须进入笛卡尔模式。")
        x, y, z, qx, qy, qz, qw = target
        pose = self.sdk.Pose(x=x, y=y, z=z, qx=qx, qy=qy, qz=qz, qw=qw)
        self.submit_command(self.arm_commands, self.arm.set_cartesian_pose, pose, "提交末端目标")

    def prepare_vr(self):
        if self.cartesian_vr:
            if not self.vr_config:
                raise ValueError("笛卡尔 VR 需要设备映射和夹爪行程。")
            lower, upper = self.vr_config["gripper_range"]
            if not (math.isfinite(lower) and math.isfinite(upper) and 0 <= lower <= upper):
                raise ValueError("夹爪行程无效。")
            if self.joint_bounds:
                minimum, maximum = self.joint_bounds[6]
                if not minimum <= lower <= upper <= maximum:
                    raise ValueError("夹爪行程超出已配置边界。")
            return
        self.load_vr_kinematics(self.urdf_xml)
        self.prepare_joint()

    def cartesian_gripper_target(self, trigger):
        lower, upper = self.vr_config["gripper_range"]
        return lower + (upper - lower) * min(1.0, max(0.0, trigger))

    def end_commands(self):
        self.set_mode(self.sdk.Mode.IDLE)

    def home(self):
        if self.arm.get_mode() == self.sdk.Mode.GRAVITY_COMPENSATION:
            raise ValueError("设备仍在拖拽模式，请先结束拖拽。")
        future = self.arm.homing(self.sdk.TimeLimitedStrategy(3.0))
        if future.done():
            self.check(future.result(), "执行复位动作")
        else:
            self.home_future = future
        self.drag = False

    def close(self):
        try:
            if self.arm is not None:
                self.check(self.arm.close(), "关闭机械臂")
        finally:
            if self.camera is not None and self.camera_open:
                self.check(self.camera.close(),"关闭相机")
