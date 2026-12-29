"""Map each calibrated VR target to a bounded, streaming joint target."""
import math

from backend.control.cartesian_vr import (
    desktop_heading, desktop_orientation, desktop_related_pose, inverse, multiply,
)


class VrKinematics:
    def __init__(self, xml, joint_names, configuration, joint_bounds):
        try:
            import numpy as np
            import pinocchio as pin
        except ImportError as exc:
            raise ValueError(f"离线 VR 逆解需要 NumPy 和 Pinocchio Python 绑定：{exc}") from exc
        self.np, self.pin = np, pin
        self.model = pin.buildModelFromXML(xml)
        self.data = self.model.createData()
        self.frame = self.model.getFrameId(configuration["ee_frame"])
        if self.frame >= self.model.nframes:
            raise ValueError("VR 配置的末端坐标系不存在。")
        if not all(self.model.existJointName(name) for name in joint_names):
            raise ValueError("VR 模型关节名与 SDK 配置不一致。")
        joints = [self.model.joints[self.model.getJointId(name)] for name in joint_names]
        if any(j.nq != 1 or j.nv != 1 for j in joints):
            raise ValueError("VR 求解需要六个一自由度关节。")
        self.indices = [j.idx_q for j in joints]
        self.velocities = [j.idx_v for j in joints]
        self.bounds = np.asarray(joint_bounds, dtype=float)
        self.workspace = np.asarray(configuration["workspace_xyz"], dtype=float)
        self.rotation = np.asarray(configuration["controller_to_base_xyzw"], dtype=float)
        self.gripper = np.asarray(configuration["gripper_range"], dtype=float)
        self.scale = float(configuration["scale"])
        self.position_step = float(configuration.get("max_position_step", 0.01))
        self.rotation_step = float(configuration.get("max_rotation_step", 0.05))
        self.joint_step = float(configuration["joint_step"])
        self.gripper_step = float(configuration.get("gripper_step", self.joint_step))
        if self.bounds.shape != (7, 2) or self.workspace.shape != (3, 2) or self.rotation.shape != (4,) or self.gripper.shape != (2,):
            raise ValueError("真机 VR 的标定、工作空间或夹爪边界形状无效。")
        if not all(np.isfinite(item).all() for item in (self.bounds, self.workspace, self.rotation, self.gripper)):
            raise ValueError("VR 配置含有无效数值。")
        norm = np.linalg.norm(self.rotation)
        if not (0.999 <= norm <= 1.001 and 0 < self.scale <= 1 and
                0 < self.position_step <= 0.02 and 0 < self.rotation_step <= 0.12 and
                0 < self.joint_step <= 0.05 and
                0 < self.gripper_step <= 0.05 and
                (self.bounds[:, 0] < self.bounds[:, 1]).all() and
                (self.workspace[:, 0] < self.workspace[:, 1]).all() and
                ((self.bounds[6, 0] <= self.gripper) & (self.gripper <= self.bounds[6, 1])).all()):
            raise ValueError("真机 VR 的标定或控制边界无效。")
        self.rotation = (self.rotation / norm).tolist()

    def preparation(self, feedback):
        return self._placement(feedback).copy()

    def _q(self, feedback):
        q = self.pin.neutral(self.model)
        q[self.indices] = feedback[:6]
        return q

    def _placement(self, feedback):
        self.pin.framesForwardKinematics(self.model, self.data, self._q(feedback))
        return self.data.oMf[self.frame]

    def _quaternion(self, xyzw):
        return self.pin.Quaternion(xyzw[3], *xyzw[:3])

    def target(self, origin, current, reference, feedback):
        np, pin = self.np, self.pin
        initial_orientation = desktop_orientation(origin["rotation_xyzw"])
        heading_to_base = multiply(self.rotation, inverse(desktop_heading(initial_orientation)))
        displacement, rotation = desktop_related_pose(
            current["position"], desktop_orientation(current["rotation_xyzw"]),
            origin["position"], initial_orientation, heading_to_base,
        )
        wanted_position = reference.translation + np.asarray(displacement) * self.scale
        if not ((self.workspace[:, 0] <= wanted_position) & (wanted_position <= self.workspace[:, 1])).all():
            raise ValueError("VR 目标超出标定工作空间。")
        wanted_rotation = self._quaternion(rotation).matrix() @ reference.rotation
        actual = self._placement(feedback)
        if not ((self.workspace[:, 0] <= actual.translation) & (actual.translation <= self.workspace[:, 1])).all():
            raise ValueError("当前末端反馈超出 VR 工作空间。")
        linear = wanted_position - actual.translation
        angular = pin.log3(wanted_rotation @ actual.rotation.T)
        linear *= self.position_step / max(self.position_step, np.linalg.norm(linear))
        angular *= self.rotation_step / max(self.rotation_step, np.linalg.norm(angular))
        limited = pin.SE3(pin.exp3(angular) @ actual.rotation, actual.translation + linear)
        error = pin.log6(actual.actInv(limited)).vector
        q = self._q(feedback)
        jacobian = pin.computeFrameJacobian(self.model, self.data, q, self.frame, pin.LOCAL)[:, self.velocities]
        damping = 0.02
        velocity = jacobian.T @ np.linalg.solve(jacobian @ jacobian.T + damping**2 * np.eye(6), error)
        if not np.isfinite(velocity).all():
            raise ValueError("VR 关节求解失败。")
        velocity *= self.joint_step / max(self.joint_step, np.max(np.abs(velocity)))
        return (q[self.indices] + velocity).tolist() + [self.gripper_target(current["trigger"], feedback[6])]

    def gripper_position(self, trigger):
        lower, upper = self.gripper
        return float(lower + (upper - lower) * trigger)

    def gripper_target(self, trigger, feedback):
        grip = self.gripper_position(trigger)
        return feedback + float(self.np.clip(grip - feedback, -self.gripper_step, self.gripper_step))
