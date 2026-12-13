"""Send queued alerts (alerts.json) through the Resend API and mark them sent.
Needs RESEND_API_KEY; without it this does nothing, so the Claude scheduled task stays the sender.
Idempotency key matches that task's ("cw-<id>-<t>"), so a double send is dropped by Resend.
Email body: HTML table with labeled buttons (no raw links shown), plus a plain-text fallback."""
import json, os, html, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

SITE = "https://cloudwatch.chrisgill.com/"
FROM = "Cloud Service Watch <cloudwatch@brief.chrisgill.com>"
TO = ["chris.gill@valero.com"]
DRY = os.environ.get("DRY_RUN") == "1"
CT = ZoneInfo("America/Chicago")

COLORS = {  # status: (background, text)
    "up": ("#DCFCE7", "#166534"), "warn": ("#FEF3C7", "#92400E"), "down": ("#FEE2E2", "#991B1B"),
    "maintenance": ("#DBEAFE", "#1E40AF"), "unknown": ("#E5E7EB", "#374151"), "test": ("#E5E7EB", "#374151"),
}
LABELS = {"up": "Up", "warn": "Warning", "down": "Down", "maintenance": "Maintenance", "unknown": "Unknown", "test": "Test"}
BAR = {"warn": "#F59E0B", "down": "#DC2626", "maintenance": "#2563EB"}

def lookup():
    """Extra details from the current snapshot (what the service covers, user reports)."""
    try: return {s["id"]: s for s in json.load(open("status.json"))["services"]}
    except Exception: return {}

def pill(status):
    bg, fg = COLORS.get(status, COLORS["unknown"])
    return (f'<span style="display:inline-block;padding:3px 10px;border-radius:10px;background:{bg};'
            f'color:{fg};font-weight:bold;font-size:13px;">{LABELS.get(status, status.title())}</span>')

def row(label, value, shade):
    bg = "#F9FAFB" if shade else "#FFFFFF"
    return (f'<tr><td style="padding:10px 14px;background:{bg};color:#6B7280;font-size:13px;width:120px;'
            f'vertical-align:top;border-bottom:1px solid #E5E7EB;">{label}</td>'
            f'<td style="padding:10px 14px;background:{bg};color:#111827;font-size:14px;vertical-align:top;'
            f'border-bottom:1px solid #E5E7EB;">{value}</td></tr>')

def button(text, url):
    bg, fg, border = "#1F3A68", "#FFFFFF", "#1F3A68"
    return (f'<td style="padding:0 8px 0 0;"><a href="{html.escape(url)}" style="display:inline-block;'
            f'padding:10px 18px;background:{bg};color:{fg};border:1px solid {border};border-radius:6px;'
            f'font-size:14px;font-weight:bold;text-decoration:none;white-space:nowrap;">{text}</a></td>')

def build_html(a, extra):
    e = html.escape
    t = datetime.fromisoformat(a["t"]).astimezone(CT)
    when = t.strftime("%a %b %-d, %-I:%M %p CT")
    rows = [("Service", f'<b>{e(a["name"])}</b>'),
            ("Status", f'{pill(a["from"])} &nbsp;&rarr;&nbsp; {pill(a["to"])}'),
            ("Summary", e(a["text"]))]
    if a.get("incident"): rows.append(("Incident", e(a["incident"])))
    rows.append(("Detected", when))
    if extra.get("reports_24h") is not None: rows.append(("User reports (24h)", str(extra["reports_24h"])))
    if extra.get("covers"): rows.append(("Covers", e(extra["covers"])))
    table = "".join(row(k, v, i % 2 == 1) for i, (k, v) in enumerate(rows))
    bar = BAR.get(a["to"], "#6B7280")
    return f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:#F3F4F6;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F3F4F6;"><tr><td align="center" style="padding:16px 8px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#FFFFFF;border-radius:8px;overflow:hidden;font-family:Segoe UI,Arial,sans-serif;">
<tr><td style="background:#1F3A68;padding:14px 18px;color:#FFFFFF;font-size:16px;font-weight:bold;">Cloud Service Watch</td></tr>
<tr><td style="height:5px;background:{bar};font-size:0;line-height:0;">&nbsp;</td></tr>
<tr><td style="padding:16px 18px 6px 18px;font-size:18px;font-weight:bold;color:#111827;">{e(a["name"])} status changed</td></tr>
<tr><td style="padding:8px 18px 16px 18px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #E5E7EB;border-collapse:collapse;">{table}</table>
</td></tr>
<tr><td style="padding:0 18px 20px 18px;"><table role="presentation" cellpadding="0" cellspacing="0"><tr>
{button("StatusGator", a["url"])}{button("Cloud Watch", SITE)}
</tr></table></td></tr>
<tr><td style="padding:12px 18px;background:#F9FAFB;color:#9CA3AF;font-size:12px;">Sent when a watched service changes from Up. Data from StatusGator public pages.</td></tr>
</table></td></tr></table></body></html>"""

def build_text(a):
    lines = [f'{a["name"]}: {a["from"]} -> {a["to"]}', a["text"], a.get("incident", ""),
             "StatusGator: " + a["url"], "Cloud Watch: " + SITE]
    return "\n".join(x for x in lines if x)

def send(a, key, extra):
    payload = {"from": FROM, "to": TO, "subject": f'{a["name"]}: {a["from"]} -> {a["to"]}',
               "html": build_html(a, extra), "text": build_text(a)}
    req = urllib.request.Request(
        "https://api.resend.com/emails", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Idempotency-Key": f'cw-{a["id"]}-{a["t"]}', "User-Agent": "cloud-watch/1.0"})
    urllib.request.urlopen(req, timeout=20).read()

def main():
    key = os.environ.get("RESEND_API_KEY", "")
    if not key and not DRY:
        print("send_alerts: RESEND_API_KEY not set, skipping"); return
    queue = json.load(open("alerts.json"))
    info = lookup()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    sent = 0
    for a in queue:
        if a.get("sent") or a["id"] == "test": continue
        if datetime.fromisoformat(a["t"]) < cutoff:
            a["sent"] = True; print("expired, marked sent:", a["id"]); continue
        try:
            if DRY: print("would send:", a["name"], a["from"], "->", a["to"])
            else: send(a, key, info.get(a["id"], {}))
            a["sent"] = True; sent += 1
        except (urllib.error.URLError, OSError) as e:
            print("send failed for", a["id"], e)
    if not DRY: json.dump(queue, open("alerts.json", "w"), indent=1)
    print("send_alerts: sent", sent)

if __name__ == "__main__":
    main()
