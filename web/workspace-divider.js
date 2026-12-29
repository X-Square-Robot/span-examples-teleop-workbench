import { preferenceKey } from './preferences.js';
import {t} from './i18n.js';

export function setupWorkspaceDivider() {
  const handle = document.getElementById('workspaceDivider');
  const workspace = handle.parentElement;
  const controls = workspace.querySelector('.ctrlcol');
  const readout = handle.querySelector('.splitReadout');
  const storageKey = preferenceKey('workspace-split');
  let share = 0;
  let drag = null;

  function layout() {
    const gutter = handle.getBoundingClientRect().width;
    const bounds = workspace.getBoundingClientRect();
    const width = bounds.width - gutter;
    if (!gutter || width <= 0) return null;
    return {width, gutter, edge: bounds.right, minimum: parseFloat(getComputedStyle(controls).minWidth) / width};
  }

  function refresh() {
    handle.setAttribute('aria-label', t('影像区宽度'));
    handle.title = t('拖动或按左右方向键调整宽度，双击恢复默认布局');
    const bounds = layout();
    if (!bounds) return;
    const right = Math.round(100 * Math.max(share, bounds.minimum));
    const left = 100 - right;
    const text = t('影像 {view}% · 交互 {controls}%', {view: left, controls: right});
    readout.textContent = text;
    handle.setAttribute('aria-valuemax', String(100 - Math.round(100 * bounds.minimum)));
    handle.setAttribute('aria-valuenow', String(left));
    handle.setAttribute('aria-valuetext', text);
  }

  function apply(value) {
    share = value;
    workspace.style.setProperty('--right-share', String(share));
    refresh();
  }

  function clamp(value, minimum) {
    return value <= minimum + 0.00002 ? 0 : Math.min(value, 0.5);
  }

  function save() {
    try {
      // Store zero on reset so a previous layout is not imported again.
      localStorage.setItem(storageKey, String(share));
    } catch { /* The divider still works when browser storage is unavailable. */ }
  }

  try {
    const saved = Number(localStorage.getItem(storageKey));
    if (Number.isFinite(saved) && saved > 0 && saved <= 0.5) share = saved;
  } catch { /* Use the original layout. */ }
  apply(share);

  handle.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0 || drag) return;
    const grip = handle.getBoundingClientRect();
    drag = {id: event.pointerId, start: share, offset: grip.left + grip.width / 2 - event.clientX};
    handle.setPointerCapture(event.pointerId);
    handle.focus({preventScroll: true});
    handle.setAttribute('data-dragging', '');
    event.preventDefault();
  });

  function move(event) {
    if (drag?.id !== event.pointerId) return;
    const bounds = layout();
    if (!bounds) return;
    const pixels = bounds.edge - event.clientX - drag.offset - bounds.gutter / 2;
    apply(clamp(pixels / bounds.width, bounds.minimum));
  }

  function finish(event) {
    if (drag?.id !== event.pointerId) return;
    if (event.type === 'pointerup') {
      move(event);
      save();
    } else {
      apply(drag.start);
    }
    drag = null;
    handle.removeAttribute('data-dragging');
    if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
  }
  handle.addEventListener('pointermove', move);
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    handle.addEventListener(type, finish);
  }

  handle.addEventListener('dblclick', () => { apply(0); save(); });
  handle.addEventListener('keydown', event => {
    const bounds = layout();
    if (!bounds) return;
    const current = Math.max(bounds.minimum, share);
    const targets = {ArrowLeft: current + 0.02, ArrowRight: current - 0.02, Home: 0.5, End: 0};
    if (!Object.hasOwn(targets, event.key)) return;
    event.preventDefault();
    apply(clamp(targets[event.key], bounds.minimum));
    save();
  });

  const observer = new ResizeObserver(refresh);
  observer.observe(workspace);
  observer.observe(controls);
  return refresh;
}
