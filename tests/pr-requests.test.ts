import { expect, test } from "vitest";
import { pullRequests } from "../scripts/pr-requests.ts";

test("each gh pr command is read with all its arguments and the folder it runs in", async () => {
  for (const [cmd = "", ...expected] of [
    ["gh pr merge 42 --rebase 2>&1", "merge 42 --rebase @/work"],
    ["gh pr merge 42 --rebase 2>&1 | tail -3", "merge 42 --rebase @/work"],
    ["gh pr merge 42 --rebase >result.txt", "merge 42 --rebase @/work"],
    ["gh pr merge 42 --rebase &>> 'my result.txt'", "merge 42 --rebase @/work"],
    ["gh pr merge 2> errors.txt 42 --rebase", "merge 42 --rebase @/work"],
    ["2>/dev/null gh pr merge 42 --rebase", "merge 42 --rebase @/work"],
    ["{ gh pr merge 42; }", "merge 42 @/work"],
    ["time gh pr merge 42", "merge 42 @/work"],
    ["time -p gh pr merge 42", "merge 42 @/work"],
    ["echo $(date) && gh pr merge 42", "merge 42 @/work"],
    ["gh pr merge 42 --body-file <(echo hi) --rebase", "merge 42 --body-file <(echo hi) --rebase @/work"],
    ["gh pr merge 42 --body-file $(pwd)/notes.md", "merge 42 --body-file $(pwd)/notes.md @/work"],
    [
      'gh pr merge 42 --subject "$(git log -1 --format="%s (%h)")"',
      'merge 42 --subject $(git log -1 --format="%s (%h)")" @/work',
    ],
    ["gh pr merge 42 --subject $(cd /; date)", "merge 42 --subject $(cd /; date) @/work"],
    ["(cd / && ls); gh pr merge 42", "merge 42 @/work"],
    [
      "cd . && gh pr merge 42 --body \"$(cat <<'EOF'\nuse { a | b }, cd x | y and 10> z\nEOF\n)\"",
      "merge 42 --body $(cat <<'EOF'\nuse { a | b }, cd x | y and 10> z\nEOF\n)\" @/work",
    ],
    ["cd . && gh pr merge 42 --body 'use { a } and 10> z'", "merge 42 --body use { a } and 10> z @/work"],
    ["gh pr merge 42 --body-file - <<'EOF'\nDon't stop\nEOF", "merge 42 --body-file - @/work"],
    [
      "cd . >/dev/null 2>&1 && gh pr merge 42 -F - --rebase <<'EOF' | tail -3\nhi\nEOF",
      "merge 42 -F - --rebase @/work",
    ],
    ["cd . || { echo no; exit 1; }; gh pr merge 42", "merge 42 @/work"],
    ["cat <<'EOF' > /dev/null\n{ cd / | cat; }\nEOF\ngh pr merge 42", "merge 42 @/work"],
    [
      'gh pr merge 42 --body "fix GH_REPO=other handling"',
      "merge 42 --body fix GH_REPO=other handling @/work",
    ],
    ["gh pr merge 42 -F - <<'E' 2>&1 | tail\nhi\nE", "merge 42 -F - @/work"],
    ["true && cd . && gh pr merge 42", "merge 42 @/work"],
    ["cd -- . && gh pr merge 42", "merge 42 @/work"],
    ["command cd . && gh pr merge 42", "merge 42 @/work"],
    ['gh pr merge 42 "--subject=$S"', 'merge 42 --subject=$S" @/work'],
    ["env -u GH_REPO gh pr merge 42", "merge 42 @/work"],
    ["# Don't wait\ngh pr merge 42", "merge 42 @/work"],
    ["gh pr merge -s 42", "merge -s 42 @/work"],
    ["gh pr merge -sd 42 -t title", "merge -sd 42 -t title @/work"],
    [
      "gh pr merge 42 --subject 'explain 2>&1 and > file'",
      "merge 42 --subject explain 2>&1 and > file @/work",
    ],
    ["gh pr merge > >(tee log) 99", "merge 99 @/work"],
    ["gh pr merge 42 > >(tee log) --repo other/repo", "merge 42 --repo other/repo @/work"],
    ["gh pr merge 42 >$(mktemp) --repo other/repo", "merge 42 --repo other/repo @/work"],
    ["gh pr merge 99>out", "merge 99 @/work"],
    ["gh pr merge 42 99>out", "merge 42 99 @/work"],
    ["{ gh pr merge 99; }", "merge 99 @/work"],
    ["time -p gh pr merge 99", "merge 99 @/work"],
    ["timeout 60 gh pr merge 99", "merge 99 @/work"],
    ["until gh pr merge 99; do sleep 1; done", "merge 99 @/work"],
    ['out="$(gh pr merge 99)"', "merge 99 @/work"],
    ["gh > >(tee log) pr merge 99", "merge 99 @/work"],
    ["gh >$(mktemp) pr merge 99", "merge 99 @/work"],
    ["gh pr >log-$(date +%F) merge 99", "merge 99 @/work"],
    ["gh pr --repo other/repo merge 42", "merge --repo other/repo 42 @/work"],
    ["gh pr --repo=other/repo merge 42", "merge --repo=other/repo 42 @/work"],
    ["gh pr -Rother/repo merge 42", "merge -Rother/repo 42 @/work"],
    ["gh pr merge 42 -Rother/repo", "merge 42 -Rother/repo @/work"],
    [
      "gh pr merge 42 --subject $(date) --repo other/repo",
      "merge 42 --subject $(date) --repo other/repo @/work",
    ],
    [
      "gh pr merge 42 --subject $((1+2)) --repo other/repo",
      "merge 42 --subject $((1+2)) --repo other/repo @/work",
    ],
    [
      "gh pr merge 42 --subject $(gh pr merge 99)",
      "merge 42 --subject $(gh pr merge 99) @/work",
      "merge 99 @/work",
    ],
    [
      'gh pr merge 99 --subject "$(git log --format="%s (#1)")"',
      'merge 99 --subject $(git log --format="%s (#1)")" @/work',
    ],
    ["GH_REPO=other/repo gh pr merge 42 --subject $(date)", "merge 42 --subject $(date) @/work override"],
    ["gh pr merge -s 99", "merge -s 99 @/work"],
    ["gh pr merge -m 99", "merge -m 99 @/work"],
    ["cd / && gh pr merge 42", "merge 42 @/"],
    ["gh pr merge --rebase <<'EOF' 99\nhi\nEOF", "merge --rebase 99 @/work"],
    ["gh pr merge 42 <<'EOF' --repo other/repo\nhi\nEOF", "merge 42 --repo other/repo @/work"],
    ["gh pr merge 2>&- 99", "merge 99 @/work"],
    ["! gh pr merge >out 99 &", "merge 99 @/work"],
    ["true && echo y | gh pr merge >out 99", "merge 99 @/work"],
    ["time { gh pr merge 99; }", "merge 99 @/work"],
    ["time for i in 1; do gh pr merge 99; done", "merge 99 @/work"],
    ["setsid gh pr merge 99", "merge 99 @/work"],
    ["\\cd / && gh pr merge 42", "merge 42 @/"],
    ["command cd / && gh pr merge 42", "merge 42 @/"],
    ['gh pr create "--head=$BR" --fill', 'create --head=$BR" --fill @/work'],
    ['gh pr merge 42 "--repo=$R"', 'merge 42 --repo=$R" @/work'],
    ["gh pr merge -sRother/repo 42", "merge -sRother/repo 42 @/work"],
    ["env GH_REPO=other/repo gh pr merge 42", "merge 42 @/work override"],
    ["export GH_REPO=other/repo; gh pr merge 42", "merge 42 @/work override"],
  ]) {
    const found = await pullRequests(cmd, "/work");
    const text = found?.map(({ action, args, folder, override }) =>
      [action, ...args, `@${folder}`, ...(override ? ["override"] : [])].join(" "),
    );
    expect(text, cmd).toEqual(expected);
  }
});

