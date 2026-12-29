import {createReplayChart} from "./replay-chart.js";
import {LANGUAGE_CHANGE, t as tr, locale, setLanguage, errorText, exportErrorText, skuLabel, controlLabel, armLabel, cameraLabel} from './i18n.js';
import {createScene} from './scene.js';
import {setupViews} from './views.js';
import {setupWorkspaceDivider} from './workspace-divider.js';
const $=id=>document.getElementById(id);
const ui={info:null,tasks:[],state:{},records:[],viewTask:undefined,
          liveSerial:-1,busy:false,connected:false,version:0,play:null};
const setText=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};
const refreshDivider = setupWorkspaceDivider();
const text=(tag,value,cls)=>{const el=document.createElement(tag);el.textContent=value;if(cls)el.className=cls;return el;};
let toastContent;
function toast(source, values) {
  toastContent = () => values ? tr(source, values) : errorText(source);
  setText('toast', toastContent());
  $('toast').hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { $('toast').hidden = true; }, 3400);
}
async function api(path,data){
  const opts=data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Workbench-Key':ui.info.key},body:JSON.stringify(data)};
  if ((path === 'info' || path === 'status' || path === 'preview') && AbortSignal.timeout) opts.signal = AbortSignal.timeout(5000);
  const r=await fetch('/api/'+path,{...opts,cache:'no-store'});
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    const error = new Error(body.error || '操作失败，请检查本地服务。');
    throw error;
  }
  return r.json();
}
function clock(seconds){seconds=Math.max(0,seconds||0);const n=Math.floor(seconds);return [Math.floor(n/60),n%60].map(x=>String(x).padStart(2,'0')).join(':')+'.'+Math.floor(seconds*10)%10;}
function date(s, dateOnly=false){
  if (!s) return '—';
  const time = new Date(s);
  return dateOnly ? time.toLocaleDateString(locale()) : time.toLocaleString(locale(), {hour12:false});
}
function updateJointReadout(state, connected = ui.connected) {
  const root = $('joints');
  const dual = state.sku === 'dual';
  const roles = dual ? ['left', 'right'] : [''];
  if (root.children.length !== roles.length) {
    root.replaceChildren(...roles.map(role => {
      const row = text('div', '', 'jointReadoutRow');
      if (role) row.append(text('strong', '', 'jointReadoutArm'));
      const labels = ['J1', 'J2', 'J3', 'J4', 'J5', 'J6'];
      if (!role) labels.push(tr('夹爪'));
      for (const label of labels) {
        const cell = text('div', '', 'joint');
        cell.append(text('small', label), text('span', '—'));
        row.append(cell);
      }
      return row;
    }));
  }
  roles.forEach((role, index) => {
    const row = root.children[index];
    const values = connected ? (role ? state.arms?.[role]?.position : state.sample?.position) : null;
    if (role) row.firstChild.textContent = armLabel(role);
    else row.lastElementChild.firstChild.textContent = tr('夹爪');
    row.querySelectorAll('.joint').forEach((cell, axis) => {
      const value = Number.isFinite(values?.[axis]) ? (values[axis] * 180 / Math.PI).toFixed(1) + '°' : '—';
      if (cell.lastChild.textContent !== value) cell.lastChild.textContent = value;
    });
  });
}
function makeRenderer(canvas){
  let render, latest;
  const message=text('div',tr('正在加载机械臂模型…'),'modelMessage');
  message.dataset.caption='正在加载机械臂模型…';
  message.setAttribute('role','status');
  canvas.after(message);
  createScene(canvas).then(draw=>{
    render=draw;message.remove();
    new ResizeObserver(() => { if (latest) render(...latest); }).observe(canvas);
    if(latest)render(...latest);
  }).catch((error)=>{
    console.error('Failed to display the arm model:', error);
    message.dataset.caption='机械臂模型未能显示，请检查模型文件和浏览器的 3D 支持。';
    message.textContent=tr(message.dataset.caption);
  });
  return (q, grip, rightPosition) => {
    latest = [q, grip, rightPosition];
    if (render) render(...latest);
  };
}
let renderArm=makeRenderer($('arm')), renderPlayback=null;
const views = setupViews(() => {
  controls();
  if (views.showPose) requestAnimationFrame(() => drawWorkbenchPose());
}, makeRenderer);
let cameraRequest = null;
let cameraMode;
let cameraLoadError = false;
let lastFrameAt = 0;
let requestStartedAt = 0;
// The workbench normally refreshes preview frames every 100 ms.
const frameTimeoutMs = 5000;
let hasPose = false;
let connectionFailed = false;

const wristFrames = Array.from($('wristPair').querySelectorAll('[data-wrist]'), tile => ({
  tile, side: tile.dataset.wrist, serial: -1, pending: null,
}));
let wristDeviceMode;

function updateWristFrames(state, paired) {
  $('wristPair').hidden = !paired;
  $('cameraBox').classList.toggle('pairedCamera', paired);
  for (const frame of wristFrames) {
    const status = frame.tile.querySelector('.cameraStatus');
    const available = paired && views.showCamera && ui.connected && state.cameras?.includes(frame.side);
    if (!available || wristDeviceMode !== state.mode) {
      frame.pending = null;
      frame.serial = -1;
      const image = frame.tile.querySelector('img');
      image.hidden = true;
      image.removeAttribute('src');
    }
    if (!available) {
      status.hidden = false;
      status.textContent = tr(ui.connected && paired && state.mode === 'hardware' ?
        '相机不可用' : '等待相机画面');
      continue;
    }
    if (frame.pending && performance.now() - frame.pending.started > frameTimeoutMs) {
      frame.pending = null;
    }
    if (frame.pending || frame.serial === state.serial) continue;

    const image = new Image();
    const request = {started: performance.now()};
    const serial = state.serial;
    frame.pending = request;
    image.onload = () => {
      if (frame.pending !== request) return;
      frame.pending = null;
      frame.serial = serial;
      frame.tile.querySelector('img').replaceWith(image);
      status.hidden = true;
    };
    image.onerror = () => {
      if (frame.pending !== request) return;
      frame.pending = null;
      frame.tile.querySelector('img').hidden = true;
      status.hidden = false;
      status.textContent = tr('画面加载失败，正在重试');
    };
    image.alt = cameraLabel(frame.side);
    image.src = `/api/camera/${frame.side}?v=${serial}`;
  }
  wristDeviceMode = state.mode;
}

function updateFeedback(s) {
  const device = $('device');
  const connection = ui.connected ? (s.sample ? 'ready' : 'waiting') : (connectionFailed ? 'offline' : 'connecting');
  const label = {waiting:'等待设备反馈', offline:'服务离线', connecting:'正在连接'}[connection];
  device.dataset.connection = connection;
  setText('deviceName', tr(s.mode === 'demo' ? '演示设备' : s.mode === 'hardware' ? '真实设备' : '设备'));
  $('deviceConnection').hidden = !label;
  setText('deviceConnection', label ? tr(label) : '');
  let poseLabel = hasPose ? '上次反馈姿态' : '等待姿态反馈';
  if (connection === 'ready') poseLabel = s.mode === 'hardware' ? '实时关节反馈' : '演示姿态';
  setText('viewTag', tr(poseLabel));

  const paired = s.sku === 'dual';
  updateWristFrames(s, paired);
  const available = !paired && ui.connected && s.camera_ready && !s.camera_error && views.showCamera;
  if (!available || s.mode !== cameraMode) {
    cameraRequest = null;
    cameraMode = s.mode;
    cameraLoadError = false;
    ui.liveSerial = -1;
  }
  const now = performance.now();
  if (cameraRequest && now - requestStartedAt > frameTimeoutMs) {
    const expired = cameraRequest;
    cameraRequest = null;
    expired.removeAttribute('src');
    cameraLoadError = true;
  }
  const live = $('liveImg');
  const stale = ui.liveSerial >= 0 && now - lastFrameAt > frameTimeoutMs;
  live.setAttribute('aria-label', tr('腕部相机画面'));
  const reason = !ui.connected && connectionFailed ? '工作台已断开' : s.camera_error ? '相机不可用' :
    stale ? '画面未更新' : ui.liveSerial < 0 ? (cameraLoadError ? '画面加载失败，正在重试' : '等待相机画面') : '';
  live.hidden = Boolean(reason);
  $('cameraStatus').hidden = !reason;
  $('cameraStatus').title = errorText(s.camera_error || '');
  setText('cameraStatus', reason ? tr(reason) : '');
  $('camLabel').hidden = Boolean(reason);
  setText('camLabel', tr(s.mode === 'hardware' ? '实时画面' : '模拟画面'));
  if (!available || cameraRequest || ui.liveSerial === s.serial) return;

  const serial = s.serial;
  const next = new Image();
  requestStartedAt = now;
  cameraRequest = next;
  next.onload = () => {
    if (cameraRequest !== next) return;
    cameraRequest = null;
    cameraLoadError = false;
    ui.liveSerial = serial;
    lastFrameAt = performance.now();
    if (live.width !== next.naturalWidth || live.height !== next.naturalHeight) {
      live.width = next.naturalWidth;
      live.height = next.naturalHeight;
    }
    live.getContext('2d').drawImage(next, 0, 0);
    live.hidden = false;
    $('cameraStatus').hidden = true;
    $('camLabel').hidden = false;
  };
  next.onerror = () => {
    if (cameraRequest !== next) return;
    cameraRequest = null;
    cameraLoadError = true;
    if (ui.liveSerial >= 0 && performance.now() - lastFrameAt <= frameTimeoutMs) return;
    live.hidden = true;
    $('camLabel').hidden = true;
    setText('cameraStatus', tr('画面加载失败，正在重试'));
    $('cameraStatus').hidden = false;
  };
  next.src = '/api/frame?v=' + serial;
}

