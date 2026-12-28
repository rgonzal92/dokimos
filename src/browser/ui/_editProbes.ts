export const listens = `path => {
    let el = document;
    for (const i of path) {
        el = i === -1 ? el.shadowRoot : i === -2 ? el.contentDocument : el.children[i];
        if (!el) return true;
    }
    for (let n=0; el && n<=128; n++) {
        if (getEventListeners(el).beforeinput) return true;
        el = el.parentNode || el.host || el.defaultView;
    }
    return false;
}`;
export const move = String.raw`async (el, [value, planning]) => {
    const root = el.getRootNode(), parent = el.parentNode, previous = el.previousElementSibling;
    const headings = () => {
        const seen = [];
        for (let node=el; node && seen.length<=128; node=node.parentElement) {
            const title = node.parentElement?.querySelector(':scope > :is(h1,h2,h3,h4,h5,h6,[role=heading])');
            seen.push([node.getAttribute('aria-label'), title?.textContent]);
        }
        return seen;
    };
    const identity = () => JSON.stringify([
        headings(),
        ...['role','type','id','name','aria-label','aria-labelledby','placeholder','title']
            .map(key => el.getAttribute(key)),
        ...Array.from(el.labels || [], label => label.textContent),
        ...(el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => root.getElementById(id)?.textContent)
    ]);
    const editable = () => el.isConnected && !el.matches(':disabled,[readonly]') &&
        !el.closest('[inert],[aria-disabled=true],[aria-readonly=true]') &&
        el.checkVisibility({visibilityProperty:true}) && el.getClientRects().length;
    const before = identity();
    const same = () => editable() && root.activeElement === el && el.parentNode === parent &&
        el.previousElementSibling === previous && identity() === before;
    const direct = ['color','date','time','datetime-local','month','range','week'].includes(el.type);
    const text = ['email','number','password','search','tel','text','url','textarea'].includes(el.type);
    if (!direct && !text && !el.isContentEditable) return "rejected";
    if (el.type === "number" && isNaN(Number(value))) return "rejected";
    if (direct) {
        const probe = el.cloneNode(false);
        probe.value = value.trim();
        if (probe.value !== value.trim()) return "rejected";
    }
    if (planning) return true;
    if (!editable()) return false;
    el.focus();
    await Promise.resolve();
    if (!same()) return false;
    if (direct) {
        el.value = value.trim();
        if (el.value !== value.trim()) return "rejected";
        el.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
        el.dispatchEvent(new Event('change', {bubbles:true}));
        return true;
    }
    if (el.isContentEditable) document.getSelection().selectAllChildren(el);
    else el.select();
    const allowed = el.dispatchEvent(new InputEvent("beforeinput", {
        bubbles:true, composed:true, cancelable:true, data:value || null,
        inputType:value ? 'insertText' : 'deleteContentForward'
    }));
    if (!allowed) return "rejected";
    if (!same()) return false;
    if (!document.execCommand('insertText', false, value)) return "rejected";
    return el.isContentEditable || !el.isConnected || el.value === value || "rejected";
}`;
export const fillProbe = `(el, [value, pattern]) => {
    const sensitive = new RegExp(pattern, 'i');
    const eligible = () => el.isConnected &&
        el.matches('textarea,input:is([type=text],[type=search],[type=number],:not([type]))') &&
        !el.closest('[data-private],[data-sensitive]') &&
        !sensitive.test([el.id, el.name, el.placeholder, el.getAttribute('aria-label'),
            el.getAttribute('data-testid'), ...Array.from(el.labels || [], label => label.textContent)]
            .join(' ')) &&
        ['', 'off'].includes(el.autocomplete);
    if (!eligible()) return null;
    return (target, check) => {
        if (target !== el || !eligible()) return null;
        if (check === 'retained') return el.value === value;
        const invalid = el.getAttribute('aria-invalid')?.toLowerCase();
        const failed = (invalid && invalid !== 'false') || !el.validity.valid;
        return failed === (check === 'invalid');
    };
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
export const focused = `el => {
    for (let at = el; at?.isConnected;) {
        const root = at.getRootNode(), now = root.activeElement;
        if (!now || !at.contains(now)) return false;
        at = root.host;
        if (!at) try { at = root.defaultView.frameElement; } catch { return true; }
        if (!at) return true;
    }
    return false;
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
