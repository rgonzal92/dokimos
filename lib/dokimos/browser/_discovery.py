"""Compare accessible control labels within a document, without reading field values."""

import re
from collections import Counter
from contextlib import suppress

from playwright.async_api import Error, Locator, Page

from dokimos.core.sanitize import evidence_text, fence

_FIELDS = re.compile(r"^\s*(?:f\d+)?e\d+ (searchbox|textbox|combobox) (.*?)(?: \[|$)")
_REGIONS = r"""() => {
 const rows=[], positions=new Map();
 const visible=e=>e.checkVisibility({visibilityProperty:true}) && e.getClientRects().length;
 if(Array.from(document.querySelectorAll('canvas')).some(visible))
   rows.push('Canvas content not observable from accessible text. Check the original screenshot.');
 const name=e=>e.getAttribute('aria-label') ||
   (e.matches('button,[role=button]') ? e.innerText : '') || e.localName;
 const validation='[role=alert],[aria-live],[aria-invalid=true],[class*=error i],'+
  ':is(input,textarea,select) + :is(span,small,p,div):not(:has(button,[role]))';
 const query='button,[role=button],[aria-controls],[aria-owns],'+validation;
 for(const e of document.querySelectorAll(query)){
   if(!visible(e)||e.closest('[data-private],[data-sensitive]')||
      e.querySelector('[data-private],[data-sensitive],input,textarea,select,[contenteditable]')) continue;
   for(const id of (e.getAttribute('aria-controls')||e.getAttribute('aria-owns')||'').split(/\s+/)){
     const panel=document.getElementById(id);
     if(panel && visible(panel))
       rows.push(name(e)+' opens '+(panel.getAttribute('role')||panel.localName)+' '+name(panel));
   }
   if(e.matches('button,[role=button]')){
     for(let p=e;p;p=p.parentElement){
       if(!positions.has(p)) positions.set(p,getComputedStyle(p).position);
       if(['fixed','sticky'].includes(positions.get(p))){
         rows.push('Fixed region '+name(e)); break;
       }
     }
   }
   if(e.matches(validation)
      && !e.matches('button,input,textarea,select,[contenteditable]') && e.innerText?.trim())
     rows.push('Check validation: '+e.innerText.slice(0,140));
   if(rows.length>=10)break;
 }
 return rows.slice(0,10).map(x=>x.slice(0,160));
}"""


async def panel(root: Locator) -> Locator:
    links = await root.evaluate(
        """e=>['aria-controls','aria-owns'].filter(a=>e.hasAttribute(a)).map(a=>e.getAttribute(a))""",
        timeout=1000,
    )
    if not links:
        return root
    if len(set(links)) != 1 or not re.fullmatch(r"[\w:.-]{1,128}", links[0]):
        raise ValueError("Ambiguous opener panel. Take a new snapshot.")
    target = root.locator("xpath=ancestor-or-self::html").locator(f'[id="{links[0]}"]')
    if await target.count() != 1 or not await target.is_visible():
        raise ValueError("Expected one visible opener panel. Take a new snapshot.")
    return target


class Discovery:
    dirty = False
    full = False
    hint = ""
    previous: Counter[str] | None = None

    async def describe(self, page: Page, rows: list[str], full: bool) -> None:
        self.full = full
        self.hint = ""
        if not full:
            return
        current = Counter(" ".join(m.groups()) for row in rows if (m := _FIELDS.match(row)))
        notes: list[str] = []
        if self.previous is not None and self.dirty:
            notes.extend("Additional " + key for key in (current - self.previous).keys())
        if self.dirty and any("button " in r and "[disabled=True]" in r for r in rows):
            notes.append(
                "Required action disabled? Capture a screenshot and nearby validation before diagnosing."
            )
        if self.dirty or self.previous is None:
            with suppress(Error, TimeoutError):
                notes.extend(await page.evaluate(_REGIONS))
        self.previous = current
        self.dirty = False
        if notes:
            self.hint = "\n" + fence("\n".join(evidence_text(n) for n in notes), 12, 1200)
