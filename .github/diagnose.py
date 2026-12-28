"""Temporary: run the first browser tests on a fresh machine and show where redraws stop."""
import json, os, re, subprocess, sys
files = ["tests/browser-ui-view.test.ts"] + (["tests/browser-passive-monitor.test.ts"] if sys.argv[1] == "pair" else [])
env = {**os.environ, "DOKIMOS_TEST_GROUP": "browser"}
def gaps(times, start, end):
    points = [t for t in times if start - 600 <= t <= end]
    return [(b - a, a - start) for a, b in zip(points, points[1:]) if b - a > 150] or f"none of {len(points)}"
for i in range(1, 5):
    run = subprocess.run(["node_modules/.bin/vitest", "run", *files, "-t", "a Snapshot lists frame|only listed Refs|a quiet batch counts", "--reporter=verbose", "--disable-console-intercept"], env=env, capture_output=True, text=True, errors="replace")
    out = re.sub(r"\x1b\[[0-9;]*m", "", run.stdout)
    print(f"{sys.argv[1]} #{i} {dict(re.findall(r'[✓×].*?(Snapshot lists|only listed|quiet batch).*?\s(\d+)ms', out))}", flush=True)
    print("   first frame", re.findall(r"\[DEBUG-warm\] (\d+)", out))
    m = re.search(r"\[DEBUG-stall\] (\{.*\})", out)
    if not m:
        print("   no probe", " | ".join(l.strip() for l in out.splitlines() if "Error" in l)[:400])
        continue
    d = json.loads(m[1])
    c = d["clicked"]
    print(f"   click took {d['tookMs']} failed={d['failed']}")
    for f in d["seen"]:
        if f: print(f"   {f['url']:<32} redraw gaps {gaps(f['raf'], c, c + d['tookMs'] + 2600)} first {f['raf'][0] - c if f['raf'] else None} count {len(f['raf'])} | timer gaps {gaps(f['timer'], c, c + d['tookMs'] + 2600)} | {[[s[0] - c, *s[1:]] for s in f['seen']]}")