function drawPose(draw,q){if(q)draw(q.slice(0,6),q[6]);}
function drawWorkbenchPose(state = latestPreview || ui.state) {
  const {sku, sample, arms} = state;
  const position = sample?.position;
  if (!position) return;
  const rightPosition = sku === 'dual' ? arms?.right?.position : null;
  renderArm(position.slice(0, 6), position[6], rightPosition);
}
async function loadLibrary(){
  const version=++ui.version, id=ui.state.task;
  let tasks=await api('tasks'), records=[];
  if(tasks.find(t=>t.id===id)?.available){
    try{records=await api('records/'+id);}
    catch(e){
      tasks=await api('tasks');
      if(tasks.find(t=>t.id===id)?.available)throw e;
    }
  }
  if(version!==ui.version || id!==ui.state.task)return;
  ui.tasks=tasks;ui.records=records;ui.viewTask=id;
  listTasks();listRecords();controls();
}
function renderTaskInfo(task) {
  const panel = $('taskInfoScroll');
  if (panel.dataset.task !== (task?.id || '')) {
    panel.scrollTop = 0;
    panel.dataset.task = task?.id || '';
  }
  $('taskInfoEmpty').hidden = Boolean(task);
  $('taskFields').hidden = !task;
  if (!task) return;
  setText('taskBadge', task.name);
  setText('taskSku', skuLabel(task.sku || 'single'));
  setText('taskDesc', task.description || '—');
  setText('taskCreated', date(task.created));
  setText('taskPath', task.path || '—');
}
function listTasks(){
  renderTaskInfo(ui.tasks.find(task => task.id === ui.state.task));
  const tasks = ui.tasks.filter(task => (task.sku || 'single') === (ui.state.sku || 'single'));
  const root=$('taskList');root.replaceChildren();setText('taskCount',tasks.length);
  if(!tasks.length){root.append(text('div',tr('新建任务后，可在这里继续采集或查看历史数据。'),'sideempty'));return;}
  for(const t of tasks){
    const row=text('div','','taskRow'+(ui.state.task===t.id?' on':''));row.dataset.id=t.id;
    const btn=text('button',t.name,'taskItem');btn.title=t.name;btn.setAttribute('aria-pressed',String(ui.state.task===t.id));
    btn.onclick=()=>action(async()=>{await api('task',{id:t.id,expected:ui.state.task});});
    const tools=text('div','','taskTools'), edit=text('button',tr('编辑'),'link editTask'), remove=text('button',tr('删除'),'link danger removeTask');
    edit.title=tr('编辑任务「{name}」',{name:t.name});remove.title=tr('删除任务「{name}」',{name:t.name});
    edit.onclick=()=>editTask(t);remove.onclick=()=>removeTask(t);tools.append(edit,remove);
    row.append(btn,text('small',t.available?date(t.created,true):tr('目录不可用')),tools);
    root.append(row);
  }
}
function listRecords() {
  const root = $('episodes');
  root.replaceChildren();
  setText('recordCount', ui.records.length);
  $('recordEmpty').hidden = Boolean(ui.records.length);
  setText('recordEmpty', tr(ui.state.task ? '当前任务暂无录制' : '选择或新建任务后，可在此回看录制。'));
  const task = ui.viewTask;
  const timestamp = new Intl.DateTimeFormat(locale(), {
    month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23',
  });
  for (const record of ui.records) {
    const row = text('li', '', 'recentEpisode');
    const body = text('div', '', 'recentEpisodeBody');
    const heading = text('div', '', 'recentEpisodeHeading');
    let status = tr('已保存');
    if (record.end_reason === 'interrupted') status = tr('已中断');
    if (record.control_mode === 'vr' && ['vr_home', 'control_stop'].includes(record.end_reason)) {
      status = tr('遥操结束 · 已保存');
    }
    const badge = text('span', status, 'recentEpisodeStatus');
    badge.classList.toggle('interrupted', record.end_reason === 'interrupted');
    heading.append(text('strong', record.id), badge);
    const started = new Date(record.started);
    const details = [record.started && Number.isFinite(started.getTime()) ? timestamp.format(started) : '—',
      clock(record.duration), tr('{count} 个标记', {count:record.markers?.length ?? 0})];
    body.append(heading, text('div', details.join(' · '), 'recentEpisodeMeta'));
    const replay = text('button', tr('回放'), 'cardAction');
    replay.type = 'button';
    replay.setAttribute('aria-label', tr('回放 {id}', {id:record.id}));
    replay.onclick = () => openReplay(record, task).catch(error => toast(error.message));
    row.append(body, replay);
    root.append(row);
  }
}
function updateRecordingIndicator(state) {
  const mode = !state.recording ? 'idle' : state.paused ? 'paused' : 'recording';
  $('recordIndicator').dataset.state = mode;
  setText('recordState', tr({idle:'未录制', recording:'录制中', paused:'已暂停'}[mode]));
  const total = state.recording ? Math.floor(Math.max(0, state.elapsed || 0)) : 0;
  const parts = [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60];
  setText('time', parts.map(value => String(value).padStart(2, '0')).join(':'));
}
function controls(){
  const s=ui.state,t=ui.tasks.find(x=>x.id===s.task),busy=ui.busy||!ui.connected;
  const lanDemo = Boolean(ui.info?.lan_demo);
  $('chooseReal').hidden = lanDemo;
  $('choose').hidden = lanDemo;
  $('rootPath').readOnly = lanDemo;
  $('vrPreview').hidden = lanDemo;
  $('openFolder').hidden = lanDemo;
  $('lerobotOpen').hidden = lanDemo;

  const enable=(id,ok,reason='')=>{$(id).disabled=!ok;$(id).title=!ok?reason:'';};
  views.sync(s,ui.connected);
  const dual = s.sku === 'dual';
  const tracked = side => Boolean(s.vr_input?.controllers?.[side]?.tracking_valid);
  const ready = (side, gripper) => {
    const state = s.arms?.[side];
    if (!state?.position) return false;
    if (s.mode === 'demo') return true;
    return state.status?.length === 7 && (gripper ? state.status.slice(6) : state.status.slice(0, 6)).every(status => status === 'Enabled');
  };
  const hand = s.vr_hand === 'left' ? 'left' : 'right';
  const roles = dual ? [['left', 'left'], ['right', 'right']] : [['arm', hand]];
  const readiness = roles.map(([arm, controller]) => {
    const label = controller === 'left' ? '左手柄' : '右手柄';
    return [[label, tracked(controller)], ['机械臂', ready(arm, false)], ['夹爪', ready(arm, true)]];
  });
  const blocked = readiness.some(items => items.some(([, ok]) => !ok));
  const readinessPanel = $('dualReadiness');
  readinessPanel.hidden = !s.vr_profile;
  const readinessKey = JSON.stringify([locale(), roles, readiness]);
  if (!readinessPanel.hidden && readinessPanel.dataset.key !== readinessKey) {
    readinessPanel.dataset.key = readinessKey;
    readinessPanel.replaceChildren(...readiness.map((items, index) => {
      const row = text('div', '', 'armReadinessRow');
      const badges = text('div', '', 'armReadinessBadges');
      for (const [label, ok] of items) {
        const status = tr(ok ? '就绪' : '未就绪');
        const badge = text('span', tr(label), 'armReadinessBadge');
        badge.dataset.ready = String(ok);
        badge.title = tr(label) + ' · ' + status;
        badge.append(text('span', ' ' + status, 'armReadinessStatus'));
        badges.append(badge);
      }
      row.append(text('strong', armLabel(roles[index][0])), badges);
      return row;
    }));
  }
  setText('vrSessionHelp', tr(dual ? '右手 B 双击进入或退出整组遥操，长按 1 秒开始或结束录制。' : 'B／Y 双击进入或退出遥操，长按 1 秒开始或结束录制。'));
  setText('vrMarkerHelp', tr(dual ? '右手 A 单击或键盘 M 添加整组标记，录制继续。' : 'A／X 单击或键盘 M 可在录制中打点。'));
  $('vrMarkerNoteRow').hidden = !(s.recording && s.control?.mode === 'vr' && !s.paused);
  if (!s.recording) clearVrMarkerDraft();
  const activeVr = s.control?.mode === 'vr';
  const vrSelected = activeVr || (s.vr_profile && !s.control?.mode && !s.drag);
  const idleStatus = vrSelected ? '待遥操' : '未选择任务';
  const following = s.control?.vr_following ?? [];
  setText('opStatus', s.device_fault ? tr('设备故障') :
    s.control?.vr_home || s.homing ? tr('正在回正') :
    s.control?.vr_suspended ? tr('等待追踪恢复') :
    activeVr ? tr(following.length ? '跟随中' : '保持原位') :
    s.control?.mode ? controlLabel(s.control.mode) : tr(idleStatus));
  $('vrTrackingSummary').hidden = !dual || !vrSelected;
  setText('vrTrackingSummary', tr(tracked('left') && tracked('right') ? '双手已追踪' : '等待双手追踪'));
  $('vrTrackingSummary').classList.toggle('tracked', tracked('left') && tracked('right'));
  const followPanel = $('dualFollowStatus');
  followPanel.hidden = !(dual && activeVr) || Boolean(s.control?.vr_home || s.control?.vr_suspended);
  if (!followPanel.hidden) {
    const labels = ['left', 'right'].map(side => {
      const moving = following.includes(side);
      return text('span', armLabel(side) + ' · ' + tr(moving ? '跟随中' : '保持原位'), moving ? 'following' : '');
    });
    if (followPanel.textContent !== labels.map(label => label.textContent).join('')) followPanel.replaceChildren(...labels);
  }
  $('drag').hidden = !s.drag || Boolean(s.recording);
  $('teleopToggle').hidden = !vrSelected;
  setText('teleopLabel', s.control?.mode === 'vr' ? tr('退出遥操') : tr('开始遥操'));
  enable('teleopToggle', vrSelected && !busy && !controlRequestRunning && !s.control?.vr_home &&
    (s.control?.mode === 'vr' || (!s.recording && !s.homing && !s.device_fault && !blocked)));
  setText('currentTaskName', t?.name || '—');
  $('taskDetails').disabled = !t;
  setText('drag',s.drag?tr('结束拖拽'):tr('开始拖拽'));setText('recordLabel',s.recording?tr('结束录制'):tr('开始录制'));$('record').classList.toggle('active',Boolean(s.recording));
  updateRecordingIndicator(s);
  enable('drag',!busy&&!s.homing&&!s.recording&&!s.control?.mode&&(!!s.sample||s.drag),tr('请确认设备就绪，并结束录制或当前控制会话。'));
  const willRecordVr = recordingSource(s) === 'vr';
  const needsVrStart = willRecordVr && !s.vr_options?.auto_start_on_record;
  const savingHome = s.recording && s.control?.vr_home;
  const recordHint = savingHome ? '正在录制回正过程，完成后自动保存。'
    : needsVrStart && t ? '请先开始 VR 遥操，再开始录制。'
    : s.recording && activeVr && s.vr_options?.home_before_stop_recording ? '请松开侧键再结束录制，机械臂将自动回正。' : '';
  $('recordHint').hidden = !recordHint;
  setText('recordHint', tr(recordHint));
  enable('record', !busy && !controlRequestRunning && !markerWrites && !!t && !s.homing &&
    !s.control?.vr_home && !s.control?.vr_suspended && !needsVrStart &&
    (!willRecordVr || !blocked) && ((t.available && !!s.sample) || !!s.recording),
    tr(recordHint || '请选择可用任务并确认设备就绪。'));
  if (!$('record').disabled && willRecordVr) $('record').title = tr('开始录制时自动开启遥操');
  setText('homeLabel', tr('一键回正'));
  updateMarkerControls(s);
  enable('home',!busy&&!s.homing&&!s.control?.vr_home&&!s.control?.vr_suspended&&
         !!s.sample&&(s.control?.mode==='vr'|| (!s.drag&&!s.recording&&!s.control?.mode)),
         s.drag?tr('请先结束拖拽，再复位。'):s.homing?tr('正在复位，请稍候。'):tr('请先确认设备反馈可用。'));
  enable('newTask',!busy&&!s.homing&&!s.drag&&!s.recording&&!s.control?.mode,tr('请先结束录制和拖拽。'));enable('device',!busy&&!s.drag&&!s.recording&&!s.control?.mode,tr('请先结束拖拽。'));
  for(const row of $('taskList').querySelectorAll('.taskRow')){
    const available=ui.tasks.find(task=>task.id===row.dataset.id)?.available;
    const locked=busy||!!s.homing||!!s.drag||!!s.recording||!!s.control?.mode;
    row.querySelector('.taskItem').disabled=locked||!available;
    row.querySelector('.editTask').disabled=busy||!available;
    row.querySelector('.removeTask').disabled=locked;
  }
  enable('openFolder',!!t?.available&&!busy);
  $('openFolder').title = tr('打开任务文件夹');
  enable('localData',!busy);
  enable('viewAllRecords',!busy);
  enable('captureSettings',!busy);
  if($('captureDlg').open) updateCaptureForm();
  updateFolderSelection();
  for(const b of $('folderEpisodes').querySelectorAll('.danger'))b.disabled=busy||!!s.recording;
  for (const button of $('episodes').querySelectorAll('button')) button.disabled = busy;
  if (views.preview) {
    setText('opStatus',tr('双臂预览'));
    for (const id of ['drag','teleopToggle','record','home','captureSettings']) {
      enable(id,false,tr('切回单臂工作台即可采集。'));
    }
  }
  $('moveTip').hidden=!(ui.connected&&s.drag&&s.mode==='demo');$('arm').style.cursor=!$('moveTip').hidden?'ew-resize':'default';
}
let workbenchError = '';
let workbenchErrorDismissed = false;

