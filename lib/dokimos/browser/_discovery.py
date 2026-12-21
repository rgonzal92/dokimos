"""Compare accessible control labels within a document, without reading field values."""

import re
from collections import Counter
from contextlib import suppress

from playwright.async_api import Error, Page

from dokimos.core.sanitize import evidence_text, fence

_FIELDS = re.compile(r"^\s*(?:f\d+)?e\d+ (searchbox|textbox|combobox) (.*?)(?: \[|$)")
_REGIONS = r"""() => {
 const rows=[];
 const visible=e=>e.checkVisibility({visibilityProperty:true}) && e.getClientRects().length;
 const name=e=>e.getAttribute('aria-label') ||
   (e.matches('button,[role=button]') ? e.innerText : '') || e.localName;
 const query='footer,button,[role=button],[aria-controls],[aria-owns],'+
  '[role=alert],[aria-live],[aria-invalid=true]';
 for(const e of document.querySelectorAll(query)){
   if(!visible(e)||e.closest('[data-private],[data-sensitive]')||
      e.querySelector('[data-private],[data-sensitive],input,textarea,select,[contenteditable]')) continue;
   for(const id of (e.getAttribute('aria-controls')||e.getAttribute('aria-owns')||'').split(/\s+/)){
     const panel=document.getElementById(id);
     if(panel && visible(panel))
       rows.push(name(e)+' opens '+(panel.getAttribute('role')||panel.localName)+' '+name(panel));
   }
   if(e.matches('footer,button,[role=button]') && ['fixed','sticky'].includes(getComputedStyle(e).position))
     rows.push('Fixed region '+name(e));
   if(e.matches('[role=alert],[aria-live],[aria-invalid=true]')&&!e.matches('input,textarea,select,[contenteditable]'))
     rows.push('Check validation: '+e.innerText.slice(0,140));
   if(rows.length>=10)break;
 }
 return rows.slice(0,10).map(x=>x.slice(0,160));
}"""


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
        if self.dirty:
            with suppress(Error):
                notes.extend(await page.evaluate(_REGIONS))
        self.previous = current
        self.dirty = False
        if notes:
            self.hint = "\n" + fence("\n".join(evidence_text(n) for n in notes), 12, 1200)
