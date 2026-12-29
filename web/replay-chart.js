import {armLabel, t} from "./i18n.js";

const colors = ["#5243ad", "#087a6a", "#ad4e20", "#246aa0", "#963c74", "#766315"];
const joints = ["J1", "J2", "J3", "J4", "J5", "J6"];
const fields = {
  position: ["位置", "rad"],
  velocity: ["速度", "rad/s"],
  torque: ["力矩", "N·m"],
};
const inset = {left: 54, right: 18, top: 12, bottom: 24};
const values = value => Array.isArray(value) ? value : [value];

function chartChoices(playback, samples) {
  const choices = [];
  function add(id, name, rows, read, labels) {
    if (rows.some(row => Number.isFinite(row.t) && values(read(row)).some(Number.isFinite))) {
      choices.push({id, name, rows, read, labels});
    }
  }
  const addFeedback = (stream, rows, read, arm) => {
    const isJoint = stream === "arm_joints";
    const name = isJoint ? "六轴关节" : "夹爪";
    for (const [key, [field, unit]] of Object.entries(fields)) {
      add(`${arm ?? "primary"}:${stream}:${key}`,
        () => [arm && armLabel(arm), t(name), t(field) + ` (${unit})`].filter(Boolean).join(" · "),
        rows, row => read(row, key), isJoint ? joints : [name]);
    }
  };
  for (const stream of ["arm_joints", "gripper"]) {
    if (playback.split) {
      for (const arm of ['left','right']) addFeedback(stream, playback.streams[stream + '_' + arm], (row, key) => row[key], arm);
      continue;
    }
    addFeedback(stream, playback.streams[stream], (row, key) => row[key]);
    for (const arm of (playback.meta.execution_arms ?? []).slice(1)) {
      addFeedback(stream, playback.sessions, (row, key) => row.arms?.[arm]?.feedback?.[stream]?.[key], arm);
    }
  }
  for (const [stream, label] of [["vr_left", "左手柄"], ["vr_right", "右手柄"]]) {
    const rows = samples.filter(row => row.stream === stream);
    add(stream + ":position", () => `${t(label)} · ${t("位置")} (m)`, rows,
      row => row.tracking_valid === false ? null : row.position, ["X", "Y", "Z"]);
    add(stream + ":tracking", () => `${t(label)} · ${t("追踪状态")}`, rows,
      row => typeof row.tracking_valid === "boolean" ? Number(row.tracking_valid) : null, ["追踪状态"]);
    add(stream + ":grip", () => `${t(label)} · Grip`, rows,
      row => typeof row.grip === "boolean" ? Number(row.grip) : null, ["Grip"]);
    add(stream + ":trigger", () => `${t(label)} · ${t("扳机")}`, rows,
      row => row.tracking_valid === false ? null : row.trigger, ["扳机"]);
  }
  return choices;
}

