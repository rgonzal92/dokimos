import { routeHash } from "../_capture.ts";
import { interactive } from "./_probes.ts";

const usable = `el => (${interactive})(el) && !el.matches(':disabled') &&
    !el.closest('[aria-disabled=true i]') &&
    el.checkVisibility({visibilityProperty:true, opacityProperty:true}) &&
    el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0`;
export const locate = `path => {
    let el = document;
    for (const i of path) {
        el = i === -1 ? el.shadowRoot : i === -2 ? el.contentDocument : el.children[i];
        if (!el) return null;
    }
    return el;
}`;
export const listens = `path => {
    let el = (${locate})(path);
    if (!el) return true;
    for (let n=0; el && n<=128; n++) {
        if (getEventListeners(el).beforeinput) return true;
        el = el.parentNode || el.host || el.defaultView;
    }
    return false;
}`;
const editable = `el => (${usable})(el) && !el.matches('[readonly]') &&
    !el.closest('[aria-readonly=true i]') && (el.matches('input,textarea') || el.isContentEditable)`;
const textField = `el => ['email','number','password','search','tel','text','url','textarea'].includes(el.type)`;
export const inputKind = `(el, value) => {
    const direct = ['color','date','time','datetime-local','month','range','week'].includes(el.type);
    const text = (${textField})(el);
    if (!direct && !text && !el.isContentEditable) return "rejected";
    if (el.type === "number" && isNaN(Number(value))) return "rejected";
    if (direct) {
        const probe = el.cloneNode(false);
        probe.value = value.trim();
        if (probe.value !== value.trim()) return "rejected";
    }
    return direct ? 'direct' : 'text';
}`;
const assign = `(el, value) => {
    el.value = value.trim();
    if (el.value !== value.trim()) return "rejected";
    el.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
    el.dispatchEvent(new Event('change', {bubbles:true}));
    return true;
}`;
const selectAll = `el => {
    if (el.isContentEditable) el.ownerDocument.getSelection().selectAllChildren(el);
    else el.select();
}`;
const selected = `el => {
    const selection = el.ownerDocument.getSelection();
    if (el.isContentEditable) return selection?.anchorNode === el && selection.focusNode === el &&
        selection.anchorOffset === 0 && selection.focusOffset === el.childNodes.length;
    if (el.selectionStart == null) return selection?.toString() === el.value;
    return el.selectionStart === 0 && el.selectionEnd === el.value.length;
}`;
const identity = String.raw`(el, boundary) => {
    let depth = 0;
    const checks = [], ancestors = [];
    const address = doc => doc.location.origin + doc.location.pathname + (${routeHash})(doc.location.hash);
    for (let at=el; at;) {
        if (ancestors.length >= 128) return () => false;
        const node = at, parent = node.parentNode, previous = node.previousElementSibling;
        const root = node.getRootNode();
        ancestors.push(node);
        checks.push(() => node.parentNode === parent && node.previousElementSibling === previous);
        if (node.parentElement || root.host) at = node.parentElement || root.host;
        else {
            const owner = node.ownerDocument, win = owner.defaultView, path = address(owner);
            if (!win || (boundary && (win.origin !== boundary.origin ||
                owner.location.origin !== boundary.origin))) return () => false;
            at = win.frameElement;
            depth++;
            if (!at && win !== win.top && boundary?.depth !== depth) return () => false;
            if (boundary && (win === win.top || depth > boundary.depth)) return () => false;
            checks.push(() => win.document === owner && address(owner) === path);
        }
    }
    const describe = node => {
        const refs = node.getAttribute('aria-labelledby')?.trim().split(/\s+/) || [];
        const titles = node.parentElement?.querySelectorAll(':scope > :is(h1,h2,h3,h4,h5,h6,[role=heading])');
        if (refs.length > 8 || titles?.length > 128 || node.labels?.length > 128) throw new Error();
        return [
            ...['role','type','id','name','aria-label','aria-labelledby','placeholder','title','data-testid']
                .map(key => node.getAttribute(key)),
            ...Array.from(node.labels || [], label => label.textContent),
            ...refs.map(id => node.getRootNode().getElementById(id)?.textContent),
            ...Array.from(titles || [], heading => heading.textContent)
        ];
    };
    const signature = () => JSON.stringify(ancestors.map(describe));
    const before = signature();
    return () => checks.every(test => test()) && signature() === before;
}`;
const move = `async (el, value, current, start, valid) => {
    const same = selection => current(true, selection) && valid();
    const kind = (${inputKind})(el, value);
    if (kind === "rejected") return kind;
    const active = current(true);
    if (active === null || !valid()) return false;
    if (!active) el.focus();
    await Promise.resolve();
    if (!same()) return false;
    if (kind === 'text') (${selectAll})(el);
    if (!same(kind === 'text')) return false;
    start(true);
    // Playwright awaits the signal, then Chromium reports it before the input dialog (browser-input.test.ts).
    await Promise.resolve();
    await Promise.resolve();
    if (!same(kind === 'text')) return false;
    if (kind === 'direct') return (${assign})(el, value);
    const allowed = el.dispatchEvent(new InputEvent("beforeinput", {
        bubbles:true, composed:true, cancelable:true, data:value || null,
        inputType:value ? 'insertText' : 'deleteContentForward'
    }));
    if (!allowed) return "rejected";
    await Promise.resolve();
    if (!same(true)) return false;
    if (!document.execCommand('insertText', false, value)) return "rejected";
    return el.isContentEditable || !el.isConnected || el.value === value || "rejected";
}`;
const eligibleField = `(el, pattern, selector) => el.isConnected && el.matches(selector) &&
    !el.closest('[data-private],[data-sensitive]') &&
    !new RegExp(pattern, 'i').test([el.id, el.name, el.placeholder, el.getAttribute('aria-label'),
        el.getAttribute('data-testid'), ...Array.from(el.labels || [], label => label.textContent)]
        .join(' ')) &&
    ['', 'off'].includes(el.autocomplete)`;
