// Copy a previous drag-teaching preference only when its source is unambiguous.
// Leave the original in place so switching back to an older build is safe.
export function preferenceKey(name) {
  const key = `span-vr-workbench.${name}`;
  try {
    if (localStorage.getItem(key) === null) {
      const previous = Object.keys(localStorage).filter(k => k.endsWith(`-drag-teaching.${name}`));
      if (previous.length === 1) {
        const value = localStorage.getItem(previous[0]);
        if (value !== null) localStorage.setItem(key, value);
      }
    }
  } catch { /* Preferences are optional when browser storage is unavailable. */ }
  return key;
}
