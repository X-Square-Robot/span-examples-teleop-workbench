"""Versioned, editable recording settings; the UI and the recorder share this schema."""
from backend.metadata import atomic_json, read_json

MIN_HZ, MAX_HZ = 1, 30
CHANNELS = {"wrist_camera": "腕部相机", "arm_joints": "六轴关节", "gripper": "夹爪反馈"}
VR_CHANNEL = "vr_input"
VR_FIELDS = {"position": "位置", "rotation_xyzw": "旋转", "buttons": "按键与扳机", "tracking_valid": "追踪状态"}
FIELDS = {"position": "位置", "velocity": "速度", "torque": "力矩", "status": "状态"}


DUAL_CAMERAS = {f"camera_{side}": label for side, label in (
    ("left", "左腕相机"), ("head", "头部相机"), ("right", "右腕相机"))}
DUAL_FEEDBACK = {
    f"{channel}_{side}": (side, channel)
    for side in ("left", "right") for channel in ("arm_joints", "gripper")
}
DUAL_INPUTS = {"vr_left", "vr_right"}
DUAL_CHANNELS = {
    **DUAL_CAMERAS,
    "arm_joints_left": "左臂关节", "arm_joints_right": "右臂关节",
    "gripper_left": "左夹爪", "gripper_right": "右夹爪",
    "vr_left": "左手柄", "vr_right": "右手柄",
}
DUAL_FIELDS = {**FIELDS, "endpose": "末端实测位姿"}


def dual_defaults(single):
    channels = single["channels"]
    return {"version": 3, "pause_on_marker": single["pause_on_marker"], "channels": {
        **{role: {**channels["wrist_camera"], "enabled": role == "camera_head" or channels["wrist_camera"]["enabled"]}
           for role in DUAL_CAMERAS},
        **{key: {**channels[channel], "fields": [*channels[channel]["fields"], "endpose"]
                 if channel == "arm_joints" else channels[channel]["fields"]}
           for key, (_, channel) in DUAL_FEEDBACK.items()},
        **{key: channels[VR_CHANNEL] for key in sorted(DUAL_INPUTS)},
    }}


def validate_dual(settings):
    channels = settings.get("channels")
    pause = settings.get("pause_on_marker", False)
    if settings.get("version") != 3 or not isinstance(channels, dict) or channels.keys() != DUAL_CHANNELS.keys() or type(pause) is not bool:
        raise ValueError("双臂采集配置须包含九路通道。")
    result = {}
    for key, label in DUAL_CHANNELS.items():
        item = channels[key]
        allowed = VR_FIELDS if key in DUAL_INPUTS else (
            {} if key in DUAL_CAMERAS else DUAL_FIELDS if key.startswith("arm_joints_") else FIELDS)
        required = {"enabled"} | ({"fields"} if allowed else set()) | ({"hz"} if key not in DUAL_INPUTS else set())
        if not isinstance(item, dict) or item.keys() != required or type(item["enabled"]) is not bool:
            raise ValueError(f"{label}的配置项无效。")
        if "hz" in item:
            maximum = MAX_HZ if key in DUAL_CAMERAS else 100
            if type(item["hz"]) is not int or not 1 <= item["hz"] <= maximum:
                raise ValueError(f"{label}的频率须在 1–{maximum} Hz 内。")
        if allowed:
            fields = item["fields"]
            if (not isinstance(fields, list) or any(not isinstance(field, str) or field not in allowed for field in fields)
                    or len(set(fields)) != len(fields) or (item["enabled"] and not fields)):
                raise ValueError(f"请为{label}选择有效的字段。")
        result[key] = {**item, **({"fields": [field for field in allowed if field in item["fields"]]} if allowed else {})}
    if not any(item["enabled"] for item in result.values()):
        raise ValueError("请至少开启一类录制内容。")
    return {"version": 3, "pause_on_marker": pause, "channels": result}


def valid_rate(value):
    if type(value) is not int or not MIN_HZ <= value <= MAX_HZ:
        raise ValueError(f"每类录制频率须为 {MIN_HZ}–{MAX_HZ} Hz 的整数。")
    return value


def uniform_settings(rate):
    valid_rate(rate)
    return validate_settings({"version": 2, "pause_on_marker": False, "channels": {
        key: {"enabled": True, "hz": rate, **({} if key == "wrist_camera" else {"fields": list(FIELDS)})}
        for key in CHANNELS
    }})


def validate_settings(values):
    if not isinstance(values, dict):
        raise ValueError("配置必须是 JSON 对象。")
    if values.get("version") == 3:
        return validate_dual(values)
    if set(values) == {"target_hz", "channels"}:
        old = values["channels"]
        if isinstance(old, list) and len(old) == 3 and all(key in old for key in CHANNELS):
            return uniform_settings(values["target_hz"])
        raise ValueError("旧版清单不完整。")
    if set(values) - {"version", "channels", "pause_on_marker"} or values.get("version") != 2 or "channels" not in values:
        raise ValueError("需要 version 为 2 的录制配置。")
    pause_on_marker = values.get("pause_on_marker", False)
    if type(pause_on_marker) is not bool:
        raise ValueError("标记时暂停录制须为开关值。")
    channels = values["channels"]
    if not isinstance(channels, dict) or set(channels) - {VR_CHANNEL} != CHANNELS.keys():
        raise ValueError("配置需列出腕部相机、六轴关节和夹爪三项。")
    result = {}
    for key, label in CHANNELS.items():
        item = channels[key]
        required = {"enabled", "hz"} if key == "wrist_camera" else {"enabled", "hz", "fields"}
        if not isinstance(item, dict) or set(item) != required or type(item["enabled"]) is not bool:
            raise ValueError(f"{label}的配置项或启用状态无效。")
        result[key] = {"enabled": item["enabled"], "hz": valid_rate(item["hz"])}
        if "fields" in required:
            fields = item["fields"]
            if not isinstance(fields, list) or not all(isinstance(f, str) and f in FIELDS for f in fields) or len(set(fields)) != len(fields):
                raise ValueError(f"{label}含有未知或重复的字段。")
            if item["enabled"] and not fields:
                raise ValueError(f"请至少选择一个{label}字段。")
            result[key]["fields"] = [f for f in FIELDS if f in fields]
    vr = channels.get(VR_CHANNEL, {"enabled": True, "fields": list(VR_FIELDS)})
    if not isinstance(vr, dict) or set(vr) != {"enabled", "fields"} or type(vr["enabled"]) is not bool:
        raise ValueError("VR 手柄的配置项无效。")
    fields = vr["fields"]
    if (not isinstance(fields, list) or any(not isinstance(field, str) or field not in VR_FIELDS for field in fields)
            or len(fields) != len(set(fields)) or (vr["enabled"] and not fields)):
        raise ValueError("请为 VR 手柄选择有效的采集字段。")
    result[VR_CHANNEL] = {"enabled": vr["enabled"], "fields": [field for field in VR_FIELDS if field in fields]}
    if not any(item["enabled"] for item in result.values()):
        raise ValueError("请至少开启一类录制内容。")
    return {"version": 2, "pause_on_marker": pause_on_marker, "channels": result}


def load_settings(path):
    try:
        return validate_settings(read_json(path))
    except (ValueError, OSError) as exc:
        raise ValueError(f"请检查 {path.name}。{exc}") from exc


def update_settings(path, values, previous):
    current = load_settings(path)
    if validate_settings(previous) != current:
        raise ValueError("采集设置已变更，请重新打开后再保存。")
    updated = validate_settings(values)
    atomic_json(path, updated)
    return updated
