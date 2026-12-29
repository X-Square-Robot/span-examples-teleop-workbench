"""Serializes device commands and records individually timed data streams."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import logging
import math
import queue
import threading
import time

from backend.recorder.settings import (
    CHANNELS, DUAL_CAMERAS, DUAL_CHANNELS, DUAL_FEEDBACK, DUAL_FIELDS, DUAL_INPUTS,
    FIELDS, MAX_HZ, MIN_HZ, VR_CHANNEL, VR_FIELDS, dual_defaults, load_settings,
    uniform_settings, update_settings, validate_settings,
)
from backend.control.session import ControlSession, VrInputError
from backend.control.buttons import Buttons
from backend.devices.arms import CameraFrameTimeout
from backend.devices.kit import DeviceCleanupError, Kit, PROFILES
from backend.metadata import MAX_MARKER_NOTE_LENGTH, atomic_json, read_json
from backend.recorder.episode import Recording

PREVIEW_PERIOD = 1 / 20
CAMERA_PREVIEW_GRACE = 1.0
CAMERA_RECORD_TIMEOUT_LIMIT = 3


class Runtime:
    def __init__(self, project, tasks, args, vr):
        self.project, self.tasks, self.args = project, tasks, args
        self.settings_path = args.capture_settings
        self.dual_settings_path = tasks.local / "capture-dual.json"
        self.sku_path = tasks.local / "sku.json"
        try:
            saved_sku = read_json(self.sku_path)
        except (OSError, ValueError):
            saved_sku = None
        profile = saved_sku if isinstance(saved_sku, str) and saved_sku in PROFILES else "single"
        self.device = Kit(project, args, tasks.local / "sdk-logs", profile)
        self.control_preferences_path = tasks.local / "control_preferences.json"
        try:
            preferences = read_json(self.control_preferences_path)
        except (OSError, ValueError):
            preferences = {}
        self.control_preferences = {
            name: options for name, options in preferences.items()
            if name in PROFILES and isinstance(options, dict)
        } if isinstance(preferences, dict) else {}
        self.control = ControlSession(vr)
        self.vr = vr
        self.pico = json.loads((project / "config" / "teleoperation.json").read_text())["pico"]
        self.vr_options_path = tasks.local / "vr_options.json"
        self.vr_options = {key: self.pico.get(key, False) for key in ("auto_start_on_record", "home_before_stop_recording")}
        try:
            saved_options = read_json(self.vr_options_path)
            if not isinstance(saved_options, dict):
                raise ValueError("VR options must be a JSON object")
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning(
                "Could not load VR options from %s. Using defaults: %s", self.vr_options_path, error
            )
        else:
            for key, value in saved_options.items():
                if key in self.vr_options and type(value) is bool:
                    self.vr_options[key] = value
        self.buttons = Buttons(self.pico["bindings"], self.pico["double_click_ms"], self.pico["long_press_ms"])
        self.vr_generation = None
        self.vr_disconnect_error = ""
        self.vr_previous = {}
        self.vr_pending_home = None
        self.hardware_cleanup_error = None
        self.states = {}
        self.cameras = {}
        self.task = None
        self.camera_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="camera")
        self.camera_jobs = {}
        self.camera_errors = {}
        self.last_camera_frame = {}
        self.last_camera_capture = {}
        self.camera_error = ""
        self.next_camera = {}
        self.next_preview = 0.0
        self.record = None
        self.marker_draft = None
        self.consumed_marker_draft = None
        self.error = ""
        self.sample = None
        self.frame = None
        self.signal_error = ""
        self.home_until = 0.0
        self.serial = 0
        self.camera_serials = {}
        self.task_revision = 0
        self.stop_event = threading.Event()
        self.queue = queue.Queue()
        self.lock = threading.Lock()
        self.snapshot = {}
        self.thread = threading.Thread(target=self.run, name="acquisition")
        self.thread.start()

    def call(self, name, data):
        reply = queue.Queue(maxsize=1)
        deadline = time.monotonic() + 20
        self.queue.put((name, data, reply, deadline))
        try:
            result = reply.get(timeout=20)
        except queue.Empty as exc:
            raise TimeoutError("控制请求超时，请先核对当前设备状态。") from exc
        if isinstance(result, Exception):
            raise result
        return result

    @property
    def home_in_progress(self):
        return time.monotonic() < self.home_until

    def publish(self):
        paused = self.record is not None and self.record.paused_at is not None
        markers = self.record.meta["markers"] if self.record else []
        latest_marker = markers[-1] if markers else None
        has_vr_profile = self.vr_profile() is not None
        with self.lock:
            self.snapshot = {"task":self.task, "task_revision":self.task_revision, "mode":self.device.mode, "drag":self.device.drag,
                             "recording":self.record.id if self.record else None,
                             "recording_settings": self.record.capture_settings if self.record else None,
                             "elapsed":round(self.record.elapsed(time.monotonic()), 2) if self.record else 0,
                             "paused": paused, "marker_count": len(markers),
                             "latest_marker": {key: latest_marker[key] for key in ("id", "t")} if latest_marker else None,
                             "consumed_marker_draft": self.consumed_marker_draft if self.record else None,
                             "pending_marker": dict(markers[-1]) if paused else None,
                             "homing": self.home_in_progress,
                             "camera_ready": self.frame is not None, "camera_error": self.camera_error,
                             "sample":self.sample,"serial":self.serial,"error":self.signal_error or self.error}
            self.snapshot.update(
                sku=self.device.profile.name, skus=list(PROFILES), arms=self.states,
                cameras=list(self.cameras), camera_roles=self.device.camera_roles(),
                camera_errors=dict(self.camera_errors), camera_serials=dict(self.camera_serials),
                control=self.control.snapshot(),
                vr_disconnect_error=self.vr_disconnect_error,
                camera_configured=self.device.primary.has_camera,
                vr_hand=self.vr_side(), control_mode_preference=self.preferred_control_mode(),
                vr_profile=has_vr_profile, vr_options=dict(self.vr_options),
                vr_input=self.vr.status() if has_vr_profile else None,
                sdk_version=self.device.primary.sdk.__version__ if self.device.mode == "hardware" else None,
                device_fault=self.device.fault or self.hardware_cleanup_error,
            )
            self.image = self.frame
            self.images = dict(self.cameras)

    def finish(self, reason):
        record, self.record = self.record, None
        if record:
            return record.finish(reason)

    def switch_device(self, profile, mode):
        if self.record or self.device.drag or self.control.mode or self.home_in_progress:
            raise ValueError("请先结束采集、控制会话和复位。")
        if profile not in PROFILES or mode not in ("demo", "hardware"):
            raise ValueError("SKU 或设备类型无效。")
        if mode == "hardware" and self.args.lan_demo:
            raise ValueError("免登录演示模式无法连接真实设备。")
        if mode == "hardware" and self.hardware_cleanup_error:
            raise ValueError("上次启动的设备清理失败，请检查实机并重启服务后再连接。")
        if profile == self.device.profile.name and mode == self.device.mode and not self.device.fault:
            return
        previous_sku = self.device.profile.name
        self.collect_camera(wait=True)
        self.buttons.reset()
        self.vr_previous.clear()
        try:
            try:
                self.device.close()
            except RuntimeError as exc:
                self.device.fault = str(exc)
                raise
            try:
                self.device = Kit(self.project, self.args, self.tasks.local / "sdk-logs", profile, mode)
            except Exception as exc:
                if isinstance(exc, DeviceCleanupError):
                    self.hardware_cleanup_error = str(exc)
                self.device = Kit(self.project, self.args, self.tasks.local / "sdk-logs", profile)
                raise
        finally:
            if self.device.profile.name != previous_sku:
                self.task = None
                self.task_revision += 1
            self.states, self.cameras = {}, {}
            self.sample = self.frame = None
            self.next_camera.clear()
            self.camera_errors.clear()
            self.last_camera_frame.clear()
            self.last_camera_capture.clear()
            self.camera_serials.clear()
            self.next_preview = 0
            self.camera_error = self.signal_error = ""

    def capture_config(self):
        if self.device.profile.name != "dual":
            return load_settings(self.settings_path)
        if self.dual_settings_path.is_file():
            return load_settings(self.dual_settings_path)
        return dual_defaults(load_settings(self.settings_path))

    def camera_channels(self, settings):
        if settings["version"] == 3:
            return {key[7:]: key for key in DUAL_CAMERAS if settings["channels"][key]["enabled"]}
        if not settings["channels"]["wrist_camera"]["enabled"]:
            return {}
        primary = self.device.profile.arms[0]
        return {**{role: "wrist_camera" for role in self.device.camera_roles()}, primary: "wrist_camera"}

    def write_feedback(self, record, channel, side):
        state = self.states[side]
        if "endpose" in record.active[channel]["fields"]:
            device = self.device.arms[side]
            pose = device.read_endpose() if self.device.mode == "hardware" else device.read_pose(state["position"])
            state = dict(state, endpose=pose)
        record.write(channel, state["t"], state)
        record.advance(channel, time.monotonic())

    def write_record_snapshot(self, record):
        for channel in record.active:
            if channel in DUAL_FEEDBACK or channel in ("arm_joints", "gripper"):
                side = DUAL_FEEDBACK[channel][0] if channel in DUAL_FEEDBACK else self.device.profile.arms[0]
                self.write_feedback(record, channel, side)
        self.write_session(record, time.monotonic())

    def write_session(self, record, now):
        action = self.control.action if self.control.action_time is not None and now - self.control.action_time <= .25 else None
        record.write_session(now, self.states, action)

    def vr_profile(self):
        return self.pico["profiles"].get(self.device.profile.name)

    def vr_side(self):
        if self.device.profile.name == "dual":
            return "right"
        profile = self.vr_profile()
        side = self.control_preferences.get(self.device.profile.name, {}).get("vr_hand")
        return side if side in ("left", "right") else (profile["operation_hand"] if profile else "right")

    def preferred_control_mode(self):
        mode = self.control_preferences.get(self.device.profile.name, {}).get("mode")
        return mode if mode in ("drag", "vr", "leader") else "drag"

    def save_control_preference(self, key, value):
        sku = self.device.profile.name
        options = self.control_preferences.get(sku, {})
        if options.get(key) == value:
            return
        preferences = self.control_preferences | {sku: options | {key: value}}
        atomic_json(self.control_preferences_path, preferences)
        self.control_preferences = preferences

    def set_vr_hand(self, side):
        if self.control.mode or self.record or self.device.drag:
            raise ValueError("请先结束控制和录制，再切换手柄。")
        if side not in ("left", "right"):
            raise ValueError("选择左手柄或右手柄。")
        if self.device.profile.name == "dual" and side != "right":
            raise ValueError("双臂会话操作固定为右手。")
        self.save_control_preference("vr_hand", side)
        self.buttons.reset()
        self.vr_previous.clear()

    def vr_mapping(self):
        profile = self.vr_profile()
        if profile is None:
            return {name: self.vr_side() for name in self.device.profile.arms}
        return {arm: self.vr_side() if side == "selected" else side
                for arm, side in profile["arms"].items()}

    def vr_home(self, action, cue=None):
        if self.control.homing or self.control.vr_suspended:
            raise ValueError("VR 正在回正或等待手柄恢复。")
        if self.control.mode != "vr":
            raise ValueError("请先开始 VR 遥操。")
        controllers, _ = self.control.controllers()
        dual = self.device.profile.name == "dual"
        held = [name for name, sample in controllers.items() if sample["grip"]]
        if held:
            if dual:
                raise ValueError("请先松开对应手柄侧键：" + "、".join(held))
            raise ValueError("请先松开侧键，再回正或退出遥操。")
        # Exiting always returns home. Keep the recorder open through that
        # same motion only when the user requested the return in the episode.
        if action == "exit" and not (self.record and self.vr_options["home_before_stop_recording"]):
            if self.record:
                self.write_session(self.record, time.monotonic())
            self.control.stop(self.device)
            if self.record:
                self.finish("vr_home")
            self.device.home()
            if self.device.mode == "hardware":
                self.home_until = time.monotonic() + 3.0
            self.confirm_vr(cue)
            return
        try:
            self.control.begin_vr_home(self.device)
        except (RuntimeError, ValueError, OSError) as exc:
            self.stop_failed_control(exc)
            raise
        self.vr_pending_home = (action, cue)

    def start_vr(self, cue=None):
        dual = self.device.profile.name == "dual"
        if dual:
            snapshot = self.vr.status()
            held = [side for side, sample in snapshot["controllers"].items()
                    if sample and (sample["grip"] or sample["trigger"] > .05)]
            if held:
                raise ValueError("请先松开对应手柄的侧键和扳机：" + "、".join(held))
        self.control.start(self.device, "vr", {"side": self.vr_side(), "mapping": self.vr_mapping()})
        try:
            # Manual entry and record-triggered entry both use the current pose.
            self.control.begin_cartesian_follow(self.device)
            self.confirm_vr(cue)
        except Exception:
            self.control.stop(self.device)
            raise

    def confirm_vr(self, cue):
        if cue:
            hand, generation, event = cue
            self.vr.vibrate(hand, generation, self.pico["haptics"][event])

    def complete_vr_home(self):
        action, cue = self.vr_pending_home
        self.vr_pending_home = None
        if self.record and action != "return":
            self.write_record_snapshot(self.record)
            self.finish("vr_home" if action == "exit" else "user")
        else:
            cue = None
        if action == "exit":
            self.control.stop(self.device)
        elif self.control.cartesian_follow:
            self.control.begin_cartesian_follow(self.device)
        self.confirm_vr(cue)

    def vr_event(self, event, hand, generation):
        cue = (hand, generation, event)
        if (self.home_in_progress or self.device.drag or
                self.control.mode not in (None, "vr") or self.control.homing or self.control.vr_suspended):
            return
        if event == "toggle_teleop":
            if self.control.mode == "vr":
                self.vr_home("exit", cue)
            elif not self.record:
                self.start_vr(cue=cue)
        elif event == "record":
            self.command("record", {"on": not self.record, "source": "vr"}, cue=cue)
        elif event == "mark" and self.control.mode == "vr" and self.record:
            self.command("mark", {"expected": self.task, "episode": self.record.id})
            self.confirm_vr(cue)

    def consume_vr(self):
        if self.args.lan_demo:
            return
        frames = self.vr.drain()
        if not frames:
            return
        status = self.vr.status()
        generation = status["generation"]
        if generation != self.vr_generation:
            self.vr_generation = generation
            self.vr_previous.clear()
            self.buttons.reset()
        action_hand = self.vr_side()
        mapping = self.vr_mapping()
        if self.vr_disconnect_error and status["state"] == "receiving" and all(
            (status["controllers"].get(side) or {}).get("tracking_valid") for side in mapping.values()
        ):
            self.vr_disconnect_error = ""
        for session, sample in frames:
            side = sample.hand
            active = self.control.mode == "vr" and session == self.control.vr_generation
            if side not in mapping.values():
                continue
            if active and self.record:
                channels = self.record.capture_settings["channels"]
                config = channels.get(f"vr_{side}", channels.get(VR_CHANNEL))
                if config["enabled"]:
                    self.write_vr_input(sample, config["fields"])
                    active = self.control.mode == "vr"
            if session != generation:
                continue
            previous = self.vr_previous.get(side)
            jump = bool(previous and sample.tracking_valid and previous.tracking_valid and (
                math.dist(previous.position, sample.position) > 0.30 or
                abs(sum(a * b for a, b in zip(previous.rotation_xyzw, sample.rotation_xyzw)))
                < math.cos(1.8 / 2)
            ))
            self.vr_previous[side] = sample
            if not sample.tracking_valid or jump:
                self.buttons.reset()
                if active:
                    self.interrupt_vr(VrInputError(f"{side}：VR 追踪中断或坐标跳变。"))
                continue
            if active:
                try:
                    fresh = time.monotonic() - sample.received_monotonic <= self.vr.freshness
                    if not sample.grip:
                        self.control.grip_released(self.device, side)
                        # A quick regrip can already be the latest snapshot. Use
                        # the ordered, valid release frame to resume first.
                        if (fresh and self.control.vr_suspended and self.control.cartesian_follow
                                and len(self.control.targets) == 1 and sample.trigger <= .05):
                            self.control.resume_vr(self.device)
                    elif fresh:
                        self.control.accept_cartesian_input(self.device, sample)
                except VrInputError as exc:
                    self.interrupt_vr(exc)
                    continue
                except (ValueError, RuntimeError, OSError) as exc:
                    self.stop_failed_control(exc)
                    continue
            if (self.vr_profile() and side == action_hand and
                    time.monotonic() - sample.received_monotonic <= self.vr.freshness):
                events = list(self.buttons.update(
                    {key: getattr(sample, key) for key in self.pico["bindings"]}, sample.received_monotonic))
                for event in events:
                    try:
                        self.vr_event(event, side, session)
                        self.error = ""
                    except (ValueError, RuntimeError, OSError) as exc:
                        self.error = str(exc)

    def write_vr_input(self, sample, fields):
        payload = {"hand": sample.hand, "seq": sample.seq, "received_monotonic": sample.received_monotonic}
        for field in fields:
            if field == "buttons":
                payload.update(grip=sample.grip, trigger=sample.trigger,
                               primary=sample.primary, secondary=sample.secondary)
            else:
                payload[field] = getattr(sample, field)
        try:
            self.record.write_input(f"vr_{sample.hand}", sample.received_monotonic, payload)
        except OSError as exc:
            self.fail_recording(exc, disk=True)

    def write_leader(self, record):
        if self.control.mode == "leader":
            leader = self.states[self.device.profile.leader]
            self.leader_sequence += 1
            record.write_input("leader_input", leader["t"], {
                "seq": self.leader_sequence,
                **{field: leader[field] for field in ("position", "velocity", "torque", "status")},
            })

    def command(self, name, data, *, cue=None):
        if "expected" in data and data["expected"] != self.task:
            raise ValueError("当前任务已变更，请刷新后重试。")
        if name == "capture_settings":
            settings = self.record.capture_settings if self.record else self.capture_config()
            dual = settings["version"] == 3
            return {
                "settings": settings, "min_hz": MIN_HZ, "max_hz": MAX_HZ,
                "channels": DUAL_CHANNELS if dual else {**CHANNELS, VR_CHANNEL: "VR 手柄"},
                "fields": FIELDS, "arm_fields": DUAL_FIELDS if dual else FIELDS, "vr_fields": VR_FIELDS,
            }
        if name == "set_capture_settings":
            if self.record:
                raise ValueError("录制中仅可查看，请先结束当前录制。")
            if self.device.profile.name == "dual":
                current = self.capture_config()
                if validate_settings(data["previous"]) != current:
                    raise ValueError("采集设置已变更，请重新打开后再保存。")
                updated = validate_settings(data["settings"])
                if updated["version"] != 3:
                    raise ValueError("双臂采集配置须包含九路通道。")
                atomic_json(self.dual_settings_path, updated)
                return updated
            if "settings" in data:
                if validate_settings(data["settings"])["version"] != 2:
                    raise ValueError("单臂配置版本无效。")
                return update_settings(self.settings_path, data["settings"], data["previous"])
            return update_settings(self.settings_path, uniform_settings(data["target_hz"]),
                                   uniform_settings(data["previous_hz"]))
        if self.home_in_progress and name not in ("device", "edit_task"):
            raise ValueError("正在复位，请稍候。")
        if name == "create":
            if self.record or self.device.drag or self.control.mode:
                raise ValueError("请先结束录制和拖拽，再新建任务。")
            if data.get("sku", self.device.profile.name) != self.device.profile.name:
                raise ValueError("工作台构型已切换，请重新打开任务表单。")
            self.task = self.tasks.create(data["name"], None if self.args.lan_demo else data.get("root"),
                                          data.get("description", ""), self.device.profile.name)
            self.task_revision += 1
            return {"id": self.task}
        elif name == "edit_task":
            self.tasks.edit(data)
            self.task_revision += 1
        elif name == "remove_task":
            if self.record or self.device.drag or self.control.mode:
                raise ValueError("请先结束录制并退出拖拽，再删除任务。")
            task = data["id"]
            self.tasks.remove(task)
            self.task_revision += 1
            if self.task == task:
                self.task = None
        elif name == "task":
            if self.record or self.device.drag or self.control.mode:
                raise ValueError("请先结束录制和拖拽，再切换任务。")
            task = data.get("id")
            if task:
                folder = self.tasks.path(task, for_capture=True)
                if read_json(folder / "task.json").get("sku", "single") != self.device.profile.name:
                    raise ValueError("请选择与当前构型一致的任务。")
            self.task = task
        elif name == "device":
            self.switch_device(self.device.profile.name, data["mode"])
        elif name == "sku":
            self.switch_device(data["profile"], data.get("mode", self.device.mode))
            atomic_json(self.sku_path, self.device.profile.name)
        elif name == "vr_options":
            if self.record or self.control.homing:
                raise ValueError("请先结束录制和回正，再更改 VR 采集设置。")
            if data.keys() != self.vr_options.keys() or any(type(value) is not bool for value in data.values()):
                raise ValueError("VR 采集设置无效。")
            self.vr_options_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.vr_options_path, data)
            self.vr_options = dict(data)
        elif name == "vr_hand":
            self.set_vr_hand(data["side"])
        elif name == "control_preference":
            mode = data.get("mode")
            if mode not in ("drag", "vr", "leader"):
                raise ValueError("未知控制模式。")
            self.save_control_preference("mode", mode)
        elif name == "control_start":
            if self.record:
                raise ValueError("请先结束当前录制。")
            if data["mode"] == "vr":
                self.set_vr_hand(data.get("side", self.vr_side()))
                self.start_vr()
            else:
                self.control.start(self.device, data["mode"], data)
        elif name == "control_stop":
            if not self.control.mode:
                raise ValueError("没有正在进行的控制会话。")
            if self.control.mode == "vr" and not (self.control.homing or self.control.vr_suspended):
                self.vr_home("exit")
                return
            self.vr_pending_home = None
            try:
                self.control.stop(self.device)
            except RuntimeError as exc:
                if self.record:
                    self.fail_recording(exc)
                raise
            if self.record:
                self.finish("control_stop")
        elif name == "drag":
            if self.record or self.control.mode:
                raise ValueError("请先结束录制或当前控制会话。")
            if data["on"] and self.sample is None:
                raise ValueError("请先确认机械臂反馈可用。")
            self.device.set_drag(bool(data["on"]))
        elif name == "scrub":
            if self.device.mode != "demo" or not self.device.drag:
                raise ValueError("仅演示拖拽期间可以用鼠标移动机械臂。")
            self.device.scrub(max(-32,min(32,float(data["delta"]))))
        elif name == "home":
            if self.control.mode == "vr":
                self.vr_home("return")
                return
            if self.record or self.device.drag or self.control.mode:
                raise ValueError("请先结束录制、拖拽或控制会话，再复位。")
            if self.sample is None:
                raise ValueError("请先确认设备反馈可用。")
            self.device.home()
            if self.device.mode == "hardware":
                # Reserve the requested SDK motion window after submission.
                self.home_until = time.monotonic() + 3.0
        elif name in ("mark", "resume_marker", "marker_draft"):
            if not self.record or data.get("expected") != self.task or data.get("episode") != self.record.id:
                raise ValueError("当前录制已变更，请刷新后重试。")
            if name == "marker_draft":
                token = data.get("draft")
                if self.control.mode != "vr" or not isinstance(token, str) or not 1 <= len(token) <= 64:
                    raise ValueError("标记备注草稿只适用于 VR 录制。")
                note = data.get("note")
                if not isinstance(note, str):
                    raise ValueError("标记备注最多可填写 99 个字符。")
                if token != self.consumed_marker_draft:
                    # Keep one extra character so a physical mark rejects an oversized draft.
                    self.marker_draft = (token, note[:MAX_MARKER_NOTE_LENGTH + 1])
                return
            if name == "mark":
                continuous = self.control.mode == "vr"
                token, note = data.get("draft"), data.get("note", "")
                if not continuous or not isinstance(token, str) or len(token) > 64:
                    token = None
                if continuous and "note" not in data and self.marker_draft is not None:
                    token, note = self.marker_draft
                if token and token == self.consumed_marker_draft:
                    note = ""
                marker = self.record.mark(continuous=continuous, note=note)
                if continuous and token:
                    self.consumed_marker_draft = token
                    if self.marker_draft and self.marker_draft[0] == token:
                        self.marker_draft = None
                if self.record.paused_at is not None:
                    # A pending camera read may complete inside the pause or after a quick resume.
                    # Keep it for live preview only.
                    self.camera_jobs = {role: (job, None, channel, pause)
                                        for role, (job, _, channel, pause) in self.camera_jobs.items()}
            else:
                marker = self.record.resume_marker(data["marker"], data["note"])
            return {"marker": dict(marker), "paused": self.record.paused_at is not None}
        elif name == "record":
            if self.control.vr_suspended:
                raise ValueError("请等待手柄恢复追踪。")
            if self.control.homing:
                raise ValueError("请等待 VR 回正完成。")
            if data["on"]:
                if self.record or not self.task:
                    raise ValueError("请先选择任务，并确认没有正在进行的录制。")
                if self.sample is None:
                    raise ValueError("当前没有可用的机械臂反馈。")
                idle = not self.device.drag and not self.control.mode
                if idle and data.get("source") == "active":
                    raise ValueError("控制会话已结束，请重新确认录制模式。")
                demo_recording = data.get("source") == "demo"
                if demo_recording and (self.device.mode != "demo" or not idle):
                    raise ValueError("演示录制仅适用于空闲的演示设备。")
                auto_vr = idle and data.get("source", self.preferred_control_mode()) == "vr"
                if auto_vr and not self.vr_options["auto_start_on_record"]:
                    raise ValueError("请先开始 VR 遥操，再开始录制。")
                folder = self.tasks.path(self.task, for_capture=True)
                settings = self.capture_config()
                self.collect_camera()
                roles = self.camera_channels(settings)
                missing = [DUAL_CAMERAS.get(f"camera_{role}", role) for role in roles if role not in self.cameras]
                if missing:
                    raise ValueError("所选相机不可用：" + "、".join(missing))
                if (not auto_vr and self.control.mode not in ("vr", "leader") and
                        not any(item["enabled"] for key, item in settings["channels"].items() if key != VR_CHANNEL and key not in DUAL_INPUTS)):
                    raise ValueError("当前模式没有可录制的通道，请检查采集设置。")
                auto_drag = idle and not auto_vr and not demo_recording
                if auto_vr:
                    self.start_vr()
                elif auto_drag:
                    self.device.set_drag(True)
                rec = None
                try:
                    rec = Recording(folder, self.task, self.device.mode, settings)
                    rec.meta.update(sku=self.device.profile.name, control_mode=self.control.mode or ("demo" if demo_recording else "drag"),
                                    execution_arms=list(self.device.profile.arms))
                    if self.control.mode == "vr":
                        rec.meta.update(vr_mapping=self.vr_mapping(), vr_operation_hand=self.vr_side())
                    self.states = self.device.states()
                    self.write_record_snapshot(rec)
                    self.leader_sequence = 0
                    self.write_leader(rec)
                except Exception as start_error:
                    try:
                        if rec is not None:
                            rec.abort()
                    finally:
                        if auto_vr:
                            self.control.stop(self.device)
                        elif auto_drag:
                            try:
                                self.device.set_drag(False)
                            except Exception as rollback_error:
                                raise RuntimeError(f"录制未开始（{start_error}），退出拖拽未获确认：{rollback_error}") from rollback_error
                    raise
                self.record = rec
                self.marker_draft = None
                self.consumed_marker_draft = None
                self.error = ""
                self.confirm_vr(cue)
            elif not self.record:
                raise ValueError("没有正在录制的 Episode。")
            elif self.control.mode == "vr" and self.vr_options["home_before_stop_recording"]:
                self.vr_home("save_record", cue)
            else:
                episode = self.finish("user")
                self.confirm_vr(cue)
                return episode
        else:
            raise ValueError("未知操作。")

    def fail_recording(self, exc, disk=False):
        if disk:
            self.vr_pending_home = None
            self.buttons.reset()
            self.vr.discard_haptics()
            failed, self.record = self.record, None
            try:
                failed.abort()
            except OSError:
                pass
            self.error = f"录制写入失败，未完成目录保留在 {failed.path}。{exc}"
            if self.control.mode:
                try:
                    self.control.stop(self.device, self.error)
                except RuntimeError:
                    pass
            return
        try:
            self.finish("interrupted")
            self.error = "采集已中断，此前完整样本已保存。" + (str(exc) if exc is not None else "")
        except (OSError, ValueError) as write_error:
            self.error = f"保存异常：{write_error}"

    def log_camera_timeout(self, role, channel, recording, exc):
        record = self.record if recording else None
        last_frame = self.last_camera_capture.get(role)
        event = {
            "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "error": "CAMERA_TIMEOUT",
            "sku": self.device.profile.name,
            "role": role,
            "device": exc.device,
            "channel": channel,
            "timeout_ms": exc.timeout_ms,
            "read_ms": round((exc.finished - exc.started) * 1000, 2),
            "since_last_frame_ms": (None if last_frame is None else
                                    round((exc.finished - last_frame) * 1000, 2)),
            "episode": record.id if record else None,
            "episode_elapsed_s": round(record.elapsed(exc.finished), 3) if record else None,
        }
        try:
            with (self.tasks.local / "camera-timeouts.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError as error:
            logging.getLogger(__name__).warning("Failed to write camera timeout log: %s. Event: %s", error, event)

    def collect_camera(self, wait=False):
        primary = self.device.profile.arms[0]
        for role, (job, owner, channel, pause) in tuple(self.camera_jobs.items()):
            if not wait and not job.done():
                continue
            del self.camera_jobs[role]
            self.serial += 1
            recording = owner is not None and self.record is owner and owner.paused_at is None and owner.paused_seconds == pause
            try:
                timestamp, image = job.result()
            except Exception as exc:
                if (isinstance(exc, CameraFrameTimeout) and not recording and role in self.cameras
                        and time.monotonic() - self.last_camera_frame[role] < CAMERA_PREVIEW_GRACE):
                    continue
                if isinstance(exc, CameraFrameTimeout):
                    self.log_camera_timeout(role, channel, recording, exc)
                    if recording:
                        count = owner.note_camera_timeout(role, channel, exc.finished)
                        if count < CAMERA_RECORD_TIMEOUT_LIMIT:
                            self.camera_errors[role] = f"{exc}（连续 {count} 次，仍在录制）"
                            continue
                        exc = ValueError(f"{exc}（连续 {count} 次）")
                self.cameras.pop(role, None)
                self.camera_errors[role] = str(exc)
                self.next_camera[role] = time.monotonic() + 1
                if recording:
                    self.fail_recording(ValueError(f"{DUAL_CAMERAS.get(f'camera_{role}', role)}：{exc}"))
            else:
                if self.record is not None:
                    self.record.camera_timeout_streaks.pop(role, None)
                self.cameras[role] = image
                self.last_camera_frame[role] = time.monotonic()
                self.last_camera_capture[role] = timestamp
                self.camera_serials[role] = self.serial
                self.camera_errors.pop(role, None)
                if recording:
                    try:
                        if channel == "wrist_camera" and role != primary:
                            owner.write_camera(role, timestamp, image)
                        else:
                            owner.write(channel, timestamp, image)
                    except OSError as exc:
                        self.fail_recording(exc, disk=True)
        self.frame = self.cameras.get(primary)
        self.camera_error = self.camera_errors.get(primary, "")

    def schedule_cameras(self, record, now):
        channels = self.camera_channels(record.capture_settings) if record else {}
        due = {key for key in set(channels.values()) if record.due(key, now)}
        pending_channels = set()
        for role in self.device.camera_roles():
            if role in self.camera_jobs:
                continue
            channel = channels.get(role)
            selected = channel in due
            if not selected and now < self.next_camera.get(role, 0):
                continue
            self.next_camera[role] = now + PREVIEW_PERIOD
            owner = record if selected else None
            job = self.camera_pool.submit(self.device.read_camera_role, role)
            self.camera_jobs[role] = (job, owner, channel, record.paused_seconds if owner else None)
            job.add_done_callback(lambda _: self.queue.put(None))
            if selected:
                pending_channels.add(channel)
        for channel in pending_channels:
            record.advance(channel, now)

    def tick(self):
        self.consume_vr()
        self.collect_camera()
        now = time.monotonic()
        rec = self.record
        if rec is not None:
            try:
                rec.check()
            except OSError as exc:
                self.fail_recording(exc, disk=True)
                rec = None
        self.schedule_cameras(rec, now)
        due = {key: side for key, (side, _) in DUAL_FEEDBACK.items() if rec and rec.due(key, now)}
        due.update({key: self.device.profile.arms[0] for key in ("arm_joints", "gripper") if rec and rec.due(key, now)})
        control_due = bool(self.control.mode and now >= self.control.next_tick)
        cartesian_record_due = False
        if control_due and self.control.cartesian_active:
            cartesian_record_due = rec is not None
            try:
                self.control.tick(self.device, self.states, now)
            except VrInputError as exc:
                self.interrupt_vr(exc)
            except Exception as exc:
                self.stop_failed_control(exc)
            if rec is not self.record:
                rec, due = self.record, {}
                cartesian_record_due = False
            control_due = False
        if due or control_due or cartesian_record_due or now >= self.next_preview:
            self.next_preview = now + PREVIEW_PERIOD
            try:
                read_errors = {}
                self.states = self.device.states(read_errors)
                if read_errors:
                    raise RuntimeError("；".join(f"{side}：{error}" for side, error in read_errors.items()))
                self.sample = self.states[self.device.profile.arms[0]]
                if self.control.mode == "vr" and self.device.mode == "hardware" and self.device.profile.name == "dual":
                    self.control.require_dual_feedback(self.states)
                self.signal_error = ""
            except Exception as exc:
                self.sample = None
                self.signal_error = str(exc)
                if self.control.mode:
                    self.stop_failed_control(exc, device_fault=self.device.profile.name != "dual")
                elif self.device.drag and self.device.mode == "hardware":
                    try:
                        self.device.set_drag(False)
                    except RuntimeError:
                        pass
                    if not self.device.fault:
                        self.device.fault = str(exc)
                if self.record:
                    self.fail_recording(exc)
            else:
                if control_due:
                    try:
                        self.control.tick(self.device, self.states, now)
                    except VrInputError as exc:
                        self.interrupt_vr(exc)
                        rec = self.record
                    except Exception as exc:
                        self.stop_failed_control(exc)
                        rec = self.record
                    else:
                        if self.vr_pending_home and not self.control.homing:
                            try:
                                self.complete_vr_home()
                            except (OSError, ValueError, RuntimeError) as exc:
                                if self.record and isinstance(exc, OSError):
                                    self.fail_recording(exc, disk=True)
                                elif self.control.cartesian_follow and not self.control.cartesian_active:
                                    self.stop_failed_control(exc)
                                elif self.record:
                                    self.fail_recording(exc)
                                else:
                                    self.error = str(exc)
                            rec = self.record
                try:
                    if rec is not None:
                        self.write_leader(rec)
                    if rec is not None and rec.paused_at is None and (due or control_due or cartesian_record_due):
                        self.write_session(rec, time.monotonic())
                    for key, side in due.items() if rec is not None and rec.paused_at is None else ():
                        self.write_feedback(rec, key, side)
                except OSError as exc:
                    self.fail_recording(exc, disk=True)
                except (RuntimeError, ValueError) as exc:
                    self.fail_recording(exc)
        self.publish()
        deadlines = [self.next_preview]
        if self.control.mode:
            deadlines.append(self.control.next_tick)
        idle_roles = set(self.device.camera_roles()) - self.camera_jobs.keys()
        deadlines.extend(self.next_camera.get(role, now) for role in idle_roles)
        if self.record and self.record.paused_at is None:
            camera_channels = self.camera_channels(self.record.capture_settings)
            idle_channels = {camera_channels.get(role) for role in idle_roles}
            deadlines.extend(when for key, when in self.record.deadlines.items()
                             if key in idle_channels or key in DUAL_FEEDBACK or key in ("arm_joints", "gripper"))
        if self.vr_generation is not None and self.vr.status()["state"] == "receiving":
            deadlines.append(now + 0.01)
        return max(0, min(deadlines) - time.monotonic())

    def interrupt_vr(self, exc):
        self.vr_pending_home = None
        self.buttons.reset()
        self.vr.discard_haptics()
        if (exc.interrupted_connection or self.control.homing or
                self.device.profile.name == "dual"):
            self.stop_failed_control(exc, device_fault=False)
            return
        try:
            self.control.suspend_vr(self.device, exc)
        except Exception as stop_error:
            self.stop_failed_control(stop_error)
        if self.record:
            self.fail_recording(exc)

    def stop_failed_control(self, exc, *, device_fault=True):
        self.vr_pending_home = None
        self.buttons.reset()
        self.vr.discard_haptics()
        if device_fault and self.device.mode == "hardware":
            self.device.fault = str(exc)
        disconnected = isinstance(exc, VrInputError) and exc.interrupted_connection
        if disconnected:
            self.vr_disconnect_error = str(exc)
        try:
            self.control.stop(self.device, None if disconnected else str(exc))
        except RuntimeError:
            pass
        if self.record:
            self.fail_recording(None if disconnected else exc)

    def run(self):
        try:
            while not self.stop_event.is_set():
                timeout = self.tick()
                try:
                    item = self.queue.get(timeout=timeout)
                except queue.Empty:
                    continue
                if item is None:
                    continue
                name, data, reply, deadline = item
                try:
                    if time.monotonic() > deadline:
                        raise TimeoutError("控制请求已过期。")
                    self.consume_vr()
                    result = self.command(name, data)
                    self.publish()
                    reply.put(result)
                except Exception as exc:
                    self.publish()
                    reply.put(exc)
        finally:
            try:
                self.collect_camera(wait=True)
                self.finish("server_shutdown")
            finally:
                try:
                    self.control.stop(self.device)
                finally:
                    self.camera_pool.shutdown(wait=True)
                    self.device.close()

    def close(self):
        self.stop_event.set()
        self.thread.join()
