"""Fetch StatusGator public pages and run update.py. Runs in GitHub Actions.
Usage: fetch_status.py [--force]   (without --force, obeys the Central-time schedule)"""
import json, re, html, subprocess, sys, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

def due(now):
    """Run when the data is older than the tier's interval (minus slack).
    GitHub often drops or delays scheduled runs, so the workflow fires every 10 minutes
    and this check decides whether a refresh is actually needed."""
    try:
        last = datetime.fromisoformat(json.load(open("status.json"))["generated_at"].replace("Z", "+00:00"))
        age = (now.astimezone(ZoneInfo("UTC")) - last).total_seconds() / 60
    except Exception:
        return True
    wd, h = now.weekday(), now.hour          # Mon=0
    if wd >= 5: need = 230                   # weekends: every 4 h
    elif 6 <= h <= 18: need = 50             # weekdays 6 AM-6 PM: hourly
    else: need = 110                         # weekday overnight: every 2 h
    return age >= need

def lines(body):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    return [l.strip() for l in t.split("\n") if l.strip()]

def parse(body):
    L = lines(body)
    i = next(j for j, l in enumerate(L) if l.startswith("Is ") and l.endswith("down?"))
    headline = L[i + 1]
    low = headline.lower()
    if re.search(r"\bis down\b|\bdown$|\bmajor\b", low): st = "down"
    elif "maintenance" in low: st = "maintenance"
    elif re.search(r"\bis up\b", low): st = "up"
    elif re.search(r"issue|degrad|disrupt|partial|problem|outage|warn", low): st = "warn"
    else: st = "unknown"
    last = None
    k = next((j for j, l in enumerate(L) if l.startswith("StatusGator last checked")), None)
    if k is not None and re.match(r"[A-Z][a-z]+ \d+, \d{4} at ", L[k + 1]):
        last = L[k + 1]
    else:  # some pages only say "Last checked from ... 2 min. 17 sec. ago"
        m = next((re.search(r"Last checked .*? ((?:\d+ (?:hr|min|sec)\.? ?)+)ago", l) for l in L if l.startswith("Last checked from")), None)
        if m:
            secs = sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u[0]] for n, u in re.findall(r"(\d+) (hr|min|sec)", m.group(1)))
            t = datetime.now(ZoneInfo("UTC")) - timedelta(seconds=secs)
            last = t.strftime("%B %-d, %Y at %-I:%M %p UTC")
    rep = next((l for l in L if "user-submitted reports" in l), "")
    m = re.search(r"There (?:have been|has been) (no|\d+) user-submitted", rep)
    reports = None if not m else (0 if m.group(1) == "no" else int(m.group(1)))
    latest = None
    if "Incident name" in L:
        n = L.index("Incident name")
        row = L[n + 4: n + 10]          # Incident name | Duration | Started | Severity headers precede
        if len(row) >= 5 and "icon" in row[3]:
            latest = {"title": row[0], "duration": row[1], "start": re.sub(r"\s+", " ", row[2]), "severity": row[4]}
    return {"name": headline, "status": st, "status_text": headline, "last_checked": last,
            "reports_24h": reports, "active_incident": (latest or {}).get("title") if st != "up" else None,
            "latest_incident": latest}

# ---- Vendors' own public status pages -------------------------------------------------
# Each returns records: {vendor, id, name, url, raw_status, title, message, ours, elsewhere, fetch_ok}
# "ours" / "elsewhere" count open events in North America (or global / no region) vs other regions.

# Microsoft (status.cloud.microsoft): one status per product family, no regions. Microsoft says the
# M365 entry is updated only when issues stop tenant admins from reaching Service health.
MS_PUBLIC = [("m365", "Microsoft 365 (Business/Enterprise)", "mac"),
             ("azure", "Azure", "azure"),
             ("power-platform", "Power Platform", "ppac")]
NA_REGION = re.compile(r"^(us|ca|mx|northamerica|global)\b|^(us|global)$", re.I)

def get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    return urllib.request.urlopen(req, timeout=30).read()

def fetch_microsoft():
    out = []
    for key, name, path in MS_PUBLIC:
        rec = {"vendor": "microsoft", "id": key, "name": name, "url": "https://status.cloud.microsoft/"}
        try:
            d = json.loads(get("https://status.cloud.microsoft/api/posts/" + path).decode("utf-8", "replace"))
            if isinstance(d, list):
                d = d[0] if d else {}
            rec.update({"raw_status": d.get("Status"), "title": d.get("Title") or None,
                        "message": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(d.get("Message") or ""))).strip()[:400] or None,
                        "fetch_ok": True})
        except Exception as e:
            rec.update({"fetch_ok": False, "error": f"{type(e).__name__}: {e}"[:150]})
        out.append(rec)
    return out

