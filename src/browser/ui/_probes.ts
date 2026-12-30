import type { Point } from "../_frames.ts";

export const interactive = `el => {
    if (!el.isConnected || getComputedStyle(el).interactivity === 'inert') return false;
    let node = el;
    for (let depth = 0; node && depth < 128; depth++) {
        if (node.hasAttribute('inert')) return false;
        if (node.matches('dialog:modal')) return true;
        node = node.assignedSlot || node.parentElement || node.getRootNode().host;
    }
    return !node && !document.querySelector('dialog:modal');
}`;
export const pathOf = `el => {
    const path = [];
    while (el && path.length <= 128) {
        if (el.parentNode) {
            path.push(Array.prototype.indexOf.call(el.parentNode.children,el));
            el = el.parentNode;
        } else if (el.host) {
            path.push(-1);
            el = el.host;
        } else if (el.defaultView?.frameElement) {
            path.push(-2);
            el = el.defaultView.frameElement;
        } else break;
    }
    return path.reverse();
}`;
export const checked = `el => {
    if (!el.matches('input, textarea, select') && !el.isContentEditable) {
        const control = el.closest('button, [role=button], [role=checkbox], [role=radio]');
        if (control) el = control;
        else if (!el.matches('a, option, optgroup, [role=link]')) el = el.closest('label')?.control || el;
    }
    if (el instanceof HTMLInputElement && ['checkbox', 'radio'].includes(el.type))
        return el.indeterminate ? 'mixed' : el.checked;
    const roleOf = EXPLICIT_ROLE;
    const role = roleOf(el) || (el.matches('option') ? 'option' : null);
    const checkable = ['checkbox', 'menuitemcheckbox', 'option', 'radio', 'switch',
                       'menuitemradio', 'treeitem'];
    if (!checkable.includes(role)) throw new Error();
    const checked = el.getAttribute('aria-checked')?.toLowerCase();
    if (['option', 'treeitem'].includes(role) && !['true', 'false', 'mixed'].includes(checked))
        throw new Error();
    return checked === 'mixed' ? 'mixed' : checked === 'true';
}`;
export const buttonState = `(el, state) => {
    if (state === 'expanded') {
        if (el.matches('details > summary:first-of-type')) return el.parentElement.open;
        const target = el.popoverTargetElement;
        if (target?.popover != null && el.matches(':enabled') &&
            ['button', 'submit', 'reset'].includes(el.type) && !(el.form && el.type === 'submit'))
            return target.matches(':popover-open');
    }
    return el.getAttribute('aria-' + state)?.toLowerCase() === 'true';
}`;
export function reachable(el: Node, point: Point | null): Partial<Point> | null {
  if (!(el instanceof Element)) return null;
  const target = el.closest("button, [role=button], a, [role=link]") || el;
  if (!point) {
    const rect = [...el.getClientRects()].find((box) => box.width && box.height);
    if (!rect) return {};
    point = {
      x: (Math.max(rect.left, 0) + Math.min(rect.right, innerWidth)) / 2,
      y: (Math.max(rect.top, 0) + Math.min(rect.bottom, innerHeight)) / 2,
    };
  }
  let hit = document.elementFromPoint(point.x, point.y);
  for (let depth = 0; hit?.shadowRoot && depth < 128; depth++) {
    const inner: Element | null = hit.shadowRoot.elementFromPoint(point.x, point.y);
    if (!inner || inner === hit) break;
    hit = inner;
  }
  for (let depth = 0; hit && depth < 1000; depth++) {
    if (hit === target) return point;
    const root = hit.getRootNode();
    hit = hit.assignedSlot ?? hit.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  }
  return null;
}
export const pressed = `el => {
    const target = el.closest('button, [role=button], a, [role=link]') || el;
    const page = el.ownerDocument.defaultView;
    let stop;
    const arrived = new Promise(resolve => {
        const seen = event => { if (event.isTrusted && event.composedPath().includes(target)) resolve(true); };
        page.addEventListener('pointerdown', seen, true);
        stop = () => { page.removeEventListener('pointerdown', seen, true); resolve(false); };
    });
    return {arrived, stop};
}`;
