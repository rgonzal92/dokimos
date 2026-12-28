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
    if os.environ.get("COLD"):
        subprocess.run("sync; echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null", shell=True)
    run = subprocess.run(["node_modules/.bin/vitest", "run", *files, "-t", names, "--reporter=verbose", "--disable-console-intercept"], env=env, capture_output=True, text=True, errors="replace")
    out = ansi.sub("", run.stdout)
    took = dict(re.findall(r"[✓×].*?(Snapshot lists|only listed|quiet batch).*?\s(\d+)ms", out))
    print(f"{mode} #{i} {took}", flush=True)
    rows = []
    for line in ansi.sub("", run.stderr).splitlines():
        if m := stamp.match(line):
            rows.append((datetime.datetime.fromisoformat(m[1].replace("Z", "+00:00")).timestamp() * 1000, m[2][3:6], m[3]))
    api = [r for r in rows if r[1] == "api"]
    at = next((n for n, r in enumerate(api) if "elementHandle.click started" in r[2]), None)
    if at is None:
        continue
    origin = api[at][0]
    waits = [(api[n + 1][0] - api[n][0], api[n]) for n in range(len(api) - 1) if api[n + 1][0] - api[n][0] >= 250]
    for gap, (t, _, text) in waits:
        print(f"    api gap {gap:.0f} at {t - origin:.0f} after {text[:90]}")
    stuck = [t for gap, (t, _, text) in waits if "visible, enabled and stable" in text and gap >= 500]
    if stuck and shown < 3:
        shown += 1
        for t, kind, text in [r for r in rows if stuck[0] - 400 < r[0] < stuck[0] + 1700 and "Network." not in r[2]][:220]:
            print(f"  {t - origin:7.0f} {kind} {text[:230]}")