export function createReplayChart(playback, samples, onSeek, timeLabel) {
  const select = document.getElementById("playChartField");
  const plot = document.getElementById("playChartPlot");
  const canvas = document.getElementById("playChart");
  const cursor = document.getElementById("playChartCursor");
  const legend = document.getElementById("playChartLegend");
  const empty = document.getElementById("playChartEmpty");
  const choices = chartChoices(playback, samples);
  const duration = Math.max(0, playback.meta.duration || 0);
  const ctx = canvas.getContext("2d");
  let points = [], lines = [], time = 0;
  let low = 0, high = 1;

  function labels() {
    const selected = select.value;
    select.replaceChildren(...choices.map(choice => new Option(choice.name(), choice.id)));
    if (choices.some(choice => choice.id === selected)) select.value = selected;
  }

  function selectSeries() {
    const choice = choices.find(item => item.id === select.value);
    legend.replaceChildren();
    if (!choice) return;
    points = choice.rows.filter(row => Number.isFinite(row.t))
      .map(row => ({t:row.t, values:values(choice.read(row))}))
      .sort((a, b) => a.t - b.t);
    low = Infinity;
    high = -Infinity;
    for (const point of points) {
      for (const value of point.values) {
        if (!Number.isFinite(value)) continue;
        low = Math.min(low, value);
        high = Math.max(high, value);
      }
    }
    if (low === high) {
      const padding = Math.max(.01, Math.abs(low) * .05);
      low -= padding;
      high += padding;
    }
    lines = choice.labels.map((label, index) => {
      const item = document.createElement("span");
      item.style.setProperty("--series-color", colors[index]);
      legend.append(item);
      return {label, item, index};
    });
    draw();
    update(time);
  }

  function draw() {
    if (!ctx || !lines.length || !plot.clientWidth) return;
    const width = plot.clientWidth;
    const height = plot.clientHeight;
    const scale = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    const w = Math.max(1, width - inset.left - inset.right);
    const h = Math.max(1, height - inset.top - inset.bottom);
    ctx.font = "11px system-ui, sans-serif";
    ctx.fillStyle = "#65616e";
    ctx.textAlign = "right";
    for (const fraction of [0, .5, 1]) {
      const y = inset.top + h * fraction;
      ctx.strokeStyle = "#dddbe6";
      ctx.beginPath();
      ctx.moveTo(inset.left, y);
      ctx.lineTo(inset.left + w, y);
      ctx.stroke();
      ctx.fillText((high - (high - low) * fraction).toPrecision(3), inset.left - 5, y + 4);
    }
    for (const [fraction, align] of [[0, "left"], [.5, "center"], [1, "right"]]) {
      ctx.textAlign = align;
      ctx.fillText(timeLabel(duration * fraction), inset.left + w * fraction, height - 5);
    }
    for (const {index} of lines) {
      let continuous = false;
      ctx.strokeStyle = colors[index];
      ctx.fillStyle = colors[index];
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      for (const point of points) {
        const value = point.values[index];
        if (!Number.isFinite(value)) {
          continuous = false;
          continue;
        }
        const x = inset.left + (duration ? point.t / duration : 0) * w;
        const y = inset.top + (high - value) / (high - low) * h;
        if (continuous) ctx.lineTo(x, y);
        else {
          ctx.moveTo(x, y);
          ctx.fillRect(x - 1, y - 1, 2, 2);
        }
        continuous = true;
      }
      ctx.stroke();
    }
  }

  function update(at) {
    time = at;
    if (!points.length) return;
    let first = 0, last = points.length;
    while (first < last) {
      const mid = (first + last) >>> 1;
      if (points[mid].t <= at) first = mid + 1;
      else last = mid;
    }
    const current = points[first - 1]?.values ?? [];
    for (const {label, item, index} of lines) {
      const value = current[index];
      const caption = `${t(label)} ${Number.isFinite(value) ? Number(value.toFixed(3)) : "—"}`;
      if (item.textContent !== caption) item.textContent = caption;
    }
    const width = Math.max(0, plot.clientWidth - inset.left - inset.right);
    cursor.style.left = `${inset.left + (duration ? Math.min(1, Math.max(0, at / duration)) : 0) * width}px`;
  }

  const available = Boolean(ctx && choices.length);
  select.hidden = plot.hidden = !available;
  empty.hidden = available;
  select.onchange = selectSeries;
  canvas.onclick = event => {
    const bounds = canvas.getBoundingClientRect();
    const ratio = (event.clientX - bounds.left - inset.left) / Math.max(1, bounds.width - inset.left - inset.right);
    onSeek(duration * Math.max(0, Math.min(1, ratio)));
  };
  let resize;
  if (available) {
    labels();
    selectSeries();
    resize = new ResizeObserver(() => { draw(); update(time); });
    resize.observe(plot);
  }
  return {
    update,
    translate() { if (available) { labels(); update(time); } },
    close() { resize?.disconnect(); select.onchange = null; canvas.onclick = null; },
  };
}
