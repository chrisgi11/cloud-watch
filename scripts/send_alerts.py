"""Send queued alerts (alerts.json) through the Resend API and mark them sent.
Needs RESEND_API_KEY; without it this does nothing, so the Claude scheduled task stays the sender.
Idempotency key matches that task's ("cw-<id>-<t>"), so a double send is dropped by Resend."""
import json, os, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

SITE = "https://cloudwatch.chrisgill.com/"
FROM = "Cloud Service Watch <cloudwatch@brief.chrisgill.com>"
TO = ["chris.gill@valero.com"]
DRY = os.environ.get("DRY_RUN") == "1"

def send(a, key):
    body = "\n".join(x for x in [a["text"], a.get("incident", ""), a["url"], SITE] if x)
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps({"from": FROM, "to": TO, "subject": f'{a["name"]}: {a["from"]} -> {a["to"]}', "text": body}).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Idempotency-Key": f'cw-{a["id"]}-{a["t"]}', "User-Agent": "cloud-watch/1.0"})
    urllib.request.urlopen(req, timeout=20).read()

def main():
    key = os.environ.get("RESEND_API_KEY", "")
    if not key and not DRY:
        print("send_alerts: RESEND_API_KEY not set, skipping"); return
    queue = json.load(open("alerts.json"))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    sent = 0
    for a in queue:
        if a.get("sent") or a["id"] == "test": continue
        if datetime.fromisoformat(a["t"]) < cutoff:
            a["sent"] = True; print("expired, marked sent:", a["id"]); continue
        try:
            if DRY: print("would send:", a["name"], a["from"], "->", a["to"])
            else: send(a, key)
            a["sent"] = True; sent += 1
        except (urllib.error.URLError, OSError) as e:
            print("send failed for", a["id"], e)
    if not DRY: json.dump(queue, open("alerts.json", "w"), indent=1)
    print("send_alerts: sent", sent)

main()
