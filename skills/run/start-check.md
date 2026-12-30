# Identity with Start Check

If `start_check=on` and this run needs another role or context marker, name it once at
   the top level, such as `"start_check":{"role":"Reviewer"}`. Never name an account.

**Start Check.** With `start_check=on` in the Info-only Check, the first call on
   the blank page opens the application, verifies account, role and Agency on
   screen and records them. A match adds nothing to your work, so begin with
   the actual test and set `verified:true` once its other prerequisites hold.
   `start_check` in the reply names what differs. No test step ran and the
   plan was not saved. Stop on a wrong account. Correct a role or Agency only under
   the rules in **Browser safety and evidence**. If the user corrects it, send the
   call again and Dokimos compares again. To correct it yourself, close this run with
   `report RUN --finish`, choose the exact visible label with `browser_act` without
   `run_id` or `plan`, confirm it on screen and start a new run. A run that is
   stopped here may be finished for this. Until the check matches, only
   `Prerequisite` Attempts also run. A call that begins with `goto` compares on the
   start page. Never remove `[start_check]` to get past it.
   Activity on the start page is listed in the same field and stays open as
   `console in start-check.2` until reviewed.
   Verify flags, data and readiness yourself in both cases.