def aws_region(ev):
    """Region code from the event's service key (e.g. 'ec2-us-east-1') or ARN; None = global."""
    m = re.search(r"((?:us|ca|mx|eu|ap|sa|me|af|il|cn)-[a-z]+-\d)$", ev.get("service", ""))
    if not m:
        m = re.search(r"arn:aws:health:([a-z]+-[a-z]+-\d)", ev.get("arn", ""))
    return m.group(1) if m else None

def fetch_aws():
    rec = {"vendor": "aws", "id": "aws", "name": "AWS", "url": "https://health.aws.amazon.com/health/status"}
    try:
        b = get("https://health.aws.amazon.com/public/currentevents")
        txt = b.decode("utf-16") if b[:2] in (b"\xfe\xff", b"\xff\xfe") else b.decode("utf-8-sig")
        events = json.loads(txt or "[]")
        ours, elsewhere = [], []
        for ev in events:
            reg = aws_region(ev)
            item = {"service": ev.get("service_name"), "region": ev.get("region_name") or reg or "Global",
                    "summary": ev.get("summary"), "status": ev.get("status")}
            (ours if reg is None or NA_REGION.match(reg) else elsewhere).append(item)
        rec.update({"raw_status": "Issues in North America" if ours else "No issues in North America",
                    "title": "; ".join(f"{e['service']} ({e['region']}): {e['summary']}" for e in ours) or None,
                    "elsewhere_detail": "; ".join(f"{e['service']} ({e['region']}): {e['summary']}" for e in elsewhere) or None,
                    "ours": len(ours), "elsewhere": len(elsewhere), "fetch_ok": True})
    except Exception as e:
        rec.update({"fetch_ok": False, "error": f"{type(e).__name__}: {e}"[:150]})
    return [rec]

def fetch_google():
    rec = {"vendor": "google", "id": "gcp", "name": "Google Cloud", "url": "https://status.cloud.google.com/"}
    try:
        incidents = json.loads(get("https://status.cloud.google.com/incidents.json").decode("utf-8"))
        ours, elsewhere = [], []
        for i in incidents:
            if i.get("end"):
                continue
            locs = [l.get("id", "") for l in (i.get("currently_affected_locations") or [])]
            item = {"desc": i.get("external_desc"), "impact": i.get("status_impact"), "locs": locs}
            (ours if not locs or any(NA_REGION.match(l) for l in locs) else elsewhere).append(item)
        worst = "No issues in North America"
        if any(x["impact"] == "SERVICE_OUTAGE" for x in ours):
            worst = "Outage in North America"
        elif any(x["impact"] == "SERVICE_DISRUPTION" for x in ours):
            worst = "Disruption in North America"
        elif ours:
            worst = "Information notice"
        rec.update({"raw_status": worst,
                    "title": "; ".join(x["desc"] or "" for x in ours) or None,
                    "elsewhere_detail": "; ".join(f"{x['desc']} ({', '.join(x['locs'])})" for x in elsewhere) or None,
                    "ours": len(ours), "elsewhere": len(elsewhere), "fetch_ok": True})
    except Exception as e:
        rec.update({"fetch_ok": False, "error": f"{type(e).__name__}: {e}"[:150]})
    return [rec]

def fetch_vendor():
    return fetch_microsoft() + fetch_aws() + fetch_google()

def main():
    if "--force" not in sys.argv and not due(datetime.now(ZoneInfo("America/Chicago"))):
        print("not due"); return
    res = {}
    for s in json.load(open("services.json")):
        url = "https://statusgator.com/services/" + s["slug"]
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
            r = parse(urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace"))
            r["name"] = s["name"]; res[s["id"]] = r
        except Exception as e:
            res[s["id"]] = {"error": f"{type(e).__name__}: {e}"[:150]}
    json.dump(res, open("/tmp/results.json", "w"))
    json.dump(fetch_vendor(), open("/tmp/vendor.json", "w"))
    print(json.dumps(res, indent=1)[:1500])
    if all("error" in v for v in res.values()):
        print("ALL FAILED; leaving data untouched"); sys.exit(1)
    subprocess.run([sys.executable, "scripts/update.py", "/tmp/results.json", "/tmp/vendor.json"], check=True)

main()
# last manual refresh: 2026-11-19T03:26:31Z
