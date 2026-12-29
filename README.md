# SPAN VR Teleoperation and Data Capture Workbench

**English** | [简体中文](README.zh-CN.md)

Control one or two SPAN arms with PICO controllers from a local web browser. The workbench supports offline demos, recording, playback, and LeRobot v3.0 export. It runs on a single computer without ROS 2.

Choose a version from [workbench releases][workbench-releases], then run the commands below from the [workbench repository][workbench] root. The first installation requires internet access. Approve system permission requests when prompted.

**Setup language** The first interactive run of `--hardware`, `--configure`, or `--export` asks you to choose a language. Press Enter to use the terminal language, with English as the fallback. All three commands reuse your choice.

**Workbench language** When you save a setup language, the workbench uses it the next time you open or refresh the page. The language switch in the top right overrides it for this browser until you save a setup language again. With neither preference set, the workbench uses the browser language and falls back to English.

## 1. Connect the robot and PICO headset

| Platform | Hardware support |
| --- | --- |
| Ubuntu 24.04 x86_64 / aarch64 | Linux `cp312` wheel for x86_64 or aarch64 |
| macOS on Apple Silicon | macOS arm64 `cp312` wheel |
| Windows x64 | Hardware support is pending Windows SDK and device integration |

### 1.1 Install dependencies and check the SDK

Check the workbench release notes for the required SDK version, then open [SPAN SDK releases][sdk-releases]. Download the `cp312` wheel for your operating system and CPU architecture. Place the matching `.whl.sha256` file beside it. On macOS, open Terminal from the desktop. Replace the example path with the path to the downloaded wheel.

```bash
./setup-workbench.sh --hardware --wheel "/path/to/span_sdk-xxx.whl"
```

The installer verifies the checksum, installs the SDK, native libraries, ADB, and offline VR dependencies, then checks the SDK and offline inverse kinematics.

### 1.2 Wire and configure the devices

Connect the computer to **PC USB (①)** on the board. For two arms, the defaults are **CAN2 (⑤) for the left arm** and **CAN3 (③) for the right arm**. A single arm defaults to **CAN3 (③)**. Connect the PICO headset to the computer with a USB data cable.

<img src="docs/wiring.png" alt="SPAN controller board wiring diagram" width="640">

On Ubuntu, verify that `ip -details link show type can` lists the configured SocketCAN interfaces. On macOS, connect one arm to the CAN1/CAN2 group and the other to the CAN3/CAN4 group.

After the SDK check passes, start the device wizard.

```bash
./setup-workbench.sh --configure
```

To change the language saved in `.local/setup-language`, run `./setup-workbench.sh --configure --lang en` for English or replace `en` with `zh` for Simplified Chinese. With `--hardware` or `--export`, `--lang` applies only to that run.

Choose single or dual arm and match each CAN interface and camera to the physical wiring. Camera bindings are initially empty. Select each connected wrist camera by number or explicitly skip it. Ubuntu lists detected CAN interfaces and video capture devices. macOS lists logical CAN channels and camera unique IDs. After confirmation, the wizard saves your settings to `.local/arms-local-linux.json` or `.local/arms-local-mac.json` and backs up any previous configuration as `.json.bak`. Git ignores both files.

**Single-arm and dual-arm modes have separate settings.** To use one arm of a dual-arm kit, run `./setup-workbench.sh --configure` again. Select **Single arm** and configure that arm's CAN interface and wrist camera. Save, restart the workbench, and switch to single-arm mode before connecting.

For dual-arm operation, select the head camera's **RGB video input** after configuring both wrist cameras. The wizard prefers the saved camera if connected, then tries to identify a single Orbbec RGB camera. Check the default before pressing Enter. If there is no default, enter the camera number.

Ubuntu prefers USB port paths under `/dev/v4l/by-path/`. Verify the left and right wrist camera ports during initial setup and reconnect each camera to the same port.

**After changing USB ports**, check for changes to Ubuntu device paths or macOS camera IDs. If they changed, rerun `./setup-workbench.sh --configure` for each affected mode, select the cameras again, save, and restart the workbench.