function showWorkbenchError(message = workbenchError) {
  if (message !== workbenchError) {
    workbenchError = message;
    workbenchErrorDismissed = false;
  }
  const close = $('dismissError');
  close.title = tr('关闭');
  close.setAttribute('aria-label', close.title);
  setText('errorMessage', errorText(workbenchError));
  $('error').hidden = !workbenchError || workbenchErrorDismissed;
}

$('dismissError').onclick = () => {
  workbenchErrorDismissed = true;
  showWorkbenchError();
};

async function sync(force=false){
  const generation=markerGeneration;
  const s=await api('status'),prev=ui.state;
  if(generation!==markerGeneration)return;
  if (prev.mode !== s.mode || prev.sku !== s.sku) {
    hasPose = false;
    latestPreview = null;
  }
  if (s.sample?.position) hasPose = true;
  if (prev.task !== s.task || prev.recording !== s.recording ||
      (vrMarkerDraft && s.consumed_marker_draft === vrMarkerDraft)) clearVrMarkerDraft();
  connectionFailed = false;
  const markerIsNew = ui.connected && s.recording && !s.paused && prev.task === s.task &&
    s.latest_marker?.id > (prev.recording === s.recording ? prev.marker_count || 0 : 0);
  ui.connected=true;ui.state=s;
  if (markerIsNew) showMarkerToast(s.latest_marker);
  if(force||ui.viewTask!==s.task||prev.recording!==s.recording||prev.task_revision!==s.task_revision||prev.sku!==s.sku)await loadLibrary();
  controls();
  showWorkbenchError(s.device_fault || s.control?.error || s.vr_disconnect_error || s.error || '');
}
let polling=false;
async function poll(){
  if(polling||ui.busy||markerWrites)return;polling=true;
  try {
    const reconnect = !ui.connected;
    if (reconnect) ui.info = await api('info');
    await sync(reconnect);
  } catch (e) {
    connectionFailed = true;
    ui.connected = false;
    controls();
    latestPreview = null;
    updateFeedback(ui.state);
    views.updateLive(ui.state, false);
    updateJointReadout(ui.state);
    showWorkbenchError('无法连接本地工作台，请确认启动程序仍在运行。');
  }
  finally{polling=false;}
}
let latestPreview = null;
let previewPending = false;
async function pollPreview() {
  if (!ui.connected || previewPending || document.hidden) return;
  previewPending = true;
  try {
    const state = await api('preview');
    if (!ui.connected || state.mode !== ui.state.mode || state.sku !== ui.state.sku) return;
    latestPreview = state;
    if (state.sample?.position) hasPose = true;
    updateFeedback(state);
    views.updateLive(state, true);
    updateJointReadout(state);
    if (views.showPose) drawWorkbenchPose(state);
  } catch {
    // The status poll owns connection errors and reconnects.
  } finally {
    previewPending = false;
  }
}
async function action(fn,errEl){
  if(ui.busy)return;ui.busy=true;controls();
  try{await fn();await sync(true);}
  catch(e){if(errEl)setText(errEl,errorText(e.message));else toast(e.message);}
  finally{ui.busy=false;controls();}
}
let confirmFn;
function confirmDialog(title,message,fn,label=tr('确认')){setText('confirmTitle',title);setText('confirmText',message);setText('confirmYes',label);$('confirmYes').classList.toggle('destructive',label===tr('永久删除'));confirmFn=fn;$('confirmDlg').showModal();}
$('confirmYes').onclick=()=>{$('confirmDlg').close();if(confirmFn)confirmFn();};
for(const b of document.querySelectorAll('[data-close]'))b.onclick=()=>b.closest('dialog').close();
let captureConfig = null;
let displayedRecording = null;
const recordingOptions = {
  auto_start_on_record: 'vrAutoStart',
  home_before_stop_recording: 'vrHomeBeforeStop',
};
let previousRecordingOptions = null;

function selectSettingsTab(index, focus=false) {
  const tabs = [$('captureTab'), $('recordOptionsTab')];
  tabs.forEach((tab, i) => {
    tab.setAttribute('aria-selected', String(i === index));
    tab.tabIndex = i === index ? 0 : -1;
    $(tab.getAttribute('aria-controls')).hidden = i !== index;
  });
  if (focus) tabs[index].focus();
}

