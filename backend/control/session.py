"""Single-owner control sessions for joint following and VR preview."""
import math
import time
from backend.devices.arms import CartesianQueueFull
from .cartesian_vr import (
    CartesianFollow, desktop_heading, desktop_orientation, desktop_related_pose, inverse, multiply,
)


def vector(values, size):
    if not isinstance(values, (tuple, list)) or len(values) != size:
        raise ValueError(f"需要 {size} 维数值。")
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise ValueError("目标含无效数值。")
    return list(values)


def mapped_pose(origin, current, robot_pose):
    initial_orientation = desktop_orientation(origin["rotation_xyzw"])
    delta, relative = desktop_related_pose(
        current["position"], desktop_orientation(current["rotation_xyzw"]),
        origin["position"], initial_orientation, inverse(desktop_heading(initial_orientation)),
    )
    distance = math.hypot(*delta)
    scale = min(0.25, 0.12 / distance) if distance else 0.25
    return [p + scale*d for p, d in zip(robot_pose[:3], delta)] + multiply(relative, robot_pose[3:])


class VrInputError(ValueError):
    def __init__(self, message, *, interrupted_connection=False):
        super().__init__(message)
        self.interrupted_connection = interrupted_connection


class ControlSession:
    period = 0.05

    def __init__(self, vr):
        self.vr = vr
        self.mode = None
        self.error = None
        self.next_tick = 0
        self.side = "right"
        self.origin = {}
        self.homing = False
        self.vr_suspended = False
        self.action = None
        self.action_time = None
        self.cartesian_follow = {}
        self.cartesian_active = False

    def snapshot(self):
        return {"mode": self.mode, "error": self.error, "action": self.action,
                "vr_home": self.homing, "vr_suspended": self.vr_suspended,
                "vr_following": (list(self.origin) + [name for name, follow in self.cartesian_follow.items()
                                 if follow.origin is not None]) if self.mode == "vr" else []}

    def start(self, kit, mode, data):
        kit.require_ready()
        if self.mode is not None or kit.drag:
            raise ValueError("请先结束当前控制模式。")
        if mode not in {"vr", "leader"}:
            raise ValueError("未知控制模式。")
        self.targets = tuple(kit.profile.arms)
        states = kit.states()
        if mode == "vr" and kit.mode == "hardware" and kit.profile.name == "dual":
            self.require_dual_feedback(states)
        self.anchor = {name: list(states[name]["position"]) for name in self.targets}
        self.side = data.get("side", "right")
        if self.side not in {"left", "right"}:
            raise ValueError("选择左手柄或右手柄。")
        self.origin = {}
        self.cartesian_follow = {}
        self.cartesian_active = False
        self.poses = {}
        self.rearm = set()
        self.vr_hold = {}
        self.homing = False
        self.vr_suspended = False
        self.leader_offset = None
        self.leader_prepared = False
        if mode == "leader" and not kit.profile.leader:
            raise ValueError("当前 SKU 没有主臂角色。")
        if mode == "vr":
            if kit.mode == "hardware" and all(kit.arms[name].cartesian_vr for name in self.targets):
                self.cartesian_follow = {
                    name: CartesianFollow(kit.arms[name].vr_config or {}) for name in self.targets
                }
            self.vr_mapping = data.get("mapping") or (
                {arm: arm for arm in self.targets} if len(self.targets) == 2 else {self.targets[0]: self.side})
            controllers, snapshot = self.controllers()
            self.vr_generation = snapshot["generation"]
            self.rearm = {name for name, sample in controllers.items() if sample["grip"]}
        prepared = []
        try:
            for name in self.targets:
                prepared.append(kit.arms[name])
                if mode == "vr":
                    kit.arms[name].prepare_vr()
                else:
                    kit.arms[name].prepare_joint()
            if mode == "leader":
                kit.arms[kit.profile.leader].set_drag(True)
                self.leader_prepared = True
                self.leader_offset = list(states[kit.profile.leader]["position"])
        except Exception:
            failures = []
            for device in reversed(prepared):
                try:
                    device.end_commands()
                except Exception as exc:
                    failures.append(str(exc))
            if failures:
                kit.fault = "；".join(failures)
            raise
        self.action, self.action_time = None, None
        self.error = None
        self.next_tick = time.monotonic()
        self.mode = mode

    def require_dual_feedback(self, states):
        for name in self.targets:
            status = states[name]["status"]
            if any(value != "Enabled" for value in status[:6]):
                raise ValueError(f"{name}：机械臂未就绪。")
            if status[6] != "Enabled":
                raise ValueError(f"{name}：夹爪未就绪。")

    def controllers(self):
        snapshot = self.vr.status()
        if snapshot["state"] != "receiving":
            raise VrInputError("VR 数据超时或已断开。", interrupted_connection=True)
        controllers = {arm: snapshot["controllers"][side] for arm, side in self.vr_mapping.items()}
        if self.mode == "vr" and snapshot["generation"] != self.vr_generation:
            raise VrInputError("VR 连接已重新建立，请重新进入遥操。", interrupted_connection=True)
        if not all(c and c["tracking_valid"] for c in controllers.values()):
            missing = "、".join(arm for arm, sample in controllers.items() if not sample or not sample["tracking_valid"])
            raise VrInputError("手柄跟踪不可用：" + missing)
        return controllers, snapshot

    def grip_released(self, kit, hand):
        for arm, side in self.vr_mapping.items():
            if side == hand:
                self.rearm.discard(arm)
                follow = self.cartesian_follow.get(arm)
                if follow is not None:
                    if self.cartesian_active and follow.origin is not None:
                        device = kit.arms[arm]
                        hold = device.read_endpose()
                        device.apply_cartesian_target(hold)
                        follow.output = hold
                    follow.release()
                if self.origin.pop(arm, None) is not None:
                    self.vr_hold.pop(arm, None)

    def suspend_vr(self, kit, error):
        if self.vr_suspended:
            return
        self.homing = False
        self.cartesian_active = False
        for follow in self.cartesian_follow.values():
            follow.release()
        self.origin.clear()
        self.vr_hold.clear()
        self.action, self.action_time = None, None
        self.error = str(error)
        self.vr_suspended = True
        for name in self.targets:
            kit.arms[name].end_commands()

    def resume_vr(self, kit):
        for name in self.targets:
            kit.arms[name].prepare_vr()
        self.begin_cartesian_follow(kit)
        self.vr_suspended = False
        self.error = None

    def begin_vr_home(self, kit):
        self.native_home = bool(self.cartesian_follow)
        if self.native_home:
            self.cartesian_active = False
            self.action, self.action_time = None, None
            for name in self.targets:
                kit.arms[name].end_commands()
            kit.home()
        else:
            self.home_targets = {name: kit.arms[name].vr_home_target() for name in self.targets}
            self.home_stable = 0
        self.homing = True
        self.home_deadline = time.monotonic() + 15
        self.origin.clear()
        self.vr_hold.clear()

    def advance_vr_home(self, kit, states, now):
        if self.native_home:
            # Hardware.home checks immediate results. Hardware.read_state checks
            # deferred results before this tick and raises on SDK failure.
            waiting = [name for name in self.targets if kit.arms[name].home_future is not None]
            if waiting:
                if now >= self.home_deadline:
                    raise RuntimeError("VR 回正超时，SDK 尚未返回结果：" + "、".join(waiting))
                return
        elif not self._advance_joint_home(kit, states, now):
            return

        self.homing = False
        controllers, _ = self.controllers()
        self.rearm = {name for name, sample in controllers.items() if sample["grip"]}

    def _advance_joint_home(self, kit, states, now):
        # Joint-stepped simulation has no SDK completion result.
        feedback = {name: states[name]["position"] for name in self.targets}
        pending = []
        for name, target in self.home_targets.items():
            for i, (wanted, actual, velocity) in enumerate(
                    zip(target, feedback[name], states[name]["velocity"])):
                if not (abs(wanted - actual) <= 0.01 and abs(velocity) <= 0.05):
                    axis = f"J{i + 1}" if i < 6 else "夹爪"
                    pending.append(f"{name} {axis} {actual - wanted:+.4f} rad ({velocity:+.4f} rad/s)")
        if now >= self.home_deadline:
            if pending:
                raise RuntimeError("VR 回正超时，未到位反馈：" + "；".join(pending))
            raise RuntimeError("VR 回正超时，关节反馈未连续稳定。")
        self.home_stable = 0 if pending else self.home_stable + 1
        self.apply_joints(kit, {
            name: kit.arms[name].vr_home_step(feedback[name], target)
            for name, target in self.home_targets.items()
        })
        return self.home_stable >= 3

    def begin_cartesian_follow(self, kit):
        if not self.cartesian_follow:
            return
        self.controllers()
        seeds = {name: follow.set_reference(kit.arms[name].read_endpose())
                 for name, follow in self.cartesian_follow.items()}
        for name, follow in self.cartesian_follow.items():
            device = kit.arms[name]
            device.prepare_cartesian()
            device.apply_cartesian_target(seeds[name])
            follow.release()
            follow.output = seeds[name]
        self.cartesian_active = True
        self.next_tick = time.monotonic()

    def accept_cartesian_input(self, kit, sample):
        if not self.cartesian_active or not sample.grip:
            return
        for name, side in self.vr_mapping.items():
            if side != sample.hand or name in self.rearm:
                continue
            follow = self.cartesian_follow[name]
            if follow.origin is None:
                follow.set_reference(kit.arms[name].read_endpose())
            try:
                target = follow.target(sample)
            except ValueError:
                continue
            try:
                kit.arms[name].apply_cartesian_target(target)
            except CartesianQueueFull as exc:
                follow.submit_error = str(exc)
            else:
                follow.output = target
                follow.submit_error = None

    def tick_cartesian(self, kit, now):
        controllers, _ = self.controllers()
        failures = []
        for name, follow in self.cartesian_follow.items():
            if follow.submit_error:
                failures.append(f"{name}：{follow.submit_error}")
            device = kit.arms[name]
            target = device.cartesian_gripper_target(controllers[name]["trigger"])
            try:
                device.apply_gripper_target(target)
            except ValueError as exc:
                failures.append(f"{name}：{exc}")
        self.error = "；".join(failures) or None
        self.action = {"kind": "cartesian",
                       "targets": {name: [*follow.output, controllers[name]["trigger"]]
                                   for name, follow in self.cartesian_follow.items()},
                       "controllers": controllers}
        self.action_time = now
        self.next_tick = now + self.period

    def action_for_vr(self, kit, states):
        controllers, _ = self.controllers()
        joint_vr = all(kit.arms[name].vr_kinematics is not None for name in self.targets)
        targets = {}
        for name, sample in controllers.items():
            device = kit.arms[name]
            feedback = states[name]["position"]
            if not sample["grip"]:
                self.rearm.discard(name)
                self.origin.pop(name, None)
            following = sample["grip"] and name not in self.rearm
            if following and name not in self.origin:
                self.origin[name] = sample
                self.poses[name] = device.vr_reference()
                self.vr_hold.pop(name, None)
            if joint_vr:
                if following:
                    targets[name] = device.vr_joint_target(self.origin[name], sample, self.poses[name])
                else:
                    hold = self.vr_hold.setdefault(name, list(feedback[:6]))
                    targets[name] = hold + [device.vr_gripper_target(sample["trigger"], feedback[6])]
            else:
                pose = mapped_pose(self.origin[name], sample, self.poses[name]) if following else device.read_pose()
                device.apply_pose(pose, sample["trigger"])
                targets[name] = pose + [sample["trigger"]]
        if joint_vr:
            self.apply_joints(kit, targets)
        else:
            self.action = {"kind": "cartesian", "targets": targets}
            self.action_time = time.monotonic()
        self.action["controllers"] = controllers

    def apply_joints(self, kit, actions):
        if not isinstance(actions, dict) or set(actions) != set(self.targets):
            raise ValueError("模型或遥操输入未覆盖当前执行臂。")
        targets = {name: vector(actions[name], 7) for name in self.targets}
        if kit.mode == "hardware":
            for name, target in targets.items():
                device = kit.arms[name]
                device.validate_joint(target[:6])
                lower, upper = device.joint_bounds[6]
                target[6] = min(upper, max(lower, target[6]))
            for name, target in targets.items():
                kit.arms[name].apply_arm_target(target)
            gripper_errors = []
            for name, target in targets.items():
                try:
                    kit.arms[name].apply_gripper_target(target[6])
                except ValueError as exc:
                    gripper_errors.append(f"{name}：{exc}")
            self.error = "；".join(gripper_errors) or None
        else:
            for name, target in targets.items():
                kit.arms[name].validate_joint(target)
            for name, target in targets.items():
                kit.arms[name].apply_joint(target)
        self.action = {"kind": "joint", "targets": targets}
        self.action_time = time.monotonic()

    def tick(self, kit, states, now):
        if not self.mode or now < self.next_tick:
            return
        if self.cartesian_active:
            self.tick_cartesian(kit, now)
            return
        self.next_tick = now + self.period
        if self.mode == "vr":
            controllers, _ = self.controllers()
            if self.vr_suspended:
                if all(not sample["grip"] and sample["trigger"] <= .05
                       for sample in controllers.values()):
                    self.resume_vr(kit)
                return
            if self.homing:
                self.advance_vr_home(kit, states, now)
            else:
                self.action_for_vr(kit, states)
        elif self.mode == "leader":
            leader = states[kit.profile.leader]["position"]
            self.apply_joints(kit, {
                name: [base + current - origin for base, current, origin in zip(
                    self.anchor[name], leader, self.leader_offset)]
                for name in self.targets
            })

    def stop(self, kit, error=None):
        mode, self.mode = self.mode, None
        self.homing = False
        self.vr_suspended = False
        self.cartesian_active = False
        self.cartesian_follow.clear()
        self.origin.clear()
        self.action, self.action_time = None, None
        self.error = error
        errors = []
        if mode in {"leader", "vr"}:
            for name in self.targets:
                try:
                    kit.arms[name].end_commands()
                except Exception as exc:
                    errors.append(str(exc))
        if mode == "leader" and self.leader_prepared:
            try:
                kit.arms[kit.profile.leader].set_drag(False)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            kit.fault = "；".join(errors)
            self.error = "；".join(filter(None, (self.error, *errors)))
            raise RuntimeError(self.error)