### 1.3 Prepare the PICO headset

Download the matching APK from [SPAN VR Input releases][pico-releases]. Connect the headset via USB and allow USB debugging in the headset.

Check that the headset appears as `device` before installing the APK. Replace the example path with the downloaded file's path.

```bash
adb devices -l
adb install -r "/path/to/xxx.apk"
```

Open SPAN VR Input in the headset and keep it in the foreground.

### 1.4 Start the workbench and connect

| Platform | Start command |
| --- | --- |
| Ubuntu | `./start-workbench-linux.sh` |
| macOS | Run `./start-workbench-mac.sh` in Terminal on the Mac desktop. Grant camera access when prompted. |

The launcher looks for a local configuration in `.local/`, then a legacy configuration in the repository root, then a platform template in `config/`.

**Connecting to a physical device enables the motors.** Select the correct arm configuration, check the wiring, and clear the space around the robot before selecting **Physical device**. Verify joint feedback and camera images, then select **Connect PICO**.

With multiple headsets connected, append `--vr-adb-serial <serial>` to the start command. To check controller input separately, run `python -m backend.devices.pico --frames 10` in the same Python environment.

### 1.5 Enable LeRobot v3.0 export (optional)

Run the following command from the repository root when you need to export a dataset.

```bash
./setup-workbench.sh --export
```

The script installs FFmpeg and sets up LeRobot in a separate Python environment. The first download may take some time. In **Local data**, select saved episodes and choose **Export LeRobot v3.0**. The default is 20 FPS, adjustable from 1 to 30 FPS. Datasets are saved under `exports/` in the task directory.

**VR controller data** — `observation.vr.*` stores controller `position` (metres) and `rotation_xyzw` in VR tracking space, `trigger`, `primary` (left X / right A), `secondary` (left Y / right B), and `tracking_valid`. Grip keeps its existing key, `observation.grip` (1 pressed, 0 released). Robot targets remain in `action` with the same dimensions.

Single-arm exports use the selected controller. Dual-arm exports list the left hand first and include only fields recorded in full for both hands. You can re-export existing recordings. Short presses can fall between export frames. Check the original `samples.jsonl` for the full button history.

**Training note** — When the SDK returns the arms home before recording stops, the export keeps video and measured states but repeats the last Cartesian command as padding. If `action_padding_start_frame` in `span_episodes.json` is non-null, exclude action labels from that zero-based frame index through the end of the episode.

## SDK and device configuration

Use the SPAN SDK version listed in the workbench release notes. The SDK provides arm and gripper parameters. Use the device wizard to match CAN interfaces and cameras to your wiring.

## Teleoperation and recording

1. **Choose a task and capture settings.** Dual-arm recording initially selects both wrist cameras and the head camera. If the head camera is absent, clear **Head camera** under **Settings → Capture content** and save. Controller inputs are recorded at their incoming rate.
2. **Start teleoperation.** Hold Grip to follow the controller and release it to hold position. The trigger controls the gripper independently. See **Help** for all controls.
3. **Record and mark.** Enable **Start teleoperation when recording begins** under **Settings → Recording settings** to start recording from the current pose. Otherwise, enter teleoperation first. To mark a moment, select **Mark** or press A on the right controller or X on the left in single-arm mode, depending on the selected hand. In dual-arm mode, press A on the right controller.
4. **Stop and replay.** With **Return home before saving** enabled, release all Grip buttons before stopping. The workbench records the return motion and keeps teleoperation active after saving. With the option disabled, it saves immediately. Open **Local data** to replay or export the original recordings.

[workbench]: https://github.com/X-Square-Robot/span-examples-teleop-workbench
[workbench-releases]: https://github.com/X-Square-Robot/span-examples-teleop-workbench/releases
[pico-releases]: https://github.com/X-Square-Robot/span-examples-pico-input/releases
[sdk-releases]: https://github.com/X-Square-Robot/span_sdk/releases