[$('captureTab'), $('recordOptionsTab')].forEach((tab, index) => {
  tab.onclick = () => selectSettingsTab(index);
  tab.onkeydown = event => {
    const next = {ArrowLeft: 1-index, ArrowRight: 1-index, Home: 0, End: 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectSettingsTab(next, true);
  };
});

function renderCaptureSettings(settings) {
  const dual = settings.version === 3;
  $('captureDlg').classList.toggle('dualCapture', dual);
  setText('captureIntro', tr(dual ? '分别选择各路画面、机械臂和手柄的录制内容。设置从下一条双臂录制生效。' : '此设置适用于本机的所有任务，从下一条录制生效。'));
  setText('captureCancel', tr(dual ? '取消' : '关闭'));
  setText('saveCapture', tr(dual ? '保存设置' : '保存'));
  const rows = Object.entries(captureConfig.channels).map(([key, name]) => {
    const saved = settings.channels[key];
    if (dual) name = {
      arm_joints_left:'左臂六轴关节', arm_joints_right:'右臂六轴关节',
      gripper_left:'左夹爪反馈', gripper_right:'右夹爪反馈',
    }[key] || name;
    const row = text('section', '', 'streamCard');
    row.dataset.stream = key;
    const head = text('div', '', 'streamHeader');
    const title = text('label', '');
    const enabled = document.createElement('input');
    enabled.type = 'checkbox';
    enabled.className = 'streamOn';
    enabled.checked = saved.enabled;
    title.append(enabled, document.createTextNode(tr(name)));
    const rate = text('label', '', 'streamRate');
    if (!Object.hasOwn(saved, 'hz')) {
      rate.textContent = tr('按实收帧录制');
    } else {
      const hz = document.createElement('input');
      hz.type = 'number';
      hz.className = 'streamHz';
      hz.min = captureConfig.min_hz;
      hz.max = settings.version === 3 && !key.startsWith('camera_') ? 100 : captureConfig.max_hz;
      hz.step = 1;
      hz.required = true;
      hz.value = saved.hz;
      hz.setAttribute('aria-label', tr('{name}目标频率',{name:tr(name)}));
      rate.append(hz, document.createTextNode(' Hz'));
    }
    head.append(title, rate);
    row.append(head);
    if (!saved.fields) {
      if (!dual) row.append(text('p', tr('保存 JPEG 图像和取帧时刻。'), 'hint'));
    } else {
      const group = text('div', '', 'streamFields');
      group.setAttribute('role','group');
      group.setAttribute('aria-label', tr('{name}保存字段',{name:tr(name)}));
      for (const [field, label] of Object.entries(key.startsWith('vr_') ? captureConfig.vr_fields : key.startsWith('arm_joints') ? captureConfig.arm_fields : captureConfig.fields)) {
        const choice = text('label','');
        const check = document.createElement('input');
        check.type = 'checkbox';
        check.value = field;
        check.checked = saved.fields.includes(field);
        const statusLabel = key.startsWith('gripper_') ? '开合状态' : '运动状态';
        choice.append(check, document.createTextNode(tr(dual && field === 'status' ? statusLabel : label)));
        group.append(choice);
      }
      row.append(group);
    }
    enabled.onchange = updateCaptureForm;
    return row;
  });
  const container = $('captureChannels');
  if (!dual) {
    container.replaceChildren(...rows);
    return;
  }
  container.replaceChildren(...[
    ['相机视角', ['camera_left','camera_head','camera_right']],
    ['机械臂与夹爪', ['arm_joints_left','arm_joints_right','gripper_left','gripper_right']],
    ['VR 手柄', ['vr_left','vr_right']],
  ].map(([label, keys], index) => {
    const section = text('section', '', 'streamSection');
    const heading = text('h3', tr(label));
    heading.id = 'captureGroup' + index;
    section.setAttribute('aria-labelledby', heading.id);
    const grid = text('div', '', index === 0 ? 'streamGrid' : 'streamGrid streamPair');
    grid.append(...keys.map(key => rows.find(row => row.dataset.stream === key)));
    section.append(heading, grid);
    return section;
  }));
}

function updateCaptureForm() {
  const active = ui.state.recording;
  if (captureConfig && active && active !== displayedRecording && ui.state.recording_settings) {
    renderCaptureSettings(ui.state.recording_settings);
  }
  displayedRecording = active;
  const locked = !captureConfig || Boolean(active) || !ui.connected || ui.busy;
  for (const row of $('captureChannels').querySelectorAll('.streamCard')) {
    const toggle = row.querySelector('.streamOn');
    toggle.disabled = locked;
    row.classList.toggle('streamOff', !toggle.checked);
    for (const input of row.querySelectorAll('.streamHz, .streamFields input')) {
      input.disabled = locked || !toggle.checked;
    }
  }
  for (const id of Object.values(recordingOptions)) {
    $(id).disabled = locked || Boolean(ui.state.control?.vr_home);
  }
  $('saveCapture').disabled = locked;
  if (captureConfig) setText('captureHelp', active ? tr('录制中仅可查看本条设置。') : tr(captureConfig.settings.version === 3 ? '三路相机各 1–30 Hz，左右臂与夹爪各 1–100 Hz，手柄按实收帧录制。' : '相机和机械臂反馈可独立设置 1–30 Hz，VR 手柄按实收帧录制。'));
}

$('captureSettings').onclick = async () => {
  captureConfig = null;
  displayedRecording = null;
  $('captureChannels').replaceChildren();
  setText('captureError', '');
  setText('captureHelp', tr('正在读取配置…'));
  selectSettingsTab(0);
  previousRecordingOptions = {...ui.state.vr_options};
  for (const [key, id] of Object.entries(recordingOptions)) $(id).checked = Boolean(previousRecordingOptions[key]);
  $('captureDlg').showModal();
  updateCaptureForm();
  try {
    captureConfig = await api('capture_settings');
    renderCaptureSettings(captureConfig.settings);
    updateCaptureForm();
  } catch (e) {
    setText('captureHelp', '');
    setText('captureError',errorText(e.message));
  }
};

$('captureForm').onsubmit = event => {
  event.preventDefault();
  if (!captureConfig || ui.state.recording) return;
  const channels = {};
  for (const row of $('captureChannels').querySelectorAll('.streamCard')) {
    const key = row.dataset.stream;
    const enabled = row.querySelector('.streamOn').checked;
    const rate = row.querySelector('.streamHz');
    channels[key] = {enabled};
    if (rate) {
      const hz = rate.valueAsNumber;
      channels[key].hz = Number.isInteger(hz) && hz >= Number(rate.min) && hz <= Number(rate.max)
        ? hz : captureConfig.settings.channels[key].hz;
    }
    if (row.querySelector('.streamFields')) {
      channels[key].fields = [...row.querySelectorAll('.streamFields input:checked')].map(input => input.value);
    }
  }
  action(async () => {
    const settings = {...captureConfig.settings, channels};
    const options = Object.fromEntries(Object.entries(recordingOptions).map(([key, id]) => [key, $(id).checked]));
    const captureChanged = Object.keys(channels).some(key => JSON.stringify(channels[key]) !== JSON.stringify(captureConfig.settings.channels[key]));
    const optionsChanged = Object.keys(options).some(key => options[key] !== previousRecordingOptions[key]);
    if (optionsChanged && ui.state.control?.vr_home) throw Error(tr('请等待 VR 回正完成。'));
    if (captureChanged) {
      captureConfig.settings = await api('set_capture_settings', {settings, previous: captureConfig.settings});
    }
    if (optionsChanged) {
      await api('vr_options', options);
      previousRecordingOptions = options;
    }
    $('captureDlg').close();
    toast('采集设置已保存，从下一条录制生效');
  }, 'captureError');
};

function updateTaskNameLength() {
  const input = $('name');
  const length = Array.from(input.value.trim()).length;
  const message = length > 80 ? tr('任务名称最多可填写 80 个字符。') : '';
  setText('taskNameCount', length + ' / 80');
  setText('taskNameError', message);
  input.setCustomValidity(message);
}
$('name').oninput = updateTaskNameLength;

$('newTask').onclick=()=>{setText('createError','');$('createSku').dataset.sku=ui.state.sku || 'single';$('createSku').value=skuLabel($('createSku').dataset.sku);$('rootPath').value=ui.info.default;$('name').value='';$('description').value='';updateTaskNameLength();$('rootPath').setCustomValidity('');$('createDlg').showModal();$('name').focus();};
$('choose').onclick=async()=>{try{const {path}=await api('choose',{language:locale()});if(path){$('rootPath').value=path;$('rootPath').setCustomValidity('');}}catch(e){setText('createError',errorText(e.message));}};
$('createForm').onsubmit=e=>{e.preventDefault();action(async()=>{
  await api('create',{name:$('name').value,description:$('description').value,sku:$('createSku').dataset.sku,root:$('rootPath').value,expected:ui.state.task});$('createDlg').close();toast('任务已创建');
},'createError');};
let editingTask=null;
function editTask(task){
  editingTask=task;$('editName').value=task.name;$('editDesc').value=task.description||'';
  setText('editError','');$('editDlg').showModal();$('editDesc').focus();
}
$('editForm').onsubmit=e=>{e.preventDefault();action(async()=>{
  await api('edit_task',{id:editingTask.id,previous_description:editingTask.description||'',description:$('editDesc').value});
  $('editDlg').close();toast('任务描述已保存');
},'editError');};
$('device').onclick=()=>{setText('deviceError','');$('deviceDlg').showModal();};
function setDevice(mode){action(async()=>{await api('device',{mode});$('deviceDlg').close();toast(mode==='demo'?'已使用演示设备':'已连接真实设备');},'deviceError');}
$('chooseDemo').onclick=()=>setDevice('demo');
$('chooseReal').onclick=()=>{if(ui.state.mode==='hardware'){$('deviceDlg').close();return;}confirmDialog(tr('连接并使能机械臂'),tr('请确认 SDK 环境与硬件参数匹配。继续后将打开腕部相机并使能机械臂。'),()=>setDevice('hardware'));};
$('drag').onclick=()=>action(async()=>{await api('drag',{on:!ui.state.drag});});
function recordingSource(state) {
  if (state.drag || state.control?.mode) return 'active';
  // Keep offline demo recording usable without a headset.
  const hands = state.sku === 'dual' ? ['left', 'right'] : [state.vr_hand || 'right'];
  if (state.mode === 'demo' && !hands.every(side => state.vr_input?.controllers?.[side]?.tracking_valid)) return 'demo';
  return 'vr';
}
$('record').onclick = () => {
  const state = ui.state;
  const stop = Boolean(state.recording);
  const source = recordingSource(state);
  if (!stop && source === 'vr' && state.mode === 'hardware' && !window.confirm(tr('确认设备周围安全并启动真机控制？'))) return;
  action(async () => {
    const episode = await api('record', {on:!stop, expected:state.task, ...(stop ? {} : {source})});
    if (stop && episode.id) toast('{id} 已保存', {id:episode.id});
  });
};
const maxMarkerLength = 99;
let pendingEditor = '';
let markerChain = Promise.resolve();
let markerGeneration = 0;
let markerWrites = 0;
let vrMarkerDraft = null;

function showMarkerToast(marker) {
  toast('已添加标记 {id} · {time}', {id:marker.id, time:clock(marker.t)});
}

function clearVrMarkerDraft() {
  vrMarkerDraft = null;
  $('vrMarkerNote').value = '';
  setText('vrMarkerNoteError', '');
  checkNote('vrMarkerNote', 'vrMarkerNoteCount', 'vrMarkerNoteError');
}

$('vrMarkerNote').oninput = () => {
  setText('vrMarkerNoteError', '');
  updateMarkerControls(ui.state);
  const {task, recording:episode, control} = ui.state;
  if (!episode || control?.mode !== 'vr') return;
  const draft = crypto.getRandomValues(new Uint32Array(4)).join('-');
  vrMarkerDraft = draft;
  const note = $('vrMarkerNote').value;
  markerChain = markerChain.then(async () => {
    if (vrMarkerDraft !== draft || ui.state.task !== task || ui.state.recording !== episode) return;
    await api('marker_draft', {expected:task, episode, draft,
      note:Array.from(note).slice(0, maxMarkerLength + 1).join('')});
  }).catch(error => {
    if (vrMarkerDraft === draft && ui.state.recording === episode) toast(error.message);
  });
};
function checkNote(inputId, countId, errorId) {
  const length = Array.from($(inputId).value).length;
  const exceeded = length > maxMarkerLength;
  setText(countId, length + ' / ' + maxMarkerLength);
  $(inputId).setAttribute('aria-invalid', String(exceeded));
  if (exceeded) setText(errorId, tr('标记备注最多可填写 99 个字符。'));
  return !exceeded;
}
function updateMarkerControls(state) {
  const pending = state.paused && state.pending_marker;
  const id = pending ? state.task + '/' + state.recording + '/' + pending.id : '';
  $('captureButtons').hidden = Boolean(pending);
  $('markerBar').hidden = !state.recording || Boolean(pending);
  const vrNoteValid = $('vrMarkerNoteRow').hidden ||
    checkNote('vrMarkerNote', 'vrMarkerNoteCount', 'vrMarkerNoteError');
  $('mark').disabled = !state.recording || ui.busy || !ui.connected || !vrNoteValid;
  const markerCount = tr('已标记 {count} 处', {count:state.marker_count || 0});
  const latest = state.latest_marker;
  setText('markerCount', latest ? `${markerCount} · ${tr('最近标记 {id} · {time}', {id:latest.id, time:clock(latest.t)})}` : markerCount);
  $('markerPause').hidden = !pending;
  if (id !== pendingEditor) {
    pendingEditor = id;
    $('markerNote').value = pending ? pending.note : '';
    setText('markerNoteError', '');
    if (pending && !document.querySelector('dialog[open]')) $('markerNote').focus({preventScroll:true});
  }
  if (pending) {
    setText('pendingMarkerTitle', tr('标记 {id} · {time}', {id:pending.id, time:clock(pending.t)}));
    $('resumeMarker').disabled = !checkNote('markerNote','markerNoteCount','markerNoteError') || !ui.connected || ui.busy || markerWrites > 0;
  }
}
$('markerNote').oninput = () => {setText('markerNoteError',''); updateMarkerControls(ui.state);};

// Serialize physical key presses so a fast second press resumes the marker created by the first.
function queueMarker(intent) {
  const {task, recording:episode} = ui.state;
  const note = $('vrMarkerNote').value;
  const draft = vrMarkerDraft;
  if (!episode || !ui.connected || ui.busy) return;
  markerWrites++;
  markerGeneration++;
  controls();
  markerChain = markerChain.then(async () => {
    const state = ui.state;
    if (state.task !== task || state.recording !== episode) return;
    const resume = Boolean(state.paused);
    if ((intent === 'resume' && !resume) || (intent === 'mark' && resume)) return;
    if (resume && !checkNote('markerNote','markerNoteCount','markerNoteError')) return;
    const payload = {expected:task, episode};
    if (resume) Object.assign(payload, {marker:state.pending_marker.id, note:$('markerNote').value});
    if (!resume && state.control?.mode === 'vr') {
      if (Array.from(note).length > maxMarkerLength) return;
      payload.note = note;
      if (draft) payload.draft = draft;
    }
    const result = await api(resume ? 'resume_marker' : 'mark', payload);
    if (!resume && payload.note === note && vrMarkerDraft === draft && $('vrMarkerNote').value === note &&
        ui.state.task === task && ui.state.recording === episode) clearVrMarkerDraft();
    markerGeneration++;
    if (ui.state.task !== task || ui.state.recording !== episode) return;
    Object.assign(ui.state, {
      paused:result.paused, pending_marker:result.paused ? result.marker : null,
      marker_count:result.marker.id, latest_marker:result.marker
    });
    if (result.paused) ui.state.elapsed = result.marker.t;
    controls();
    if (resume) {
      $('mark').focus({preventScroll:true});
    } else if (!result.paused) showMarkerToast(result.marker);
  }).catch(error => {
    if (ui.state.paused) setText('markerNoteError',errorText(error.message));
    else toast(error.message);
  }).finally(() => {markerWrites--;controls();});
}
$('mark').onclick = () => queueMarker('mark');
$('resumeMarker').onclick = () => queueMarker('resume');
const markerNoteInputs = [$('vrMarkerNote'), $('editMarkerNote')];
for (const input of markerNoteInputs) {
  input.addEventListener('keydown', event => {
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    input.blur();
  });
}
document.addEventListener('pointerdown', event => {
  const input = document.activeElement;
  if (markerNoteInputs.includes(input) && event.target !== input) {
    input.blur();
  }
}, true);
document.addEventListener('keydown', event => {
  const mark = event.code === 'KeyM';
  if ((!mark && event.code !== 'Space') || event.isComposing || event.keyCode === 229 || event.defaultPrevented ||
      event.shiftKey || event.altKey || event.ctrlKey || event.metaKey || !ui.state.recording ||
      !$('libraryPage').hidden || document.querySelector('dialog[open]')) return;
  const target = event.target;
  if (target !== $('markerNote') && target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
  event.preventDefault();
  if (!event.repeat) queueMarker(mark ? 'mark' : 'toggle');
});
$('home').onclick=()=>{
  const expected=ui.state.task;
  if(ui.state.control?.mode==='vr'){action(()=>api('home',{expected}));return;}
  if(ui.state.mode==='hardware'){
    confirmDialog(tr('让机械臂回到零位'),tr('机械臂将移动到 SDK 配置的零位。请确认运动空间允许复位。'),()=>action(async()=>{await api('home',{expected});toast('复位已提交');}));
  }else action(async()=>{await api('home',{expected});toast('演示机械臂已复位');});
};
function updateRail(){
  const closed=$('shell').classList.contains('railClosed');
  const toggle=$('taskToggle'), label=closed?tr('展开任务栏'):tr('收起任务栏');
  $('taskRail').hidden=closed;
  toggle.setAttribute('aria-expanded',String(!closed));
  toggle.setAttribute('aria-label',label);
  toggle.title=label;
}
for (const [id, panel] of [['showVision', 'vision'], ['showLibrary', 'library']]) {
  $(id).onclick = () => {
    $('workspace').dataset.panel = panel;
    $('showVision').setAttribute('aria-pressed', String(panel === 'vision'));
    $('showLibrary').setAttribute('aria-pressed', String(panel === 'library'));
  };
}
$('taskToggle').onclick=()=>{
  $('shell').classList.toggle('railClosed');
  updateRail();
  requestAnimationFrame(() => drawWorkbenchPose());
};
$('openFolder').onclick=()=>action(async()=>{await api('open',{task:ui.state.task});});
function removeTask(task){
  confirmDialog(tr('删除任务「{name}」？',{name:task.name}),tr('任务会从采集列表移除。已保存的文件和录制均保留，可在「本地数据」继续回放或打开文件夹。'),
    ()=>action(async()=>{await api('remove_task',{id:task.id});toast('任务已删除，录制保留在「本地数据」');}),tr('删除任务'));
}
function deleteRecordings(task,ids){
  const name=ui.tasks.find(t=>t.id===task)?.name||$('folderName').textContent;
  confirmDialog(tr('永久删除录制？'),tr('将从「{name}」的任务目录中删除 {ids} 的整个文件夹，包括图像、关节数据和录制信息。此操作无法恢复。',{name,ids:ids.join(locale()==='en'?', ':'、')}),()=>action(async()=>{
    await api('delete',{task,ids});
    if(!$('libraryPage').hidden)await loadDirectories(task);
    else toast('所选录制已删除');
  },!$('libraryPage').hidden?'libraryError':null),tr('永久删除'));
}
let folderId=null, folderRequest=0, directoryRequest=0, directorySignature='', refreshTimer;
let folderRecords = [];
const folderSelected = new Set();
$('folderDeleteSelected').onclick = () => deleteRecordings(folderId, [...folderSelected]);

function updateFolderSelection() {
  const all = $('folderSelectAll');
  const empty = folderRecords.length === 0;
  all.disabled = empty || ui.busy;
  $('folderDeleteSelected').disabled = !folderSelected.size || ui.busy || !ui.connected || Boolean(ui.state.recording);
  all.checked = !empty && folderSelected.size === folderRecords.length;
  all.indeterminate = folderSelected.size > 0 && !all.checked;
  const exportDisabled = empty || !folderSelected.size || ui.busy || !ui.connected;
  $('exportLeRobot').disabled = exportDisabled;
  $('exportOriginal').disabled = exportDisabled;
}

$('folderSelectAll').onchange = () => {
  folderSelected.clear();
  for (const checkbox of $('folderEpisodes').querySelectorAll('input[type=checkbox]')) {
    checkbox.checked = $('folderSelectAll').checked;
    if (checkbox.checked) folderSelected.add(checkbox.value);
  }
  updateFolderSelection();
};
async function selectDirectory(folder){
  const request=++folderRequest;
  if (folderId !== folder.id) folderSelected.clear();
  folderId=folder.id;
  folderRecords = [];
  updateFolderSelection();
  for(const b of $('folders').children)b.setAttribute('aria-pressed',String(b.dataset.id===folderId));
  setText('folderName',folder.name);
  setText('folderStatus', [folder.removed ? tr('已删除任务 · 数据保留') : tr('本地任务'), skuLabel(folder.sku || 'single')].join(' · '));
  setText('folderPath',folder.path);setText('folderDesc',folder.description||'');$('folderDesc').hidden=!folder.description;
  $('folderOpen').disabled=!folder.available;
  $('folderClear').hidden=!folder.removed;
  $('folderClear').onclick=()=>confirmDialog(tr('清理已删除任务的目录？'),
    tr('将永久删除「{name}」的整个文件夹及其中全部文件（含 {count} 条录制）。此操作无法恢复。',{name:folder.name,count:folder.count})+'\n'+folder.path,
    ()=>action(async()=>{
      await api('clear_directory',{task:folder.id});
      await loadDirectories();
    },'libraryError'),tr('永久删除'));
  const rows=$('folderEpisodes');rows.replaceChildren();
  setText('libraryError','');$('folderEmpty').hidden=false;
  setText('folderEmpty',folder.available?tr('读取录制中…'):tr('目录不可用，请检查保存位置。'));
  if(!folder.available)return;
  try{
    const records=await api('records/'+folder.id);
    if(request!==folderRequest)return;
    folderRecords = records;
    const available = new Set(records.map(rec => rec.id));
    for (const id of folderSelected) if (!available.has(id)) folderSelected.delete(id);
    updateFolderSelection();
    $('folderEmpty').hidden=records.length>0;setText('folderEmpty',tr('这个目录还没有已保存的录制。'));
    for(const rec of records){
      const row=rows.insertRow();
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.value = rec.id;
      checkbox.checked = folderSelected.has(rec.id);
      checkbox.setAttribute('aria-label', tr('选择 {id}', {id:rec.id}));
      checkbox.onchange = () => {
        if (checkbox.checked) folderSelected.add(rec.id);
        else folderSelected.delete(rec.id);
        updateFolderSelection();
      };
      row.insertCell().append(checkbox);
      for(const value of [rec.id,date(rec.started),clock(rec.duration)])row.insertCell().textContent=value;
      const actions=row.insertCell(),replay=text('button',tr('回放'),'link'),del=text('button',tr('删除'),'link danger');
      replay.onclick=()=>openReplay(rec,folder.id).catch(e=>setText('libraryError',errorText(e.message)));
      del.disabled=ui.busy||!!ui.state.recording;
      del.onclick=()=>deleteRecordings(folder.id,[rec.id]);
      actions.append(replay,del);
    }
  }catch(e){if(request===folderRequest){setText('folderEmpty',tr('无法读取录制。'));setText('libraryError',errorText(e.message));}}
}
async function loadDirectories(preferred,force=true){
  const request=++directoryRequest;
  const folders=await api('directories'),nav=$('folders');
  if(request!==directoryRequest||$('libraryPage').hidden)return;
  const signature=JSON.stringify(folders);
  if(!force&&directorySignature===signature)return;
  const present=new Set(folders.map(f=>f.id));
  if(ui.tasks.some(t=>t.available!==present.has(t.id)))await loadLibrary();
  if(request!==directoryRequest||$('libraryPage').hidden)return;
  directorySignature=signature;
  setText('libraryError','');
  nav.replaceChildren();$('libraryEmpty').hidden=folders.length>0;$('libraryBody').hidden=!folders.length;
  if (!folders.length) {
    folderId = null;
    folderRequest++;
    folderRecords = [];
    folderSelected.clear();
    updateFolderSelection();
    return;
  }
  for(const folder of folders){
    const b=text('button','','folderItem');b.dataset.id=folder.id;b.title=folder.path;
    b.append(text('strong',folder.name),text('small',(folder.removed?tr('已删除任务'):tr('本地任务'))+' · '+(folder.available?tr('{count} 条录制',{count:folder.count}):tr('目录不可用'))),
             text('small',date(folder.created)));
    b.onclick=()=>selectDirectory(folder);nav.append(b);
  }
  await selectDirectory(folders.find(f=>f.id===(preferred||folderId))||folders[0]);
}
let refreshing=false;
async function refreshDirectories(){
  if(refreshing||ui.busy||document.hidden||$('libraryPage').hidden||$('confirmDlg').open||$('playDlg').open)return;
  refreshing=true;
  try{await loadDirectories(null,false);}
  catch(e){if(!$('libraryPage').hidden)setText('libraryError',errorText(e.message));}
  finally{refreshing=false;}
}
function showWorkbenchPage(showLibrary) {
  if (originalExportRunning) return;
  if (showLibrary === !$('libraryPage').hidden) return;
  $('libraryPage').hidden = !showLibrary;
  $('shell').hidden = showLibrary;
  $('workbenchPage').toggleAttribute('aria-current', !showLibrary);
  $('localData').toggleAttribute('aria-current', showLibrary);
  $(showLibrary ? 'localData' : 'workbenchPage').setAttribute('aria-current', 'page');
  if (showLibrary) {
    $('libraryBody').hidden = $('libraryEmpty').hidden = true;
    setText('libraryError', '');
    loadDirectories(ui.state.task || folderId).catch(e => {
      if (!$('libraryPage').hidden) setText('libraryError', errorText(e.message));
    });
    refreshTimer = setInterval(refreshDirectories, 1500);
  } else {
    clearInterval(refreshTimer);
    directoryRequest++;
    folderRequest++;
    directorySignature = '';
    requestAnimationFrame(() => drawWorkbenchPose());
  }
}
$('workbenchPage').onclick = () => showWorkbenchPage(false);
$('localData').onclick = $('viewAllRecords').onclick = () => showWorkbenchPage(true);
$('workbenchHelp').onclick = () => $('helpDlg').showModal();
$('taskDetails').onclick = () => {
  const panel = $('taskInfoScroll');
  panel.hidden = !panel.hidden;
  $('taskDetails').setAttribute('aria-expanded', String(!panel.hidden));
};
window.addEventListener('focus',refreshDirectories);
document.addEventListener('visibilitychange',refreshDirectories);
$('folderOpen').onclick=()=>api('open',{task:folderId}).catch(e=>setText('libraryError',errorText(e.message)));
let pointer=null,delta=0,sending=false;
async function flushDrag(){if(sending||Math.abs(delta)<.3)return;sending=true;const amount=delta;delta=0;try{await api('scrub',{delta:amount,expected:ui.state.task});}catch{}finally{sending=false;if(Math.abs(delta)>=.3)flushDrag();}}
$('arm').onpointerdown=e=>{if(ui.state.drag&&ui.state.mode==='demo'){pointer=e.clientX;$('arm').setPointerCapture(e.pointerId);}};
$('arm').onpointermove=e=>{if(pointer!==null){delta+=(e.clientX-pointer)*.13;pointer=e.clientX;flushDrag();}};
$('arm').onpointerup=$('arm').onpointercancel=()=>{pointer=null;};
const streamNames = {wrist_camera: '相机', arm_joints: '六轴', gripper: '夹爪', camera_left:'左腕相机', camera_head:'头部相机', camera_right:'右腕相机', arm_joints_left:'左臂关节', arm_joints_right:'右臂关节', gripper_left:'左夹爪', gripper_right:'右夹爪', vr_left:'左手柄', vr_right:'右手柄'};
const fieldNames = {endpose:'末端实测位姿', position: '位置 rad', velocity: '速度 rad/s', torque: '力矩 N·m', status: '状态'};

function replayStreams(data) {
  const streams = Object.fromEntries(Object.keys(streamNames).map(key => [key, []]));
  for (const row of data.samples) {
    if (row.stream || data.meta.schema >= 2) {
      if (Object.hasOwn(streams, row.stream)) streams[row.stream].push(row);
      continue;
    }
    // Older episodes stored all seven joints and a frame reference in a single row.
    const arm = {t: row.t}, grip = {t: row.t};
    for (const field of Object.keys(fieldNames)) {
      if (Array.isArray(row[field])) {
        arm[field] = row[field].slice(0, 6);
        grip[field] = row[field][6];
      }
    }
    streams.arm_joints.push(arm);
    streams.gripper.push(grip);
    if (row.frame) streams.wrist_camera.push({t: row.frame_t ?? row.t, frame: row.frame});
  }
  for (const rows of Object.values(streams)) rows.sort((a, b) => a.t - b.t);
  return streams;
}

function latestAt(series, t) {
  if (!series.length || series[0].t > t) return null;
  let lo = 0, hi = series.length - 1;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (series[mid].t <= t) lo = mid;
    else hi = mid - 1;
  }
  return series[lo];
}

function rateSummary(meta) {
  const settings = meta.capture_settings;
  if (!settings) return tr('历史录制未记录采集频率');
  const rate = hz => Number.isFinite(hz) ? hz + ' Hz' : tr('样本不足');
  if (meta.schema < 2) return tr('目标 {hz} Hz · 平均实际 {rate}',{hz:settings.target_hz,rate:rate(meta.measured_hz)});
  const scheduled = Object.entries(settings.channels).filter(([, item]) => item.enabled && Number.isFinite(item.hz)).map(([key, item]) =>
    tr('{name} {hz} Hz（实际 {rate}）',{name:tr(streamNames[key]),hz:item.hz,rate:rate(meta.stream_stats?.[key]?.measured_hz)}));
  const inputs = {
    vr_left: '左手柄',
    vr_right: '右手柄',
    leader_input: '主臂输入',
  };
  const measured = Object.entries(inputs).filter(([key]) => meta.stream_stats?.[key]).map(([key, name]) =>
    tr('{name}（实际 {rate}）', {name:tr(name), rate:rate(meta.stream_stats[key].measured_hz)}));
  return [...scheduled, ...measured].join(' · ');
}

async function openReplay(rec, task=ui.state.task) {
  const data = await api('records/' + task + '/' + rec.id);
  if (!data.samples.length) throw Error(tr('本条录制没有可用样本。'));
  const streams = replayStreams(data);
  const dual = data.meta.sku === 'dual';
  const sessions = data.samples.filter(row => row.stream === 'session').sort((a,b) => a.t-b.t);
  const split = data.meta.capture_settings?.version === 3;
  const hasPose = split ? ['left','right'].every(side => streams['arm_joints_' + side].some(row => row.position)) : dual ? sessions.some(row => row.arms?.left?.arm_joints && row.arms?.right?.arm_joints) :
    Boolean(streams.arm_joints[0]?.position);
  const cameras = new Map();
  for (const row of data.samples) {
    if (!row.stream?.startsWith('camera_')) continue;
    if (!cameras.has(row.stream)) cameras.set(row.stream, []);
    cameras.get(row.stream).push(row);
  }
  for (const rows of cameras.values()) rows.sort((a,b) => a.t-b.t);
  const rightWrist = dual ? cameras.get('camera_right') ?? [] : [];
  const head = cameras.get('camera_head') ?? [];
  if (dual) for (const key of ['camera_left','camera_head','camera_right']) cameras.delete(key);
  const poseTimes = split
    ? ['left', 'right'].map(side => streams['arm_joints_' + side].find(row => row.position)?.t)
    : [dual ? sessions.find(row => row.arms?.left?.arm_joints && row.arms?.right?.arm_joints)?.t
            : streams.arm_joints.find(row => row.position)?.t];
  const firstFrameTimes = [(split ? streams.camera_left : streams.wrist_camera)[0]?.t,
    rightWrist[0]?.t, head[0]?.t, ...poseTimes];
  // Skip acquisition startup jitter without jumping over a stream that began later.
  const start = Math.max(0, ...firstFrameTimes.filter(t => Number.isFinite(t) && t <= 0.1));
  ui.play = {streams, task, meta:data.meta, t:start, start, playing:false, last:0, outputs:[],
    dual, split, sessions, hasPose, rightWrist, head};
  $('playViews').classList.toggle('dualReplay', dual);
  $('playRightWrist').hidden = !dual;
  $('playHead').hidden = !dual;
  for (const id of ['playImage', 'playRightWristImage', 'playHeadImage']) {
    $(id).removeAttribute('src');
    delete $(id).dataset.frame;
  }
  ui.play.extraCameras = [...cameras].map(([name, rows]) => {
    const figure = text('figure', '');
    const camera = name.slice('camera_'.length);
    const image = new Image();
    const caption = text('figcaption', cameraLabel(camera));
    image.alt = caption.textContent;
    figure.append(caption, image);
    return {figure, image, rows, camera, caption};
  });
  $('playExtraCameras').replaceChildren(...ui.play.extraCameras.map(camera => camera.figure));
  $('playReadouts').replaceChildren();
  $('playReadouts').closest('details').open = false;
  for (const key of split ? ['arm_joints_left','gripper_left','arm_joints_right','gripper_right'] : ['arm_joints','gripper']) {
    const fields = Object.keys(fieldNames).filter(field => Object.hasOwn(streams[key][0] || {}, field));
    for (const field of fields) {
      const row = text('div', '');
      const output = text('output', '—');
      const caption = text('strong', '');
      row.append(caption, output);
      $('playReadouts').append(row);
      ui.play.outputs.push({key, field, caption, output});
    }
  }
  translatePlayback();
  $('timeline').max = data.meta.duration;
  renderMarkers();
  $('speed').value = '1';
  $('playRateDetails').open = false;
  $('playDlg').showModal();
  ui.play.chart = createReplayChart(ui.play, data.samples, seekPlayback, clock);
  if (hasPose) renderPlayback ??= makeRenderer($('playArm'));
  updatePlayback();
  requestAnimationFrame(animate);
}

function translatePlayback() {
  const playback = ui.play;
  if (!playback) return;
  const {meta} = playback;
  setText('playTitle', meta.id);
  setText('playContext', [meta.task_name, meta.started && date(meta.started),
    tr(meta.source === 'demo' ? '演示设备' : '真实设备'),
    meta.sku && skuLabel(meta.sku),
    meta.end_reason === 'interrupted' && tr('已中断'),
    meta.control_mode && controlLabel(meta.control_mode),
    meta.vr_operation_hand && tr(meta.vr_operation_hand === 'left' ? '左手柄' : '右手柄'),
  ].filter(Boolean).join(' · '));
  setText('playCameraLabel', tr(playback.dual ? '左腕相机' : '腕部相机'));
  setText('playRightWristLabel', tr('右腕相机'));
  setText('playHeadLabel', tr('头部相机'));
  $('playImage').alt = $('playCameraLabel').textContent;
  $('playRightWristImage').alt = $('playRightWristLabel').textContent;
  $('playRate').hidden = playback.split;
  $('playRateDetails').hidden = !playback.split;
  if (playback.split) {
    $('playRateRows').replaceChildren(...Object.entries(meta.capture_settings.channels).map(([key, item]) => {
      const row = document.createElement('tr');
      const stats = meta.stream_stats?.[key];
      const target = !item.enabled ? '—' : item.hz ? `${item.hz} Hz` : tr('按实收帧录制');
      const measured = stats?.samples ? (Number.isFinite(stats.measured_hz) ? `${stats.measured_hz} Hz` : tr('样本不足')) : tr('该通道未录制');
      row.append(...[tr(streamNames[key]), target, measured, String(stats?.samples ?? 0)].map(value => text('td', value)));
      return row;
    }));
  } else setText('playRate', rateSummary(meta));
  playback.chart?.translate();
  for (const {key, field, caption} of playback.outputs) {
    caption.textContent = tr(streamNames[key]) + ' ' + tr(fieldNames[field]);
  }
  for (const {camera, image, caption} of playback.extraCameras) {
    caption.textContent = cameraLabel(camera);
    image.alt = caption.textContent;
  }
}

function renderMarkers() {
  const p = ui.play;
  const markers = p.meta.markers || [];
  const rows = $('playMarkers');
  const ticks = $('markerTicks');
  rows.replaceChildren();
  ticks.replaceChildren();
  ticks.hidden = !markers.length;
  setText('playMarkerCount', markers.length);
  if (!markers.length) rows.append(text('p',tr('本条录制没有标记点。'),'hint'));
  for (const marker of markers) {
    const label = tr('标记 {id} · {time}',{id:marker.id, time:clock(marker.t)});
    const jump = () => seekPlayback(marker.t);
    const tick = text('button','','markerTick');
    tick.type = 'button';
    tick.title = label;
    tick.setAttribute('aria-label',label);
    const fraction = p.meta.duration ? Math.min(1,Math.max(0,marker.t/p.meta.duration)) : 0;
    tick.style.left = (fraction * 100) + '%';
    tick.onclick = jump;
    ticks.append(tick);
    const row = text('div','','markerRow');
    const time = text('button',label,'link markerJump');
    time.onclick = jump;
    const note = text('span',marker.note || tr('无备注'),'markerText');
    note.classList.toggle('subtle', !marker.note);
    const edit = text('button',tr(marker.note ? '编辑备注' : '添加备注'),'link markerEdit');
    edit.onclick = () => editMarker(p, marker, label);
    row.append(time, note, edit);
    rows.append(row);
  }
}
let editingMarker = null;
function editMarker(play, marker, label) {
  play.playing = false;
  play.t = marker.t;
  updatePlayback();
  editingMarker = {play, marker, original:marker.note};
  setText('editMarkerLabel',label);
  $('editMarkerNote').value = marker.note;
  setText('markerEditError','');
  $('saveMarkerNote').disabled = !checkNote('editMarkerNote','editMarkerCount','markerEditError');
  $('markerEditDlg').showModal();
  $('editMarkerNote').focus();
}
$('editMarkerNote').oninput = () => {
  setText('markerEditError','');
  $('saveMarkerNote').disabled = !checkNote('editMarkerNote','editMarkerCount','markerEditError');
};
$('markerEditForm').onsubmit = async event => {
  event.preventDefault();
  const edit = editingMarker;
  if (!edit || $('saveMarkerNote').disabled || !checkNote('editMarkerNote','editMarkerCount','markerEditError')) return;
  const {play, marker, original} = edit;
  const input = $('editMarkerNote');
  const dialog = $('markerEditDlg');
  $('saveMarkerNote').disabled = true;
  input.readOnly = true;
  try {
    const {marker:saved} = await api('marker_note', {
      task:play.task, episode:play.meta.id, marker:marker.id, note:input.value, previous:original
    });
    marker.note = saved.note;
    if (ui.play === play) renderMarkers();
    if (editingMarker === edit) dialog.close();
  } catch (error) {
    if (editingMarker === edit) setText('markerEditError',errorText(error.message));
  } finally {
    input.readOnly = false;
    $('saveMarkerNote').disabled = false;
  }
};
$('markerEditDlg').onclose = () => {editingMarker = null;};

function updateReplayWrist(imageId, missingId, rows, playback) {
  const sample = latestAt(rows, playback.t);
  const image = $(imageId);
  image.hidden = !sample;
  $(missingId).hidden = Boolean(sample);
  setText(missingId, tr(rows.length ? '等待首帧' : '该通道未录制'));
  if (sample) {
    const src = `/api/records/${playback.task}/${playback.meta.id}/${sample.frame}`;
    if (image.getAttribute('src') !== src) image.src = src;
  }
}

function updatePlayback() {
  const p = ui.play;
  if (!p) return;
  const arm = latestAt(p.streams.arm_joints, p.t);
  const gripper = latestAt(p.streams.gripper, p.t);
  const session = latestAt(p.sessions, p.t);
  updateReplayWrist('playImage', 'cameraMissing', p.split ? p.streams.camera_left : p.streams.wrist_camera, p);
  if (p.dual) updateReplayWrist('playRightWristImage', 'playRightWristMissing', p.rightWrist, p);

  if (p.dual) updateReplayWrist('playHeadImage', 'playHeadMissing', p.head, p);
  const feedback = side => p.split ? {
    arm_joints: latestAt(p.streams['arm_joints_' + side], p.t)?.position,
    gripper: latestAt(p.streams['gripper_' + side], p.t)?.position,
  } : session?.arms?.[side];
  const left = feedback('left');
  const right = feedback('right');
  const position = p.dual ? left?.arm_joints : arm?.position;
  const poseReady = Boolean(position && (!p.dual || right?.arm_joints));
  $('playArm').hidden = !poseReady;
  $('poseMissing').hidden = poseReady;
  setText('poseMissing', p.hasPose ? tr('等待首个位置样本') : tr('本条未录制六轴位置，无法还原姿态'));
  if (poseReady) {
    const grip = p.dual ? left.gripper : gripper?.position;
    const rightPosition = p.dual ? [...right.arm_joints, right.gripper] : null;
    renderPlayback(position, grip ?? null, rightPosition);
  }
  for (const {key, field, output} of p.outputs) {
    const value = latestAt(p.streams[key], p.t)?.[field];
    const formatted = value == null ? '—' : [].concat(value).map(v => typeof v === 'number' ? v.toFixed(3) : v).join('　');
    if (output.textContent !== formatted) output.textContent = formatted;
  }
  for (const camera of p.extraCameras) {
    const sample = latestAt(camera.rows, p.t);
    camera.image.hidden = !sample;
    if (sample && camera.image.dataset.frame !== sample.frame) {
      camera.image.dataset.frame = sample.frame;
      camera.image.src = `/api/records/${p.task}/${p.meta.id}/${sample.frame}`;
    }
  }
  const details = Object.entries(session?.arms ?? {}).map(([name,state]) => {
    const values = [...(state.arm_joints ?? []), ...(state.gripper == null ? [] : [state.gripper])];
    return values.length ? `${armLabel(name)}: ${values.map(v => v.toFixed(3)).join(', ')}` : '';
  }).filter(Boolean);
  if (p.split) {
    for (const side of ['left','right']) {
      const sample = latestAt(p.streams['vr_' + side], p.t);
      const label = tr(streamNames['vr_' + side]);
      if (!sample) {
        details.push(label + ' · ' + tr(p.streams['vr_' + side].length ? '等待首帧' : '该通道未录制'));
        continue;
      }
      const values = [];
      if (typeof sample.tracking_valid === 'boolean') values.push(tr(sample.tracking_valid ? '已追踪' : '未追踪'));
      if (typeof sample.grip === 'boolean') values.push(tr(sample.grip ? '侧键按下' : '侧键松开'));
      if (Number.isFinite(sample.trigger)) values.push(tr('扳机') + ' ' + Math.round(sample.trigger * 100) + '%');
      if (sample.position) values.push(sample.position.map(value => value.toFixed(3)).join(', ') + ' m');
      details.push([label, ...values].join(' · '));
    }
  }
  if (session?.action) {
    for (const [arm, values] of Object.entries(session.action.targets)) {
      const action = tr(session.action.kind === 'cartesian' ? '笛卡尔动作' : '关节动作');
      details.push(`${tr('{arm} · {action}', {arm:armLabel(arm), action})}: ${values.map(v => v.toFixed(3)).join(', ')}`);
    }
  }
  $('playExtraState').hidden = !details.length;
  setText('playExtraState', details.join('\n'));
  p.chart?.update(p.t);
  $('timeline').value = p.t;
  setText('playTime', clock(p.t) + ' / ' + clock(p.meta.duration));
  setText('playToggle', p.playing ? tr('暂停') : tr('播放'));
}
function animate(now){const p=ui.play;if(!p)return;
  if(p.playing){if(p.last)p.t+=Math.max(0,(now-p.last)/1000)*Number($('speed').value);
    if(p.t>=p.meta.duration){p.t=p.meta.duration;p.playing=false;}updatePlayback();}
  p.last=now;requestAnimationFrame(animate);
}
$('playToggle').onclick=()=>{const p=ui.play;if(!p)return;if(p.t>=p.meta.duration)p.t=p.start;p.playing=!p.playing;p.last=0;updatePlayback();};
function seekPlayback(time) {
  if (!ui.play) return;
  ui.play.t = time;
  ui.play.last = 0;
  updatePlayback();
}
$('timeline').oninput = () => seekPlayback(Number($('timeline').value));
$('playDlg').onclose = () => {
  ui.play?.chart?.close();
  ui.play = null;
  $('playImage').removeAttribute('src');
};
window.addEventListener('resize',()=>{drawWorkbenchPose();if(ui.play)updatePlayback();});
// The switch is outside the modal dialogs, so it never discards a form draft.
$('language').onclick=()=>setLanguage(locale()==='en'?'zh-CN':'en');
document.addEventListener(LANGUAGE_CHANGE, () => {
  listTasks();
  listRecords();
  if (!$('libraryPage').hidden) loadDirectories(folderId).catch(error => setText('libraryError', errorText(error.message)));
  controls();
  updateJointReadout(ui.state);
  updateRail();
  views.refresh();
  refreshDivider();
  for(const msg of document.querySelectorAll('.modelMessage')) msg.textContent=tr(msg.dataset.caption);
  showWorkbenchError();
  if (!$('toast').hidden && toastContent) setText('toast',toastContent());
  updateControlDialog();
  showExportStatus();
  showOriginalExportStatus();
  if (ui.play) {
    translatePlayback();
    renderMarkers();
    updatePlayback();
  }
});
document.addEventListener('invalid',event=>{
  const input=event.target;
  if(typeof input.setCustomValidity!=='function')return;
  if(input.classList.contains('streamHz'))input.setCustomValidity(tr('请输入 {min}–{max} 之间的整数。', {min:input.min, max:input.max}));
  else if(input.validity.valueMissing)input.setCustomValidity(tr('请填写此项。'));
},true);
document.addEventListener('input',event=>event.target.setCustomValidity?.(''));
const controlDialog = $('workbenchDlg');
const exportDialog = $('lerobotExportDlg');
const originalExportDialog = $('originalExportDlg');
let originalExportRunning = false;
let originalExportStatus;
let controlRequestRunning = false;
let exportRequestRunning = false;
let exportTask = null;
let exportTaskName = '';
let exportId = null;
let exportEpisodes = [];
let exportSnapshot = null;
let exportFailure = null;
let exportPollError = null;
let controlCameraRefresh = 0;

function updateControlModeFields() {
  const vr = ui.state.vr_profile;
  $('controlHandRow').hidden = !vr;
}

function updateControlDialog() {
  const s = ui.state;
  const active = s.control?.mode;
  setText('workbenchControlsLabel', active ? tr('设备与控制 · {mode}', {mode:controlLabel(active)}) : tr('设备与控制'));
  if (!controlDialog.open) return;
  updateControlModeFields();
  const fault = s.device_fault || s.control?.error || s.error;
  setText('controlHandLabel', s.sku === 'dual' ? tr('会话操作手柄') : tr('控制手柄'));
  $('controlHand').disabled = s.sku === 'dual' || controlRequestRunning || Boolean(active || s.recording || s.drag);
  if (!controlRequestRunning) $('controlHand').value = s.vr_hand || 'right';
  setText('controlState', fault ? errorText(fault) : `${s.sku ? skuLabel(s.sku) : '—'} · ${s.control?.vr_home ? tr('正在回正') : active ? controlLabel(active) : s.drag ? tr('拖拽中') : tr('待机')}`);
  $('startControl').disabled = controlRequestRunning || Boolean(active || s.drag || s.recording || s.homing || s.device_fault ||
    !s.vr_profile);
  $('stopControl').disabled = controlRequestRunning || !active || Boolean(s.control?.vr_home);
  const locked = controlRequestRunning || Boolean(active || s.drag || s.recording || s.homing);
  $('kitProfile').disabled = locked;
  $('switchSku').disabled = locked || $('kitProfile').value === s.sku;
  $('controlState').classList.toggle('formerror', Boolean(fault));
  const table = $('controlArms');
  const arms = Object.entries(s.arms ?? {});
  if (table.rows.length !== arms.length) {
    table.replaceChildren(...arms.map(() => {
      const row = text('tr', '');
      row.append(text('th', ''), ...Array.from({length: 7}, () => text('td', '')));
      return row;
    }));
  }
  arms.forEach(([id, feedback], index) => {
    const cells = table.rows[index].cells;
    const values = [armLabel(id), ...feedback.position.map(value => value.toFixed(3))];
    values.forEach((value, i) => {
      if (cells[i].textContent !== value) cells[i].textContent = value;
    });
  });
  const cameras = $('controlCameras');
  const names = (s.camera_roles ?? []).filter(name => s.cameras?.includes(name));
  const cameraKey = `${locale()}:${names.join(',')}`;
  if (cameras.dataset.names !== cameraKey) {
    cameras.dataset.names = cameraKey;
    cameras.replaceChildren(...names.map(name => {
      const figure = text('figure', '');
      const image = new Image();
      image.alt = cameraLabel(name);
      image.dataset.camera = name;
      figure.append(text('figcaption', image.alt), image);
      return figure;
    }));
  }
  if (Date.now() - controlCameraRefresh > 400) {
    controlCameraRefresh = Date.now();
    for (const image of cameras.querySelectorAll('img')) {
      image.src = `/api/camera/${encodeURIComponent(image.dataset.camera)}?v=${controlCameraRefresh}`;
    }
  }
}

async function sendControl(command, payload) {
  if (controlRequestRunning) return;
  controlRequestRunning = true;
  controls();
  updateControlDialog();
  try {
    await api(command, payload);
    await sync();
  } catch (error) {
    toast(error.message);
  } finally {
    controlRequestRunning = false;
    controls();
    updateControlDialog();
  }
}

$('workbenchControls').onclick = () => {
  const profileSelect = $('kitProfile');
  profileSelect.value = ui.state.sku || 'single';
  if (profileSelect.selectedIndex < 0) profileSelect.selectedIndex = 0;
  controlDialog.showModal();
  updateControlModeFields();
  updateControlDialog();
};
$('kitProfile').onchange = updateControlDialog;
$('switchSku').onclick = () => {
  const profile = $('kitProfile').value;
  // Return to simulation on profile change. The existing device dialog handles
  // the explicit physical connection confirmation for the new profile.
  sendControl('sku', {profile, mode:'demo'});
};
$('controlHand').onchange = () => sendControl('vr_hand', {side:$('controlHand').value});
function startSelectedControl(mode) {
  if (ui.state.mode === 'hardware' && !window.confirm(tr('确认设备周围安全并启动真机控制？'))) return;
  return sendControl('control_start', {mode, side:$('controlHand').value});
}
$('startControl').onclick = () => startSelectedControl('vr');
$('teleopToggle').onclick = () => {
  if (ui.state.control?.mode === 'vr') return sendControl('control_stop', {});
  return startSelectedControl('vr');
};
$('stopControl').onclick = () => sendControl('control_stop', {});

function showExportProgress(status) {
  const p = status.progress || {};
  const bar = $('lerobotBar');
  let stage = tr('正在加载录制数据…');
  let percent = null;
  if (status.state === 'done') {
    stage = tr('导出完成');
    percent = 100;
  } else if (p.stage === 'frames') {
    stage = tr('正在处理数据帧 {done} / {total}', {done:p.frames_done, total:p.frames_total});
    percent = Math.floor(100 * p.frames_done / p.frames_total);
  } else if (p.stage === 'encoding') stage = tr('正在编码视频…');
  else if (p.stage === 'saving') stage = tr('正在保存录制数据…');
  else if (p.stage === 'finalizing') stage = tr('正在保存数据集…');
  if (percent === null) bar.removeAttribute('value');
  else bar.value = percent;
  setText('lerobotStage', stage);
  setText('lerobotPercent', percent === null ? '' : `${percent}%`);
  setText('lerobotCurrent', p.episode ? tr('第 {number} / {count} 条 · {episode}', {
    number:p.episode_number, count:p.episode_count, episode:p.episode,
  }) : '');
  setText('lerobotElapsed', tr('已耗时 {time}', {time:clock(status.elapsed_s).split('.')[0]}));
}

function showExportStatus() {
  if (!exportDialog.open) return;
  const scope = tr('已选录制：{ids}', {ids:exportEpisodes.join(locale() === 'en' ? ', ' : '、')});
  setText('lerobotExportScope', `${exportTaskName} · ${scope}`);
  const status = exportSnapshot;
  const running = status?.state === 'running';
  const done = status?.state === 'done' && status.id === exportId;
  $('lerobotFps').disabled = running;
  $('lerobotProgress').hidden = !!exportFailure || !(running || done);
  if (!$('lerobotProgress').hidden) showExportProgress(status);
  let caption = '';
  if (exportFailure || exportPollError) caption = errorText(exportFailure || exportPollError);
  else if (done) {
    caption = tr('数据集目录：{path}', {path:'\n' + status.directory});
  } else if (status?.id === exportId && status.state === 'failed') {
    caption = exportErrorText(status.error || 'LeRobot 导出失败。');
  }
  setText('lerobotExportStatus', caption);
}

async function updateExportStatus() {
  if (exportRequestRunning || !exportDialog.open) return;
  exportRequestRunning = true;
  try {
    const status = await api('lerobot/status');
    exportPollError = null;
    exportSnapshot = status;
    $('lerobotStart').disabled = status.state === 'running';
    $('lerobotOpen').disabled = status.state !== 'done' || status.id !== exportId;
  } catch (error) {
    exportPollError = error.message;
  } finally {
    exportRequestRunning = false;
    showExportStatus();
  }
}
function showOriginalExportStatus() {
  if (!originalExportDialog.open) return;
  const {total, processed, error} = originalExportStatus;
  const bar = $('originalExportBar');
  bar.hidden = Boolean(error);
  $('originalExportClose').hidden = originalExportRunning;
  if (error) {
    setText('originalExportStatus', errorText(error));
  } else if (total > 0) {
    const percent = Math.min(99, Math.floor(100 * processed / total));
    bar.value = percent;
    setText('originalExportStatus', tr('正在打包原始录制… {percent}%', {percent}));
  } else {
    bar.removeAttribute('value');
    setText('originalExportStatus', tr('正在准备原始录制…'));
  }
}
originalExportDialog.addEventListener('cancel', event => {
  if (originalExportRunning) event.preventDefault();
});
$('exportOriginal').onclick = async () => {
  if (ui.busy || originalExportRunning || !folderId || !folderSelected.size) return;
  originalExportRunning = true;
  originalExportStatus = {};
  originalExportDialog.showModal();
  showOriginalExportStatus();
  try {
    const job = await api('original-export', {task:folderId, ids:[...folderSelected]});
    const path = `original-export/${encodeURIComponent(job.id)}`;
    do {
      originalExportStatus = await api(path);
      showOriginalExportStatus();
      if (originalExportStatus.state === 'running') await new Promise(resolve => setTimeout(resolve, 400));
    } while (originalExportStatus.state === 'running');
    if (originalExportStatus.state !== 'done') throw Error(originalExportStatus.error || '原始录制导出失败，请检查终端日志。');
    const link = document.createElement('a');
    link.href = `/api/${path}/download`;
    link.download = originalExportStatus.filename;
    document.body.append(link);
    link.click();
    link.remove();
    originalExportDialog.close();
    toast('已开始下载原始录制。');
  } catch (error) {
    originalExportStatus = {error:error.message};
  } finally {
    originalExportRunning = false;
    showOriginalExportStatus();
  }
};
$('exportLeRobot').onclick = () => {
  if (!folderId || !folderRecords.length || !folderSelected.size) return;
  const selected = [...folderSelected].sort();
  if (exportTask !== folderId || exportEpisodes.length !== selected.length ||
      selected.some((id, i) => id !== exportEpisodes[i])) exportId = null;
  exportTask = folderId;
  exportTaskName = $('folderName').textContent;
  exportEpisodes = selected;
  exportFailure = null;
  exportPollError = null;
  exportDialog.showModal();
  showExportStatus();
  updateExportStatus();
};
$('lerobotStart').onclick = async () => {
  if (!exportEpisodes.length || exportRequestRunning || !$('lerobotFps').reportValidity()) return;
  exportRequestRunning = true;
  exportFailure = null;
  exportPollError = null;
  $('lerobotStart').disabled = true;
  $('lerobotOpen').disabled = true;
  try {
    exportSnapshot = await api('lerobot/export', {task:exportTask, ids:exportEpisodes, fps:$('lerobotFps').valueAsNumber});
    exportId = exportSnapshot.id;
  } catch (error) {
    exportFailure = error.message;
    $('lerobotStart').disabled = false;
  } finally {
    exportRequestRunning = false;
    showExportStatus();
  }
};
$('lerobotOpen').onclick = () => api('lerobot/open', {task:exportTask, id:exportId}).catch(error => toast(error.message));
setInterval(() => {
  updateControlDialog();
  updateExportStatus();
}, 400);

controls();
await poll();
setInterval(poll, 100);
pollPreview();
setInterval(pollPreview, 50);
