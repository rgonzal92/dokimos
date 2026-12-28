import type { CDPSession, Page } from "playwright-core";
import * as v from "valibot";
import { freezeMinimum, type Stability, stabilityResult, stabilityRoles } from "../../core/stability.ts";
import { bounded, HealthError } from "./_health.ts";
import { evaluate, observe, world } from "./_observe.ts";

function empty(gap: Stability["gap"]): Stability {
  return { cls_score: 0, shift_count: 0, roles: [], freeze_count: 0, max_blocking_ms: 0, gap };
}

const counters = `
 const read=entries=>{
  if(entries.length>1024)summary.gap='truncated';
  for(const entry of entries.slice(0,1024)){
   if(entry.entryType==='longtask'){
     if(entry.duration>=${freezeMinimum}&&!entry.name.startsWith('cross-origin')){
      summary.freeze_count++;
      summary.max_blocking_ms=Math.max(summary.max_blocking_ms,entry.duration);
     }
     continue;
   }
   if(entry.hadRecentInput!==false)continue;
   summary.cls_score+=entry.value;
   summary.shift_count++;
   for(const {node} of entry.sources || []){
    if(!node||node.nodeType!==1||summary.roles.length>=3)continue;
    const role=node.getAttribute('role');
    const label=permitted.has(role)?role:node.localName;
    if(permitted.has(label)&&!summary.roles.includes(label))summary.roles.push(label);
   }
  }
 };
`;
function start(origin: string) {
  return `(()=>{
 if(self.origin!==${JSON.stringify(origin)}||document.readyState!=="complete")throw Error();
 const permitted=new Set(${JSON.stringify(stabilityRoles)});
 const summary=${JSON.stringify(empty(""))};
 ${counters}
 const watch=new PerformanceObserver((list,observer,options)=>{
   if(options?.droppedEntriesCount)summary.gap='truncated';
   read(list.getEntries());
 });
 const entryTypes=top===self?['layout-shift','longtask']:['layout-shift'];
 if(!entryTypes.every(type=>PerformanceObserver.supportedEntryTypes.includes(type)))throw Error();
 watch.observe({entryTypes});
 const alarm=setTimeout(()=>{
   summary.gap='timeout';
   watch.disconnect();
 },45000);
 return ()=>{
   clearTimeout(alarm);
   read(watch.takeRecords());
   watch.disconnect();
   return summary;
 };
})()`;
}
const paint = `new Promise(resolve=>{
 let frame=requestAnimationFrame(()=>{frame=requestAnimationFrame(()=>{clearTimeout(alarm);resolve(true)})});
 const alarm=setTimeout(()=>{cancelAnimationFrame(frame);resolve(false)},1200);
})`;

async function collect(cdp: CDPSession, objectId: string) {
  const { result } = await cdp.send("Runtime.callFunctionOn", {
    objectId,
    functionDeclaration: "function(){return this()}",
    returnByValue: true,
  });
  if (!result.value) return empty("unavailable");
  return v.is(stabilityResult, result.value) ? result.value : empty("truncated");
}

async function inventory(cdp: CDPSession, page: Page) {
  const origin = new URL(page.url()).origin;
  const { frameTree } = await cdp.send("Page.getFrameTree");
  if (origin === "null" || frameTree.frame.securityOrigin !== origin) throw new Error();
  const pending = [frameTree];
  const ids: string[] = [];
  for (const tree of pending) {
    if (tree.frame.securityOrigin !== origin) continue;
    ids.push(tree.frame.id);
    const children = tree.childFrames ?? [];
    if (children.length + pending.length > 64) throw new Error();
    pending.push(...children);
  }
  return { ids, origin, omitted: ids.length !== page.frames().length };
}
function combine(results: Stability[], omitted: boolean) {
  const total = empty(omitted ? "frames omitted" : "");
  for (const row of results) {
    if (row.gap) return empty(row.gap);
    total.cls_score += row.cls_score;
    total.shift_count += row.shift_count;
    total.freeze_count += row.freeze_count;
    total.max_blocking_ms = Math.max(total.max_blocking_ms, row.max_blocking_ms);
    for (const role of row.roles)
      if (!total.roles.includes(role) && total.roles.length < 3) total.roles.push(role);
  }
  return v.is(stabilityResult, total) ? total : empty("truncated");
}
async function attach(cdp: CDPSession, id: string, source: string) {
  const { context } = await world(cdp, id);
  const { objectId } = await evaluate(cdp, context, source);
  if (!objectId) throw new Error();
  return { context, objectId };
}
async function prepare(cdp: CDPSession, page: Page) {
  const { ids, origin, omitted } = await inventory(cdp, page);
  const source = start(origin);
  const frames = await Promise.all(ids.map((id) => attach(cdp, id, source).catch(() => undefined)));
  const collectAll = () =>
    Promise.all(
      frames.map((frame) =>
        frame ? collect(cdp, frame.objectId).catch(() => empty("unavailable")) : empty("unavailable"),
      ),
    );
  const main = frames[0];
  if (!main || frames.includes(undefined)) {
    await collectAll();
    throw new Error();
  }
  return async (complete: boolean) => {
    const painted = complete
      ? await bounded(evaluate(cdp, main.context, paint, true), 1500).catch(() => undefined)
      : undefined;
    const summary = combine(await collectAll(), omitted);
    if (painted?.value !== true && !summary.gap) summary.gap = "timeout";
    return summary;
  };
}

export async function stability(
  page: Page,
  action: () => Promise<void>,
  verify: () => Promise<void>,
): Promise<Stability> {
  let changed = false;
  const invalidate = () => {
    changed = true;
  };
  page.on("frameattached", invalidate).on("framedetached", invalidate).on("framenavigated", invalidate);
  try {
    const dispatch = async () => {
      await verify();
      if (changed)
        throw new HealthError("Page changed before the stability check. Stop and verify. Never replay.");
      await action();
    };
    const result = await observe<Stability>(page, dispatch, (cdp) => prepare(cdp, page), empty);
    return changed ? empty("changed state") : result;
  } finally {
    page.off("frameattached", invalidate).off("framedetached", invalidate).off("framenavigated", invalidate);
  }
}
