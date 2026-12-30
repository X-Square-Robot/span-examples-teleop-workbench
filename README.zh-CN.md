# SPAN VR 遥操数采工作台

[English](README.md) | **简体中文**

SPAN 的单机 Web 工作台。当前版本支持单臂和双执行臂的 PICO VR 遥操，以及离线演示、录制、回放和 LeRobot v3.0 导出。运行无需 ROS 2。

从[工作台发布页][workbench-releases]选择版本，在[工作台仓库][workbench]根目录运行下方命令。首次安装需要网络，按终端提示确认系统授权。

**部署语言** 首次在交互式终端运行 `--hardware`、`--configure` 或 `--export` 时，脚本会提示选择语言。按回车使用终端语言，无法识别时默认英文。三条命令共用这次选择，后续运行不再询问。

**工作台语言** 保存部署语言后，打开或刷新工作台即可生效。之后通过右上角手动切换的语言仅在当前浏览器中保留，直到再次保存部署语言。两者都未设置时，跟随浏览器语言，不支持的语言默认显示英文。

## 1. 接入真机和 PICO

| 平台 | 真机部署 |
| --- | --- |
| Ubuntu 24.04 x86_64 / aarch64 | 使用 Linux x86_64 或 aarch64 的 `cp312` wheel |
| Apple Silicon macOS | 使用 macOS arm64 的 `cp312` wheel |
| Windows x64 | 等待 Windows SDK 和设备后端接入 |

### 1.1 安装工作台依赖并自检

按工作台发版说明确认配套版本，从 [SPAN SDK 发布页][sdk-releases]下载与本机平台和 CPU 架构匹配的 `cp312` wheel，将同名 `.whl.sha256` 文件放在同一目录。打开终端并进入工作台仓库，macOS 请从桌面打开「终端」。

```bash
./setup-workbench.sh --hardware --wheel "/实际路径/SDK文件.whl"
```

脚本会校验并安装 SDK wheel，同时安装系统运行库、ADB 和离线 VR 依赖，并执行 SDK 和离线逆解自检。

### 1.2 接线并配置设备

部署电脑连接板上的 **PC USB（图中 ①）**。双臂默认左臂接 **CAN2（⑤）**，右臂接 **CAN3（③）**。单臂默认接 **CAN3（③）**。PICO 头显通过 USB 数据线接部署电脑。

<img src="docs/wiring.png" alt="SPAN 板卡接线图" width="640">

Ubuntu 先确认 `ip -details link show type can` 能列出已配置的 SocketCAN 接口。macOS 双臂分别使用 CAN1/CAN2 和 CAN3/CAN4 两组控制器。

SDK 自检通过后，运行设备配置向导。

```bash
./setup-workbench.sh --configure
```

语言偏好保存在 `.local/setup-language`。运行 `./setup-workbench.sh --configure --lang zh` 可切换并保存为中文，改用 `en` 则切换为英文。搭配 `--hardware` 或 `--export` 使用时，`--lang` 仅对本次生效。

选择单臂或双臂，再按实际接线确认 CAN 和相机。模板默认不绑定相机，首次检测到腕部相机时请按编号选择对应设备或明确跳过。向导在 Ubuntu 上列出系统识别的 CAN 接口和可取图的相机，在 macOS 上列出板载 CAN 逻辑通道和相机 Unique ID。确认后将设置保存到 `.local/arms-local-linux.json` 或 `.local/arms-local-mac.json`，已有配置在同一目录备份为 `.json.bak`。配置和备份均由 Git 忽略。

**单臂和双臂的真机配置分别保存。** 如果要在双臂套组上使用单臂模式，请再运行一次 `./setup-workbench.sh --configure`，选择「单臂」，并按实际接线配置要使用的执行臂 CAN 和腕部相机。保存后重启工作台，再切换到单臂连接真机。

双臂配置完左右腕相机后，选择头部相机的 **RGB 视频口**。向导优先选中仍在线的已配置相机，否则尝试匹配唯一的 Orbbec RGB 相机。确认默认项正确后按回车。没有默认项时，请按编号选择。

Ubuntu 优先按 USB 端口路径（`/dev/v4l/by-path/`）绑定相机。首次配置请核对左右腕相机对应的端口，拔插后尽量接回原端口。

