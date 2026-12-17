# Dokimos glossary

| Term | Meaning |
| --- | --- |
| Page | A screen identified by a route pattern. Several record URLs can share one page. Routes that differ only in the name given to a required, unrestricted ID part are the same page. |
| Section | A distinct part of a page, such as a tab or embedded form. |
| Snapshot | A bounded view of the controls and text currently exposed on a page or section, with temporary references for acting on them. |
| Intent Locator | A saved name for a control, together with the information needed to find it again. |
| Frame Chain | The ordered selectors for the frames between the page and a control. |
| Source Map | A local index of an application's pages, declarations, constraints and links across its source files. |
| Context Packet | A short briefing that combines a ticket or route with local code, controls and findings. |
| Test Plan | A private, editable list of planned cases saved by a generate command for a later run. It grants no approval and proves nothing until a run checks it. |
| Agency | The organization area selected inside the application after sign-in, which decides whose data a user sees (avoid: tenant, organization, workspace, which means the local project folder). |
| Live Effect | A change that an action makes outside the browser, such as saving or deleting a record, sending a message or commanding equipment. Judged by what the action does, not by its label. |
| Standing Approval | The kinds of Live Effect a user allows in advance for one named staging Agency (avoid: auto-approve, saved approval). It covers only changes named in the Test Plan or run report. |
| Constraint | A rule that limits valid inputs or determines when a user can take an action. |
| Passive Monitor | A listener that records browser and request errors without changing traffic. |
| Finding | A local record of a confirmed defect, its symptoms and available evidence. |
| Evidence Declaration | A workspace-scoped local rule, contract, observation, or technical lead anchored to a source file and digest in the Source Map (avoid: knowledge input). |
