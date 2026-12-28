"""Temporary: repeat the first browser tests and show what a stuck click waited for."""
import datetime, os, re, subprocess, sys, time
mode, seconds = sys.argv[1], int(sys.argv[2])
files = ["tests/browser-ui-view.test.ts"] + (["tests/browser-passive-monitor.test.ts"] if mode == "pair" else [])
names = "only listed Refs" if mode == "single" else "a Snapshot lists frame|only listed Refs|a quiet batch counts"
env = {**os.environ, "DOKIMOS_TEST_GROUP": "browser", "DEBUG": "pw:api,pw:protocol"}
ansi = re.compile(r"\x1b\[[0-9;]*m")
stamp = re.compile(r"\s*(\d{4}-\S+?Z)\s+(pw:\S+)\s+(.*)")
end, shown, i = time.time() + seconds, 0, 0
while time.time() < end:
    i += 1
    run = subprocess.run(["node_modules/.bin/vitest", "run", *files, "-t", names, "--reporter=verbose", "--disable-console-intercept"], env=env, capture_output=True, text=True, errors="replace")
    out = ansi.sub("", run.stdout)
    took = dict(re.findall(r"[✓×].*?(Snapshot lists|only listed|quiet batch).*?\s(\d+)ms", out))
    print(f"{mode} #{i} {took}", flush=True)
    if int(took.get("only listed", 0)) < 1200 or shown >= 2:
        continue
    shown += 1
    rows = []
    for line in ansi.sub("", run.stderr).splitlines():
        if m := stamp.match(line):
            rows.append((datetime.datetime.fromisoformat(m[1].replace("Z", "+00:00")).timestamp() * 1000, m[2], m[3]))
    at = next((n for n, r in enumerate(rows) if "elementHandle.click started" in r[2]), 0)
    origin = rows[at][0] if rows else 0
    for t, kind, text in [r for r in rows if origin - 700 < r[0] < origin + 1700][:260]:
        print(f"  {t - origin:7.0f} {kind[3:6]} {text[:260]}")
