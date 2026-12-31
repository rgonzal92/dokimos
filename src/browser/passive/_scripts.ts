import { accessibilityRules, scanLimits } from "../../core/accessibility.ts";
import { explicitRole } from "../ui/index.ts";
export const prepare = `
(() => {
 const selector = REGION, roleOf = ${explicitRole};
 const isDialog = el => {
   const role = roleOf(el);
   return role ? role === 'dialog' : el.matches('dialog[open]');
 };
 const elements = [];
 const trees = [document];
 for(const tree of trees) {
   for(const node of tree.querySelectorAll('*')) {
     elements.push(node);
     if(node.shadowRoot) trees.push(node.shadowRoot);
   }
 }
 const roots = selector ? elements.filter(el =>
   (selector === 'dialog' ? isDialog(el) : el.matches(selector)) &&
   el.checkVisibility({visibilityProperty:true,opacityProperty:true})) : [document];
 const root = document.readyState === 'complete' && roots.length === 1 ? roots[0] : null;
 const verify = () => !root ? 'unavailable' : !root.isConnected ? 'changed state' : undefined;
 const expire = setTimeout(()=>delete globalThis.takeScope, 30000);
 globalThis.takeScope = () => {
   delete globalThis.takeScope;
   clearTimeout(expire);
   return {root, verify, elements};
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
 runOnly:{type:'rule', values:${JSON.stringify(accessibilityRules)}.concat(EXTRA_RULES)}});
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
