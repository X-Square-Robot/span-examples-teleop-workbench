import { preferenceKey } from './preferences.js';
import { skuLabel, t } from './i18n.js';
import { createDualPreview } from './scene.js';

const byId = id => document.getElementById(id);

export function setupViews(onChange, makeRenderer) {
  const singleDeck = byId('singleDeck');
  const dualDeck = byId('dualDeck');
  const tiles = [...dualDeck.querySelectorAll('[data-view]')];
  const nodes = {
    left: byId('dualLeft'), head: byId('dualHead'),
    right: byId('dualRight'), pose: byId('dualPose')
  };
  const modeButton = byId('dualMode');
  const errorKey = '双臂模拟画面加载失败，请检查浏览器的 3D 支持。';
  let dual = false;
  let live = false;
  let drawLive;
  let sku = 'single';
  const sources = {
    single: {pose:'机械臂仿真', camera:'腕部相机'},
    dual: {left:'左腕相机', head:'头部相机', right:'右腕相机', pose:'双臂姿态'}
  };
  const visibility = {single:{}, dual:{}};
  const preference = preferenceKey('visible-views');
  try {
    const saved = JSON.parse(localStorage.getItem(preference));
    for (const mode of Object.keys(sources)) {
      for (const key of Object.keys(sources[mode])) {
        if (typeof saved?.[mode]?.[key] === 'boolean') visibility[mode][key] = saved[mode][key];
      }
    }
  } catch { /* Display preferences are optional. */ }
  const settings = byId('viewSettings');
  const sourceList = byId('viewSources');
  const modeKey = () => dual || live ? 'dual' : 'single';
  function isVisible(key) { return visibility[modeKey()][key] !== false; }
  let primary = 'pose';
  let layout = 'quad';
  let focus = 'head';
  let renderer;
  let loading;
  let loadError = false;

  function showLoadStatus() {
    const message = byId('previewLoading');
    message.hidden = !dual || (!loading && !loadError);
    message.textContent = loadError ? t(errorKey) : t('正在加载模拟画面…');
  }

  function updateSingle() {
    const swap = byId('camSwap');
    const poseVisible = visibility.single.pose !== false;
    const cameraVisible = visibility.single.camera !== false;
    const both = poseVisible && cameraVisible;
    const main = both ? primary : (poseVisible ? 'pose' : 'camera');
    singleDeck.dataset.primary = main;
    singleDeck.classList.toggle('wristLayout', sku === 'dual' && both);
    byId('poseTile').hidden = !poseVisible;
    byId('cameraBox').hidden = !cameraVisible;
    byId('focusCamera').hidden = !both || main === 'camera';
    byId('focusPose').hidden = !both || main === 'pose';
    swap.disabled = !both;
    swap.title = t('交换主视图');
    swap.setAttribute('aria-label', swap.title);
  }

  function updateLayout() {
    const visible = tiles.filter(tile => visibility.dual[tile.dataset.view] !== false);
    const count = visible.length;
    if (count && !visible.some(tile => tile.dataset.view === focus)) focus = visible[0].dataset.view;
    const effective = count <= 1 ? 'quad' : layout;
    dualDeck.dataset.count = count;
    dualDeck.dataset.layout = effective;
    dualDeck.style.setProperty('--view-secondary-count',Math.max(1, count - 1));
    for (const [id, value, label] of [
      ['quadLayout','quad',count === 4 ? '四宫格' : '均分布局'],
      ['focusLayout','focus',count === 4 ? '一大三小' : '主次布局']
    ]) {
      const button = byId(id);
      button.disabled = count <= 1;
      button.setAttribute('aria-pressed', String(effective === value));
      button.title = t(label);
      button.setAttribute('aria-label', button.title);
      button.querySelector('span').textContent = button.title;
    }
    for (const tile of tiles) {
      tile.hidden = !visible.includes(tile);
      const isPrimary = effective === 'focus' && tile.dataset.view === focus;
      tile.classList.toggle('isPrimary', isPrimary);
      tile.setAttribute('aria-pressed', String(isPrimary));
      const label = t(sources.dual[tile.dataset.view]);
      tile.querySelector('.tileLabel span').textContent = label;
      tile.title = t(isPrimary ? '当前主视图：{view}' : '放大{view}', {view:label});
      tile.setAttribute('aria-label', tile.title);
    }
  }

  function renderSources() {
    sourceList.replaceChildren();
    for (const [key,label] of Object.entries(sources[modeKey()])) {
      const row = document.createElement('label');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.value = key;
      checkbox.checked = isVisible(key);
      row.append(checkbox, document.createTextNode(t(label)));
      sourceList.append(row);
    }
  }

  function updateDisplay() {
    const hasView = Object.keys(sources[modeKey()]).some(isVisible);
    singleDeck.hidden = dual || live || !hasView;
    dualDeck.hidden = !(dual || live) || !hasView;
    byId('viewEmpty').hidden = hasView;
    updateSingle();
    updateLayout();
  }

  function refresh() {
    byId('singleMode').setAttribute('aria-pressed', String(!dual));
    byId('singleMode').textContent = skuLabel(sku);
    modeButton.setAttribute('aria-pressed', String(dual));
    byId('armVariant').textContent = dual ? t('双臂预览') : skuLabel(sku);
    byId('recordListTitle').textContent = t('最近录制');
    renderSources();
    byId('visionPane').classList.toggle('dualVision', live);
    byId('visionModelName').textContent = live ? 'SPAN Arm-6A × 2' : 'SPAN Arm-6A';
    byId('overallViewLabel').textContent = t('整体视角');
    byId('viewSettingsLabel').textContent = t(live ? '显示视角' : '影像设置');
    byId('viewSettingsToggle').title = byId('viewSettingsLabel').textContent;
    byId('viewSettingsToggle').setAttribute('aria-label', byId('viewSettingsLabel').textContent);
    byId('singleTools').hidden = dual || live;
    byId('dualTools').hidden = !(dual || live);
    byId('joints').hidden = dual;
    byId('previewCaption').hidden = !dual;
    byId('previewControlHint').hidden = !dual;
    updateDisplay();
    showLoadStatus();
  }

  function selectMode(next) {
    if (next === dual || (next && modeButton.disabled)) return;
    settings.open = false;
    dual = next;
    loadError = false;
    refresh();
    if (dual && !loading) {
      loading = createDualPreview(nodes).then(instance => {
        if (dual) renderer = instance;
        else instance.dispose();
      }).catch(error => { console.error('Failed to load the dual-arm demo view:', error); loadError = dual; }).finally(() => {
        loading = null;
        showLoadStatus();
      });
      showLoadStatus();
    } else if (!dual && renderer) {
      renderer.dispose();
      renderer = null;
    }
  }

  function changeMode(next) {
    selectMode(next);
    onChange();
  }

  function setPrimary(view) {
    primary = view;
    updateSingle();
    onChange();
  }

  byId('singleMode').onclick = () => changeMode(false);
  modeButton.onclick = () => changeMode(true);
  byId('focusPose').onclick = () => setPrimary('pose');
  byId('focusCamera').onclick = () => setPrimary('camera');
  byId('camSwap').onclick = () => setPrimary(primary === 'camera' ? 'pose' : 'camera');
  sourceList.addEventListener('change', event => {
    const {value,checked} = event.target;
    if (!Object.hasOwn(sources[modeKey()], value)) return;
    visibility[modeKey()][value] = checked;
    try { localStorage.setItem(preference, JSON.stringify(visibility)); } catch { /* In-memory settings still apply. */ }
    updateDisplay();
    onChange();
  });
  const choose = byId('chooseViews');
  choose.onclick = () => {
    settings.open = true;
    sourceList.querySelector('input').focus();
  };
  // Space operates the focused display control even while a recording accepts marker shortcuts.
  for (const control of [settings,choose]) control.addEventListener('keydown', event => {
    if (event.code === 'Space') event.stopPropagation();
  });
  settings.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    settings.open = false;
    byId('viewSettingsToggle').focus();
  });
  document.addEventListener('pointerdown', event => {
    if (settings.open && !settings.contains(event.target)) settings.open = false;
  });
  settings.addEventListener('focusout', event => {
    if (event.relatedTarget && !settings.contains(event.relatedTarget)) settings.open = false;
  });
  byId('quadLayout').onclick = () => { layout = 'quad'; updateLayout(); };
  byId('focusLayout').onclick = () => { layout = 'focus'; updateLayout(); };
  for (const tile of tiles) {
    tile.onclick = () => {
      focus = tile.dataset.view;
      layout = 'focus';
      updateLayout();
    };
  }
  refresh();
  return {
    refresh,
    get preview() { return dual; },
    get showCamera() { return !dual && !live && isVisible('camera'); },
    get showPose() { return !dual && !live && isVisible('pose'); },
    sync(state, connected) {
      const nextSku = state.sku || 'single';
      if (sku !== nextSku) {
        sku = nextSku;
        updateSingle();
      }
      const activeDual = sku === 'dual';
      if (activeDual !== live) {
        if (activeDual && dual) selectMode(false);
        live = activeDual;
        refresh();
      }
      const label = skuLabel(sku);
      byId('visionMode').textContent = t(state.mode === 'hardware' ? '真机模式' : '仿真模式');
      byId('singleMode').textContent = label;
      const idleDemo = connected && state.mode === 'demo' && !state.drag && !state.recording && !state.homing;
      if (dual && !idleDemo) selectMode(false);
      if (!dual) byId('armVariant').textContent = label;
    },
    updateLive(state, connected) {
      const demoHead = live && connected && state.mode === 'demo' && isVisible('head');
      byId('dualDemoHead').hidden = !demoHead;
      byId('dualDemoHeadLabel').hidden = !demoHead;
      byId('dualDemoHeadLabel').textContent = t('模拟画面');
      for (const [role, name] of [['left','Left'], ['head','Head'], ['right','Right']]) {
        const image = byId('dualLive' + name);
        const missing = byId('dualMissing' + name);
        nodes[role].hidden = !dual;
        const ready = live && connected && isVisible(role) && !(role === 'head' && demoHead) && state.cameras?.includes(role);
        image.hidden = !ready;
        missing.hidden = !live || Boolean(ready) || (role === 'head' && demoHead);
        missing.textContent = t(role === 'head' && !state.camera_roles?.includes('head') ? '头部相机未配置' : '相机未就绪');
        missing.title = state.camera_errors?.[role] || '';
        const serial = state.camera_serials?.[role];
        if (!ready) {
          if (image.hasAttribute('src')) image.removeAttribute('src');
          delete image.dataset.serial;
        } else if (serial != null && image.dataset.serial !== String(serial) &&
                   (!image.hasAttribute('src') || image.complete)) {
          image.dataset.serial = serial;
          image.src = `/api/camera/${role}?v=${serial}`;
        }
      }
      const left = state.arms?.left?.position;
      const right = state.arms?.right?.position;
      const pose = byId('dualLivePose');
      const poseReady = live && connected && isVisible('pose') && left && right;
      nodes.pose.hidden = !dual;
      pose.hidden = !poseReady;
      const missingPose = byId('dualMissingPose');
      missingPose.hidden = !live || Boolean(poseReady);
      missingPose.textContent = t('双臂反馈未就绪');
      if (poseReady) {
        drawLive ??= makeRenderer(pose);
        drawLive(left.slice(0, 6), left[6], right);
      }
    }
  };
}