export const fillProbe = `(el, [value, pattern]) => {
    const eligible = () => (${eligibleField})(el, pattern, 'textarea,input:is([type=text],[type=search],[type=number],:not([type]))');
    if (!eligible()) return null;
    return (target, check) => {
        if (target !== el || !eligible()) return null;
        if (check === 'retained') return el.value === value;
        const invalid = el.getAttribute('aria-invalid')?.toLowerCase();
        const failed = (invalid && invalid !== 'false') || !el.validity.valid;
        return failed === (check === 'invalid');
    };
}`;
export const validityProbe = `(el, [pattern, wanted]) => {
    if (!(${eligibleField})(el, pattern, 'select,textarea,input:not([type=password]):not([type=hidden])'))
        return null;
    const rendered = node => Boolean(node) && node.checkVisibility({visibilityProperty:true, opacityProperty:true})
        && node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
    const ids = (el.getAttribute('aria-errormessage') || '').trim().split(/\\s+/).filter(Boolean);
    const root = el.getRootNode();
    const hasError = ids.some(id => {
        const slot = root.getElementById?.(id);
        return rendered(slot) && Boolean(slot.innerText?.trim());
    });
    const attr = el.getAttribute('aria-invalid')?.toLowerCase();
    const nativeInvalid = typeof el.validity?.valid === 'boolean' && !el.validity.valid;
    const isInvalid = Boolean((attr && attr !== 'false') || nativeInvalid || hasError);
    return isInvalid === (wanted === 'invalid');
}`;
export const askProbes = `(el, [probes, key]) => probes.reduce((result, probe) => {
    try { return result ?? probe(el, key); }
    catch { return null; }
}, null)`;
export const pin = `rule => {
    const all = (root, id) => Array.from(root.querySelectorAll('[data-testid="' + id + '"]'));
    const unique = (root, id) => {
        const matches = root && id ? all(root, id) : [];
        return matches.length === 1 ? matches[0] : null;
    };
    const group = unique(document, rule.group);
    if (!group) return null;
    const rows = all(group, rule.row);
    const row = rows[rule.position - 1];
    const field = unique(row, rule.field);
    if (!(field instanceof HTMLInputElement)) return null;
    let slot = unique(group, rule.error_slot);
    const tracked = [group, ...rows, field];
    let intact = true;
    const observer = new MutationObserver(changes => {
        for (const change of changes) for (const node of change.removedNodes) {
            if (tracked.some(item => node.contains(item))) intact = false;
            if (slot && node.contains(slot)) slot = null;
        }
    });
    observer.observe(document, {subtree:true, childList:true});
    const rendered = node => node.checkVisibility({visibilityProperty:true, opacityProperty:true})
        && node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
    const valid = () => {
        const current = all(group, rule.row);
        const hints = ['id','name','autocomplete','aria-label','data-testid','placeholder']
            .map(k => field.getAttribute(k)).concat(Array.from(field.labels || [], l => l.textContent));
        const sensitive = /password|secret|token|one.time|cc-|card|security.code|passcode|pin|otp|ssn/i;
        return intact && field.type === 'number' && rendered(field) && !sensitive.test(hints.join(' '))
            && unique(document, rule.group) === group && current.length === rows.length
            && current.every((node,i) => node === rows[i]) && unique(row, rule.field) === field;
    };
    const sample = () => {
        if (!valid()) return null;
        if (slot !== unique(group, rule.error_slot)) slot = null;
        const flag = field.getAttribute('aria-invalid')?.toLowerCase();
        return {
            type:'number', editable:!field.matches(':disabled') && !field.readOnly,
            required:field.required, focused:document.activeElement === field,
            min_present:field.hasAttribute('min'), max_present:field.hasAttribute('max'),
            aria_invalid:flag === undefined ? 'absent' : ['true','false'].includes(flag) ? flag : 'other',
            group_end:!slot ? 'unknown' : rendered(slot) && !!slot.innerText.trim() ? 'visible' : 'inactive'
        };
    };
    return {field, valid, sample, close: () => observer.disconnect()};
}`;
export const sampleRaf = `pin => new Promise(done => requestAnimationFrame(() => { const a = pin.sample(); requestAnimationFrame(() => { const b = pin.sample(); if (a && b && a.group_end !== b.group_end) b.group_end = 'unknown'; done(a && b); }); }))`;
export const focused = `(el, owner) => {
    if (owner?.origin && owner.origin !== el.ownerDocument.defaultView.origin) return null;
    if (!(${usable})(el) || (!owner && el.matches('body,html,iframe,frame'))) return null;
    if (el.shadowRoot?.activeElement || !el.ownerDocument.hasFocus()) return false;
    for (let at = el, depth = 0; at && depth < 128; depth++) {
        const root = at.getRootNode();
        if (root.activeElement !== at) return false;
        if (root === el.ownerDocument) return true;
        at = root.host;
    }
    return false;
}`;
const expectedEdit = `(el, event, initial) => {
    let start = el.selectionStart ?? initial.length, end = el.selectionEnd ?? start, change = "";
    if (event.inputType === 'insertText' && event.data != null) change = event.data;
    else if (event.inputType === 'insertLineBreak') change = "\\n";
    else if (event.inputType === 'deleteContentBackward') {
        if (start === end) start = Math.max(0, start - 1);
    } else if (event.inputType === 'deleteContentForward') {
        if (start === end) end++;
    } else return;
    return initial.slice(0, start) + change + initial.slice(end);
}`;
const delivery = `(el, current, text, valid) => {
    const win = el.ownerDocument.defaultView, stop = new AbortController();
    let pending, redirected = false, typed;
    if (!text && el.matches('input,textarea') && (${textField})(el) && el.type !== "password") {
        const initial = el.value;
        let expected;
        win.addEventListener('beforeinput', event => {
            if (event.isTrusted && event.composedPath()[0] === el && el.value === initial)
                expected = (${expectedEdit})(el, event, initial);
        }, {capture:true, signal:stop.signal});
        win.addEventListener('input', event => {
            if (event.isTrusted && event.composedPath()[0] === el && el.value === expected && current(true, false))
                typed = expected;
        }, {capture:true, signal:stop.signal});
    }
    const cancel = () => {
        if (pending?.eventPhase) {
            redirected = true;
            pending.preventDefault();
        }
    };
    const check = event => {
        if (!event.isTrusted || !event.cancelable) return;
        pending = event;
        try {
            if (!redirected && event.composedPath()[0] === el && current(text, text) && valid()) return;
        } catch {}
        cancel();
    };
    for (const type of ['keydown','keypress','beforeinput']) {
        win.addEventListener(type, check, {capture:true, signal:stop.signal});
        el.addEventListener(type, check, {signal:stop.signal});
        win.addEventListener(type, check, {signal:stop.signal});
    }
    const matches = value => typed !== undefined && typed === el.value &&
        typed.trim().replace(/\\s+/g, ' ') === value && current(true, false);
    return {cancel, matches, finish: () => { stop.abort(); return !redirected; }};
}`;
export const watch = `(el, boundary) => {
    const form = el.form, root = el.getRootNode(), type = el.type, intact = (${identity})(el, boundary);
    const before = end => performance.timeOrigin + performance.now() < end;
    let start;
    const started = new Promise(resolve => { start = resolve; });
    let lost = false, sending;
    const blur = () => { lost = true; sending?.cancel(); };
    el.addEventListener('blur', blur, {once:true, capture:true});
    const current = (edit, selection) => {
        if (lost || el.form !== form || el.getRootNode() !== root || type !== el.type || !intact()) return null;
        if (edit && !(${editable})(el)) return null;
        if (selection && !(${selected})(el)) return null;
        return (${focused})(el);
    };
    return {
        current, started,
        listen: ({text, end}) => {
            if (!current(text, text) || !before(end)) return false;
            sending = (${delivery})(el, current, text, () => before(end));
            return true;
        },
        finish: () => sending.finish(),
        matches: value => sending?.matches(value),
        inspect: !el.shadowRoot && !el.matches('input,textarea,button,select,a'),
        guarded: async ({value, end}) => {
            try { return !boundary && await (${move})(el, value, current, start, () => before(end)); }
            finally { start(false); }
        },
        position: async ({focus, edit, end}) => {
            const active = current(edit);
            if (active === null || !before(end)) return false;
            if (focus && !active) el.focus();
            await Promise.resolve();
            if (!current(edit) || !before(end)) return false;
            if (edit === 'text') (${selectAll})(el);
            return before(end);
        },
        assign: ({value,end}) => current(true) && (${inputKind})(el, value) === 'direct' &&
            before(end) && (${assign})(el, value),
        stop: () => { start(false); sending?.finish(); el.removeEventListener('blur', blur, true); }
    };
}`;
export const select = String.raw`(el, wanted) => {
    const live = () => el.matches('select') ? el : el.closest('label')?.control;
    const select = live(), interactive = INTERACTIVE;
    const clean = text => text.replace(/[\u200b\u00ad]/g, '').trim().replace(/\s+/g, ' ');
    const label = clean(wanted);
    return look => {
        if (!select?.matches('select')) return 'custom';
        if (!el.isConnected || select !== live() || select.options.length > 10000) return 'unavailable';
        if (!interactive(select) || select.matches(':disabled') || select.closest('[aria-disabled=true i]') ||
            !select.checkVisibility({visibilityProperty:true}) || !select.offsetWidth || !select.offsetHeight)
            return 'waiting';
        const matches = [...select.options].filter(
            option => option.value === wanted || clean(option.label) === label);
        if (matches.length > 1) return 'ambiguous';
        const option = matches[0];
        if (!option) return 'missing';
        if (option.matches(':disabled')) return 'waiting';
        if (look) return 'ready';
        const chosen = option.label;
        select.selectedIndex = option.index;
        select.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
        select.dispatchEvent(new Event('change', {bubbles:true}));
        return [chosen];
    };
}`;
