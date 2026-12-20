"""Queue an email alert (alerts.json) when a Microsoft 365 service goes from 'up' to anything else.
scripts/send_alerts.py sends them when the RESEND_API_KEY secret is set; otherwise a Claude scheduled task does.
Compares the committed status.json with the new one."""
import json, os, subprocess, sys
from datetime import datetime, timezone

SITE = "https://cloudwatch.chrisgill.com/"
ALERT_GROUP = "Microsoft 365"   # only services in this group queue email alerts (AWS and Google Cloud do not)

def old_status():
    r = subprocess.run(["git", "show", "HEAD:status.json"], capture_output=True, text=True)
    return {s["id"]: s for s in json.loads(r.stdout)["services"]} if r.returncode == 0 else {}

def main():
    try: queue = json.load(open("alerts.json"))
    except Exception: queue = []
    if os.environ.get("NOTIFY_TEST") == "true":
        queue.append({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": "test", "name": "Test alert",
                      "from": "up", "to": "test", "text": "Test of the outage email alerts.", "incident": "", "url": SITE, "sent": False})
        json.dump(queue[-50:], open("alerts.json", "w"), indent=1); return
    old = old_status()
    new = {s["id"]: s for s in json.load(open("status.json"))["services"]}
    for sid, s in new.items():
        was, now = (old.get(sid) or {}).get("status"), s.get("status")
        if s.get("group") != ALERT_GROUP:        # email alerts are for Microsoft 365 services only
            continue
        if was == "up" and now != "up":
            inc = s.get("active_incident") or (s.get("latest_incident") or {}).get("title") or ""
            queue.append({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": sid, "name": s["name"],
                          "from": was, "to": now, "text": s.get("status_text", ""), "incident": inc, "url": s["url"], "sent": False})
            print("queued alert for", sid)
    json.dump(queue[-50:], open("alerts.json", "w"), indent=1)

main()
