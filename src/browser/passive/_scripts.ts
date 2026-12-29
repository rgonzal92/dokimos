import { accessibilityRules, scanLimits } from "../../core/accessibility.ts";
import { explicitRole } from "../ui/index.ts";
export const prepare = `
(() => {
 const selector = REGION, roleOf = ${explicitRole};
 const isDialog = el => {
   const role = roleOf(el);
   return role ? role === 'dialog' : el.matches('dialog[open]');
 };
 const find = elements => {
   if(document.readyState !== 'complete') return;
   if(!selector) return document;
   const candidates = selector === 'dialog' ? elements.filter(isDialog)
     : elements.filter(el=>el.id===selector.slice(1));
   const roots = candidates.filter(el=>el.checkVisibility({visibilityProperty:true,opacityProperty:true}));
   if(roots.length === 1) return roots[0];
 };
 function* state(elements) {
   const trees = [document];
   for(const tree of trees) {
     const walk = document.createTreeWalker(tree);
     for(let node; (node = walk.nextNode());) {
       yield* [node, node.parentNode, node.nodeValue];
       if(node.nodeType !== Node.ELEMENT_NODE) continue;
       elements.push(node);
       if(node.shadowRoot) trees.push(node.shadowRoot);
       for(const {name,value} of node.attributes) {
         if(name !== 'style' || value) yield* [name,value];
       }
       const style = getComputedStyle(node), box = node.getBoundingClientRect();
       yield* [node.checkVisibility({visibilityProperty:true,opacityProperty:true}),
         box.width, box.height, box.width && box.left + scrollX, box.height && box.top + scrollY,
         style.color, style.backgroundColor, style.opacity, style.clip, style.clipPath,
         style.overflowX, style.overflowY, style.maskImage,
         style.fontSize, style.fontWeight, getComputedStyle(node,'::before').content,
         getComputedStyle(node,'::after').content];
       if(node instanceof HTMLInputElement) yield* [node.checked, node.indeterminate, node.value];
       if(node instanceof HTMLTextAreaElement) yield node.value;
       if(node instanceof HTMLOptionElement) yield node.selected;
     }
   }
 }
 const snapshot = () => {
   const parts = [], elements = [];
   let remaining = 2000000;
   for(const part of state(elements)) {
     remaining -= typeof part === 'string' ? part.length : 0;
     if(remaining < 0 || parts.length >= 300000) return null;
     parts.push(part);
   }
   return {parts, elements, root:find(elements)};
 };
 const before = snapshot(), root = before?.root;
 const verify = () => {
   if(!before) return 'truncated';
   if(!root) return 'unavailable';
   const now = snapshot();
   if(!now) return 'truncated';
   if(root !== now.root || now.parts.length !== before.parts.length
      || now.parts.some((v,i)=>v!==before.parts[i]))
     return 'changed state';
 };
 const expire = setTimeout(()=>delete globalThis.takeScope, 30000);
 globalThis.takeScope = () => {
   delete globalThis.takeScope;
   clearTimeout(expire);
   return {root, verify, elements:before?.elements};
 };
 return root;
})()
`;
export const scan = `
axe.frameMessenger({open(){}, post(){return false}});
(async () => {
 const {root, verify, elements} = takeScope();
 const initial = verify();
 if(initial) return {gap:initial};
 const report = await axe.run(root, {iframes:false, preload:false, elementRef:true,
 runOnly:{type:'rule', values:${JSON.stringify(accessibilityRules)}}});
 const rows = [], {sampleSize, maxCount, maxPosition} = ${JSON.stringify(scanLimits)};
 let gap = (root === document ? window.frames.length : root.matches('iframe,frame'))
    || root.querySelector('iframe,frame') ? 'frames omitted' : '';
 for(const [key,outcome] of [['violations','violation'],['incomplete','manual review'],
    ['passes','passed'],['inapplicable','inapplicable']]) {
   for(const {id, impact, nodes} of report[key]) {
     const positions = nodes.slice(0,sampleSize).map(n=>elements.indexOf(n.element)+1);
     const index = positions[0] || 0;
     const targets = positions.filter(i=>i>0 && i<=maxPosition);
     if(outcome === 'violation' && targets.length !== nodes.length) gap = 'truncated';
     if(nodes.length > maxCount || index > maxPosition) gap = 'truncated';
     rows.push({rule:id, outcome, targets, impact:impact || 'none',count:Math.min(nodes.length,maxCount),
       hint:index > 0 && index <= maxPosition ? 'element '+index : 'document'});
   }
 }
 const final = verify();
 if(final) return {gap:final};
 return {gap, rules:rows, version:axe.version};
})()
`;
export const owner = `(() => {
         const matches = document.querySelectorAll(SELECTOR), el = matches[0];
         if(matches.length===1 && el.tagName==='IFRAME' && !el.hasAttribute('sandbox')
           && el.contentDocument && el.checkVisibility({visibilityProperty:true,opacityProperty:true}))
           return el;
        })()`;
export const inside = `
function(root) {
 let node = this;
 for(let depth = 0; depth < 64; depth++) {
   if(root.contains(node)) return true;
   const parent = node.assignedSlot ?? node.parentNode;
   if(parent === document) return false;
   if(!parent) return null;
   node = parent instanceof ShadowRoot ? parent.host : parent;
 }
 return null;
}
`;
