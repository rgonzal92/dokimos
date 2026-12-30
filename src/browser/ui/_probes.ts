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
export const textFits = `el => {
    const walk = document.createTreeWalker(el), range = document.createRange();
    let remaining = 1000, ancestors = 10000;
    for (let node; (node = walk.nextNode());) {
        if (!remaining--) return false;
        if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
        range.selectNodeContents(node);
        const rect = range.getBoundingClientRect();
        if (!rect.width && !rect.height) continue;
        if (rect.left < 0 || rect.top < 0 || rect.right > innerWidth || rect.bottom > innerHeight)
            return false;
        for (let box = node.parentElement; box; box = box.parentElement || box.getRootNode().host) {
            if (!ancestors--) return false;
            const style = getComputedStyle(box);
            if (style.clipPath !== 'none' || style.clip !== 'auto' || style.maskImage !== 'none' ||
                style.opacity === '0') return false;
            if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
            const clip = box.getBoundingClientRect();
            const left = clip.left + box.clientLeft, top = clip.top + box.clientTop;
            if (style.overflowX !== 'visible' &&
                (rect.left < left || rect.right > left + box.clientWidth)) return false;
            if (style.overflowY !== 'visible' &&
                (rect.top < top || rect.bottom > top + box.clientHeight)) return false;
        }
    }
    return true;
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
export const visible = `async (el, text) => {
    const clearOfPanels = box => {
        const roots = [el];
        let remaining = 1000;
        for (const root of roots) {
            if (root.shadowRoot) roots.push(root.shadowRoot);
            const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
            for (let node; (node = walk.nextNode());) {
                if (!remaining--) return false;
                if (node.shadowRoot) roots.push(node.shadowRoot);
                const panelStyle = getComputedStyle(node);
                if (!['absolute', 'fixed'].includes(panelStyle.position)) continue;
                const painted = panelStyle.backgroundColor !== 'rgba(0, 0, 0, 0)' ||
                    panelStyle.backgroundImage !== 'none' || panelStyle.backdropFilter !== 'none' ||
                    Boolean(node.textContent?.trim());
                if (!painted) continue;
                const panel = node.getBoundingClientRect();
                if (panel.left <= box.left && panel.top <= box.top && panel.right >= box.right &&
                    panel.bottom >= box.bottom &&
                    node.checkVisibility({visibilityProperty:true, opacityProperty:true})) return false;
            }
        }
        return true;
    };
    const textFits = TEXT_FITS;
    const observe = target => new Promise(resolve => {
        const observer = new IntersectionObserver(([entry]) => {
            observer.disconnect();
            resolve(entry);
        }, {trackVisibility:true, delay:100});
        observer.observe(target);
    });
    const clearInDocument = (box, popover) => {
        const walk = document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT);
        let elements = 0;
        for (let node; (node = walk.nextNode());) {
            if (++elements > 1000 || node.shadowRoot) return false;
            if (popover && node !== popover && node.matches(':modal,:fullscreen,:popover-open'))
                return false;
            const style = getComputedStyle(node);
            if (style.filter !== 'none' || style.transform !== 'none' || style.clipPath !== 'none' ||
                style.maskImage !== 'none' || style.boxShadow !== 'none' || style.clip !== 'auto' ||
                ['::before','::after'].some(p => getComputedStyle(node,p).content !== 'none')) return false;
            if (node.contains(el)) {
                if (style.opacity !== '1') return false;
                continue;
            }
            if (popover && (style.outlineStyle !== 'none' || style.textShadow !== 'none' ||
                style.borderImageSource !== 'none')) return false;
            const other = node.getBoundingClientRect();
            if (other.left < box.right && other.right > box.left &&
                other.top < box.bottom && other.bottom > box.top) return false;
        }
        return elements;
    };
    const entry = await observe(el);
    const box = entry.boundingClientRect, clip = entry.intersectionRect;
    if (entry.intersectionRatio !== 1 || !box.width || !box.height || !clearOfPanels(box) ||
        (text && !textFits(el))) return false;
    if (entry.isVisible) return true;
    const offset = Math.max(Math.abs(box.x - clip.x), Math.abs(box.y - clip.y));
    const target = el.popoverTargetElement;
    const popover = window === top && target?.matches(':popover-open') ? target : null;
    if (!popover && (window === top || offset > 0.5)) return false;
    if (!document.contains(el) || !el.checkVisibility({opacityProperty:true, visibilityProperty:true}))
        return false;
    if (popover) {
        const elements = clearInDocument(box, popover);
        if (!elements) return false;
        const mask = getComputedStyle(popover, '::backdrop');
        if (mask.backgroundColor !== 'rgba(0, 0, 0, 0)' || mask.content !== 'normal' ||
            [mask.backgroundImage, mask.backdropFilter, mask.filter, mask.boxShadow, mask.borderStyle,
             mask.borderImageSource, mask.outlineStyle].some(value => value !== 'none')) return false;
        return {elements};
    }
    for (let a = el; a; a = a.parentElement || a.getRootNode().host) {
        const style = getComputedStyle(a);
        if (style.opacity !== '1' || style.clipPath !== 'none' || style.clip !== 'auto' ||
            style.maskImage !== 'none') return false;
    }
    return 'fractional';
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
