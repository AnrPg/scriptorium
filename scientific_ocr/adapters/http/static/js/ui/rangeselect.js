// Shift+click selects a RANGE in any list of checkboxes, everywhere in the app (as in a file manager): click one
// box (the anchor), Shift+click another — every box between them takes the state of the one just clicked. The anchor
// stays (Shift+click again re-ranges from it) and survives a list that redraws itself after each click (kept by the
// list's key and the box's position). One mechanism for every list, present and future: a list may name itself with
// data-range-list="…"; otherwise its container is the nearest element holding several checkboxes. Switches
// (role="switch") and boxes marked data-norange are not list items. The list's own handlers do the rest: each box
// in the range is clicked as if by hand (so its state, counters and requests are exactly those of a click).
const anchors = new Map();                  // list key -> index of the anchor box
let replaying = false;

const BOX = 'input[type=checkbox]:not([role=switch]):not([data-norange])';
function listOf(cb) {
  const named = cb.closest('[data-range-list]');
  if (named) return named;
  for (let p = cb.parentElement; p && p !== document.body; p = p.parentElement)
    if (p.querySelectorAll(BOX).length > 1) return p;
  return null;
}
const keyOf = (list) => list.dataset.rangeList || `${location.hash.split('?')[0]}|${list.tagName}.${list.className}`;

export function installRangeSelect() {
  document.addEventListener('click', (e) => {
    if (replaying) return;
    const cb = e.target instanceof Element && e.target.matches(BOX) ? e.target : null;
    if (!cb) return;
    const list = listOf(cb);
    if (!list) return;
    const boxes = [...list.querySelectorAll(BOX)], i = boxes.indexOf(cb), key = keyOf(list);
    if (!e.shiftKey || !anchors.has(key)) { anchors.set(key, i); return; }
    const a = Math.min(anchors.get(key), boxes.length - 1), state = cb.checked;     // the click already toggled it
    const range = boxes.slice(Math.min(a, i), Math.max(a, i) + 1).filter(x => x !== cb && !x.disabled && x.checked !== state);
    setTimeout(() => {                      // after the clicked box's own handler (which may redraw the list)
      replaying = true;
      try { for (const x of range) x.click(); } finally { replaying = false; }
    });
  }, true);
}
