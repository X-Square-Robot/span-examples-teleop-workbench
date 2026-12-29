"""Coordinate mapping for Cartesian VR following."""
import math


def multiply(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw*bx + ax*bw + ay*bz - az*by,
        aw*by - ax*bz + ay*bw + az*bx,
        aw*bz + ax*by - ay*bx + az*bw,
        aw*bw - ax*bx - ay*by - az*bz,
    ]



def unit(quaternion):
    if len(quaternion) != 4 or not all(math.isfinite(value) for value in quaternion):
        raise ValueError("VR 四元数无效。")
    norm = math.hypot(*quaternion)
    if norm <= 1e-8:
        raise ValueError("VR 四元数范数过小。")
    return [value / norm for value in quaternion]


def inverse(q):
    return [-q[0], -q[1], -q[2], q[3]]


def desktop_orientation(q):
    x, y, z, w = unit(q)
    return [z, -x, y, -w]


def rotate(q, vector):
    return multiply(multiply(q, [*vector, 0]), inverse(q))[:3]


def desktop_heading(orientation):
    x, y, z = rotate(orientation, (0, 0, 1))
    horizontal = math.hypot(x, y)
    if horizontal < 1e-12:
        align = [0, 0, 0, 1] if z >= 0 else [1, 0, 0, 0]
    else:
        half_angle = math.atan2(horizontal, z) / 2
        sin_half = math.sin(half_angle)
        align = [y / horizontal * sin_half, -x / horizontal * sin_half, 0, math.cos(half_angle)]
    forward = rotate(multiply(align, orientation), (1, 0, 0))
    half_yaw = math.atan2(forward[1], forward[0]) / 2
    return [0, 0, math.sin(half_yaw), math.cos(half_yaw)]


def desktop_related_pose(position, orientation, origin, initial_orientation, heading_to_base):
    # The calibrated per-frame transforms telescope to the relative transform
    # from the grab pose when the translation scale is constant.
    x, y, z = (current - initial for current, initial in zip(position, origin))
    displacement = rotate(heading_to_base, (z, -x, y))
    rotation = multiply(orientation, inverse(initial_orientation))
    rotation = multiply(multiply(heading_to_base, rotation), inverse(heading_to_base))
    return displacement, rotation


class CartesianFollow:
    def __init__(self, configuration):
        self.basis = unit(configuration.get("controller_to_base_xyzw", ()))
        self.submit_error = None
        self.origin = None
        self.output = None

    def set_reference(self, pose):
        if len(pose) != 7 or not all(math.isfinite(value) for value in pose):
            raise ValueError("SDK 末端反馈无效。")
        self.reference = list(pose[:3]) + unit(pose[3:])
        return self.reference.copy()

    def target(self, sample):
        position = sample.position
        if len(position) != 3 or not all(math.isfinite(value) for value in position):
            raise ValueError("VR 位置无效。")
        orientation = desktop_orientation(sample.rotation_xyzw)
        reference = self.origin
        if reference is None:
            heading_to_base = multiply(self.basis, inverse(desktop_heading(orientation)))
            reference = (tuple(position), orientation, heading_to_base)
        displacement, base_rotation = desktop_related_pose(position, orientation, *reference)
        pose = [a + b for a, b in zip(self.reference[:3], displacement)]
        pose += unit(multiply(base_rotation, self.reference[3:]))
        if not all(math.isfinite(value) for value in pose):
            raise ValueError("VR 末端目标无效。")
        self.origin = reference
        return pose

    def release(self):
        self.origin = None
        self.submit_error = None