test("a gh pr command is reported as unclear when its arguments or folder may differ at run time", async () => {
  for (const cmd of [
    "merge() { gh pr merge 99; }",
    "99>out gh pr merge 99",
    "{fd}>out gh pr merge 99",
    "gh >(tee log) pr merge 99",
    "gh pr >(tee log) merge 99",
    "gh pr {fd}>out merge 99",
    "{ cd / && ls; } | tail -5; gh pr merge 42",
    "f() { cd /; }; gh pr merge 42",
    "gh pr merge 42 (",
    "# Don't rebase yet\n{ cd / && ls; } | tail -5\ngh pr merge 42 --body 'x'",
    "! { gh pr merge 99; }",
    "time { cd /; }; gh pr merge 42",
    "false && cd .; gh pr merge 42",
    "cd / && ls & gh pr merge 42",
    "true || cd /; gh pr merge 42",
    "if true; then cd /; fi; gh pr merge 42",
    "echo 99 | xargs gh pr merge",
  ])
    expect(await pullRequests(cmd, "/work"), cmd).toBeUndefined();
});

test("text that only mentions a gh pr command is ignored", async () => {
  for (const cmd of [
    "echo 'gh pr merge 42'",
    "echo { gh pr merge 99",
    "gh pr edit 99 --title ready",
    "gh search issues pr --limit 5 merge",
    "cat <<'E' > notes.md\n{ gh pr merge 99; }\nE",
    "git commit -F - <<'E' 2>&1 | tail\nexplain gh pr merge\nE",
  ])
    expect(await pullRequests(cmd, "/work"), cmd).toEqual([]);
});
