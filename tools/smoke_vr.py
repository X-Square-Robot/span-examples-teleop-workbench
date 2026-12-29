import argparse
import sys
from contextlib import contextmanager
from pathlib import Path
import json, os, shutil, socket, subprocess, tempfile, threading, time
from urllib.error import URLError
from urllib.request import Request, urlopen

parser = argparse.ArgumentParser()
parser.add_argument("--with-export", action="store_true", help="Requires lerobot 0.7 and FFmpeg")
args = parser.parse_args()
source_repo = Path(__file__).resolve().parents[1]


@contextmanager
def streaming(connection):
    samples = {
        side: dict(v=1, hand=side, tracked=True, pos=[position, 0, 0], rot=[0, 0, 0, 1],
                   grip=False, trigger=0., primary=False, secondary=False,
                   haptics=True, haptic_max_gap_ms=300)
        for side, position in (("left", .25), ("right", -.25))
    }
    stopped = threading.Event()

    def send_samples():
        sequence = 0
        while not stopped.is_set():
            sequence += 1
            lines = [json.dumps(dict(sample, seq=sequence)) for sample in samples.values()]
            try:
                connection.sendall(("\n".join(lines) + "\n").encode())
            except (BrokenPipeError, ConnectionResetError):
                return
            stopped.wait(1 / 90)

    worker = threading.Thread(target=send_samples)
    worker.start()
    try:
        yield samples
    finally:
        stopped.set()
        worker.join()


