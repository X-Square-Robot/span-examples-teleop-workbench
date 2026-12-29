import { LANGUAGE_CHANGE, t, errorText } from "./i18n.js";

const panel = document.querySelector("#vrPreview");
const status = document.querySelector("#vrPreviewStatus");
const data = document.querySelector("#vrPreviewData");
const start = document.querySelector("#vrPreviewStart");
const stop = document.querySelector("#vrPreviewStop");
let pending = false;
let timer;
let snapshot = null;
let failure = null;

function showStatus() {
  const states = {
    idle: "未连接", connecting: "正在连接", receiving: "收到输入",
    unavailable: "设备不可用", stopping: "正在关闭", stale: "数据超时",
  };
  const error = failure || snapshot?.error;
  status.textContent = error ? errorText(error) : t(states[snapshot?.state ?? "idle"]);
  data.textContent = Object.entries(snapshot?.controllers ?? {}).map(([side, value]) => {
    const label = t(side === "left" ? "左手柄" : "右手柄");
    if (!value) return `${label}: —`;
    const coordinates = value.position.map(number => number.toFixed(3)).join(", ");
    const rotation = value.rotation_xyzw.map(number => number.toFixed(3)).join(", ");
    const tracking = value.tracking_valid ? "6DoF" : t("跟踪未确认");
    return `${label}: ${tracking} · ${value.input_hz} Hz · ${value.age_ms} ms
  ${t("位置")} (XYZ): ${coordinates}
  ${t("旋转")} (XYZW): ${rotation}
  ${t("扳机")}: ${value.trigger.toFixed(2)}`;
  }).join("\n");
}

function update(snapshotValue) {
  snapshot = snapshotValue;
  failure = null;
  start.disabled = snapshot.state !== "idle";
  stop.disabled = ["idle", "stopping"].includes(snapshot.state);
  showStatus();
}

async function refresh() {
  if (pending || panel.hidden || document.querySelector("#shell").hidden) return;
  pending = true;
  try {
    const response = await fetch("/api/vr/status", {cache: "no-store"});
    if (!response.ok) throw new Error("无法读取 VR 状态。");
    update(await response.json());
  } catch (error) {
    failure = error.message;
    showStatus();
  } finally {
    pending = false;
  }
}

async function command(action) {
  if (pending) return;
  pending = true;
  start.disabled = stop.disabled = true;
  try {
    const info = await fetch("/api/info", {cache: "no-store"});
    if (!info.ok) throw new Error("无法打开工作台会话。");
    const {key} = await info.json();
    const response = await fetch(`/api/vr/${action}`, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Workbench-Key": key},
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "VR 请求失败。");
    update(result);
  } catch (error) {
    failure = error.message;
    showStatus();
    start.disabled = stop.disabled = false;
  } finally {
    pending = false;
  }
}

function scheduleRefresh() {
  clearInterval(timer);
  refresh();
  timer = setInterval(refresh, panel.open ? 250 : 1000);
}
panel.addEventListener("toggle", scheduleRefresh);
start.addEventListener("click", () => command("start"));
stop.addEventListener("click", () => command("stop"));
document.addEventListener(LANGUAGE_CHANGE, showStatus);
showStatus();
scheduleRefresh();