**更换 USB 端口后**，若 Ubuntu 的相机路径或 macOS 的相机 Unique ID 发生变化，请为每个受影响的 SKU 分别运行 `./setup-workbench.sh --configure`，重新选择相机，保存后重启工作台。

### 1.3 准备 PICO 头显

从 [SPAN VR Input 发布页][pico-releases]下载工作台发版说明指定的 APK。用 USB 连接头显，并在头显上允许 USB 调试。

运行 `adb devices -l`，确认头显状态为 `device`，再用下载文件的实际路径安装。

```bash
adb devices -l
adb install -r "/实际路径/xxx.apk"
```

安装成功后，在头显中打开 SPAN VR Input 并保持应用在前台。

### 1.4 启动并连接真机

| 平台 | 日常启动 |
| --- | --- |
| Ubuntu | `./start-workbench-linux.sh` |
| macOS | 从 Mac 桌面的「终端」运行 `./start-workbench-mac.sh`，按系统提示授予相机访问权限 |

启动脚本依次查找 `.local/` 下的本机配置、仓库根目录的旧版配置和 `config/` 下的平台模板。

进入工作台，选择 SKU 并核对接线及机械臂周边空间。连接「真实设备」会使能电机。确认关节反馈和相机画面后，点击「连接 PICO」。

连接多台头显时，可在启动命令末尾加 `--vr-adb-serial <序列号>`。如需单独检查手柄输入，在同一 Python 环境中执行 `python -m backend.devices.pico --frames 10`。

### 1.5 按需启用 LeRobot v3.0 导出

需要导出时，在工作台仓库根目录执行：

```bash
./setup-workbench.sh --export
```

脚本会安装 FFmpeg，并在独立的 Python 环境中安装 LeRobot。首次下载可能耗时较长。安装完成后，在「本地数据」中选择已保存的 Episode，再点击「导出 LeRobot v3.0」。默认导出帧率为 20 FPS，可在 1–30 FPS 之间调整。产物保存在任务目录的 `exports/` 下。

**VR 手柄数据**　`observation.vr.*` 保存手柄在 VR 坐标系中的位置 `position`（米）、姿态 `rotation_xyzw`、扳机 `trigger`、按键 `primary`（左 X / 右 A）、`secondary`（左 Y / 右 B）和追踪状态 `tracking_valid`。侧握键沿用 `observation.grip`（1 按下，0 松开）。机械臂目标仍保存在 `action` 中，维度不变。

单臂使用所选手柄，双臂按先左后右排列，仅导出两侧均完整录制的字段。已有录包可重新导出。短按可能落在两个导出帧之间，核对完整按键记录请查看原始 `samples.jsonl`。

**训练注意事项**　录制结束前自动回正时，导出保留回正画面和实测状态，尾部动作沿用最后一条笛卡尔指令占位。若 `span_episodes.json` 中的 `action_padding_start_frame` 不为 `null`，训练时请排除该帧及之后的动作标签。帧号从 0 开始，每条录制单独计数。

## SDK 与设备配置

按对应工作台版本的 Release 说明选择 SPAN SDK。机械臂与夹爪参数由 SDK 提供，CAN 和相机按实际接线在设备配置向导中设置。

## 遥操与录制

1. **选择任务和采集内容**。双臂首次录制默认勾选左腕、头部和右腕相机。真机未接头部相机时，在「设置 → 采集内容」取消勾选「头部相机」并保存。手柄数据按实收频率保存。
2. **开始遥操**。按住 Grip 让机械臂跟随，松开后保持原位。扳机独立控制夹爪。完整键位见工作台「帮助」。
3. **录制与打点**。在「设置 → 录制设置」开启「开始录制时自动开启遥操」，即可从当前姿态直接开录。关闭时需先开始遥操。录制中可点击「打点」，也可用手柄单击打点，单臂按所选手柄的 A／X，双臂按右手 A。
4. **结束与回放**。开启「结束录制前自动回正」时，先松开所有侧键再结束录制。工作台会录下回正过程，保存后保持遥操。关闭时直接保存。录完后，在「本地数据」回放或导出原始录制。

[workbench]: https://github.com/X-Square-Robot/span-examples-teleop-workbench
[workbench-releases]: https://github.com/X-Square-Robot/span-examples-teleop-workbench/releases
[pico-releases]: https://github.com/X-Square-Robot/span-examples-pico-input/releases
[sdk-releases]: https://github.com/X-Square-Robot/span-sdk/releases