def until(read, predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(.02)
    raise AssertionError(value)


def load_export(directory, episode_id):
    from lerobot.datasets import LeRobotDataset

    root = Path(directory)
    metadata = json.loads((root / "span_episodes.json").read_text(encoding="utf-8"))
    assert len(metadata) == 1 and metadata[0]["source_episode"] == episode_id
    assert "action_padding_start_frame" in metadata[0]
    dataset = LeRobotDataset("local/span", root=root, video_backend="pyav")
    assert dataset.meta.info.robot_type == "span"
    return dataset


def tap(sample, button):
    sample[button] = True
    time.sleep(.065)
    sample[button] = False
    time.sleep(.065)


with tempfile.TemporaryDirectory() as tmp, socket.socket() as headset:
    work = Path(tmp)
    repo = work / "app"
    shutil.copytree(source_repo, repo,
                    ignore=shutil.ignore_patterns(".git", ".local", ".venv*", "data", "__pycache__"))
    headset.bind(("127.0.0.1", 0))
    headset.listen()
    headset.settimeout(3)
    forward_port = headset.getsockname()[1]
    adb = work / "adb"
    adb.write_text(f"""#!/bin/sh
case "$*" in
 'devices -l') printf 'List of devices attached\npico device usb:1-1\n' ;;
 '-s pico forward tcp:0 tcp:18765') printf '{forward_port}\n' ;;
 '-s pico forward --remove tcp:{forward_port}') touch '{work}/forward-removed' ;;
 *) exit 1 ;;
esac
""")
    adb.chmod(0o755)
    env=dict(os.environ)
    env["PATH"]=f"{work}:"+env["PATH"]
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1",0))
        port=reservation.getsockname()[1]
    proc=subprocess.Popen([sys.executable,"app.py","--no-browser","--port",str(port)],cwd=repo,env=env)
    base=f"http://127.0.0.1:{port}/api/"
    def call(name, body=None):
        headers={} if body is None else {"Content-Type":"application/json","X-Workbench-Key":key}
        with urlopen(Request(base+name, data=None if body is None else json.dumps(body).encode(),headers=headers),timeout=2) as r:
            return json.load(r)
    def check_manual_start_required():
        call("control_preference", {"mode": "vr"})
        call("vr_options", {"auto_start_on_record": False, "home_before_stop_recording": True})
        for request in ({"on": True}, {"on": True, "source": "vr"}):
            try:
                call("record", request)
            except URLError as exc:
                assert exc.code == 400 and "请先开始 VR 遥操" in json.load(exc)["error"]
            else:
                raise AssertionError("Disabled VR auto-start entered a control mode")
            status = call("status")
            assert not status["recording"] and not status["drag"] and not status["control"]["mode"]

    try:
        for _ in range(60):
            try:
                info = call("info")
                assert info["id"] == "span-vr-workbench-v1"
                key = info["key"]
                break
            except (OSError,URLError):
                time.sleep(.05)
        else:
            raise RuntimeError("Workbench never started")
        until(lambda: call("status"), lambda value: value["sample"] is not None)
        assert call("status")["task"] is None
        call("drag", {"on": True})
        until(lambda: call("status"), lambda value: value["drag"])
        call("drag", {"on": False})
        until(lambda: call("status"), lambda value: not value["drag"])
        task=call("create",{"name":"Smoke"})["id"]
        time.sleep(.15)
        call("record",{"on":True})
        episode=call("status")["recording"]
        time.sleep(.20)
        call("record",{"on":False})
        call("drag", {"on": False})
        assert len(call(f"records/{task}/{episode}")["samples"])>0
        if args.with_export:
            export = call("lerobot/export", {"task": task, "ids": [episode], "fps": 30})
            for _ in range(300):
                export = call("lerobot/status")
                if export["state"] != "running":
                    break
                time.sleep(.1)
            assert export["state"] == "done", export
            dataset = load_export(export["directory"], episode)
            assert dataset.fps == 30
            assert len(dataset) > 0 and "observation.images.arm" in dataset[0]
            assert "action" not in dataset[0]
        call("sku", {"profile": "dual"})
        assert call("status")["sku"] == "dual" and call("status")["task"] is None
        preview = until(lambda: call("preview"), lambda value: value["sku"] == "dual"
                        and {"left", "head", "right"} <= value["camera_serials"].keys()
                        and {"left", "right"} <= value["arms"].keys())
        until(lambda: call("preview"), lambda value: all(
            value["camera_serials"].get(side, 0) > preview["camera_serials"][side]
            for side in ("left", "head", "right")))
        dual_task = call("create", {"name": "Dual Smoke"})["id"]
        assert {t["id"]: t["sku"] for t in call("tasks")} == {task: "single", dual_task: "dual"}
        settings = call("capture_settings")["settings"]
        assert len(settings["channels"]) == 9 and settings["channels"]["camera_head"]["enabled"]
        try:
            call("control_start", {"mode": "inference"})
        except URLError as exc:
            assert exc.code == 400 and "未知控制模式" in json.load(exc)["error"]
        else:
            raise AssertionError("Removed inference mode could still start")
        call("record", {"on": True, "source": "demo"})
        multi_episode = call("status")["recording"]
        try:
            call("sku", {"profile": "single"})
        except URLError as exc:
            assert exc.code == 400
        else:
            raise AssertionError("SKU switched during active recording")
        time.sleep(.25)
        call("record", {"on": False})
        saved = call(f"records/{dual_task}/{multi_episode}")
        assert saved["meta"]["control_mode"] == "demo"
        for side in ("left", "head", "right"):
            camera = next(row["frame"] for row in saved["samples"] if row["stream"] == f"camera_{side}")
            with urlopen(base + f"records/{dual_task}/{multi_episode}/{camera}", timeout=2) as response:
                assert response.read(2) == bytes((255, 216))
        if args.with_export:
            export = call("lerobot/export", {"task": dual_task, "ids": [multi_episode]})
            for _ in range(300):
                export = call("lerobot/status")
                if export["state"] != "running":
                    break
                time.sleep(.1)
            assert export["state"] == "done", export
            dataset = load_export(export["directory"], multi_episode)
            assert dataset.fps == 20
            item = dataset[0]
            assert all(f"observation.images.{side}" in item for side in ("left", "head", "right"))
        without_head = json.loads(json.dumps(settings))
        without_head["channels"]["camera_head"]["enabled"] = False
        call("set_capture_settings", {"settings": without_head, "previous": settings})
        call("sku", {"profile": "desktop"})
        desktop_task = call("create", {"name": "Desktop Smoke"})["id"]
        call("control_start", {"mode": "leader"})
        time.sleep(.12)
        assert "follower" in call("status")["control"]["action"]["targets"]
        call("record", {"on": True})
        leader_record = call("status")["recording"]
        time.sleep(.14)
        call("control_stop", {})
        leader_saved = call(f"records/{desktop_task}/{leader_record}")
        leader_rows = [row for row in leader_saved["samples"] if row["stream"] == "leader_input"]
        assert len(leader_rows) > 2 and [row["seq"] for row in leader_rows] == list(range(1, 1 + len(leader_rows)))
        call("sku", {"profile": "dual"})

        call("task", {"id": dual_task})
        assert not call("capture_settings")["settings"]["channels"]["camera_head"]["enabled"]
        assert call("vr/status")["state"]=="idle"
        assert call("vr/start",{})["state"]=="connecting"
        with headset.accept()[0] as connection, streaming(connection) as samples:
            detected = until(lambda: call("vr/status"),
                             lambda value: all(value["controllers"].values()))
            assert detected["controllers"]["left"]["position"][0] == .25
            assert detected["controllers"]["right"]["tracking_valid"]
            until(lambda: call("status")["vr_input"]["controllers"],
                  lambda hands: all(hand and hand["tracking_valid"] for hand in hands.values()))
            check_manual_start_required()
            tap(samples["right"], "secondary")
            tap(samples["right"], "secondary")
            entered = until(lambda: call("status")["control"], lambda value: value["mode"] == "vr")
            assert not entered["vr_home"]
            connection.settimeout(1)
            with connection.makefile("rb") as replies:
                pulse = json.loads(replies.readline())
            assert pulse["hand"] == "right" and pulse["count"] == 2
            samples["left"]["grip"] = True
            until(lambda: call("status")["control"], lambda value: value["vr_following"] == ["left"])
            samples["left"]["pos"] = [.29, 0, 0]
            samples["right"]["trigger"] = .6
            control = until(lambda: call("status")["control"],
                            lambda value: value["action"]["targets"]["left"][1] < 0
                            and value["action"]["targets"]["right"][-1] == .6)
            assert control["vr_following"] == ["left"]
            assert set(control["action"]["targets"]) == {"left", "right"}
            call("vr_options", {"auto_start_on_record": True, "home_before_stop_recording": True})
            call("record", {"on": True})
            vr_episode = call("status")["recording"]
            call("marker_draft", {"expected": dual_task, "episode": vr_episode,
                                  "draft": "too-long", "note": "字" * 100})
            tap(samples["right"], "primary")
            assert call("status")["marker_count"] == 0
            assert "99" in call("status")["error"]
            call("marker_draft", {"expected": dual_task, "episode": vr_episode,
                                  "draft": "smoke-note", "note": "字" * 99})
            tap(samples["left"], "primary")
            assert call("status")["marker_count"] == 0
            tap(samples["right"], "primary")
            assert call("status")["marker_count"] == 1
            assert call("status")["consumed_marker_draft"] == "smoke-note"
            assert not call("status")["paused"]
            connection.settimeout(1)
            with connection.makefile("rb") as replies:
                pulse = json.loads(replies.readline())
            assert pulse["hand"] == "right" and pulse["duration_ms"] == 25
            try:
                call("record", {"on": False})
            except URLError as exc:
                assert exc.code == 400 and "left" in json.load(exc)["error"]
            else:
                raise AssertionError("Homing accepted while the left grip was held")
            samples["left"]["grip"] = False
            samples["right"]["trigger"] = 0
            until(lambda: call("vr/status")["controllers"], lambda value: not value["left"]["grip"] and value["right"]["trigger"] == 0)
            call("record", {"on": False})
            until(lambda: call("status"), lambda value: not value["recording"] and value["control"]["mode"] == "vr")
            returned = call(f"records/{dual_task}/{vr_episode}")
            assert not any(row["stream"] == "camera_head" for row in returned["samples"])
            assert returned["meta"]["end_reason"] == "user"
            assert len(returned["meta"]["markers"]) == 1
            assert returned["meta"]["markers"][0]["note"] == "字" * 99
            for side in ("left", "right"):
                feedback = [row for row in returned["samples"] if row["stream"] == f"arm_joints_{side}"]
                assert feedback and max(map(abs, feedback[-1]["position"])) < .03
            original = call("export", {"task": dual_task, "ids": [vr_episode], "original": True})
            assert original["episodes"][0]["meta"]["markers"] == returned["meta"]["markers"]
            call("record", {"on": True, "source": "active"})
            exiting_record = call("status")["recording"]
            tap(samples["right"], "secondary")
            tap(samples["right"], "secondary")
            exited = until(lambda: call("status")["control"], lambda value: value["mode"] is None)
            assert not exited["vr_home"] and not exited["error"]
            assert call(f"records/{dual_task}/{exiting_record}")["meta"]["end_reason"] == "vr_home"
            with connection.makefile("rb") as replies:
                pulse = json.loads(replies.readline())
            assert pulse["hand"] == "right" and pulse["count"] == 2
            call("vr_options", {"auto_start_on_record": True, "home_before_stop_recording": False})
            samples["right"]["secondary"] = True
            auto = until(lambda: call("status"), lambda value: value["recording"])
            assert auto["control"]["mode"] == "vr" and not auto["control"]["vr_home"]
            samples["right"]["secondary"] = False
            time.sleep(.12)
            call("record", {"on": False})
            stopped = call("status")
            assert not stopped["recording"] and not stopped["control"]["vr_home"]
            assert stopped["control"]["mode"] == "vr"
            call("record", {"on": True})
            vr_episode = call("status")["recording"]
            time.sleep(.22)
            samples["right"]["tracked"] = False
            until(lambda: call("status"),
                  lambda value: value["control"]["mode"] is None and value["recording"] is None)
            vr_saved = call(f"records/{dual_task}/{vr_episode}")
            assert vr_saved["meta"]["end_reason"] == "interrupted"
            for side in ("left", "right"):
                rows = [row for row in vr_saved["samples"] if row["stream"] == f"vr_{side}"]
                assert len(rows) > 10
                assert all(b["seq"] == a["seq"] + 1 and b["t"] >= a["t"]
                           for a, b in zip(rows, rows[1:])), rows
                assert vr_saved["meta"]["stream_stats"][f"vr_{side}"]["measured_hz"] > 30

        for _ in range(60):
            if call("vr/status")["state"]=="unavailable":
                break
            time.sleep(.01)
        else:
            raise RuntimeError("Disconnect was not reported")
        assert call("vr/status")["controllers"]=={"left":None,"right":None}
        for _ in range(30):
            if call("status")["control"]["mode"] is None:
                break
            time.sleep(.02)
        else:
            raise AssertionError("VR disconnect did not end control")
        call("vr/stop",{})
        for _ in range(60):
            if call("vr/status")["state"]=="idle":
                break
            time.sleep(.01)
        call("sku", {"profile": "single"})
        call("task", {"id": task})
        previous_settings = call("capture_settings")["settings"]
        settings = json.loads(json.dumps(previous_settings))
        settings["channels"]["vr_input"]["fields"] = ["position"]
        call("set_capture_settings", {"settings": settings, "previous": previous_settings})
        call("vr/start", {})
        with headset.accept()[0] as connection, streaming(connection) as samples:
            # The readiness badges and start button use /api/status, not /api/vr/status.
            samples["left"]["tracked"] = False
            assert call("status")["vr_hand"] == "right"
            until(lambda: call("status")["vr_input"]["controllers"],
                  lambda hands: hands["right"] and hands["right"]["tracking_valid"]
                  and hands["left"] and not hands["left"]["tracking_valid"])
            call("vr_hand", {"side": "left"})
            samples["left"]["tracked"] = True
            samples["right"]["tracked"] = False
            until(lambda: call("status"), lambda state: state["vr_hand"] == "left"
                  and state["vr_input"]["controllers"]["left"]["tracking_valid"]
                  and not state["vr_input"]["controllers"]["right"]["tracking_valid"])
            time.sleep(.12)
            check_manual_start_required()
            tap(samples["left"], "secondary")
            tap(samples["left"], "secondary")
            until(lambda: call("status")["control"],
                  lambda value: value["mode"] == "vr" and not value["vr_home"])
            connection.settimeout(1)
            with connection.makefile("rb") as replies:
                pulse = json.loads(replies.readline())
                assert pulse["hand"] == "left" and pulse["gap_ms"] == 300 and pulse["count"] == 2
                samples["left"]["secondary"] = True
                single_record = until(lambda: call("status"), lambda value: value["recording"], timeout=2)
                time.sleep(.20)
                assert call("status")["recording"] == single_record["recording"]
                pulse = json.loads(replies.readline())
                assert pulse["duration_ms"] == 85
                samples["left"]["secondary"] = False
                call("marker_draft", {"expected": task, "episode": single_record["recording"],
                                      "draft": "single-note", "note": "单臂 X 键备注"})
                tap(samples["left"], "primary")
                assert call("status")["consumed_marker_draft"] == "single-note"
                assert json.loads(replies.readline())["duration_ms"] == 25
                time.sleep(.12)
                samples["left"]["secondary"] = True
                returning = until(lambda: call("status"), lambda value: value["control"]["vr_home"], timeout=2)
                assert returning["recording"] == single_record["recording"]
                until(lambda: call("status"), lambda value: not value["recording"], timeout=2)
                samples["left"]["secondary"] = False
                pulse = json.loads(replies.readline())
                assert pulse["duration_ms"] == 85
            assert call("status")["control"]["mode"] == "vr"
            single_saved = call(f"records/{task}/{single_record['recording']}")
            assert single_saved["meta"]["vr_mapping"] == {"arm": "left"}
            assert [marker["note"] for marker in single_saved["meta"]["markers"]] == ["单臂 X 键备注"]
            feedback = [row["position"] for row in single_saved["samples"] if row["stream"] == "arm_joints"]
            assert any(feedback[0]) and feedback[-1] == [0.] * 6
            time.sleep(.12)
            assert call("status")["sample"]["position"][:6] == [0.] * 6
            assert not any(row["stream"] == "vr_right" for row in single_saved["samples"])
            left_rows = [row for row in single_saved["samples"] if row["stream"] == "vr_left"]
            assert left_rows and all("position" in row and "trigger" not in row for row in left_rows)
            samples["left"]["tracked"] = False
            suspended = until(lambda: call("status"), lambda state: state["control"]["vr_suspended"])
            assert not suspended["vr_input"]["controllers"]["left"]["tracking_valid"]
            samples["left"]["grip"] = True
            samples["left"]["tracked"] = True
            time.sleep(.12)
            paused = call("status")["control"]
            assert paused["vr_suspended"] and not paused["vr_following"]
            samples["left"]["grip"] = False
            until(lambda: call("status")["control"], lambda value: not value["vr_suspended"])
            samples["left"]["grip"] = True
            until(lambda: call("status")["control"], lambda value: value["vr_following"] == ["arm"])
            samples["left"]["grip"] = False
            until(lambda: call("status")["control"], lambda value: not value["vr_following"])
            call("control_stop", {})
            until(lambda: call("status"), lambda value: value["control"]["mode"] is None)
            call("vr_options", {"auto_start_on_record": True, "home_before_stop_recording": False})
            settings["channels"]["vr_input"]["enabled"] = False
            call("set_capture_settings", {"settings": settings, "previous": call("capture_settings")["settings"]})
            call("record", {"on": True, "source": "vr"})
            auto_record = call("status")
            assert auto_record["recording"] and not auto_record["control"]["vr_home"]
            time.sleep(.12)
            call("home", {"expected": task})
            assert call("status")["control"]["vr_home"]
            returned = until(lambda: call("status"), lambda value: not value["control"]["vr_home"])
            assert returned["control"]["mode"] == "vr"
            assert not returned["control"]["vr_following"]
            assert returned["recording"] == auto_record["recording"]
            call("record", {"on": False})
            until(lambda: call("status"), lambda value: not value["recording"])
            saved = call(f"records/{task}/{auto_record['recording']}")
            assert saved["meta"]["end_reason"] == "user"
            assert not any(row["stream"].startswith("vr_") for row in saved["samples"])
            assert call("status")["control"]["mode"] == "vr"
            call("home", {"expected": task})
            assert call("status")["control"]["vr_home"]
            returned = until(lambda: call("status"), lambda value: not value["control"]["vr_home"])
            assert returned["control"]["mode"] == "vr" and not returned["recording"]
            samples["left"]["grip"] = True
            until(lambda: call("status")["control"], lambda value: value["vr_following"] == ["arm"])
            samples["left"]["grip"] = False
            call("vr/stop", {})
            until(lambda: call("status"),
                  lambda value: value["control"]["mode"] is None and value["vr_disconnect_error"])
        until(lambda: call("vr/status"), lambda value: value["state"] == "idle")
        call("vr/start", {})
        assert call("status")["vr_disconnect_error"]
        with headset.accept()[0] as connection, streaming(connection):
            recovered = until(lambda: call("status"), lambda value: not value["vr_disconnect_error"])
            assert recovered["control"]["mode"] is None and not recovered["control"]["error"]
            call("vr/stop", {})
        assert (work/"forward-removed").exists()
        print("PASS: demo capture/playback, SKU guards, dual recording, leader sessions, single/dual PICO, gestures, haptics, source-rate input, tracking loss, disconnect and cleanup")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
