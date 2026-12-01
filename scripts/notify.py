"""Open a GitHub issue when a service goes from 'up' to anything else (GitHub emails the repo owner),
and close it when the service is back up. Compares the committed status.json with the new one."""
import json, os, subprocess, sys

SITE = "https://cloudwatch.chrisgill.com/"

def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True)

def old_status():
    r = subprocess.run(["git", "show", "HEAD:status.json"], capture_output=True, text=True)
    return {s["id"]: s for s in json.loads(r.stdout)["services"]} if r.returncode == 0 else {}

def main():
    if os.environ.get("NOTIFY_TEST") == "true":
        r = gh("issue", "create", "--title", "TEST: alert email check (you can ignore this)",
               "--body", "Test of the outage email alerts. If you received this by email, alerts are working.")
        print(r.stdout, r.stderr)
        n = r.stdout.strip().rsplit("/", 1)[-1]
        if n.isdigit(): gh("issue", "close", n, "--comment", "Test complete.")
        return
    old = old_status()
    new = {s["id"]: s for s in json.load(open("status.json"))["services"]}
    for sid, s in new.items():
        was, now = (old.get(sid) or {}).get("status"), s.get("status")
        if not was or was == now: continue
        title_key = f"{s['name']}:"
        if was == "up" and now != "up":
            inc = s.get("active_incident") or (s.get("latest_incident") or {}).get("title") or ""
            body = (f"**{s['name']}** changed from **up** to **{now}**.\n\n{s.get('status_text','')}\n\n"
                    + (f"Incident: {inc}\n\n" if inc else "")
                    + f"StatusGator: {s['url']}\n\nDashboard: {SITE}")
            r = gh("issue", "create", "--title", f"{title_key} up → {now}", "--body", body)
            print(sid, "alert:", r.stdout.strip(), r.stderr.strip())
        elif now == "up":
            r = gh("issue", "list", "--state", "open", "--search", f'"{title_key}" in:title', "--json", "number,title")
            for i in json.loads(r.stdout or "[]"):
                if i["title"].startswith(title_key):
                    gh("issue", "close", str(i["number"]), "--comment", f"{s['name']} is back up.")
                    print(sid, "recovered, closed", i["number"])

main()
