"""Fetch StatusGator public pages and run update.py. Runs in GitHub Actions.
Usage: fetch_status.py [--force]   (without --force, obeys the Central-time schedule)"""
import json, re, html, html.parser, subprocess, sys, urllib.request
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

def aws_events():
    b = get("https://health.aws.amazon.com/public/currentevents")
    txt = b.decode("utf-16") if b[:2] in (b"\xfe\xff", b"\xff\xfe") else b.decode("utf-8-sig")
    return json.loads(txt or "[]")

# AWS's own service catalog (the file its Health Dashboard loads): one entry per service per Region,
# keyed the same way as impacted_services in the events feed (e.g. "ec2-us-east-1", or "cloudfront" for global).
AWS_CATALOG = "https://servicedata-us-west-2-prod.s3.amazonaws.com/services.json"
AWS_LEVEL = {1: "warn", 2: "warn", 3: "down"}       # 1 informational, 2 degraded, 3 disrupted; 0 = resolved
AWS_LEVEL_TEXT = {1: "Informational", 2: "Degraded", 3: "Disrupted"}
KEY_REGION = re.compile(r"-((?:us|ca|mx|eu|ap|sa|me|af|il|cn)-[a-z]+-\d)$")

def aws_detail(events):
    """North America view of AWS: the service list from AWS's catalog, and every service there
    that an open AWS event marks as not fully up, with Region, level, event title and latest update."""
    cat = json.loads(get(AWS_CATALOG).decode("utf-8-sig"))
    now = datetime.now(ZoneInfo("UTC")).timestamp()
    na = [c for c in cat if "NA" in (c.get("locale") or []) and (c.get("launch_date") or 0) <= now]
    by_key = {c["service"]: c for c in na}
    na_regions = {c["region_id"]: c["region_name"] for c in na if c.get("region_id")}
    services = {}
    for c in na:
        s = services.setdefault(c["service_name"].strip(), {"name": c["service_name"].strip(), "regions": [], "keys": []})
        s["keys"].append(c["service"])
        s["regions"].append(c.get("region_name") or "Global")
    issues, elsewhere = {}, {}
    for ev in events:
        if str(ev.get("status", "")) == "0":          # resolved ("recent") events
            continue
        ev_reg = aws_region(ev)
        imp = ev.get("impacted_services") or {ev.get("service", ""): {"service_name": ev.get("service_name"), "current": ev.get("status")}}
        changes = ev.get("impacted_service_status_changes") or []
        log = sorted(ev.get("event_log") or [], key=lambda x: x.get("timestamp") or 0)
        last = log[-1] if log else {}
        for key, v in imp.items():
            try: lvl = int(v.get("current") or 0)
            except ValueError: lvl = 0
            if lvl <= 0:
                continue
            m = KEY_REGION.search(key)
            reg = m.group(1) if m else ev_reg       # a global key inside a regional event belongs to that Region
            name = (v.get("service_name") or ev.get("service_name") or key).strip()
            if reg is None or reg in na_regions:
                since = max((c["timestamp"] // 1000 for c in changes if c.get("service") == key), default=int(ev.get("date") or 0))
                item = {"service": name, "key": key, "region_id": reg,
                        "region": na_regions.get(reg) or (by_key.get(key) or {}).get("region_name") or ("Global" if reg is None else reg),
                        "level": lvl, "status": AWS_LEVEL.get(lvl, "warn"), "level_text": AWS_LEVEL_TEXT.get(lvl, str(lvl)),
                        "event": ev.get("summary"), "since": since, "updated": last.get("timestamp"),
                        "message": re.sub(r"\s+", " ", last.get("message") or "")[:500] or None}
                if key not in issues or issues[key]["level"] < lvl:
                    issues[key] = item
            else:
                elsewhere.setdefault(ev.get("region_name") or reg, set()).add(name)
    issues = sorted(issues.values(), key=lambda x: (-x["level"], x["service"], x["region"]))
    return {"services": sorted(services.values(), key=lambda s: s["name"].lower()),
            "regions": sorted(na_regions.values()),
            "issues": issues,
            "elsewhere": {r: len(n) for r, n in sorted(elsewhere.items())}}

def aws_row(detail):
    """The AWS row's status, from AWS's own feed, North America only."""
    issues = detail["issues"]
    n = len(detail["services"])
    stamp = datetime.now(ZoneInfo("UTC")).strftime("%B %-d, %Y at %-I:%M %p UTC")
    if not issues:
        return {"status": "up", "status_text": f"All {n} AWS services in North America operational",
                "last_checked": stamp, "reports_24h": None, "active_incident": None, "latest_incident": None}
    worst = "down" if any(i["status"] == "down" for i in issues) else "warn"
    names = sorted({i["service"] for i in issues})
    return {"status": worst,
            "status_text": f"{len(names)} of {n} AWS services in North America with issues",
            "last_checked": stamp, "reports_24h": None,
            "active_incident": "; ".join(f"{i['service']} ({i['region']}): {i['event']}" for i in issues)[:400],
            "latest_incident": None}

def google_row(rec):
    """The Google Cloud row's status, from Google's own status page, North America only
    (open incidents that name a North America location or no location, plus problems on the Americas grid).
    Information notices count as Warn, like AWS's informational level."""
    if not rec or rec.get("fetch_ok") is False:
        return {"error": "Google Cloud status page: " + ((rec or {}).get("error") or "not read")}
    issues = rec.get("issues")
    if issues is None:
        return {"error": "Google Cloud status page: product list not read"}
    n = rec.get("service_count")
    stamp = datetime.now(ZoneInfo("UTC")).strftime("%B %-d, %Y at %-I:%M %p UTC")
    if not issues:
        return {"status": "up", "status_text": f"All {n} Google Cloud products in North America operational",
                "last_checked": stamp, "reports_24h": None, "active_incident": None, "latest_incident": None}
    worst = "down" if any(i["status"] == "down" for i in issues) else "warn"
    names = sorted({i["service"] for i in issues})
    return {"status": worst,
            "status_text": f"{len(names)} of {n} Google Cloud products in North America with issues",
            "last_checked": stamp, "reports_24h": None,
            "active_incident": "; ".join(f"{i['service']} ({i['region']}): {i['event']}" for i in issues)[:400],
            "latest_incident": None}

def fetch_aws(events=None, detail=None):
    rec = {"vendor": "aws", "id": "aws", "name": "AWS", "url": "https://health.aws.amazon.com/health/status"}
    try:
        if events is None:
            events = aws_events()
        if detail:
            rec["issues"] = detail["issues"]
            rec["service_count"] = len(detail["services"])
            rec["region_count"] = len(detail["regions"])
            rec["elsewhere_services"] = detail["elsewhere"]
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
            item = {"desc": i.get("external_desc"), "impact": i.get("status_impact"), "locs": locs, "raw": i}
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
        try:
            rec.update(google_detail([x["raw"] for x in ours]))
        except Exception as e:
            print("Google product list failed:", f"{type(e).__name__}: {e}"[:150])
    except Exception as e:
        rec.update({"fetch_ok": False, "error": f"{type(e).__name__}: {e}"[:150]})
    return [rec]

GCP_LEVEL = {"SERVICE_OUTAGE": ("down", "Outage"), "SERVICE_DISRUPTION": ("warn", "Disruption"),
             "SERVICE_INFORMATION": ("info", "Information notice")}

def google_detail(open_na):
    """Google Cloud product list (status.cloud.google.com/products.json, no per-Region data) and one line per
    product named in an open incident that affects North America (or no stated location)."""
    prods = json.loads(get("https://status.cloud.google.com/products.json").decode("utf-8"))["products"]
    title = {p["id"]: (p.get("current_title") or p["title"]).strip() for p in prods}
    issues = {}
    rank = {"down": 3, "warn": 2, "info": 1}
    for inc in open_na:
        st, lvl_text = GCP_LEVEL.get(inc.get("status_impact"), ("warn", inc.get("status_impact") or "Issue"))
        locs = [l.get("title") or l.get("id") for l in (inc.get("currently_affected_locations") or [])
                if NA_REGION.match(l.get("id", ""))] or ["Location not stated"]
        upd = inc.get("most_recent_update") or {}
        for p in inc.get("affected_products") or []:
            name = title.get(p.get("id")) or (p.get("title") or "").strip()
            item = {"service": name, "region": ", ".join(locs), "status": st, "level_text": lvl_text,
                    "event": inc.get("external_desc"), "since": inc.get("begin"), "updated": upd.get("when") or inc.get("modified"),
                    "message": re.sub(r"\s+", " ", re.sub(r"[#*_>`]", "", upd.get("text") or ""))[:500] or None}
            if name not in issues or rank[issues[name]["status"]] < rank[st]:
                issues[name] = item
    names = sorted(set(title.values()), key=str.lower)
    grid = None
    try:
        grid = google_grid()
    except Exception as e:
        print("Google Americas grid failed:", f"{type(e).__name__}: {e}"[:150])
    out = {"generated_at": datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds").replace("+00:00", "Z")}
    services = []
    for n in names:
        s = {"name": n}
        if grid and n in grid["products"]:
            cells = grid["products"][n]
            s["regions"] = [grid["regions"][r] for r in cells]
            for r, st in cells.items():                  # grid shows a problem in a Region: list it if no incident did
                if st in ("warn", "down") and (n not in issues or rank[issues[n]["status"]] < rank[st]):
                    issues[n] = {"service": n, "region": grid["regions"][r], "status": st,
                                 "level_text": "Outage" if st == "down" else "Disruption",
                                 "event": "Shown on Google's Americas status grid", "since": None, "updated": None, "message": None}
        services.append(s)
    out["services"] = services
    if grid:
        out["regions"] = list(grid["regions"].values())
    json.dump(out, open("data/gcp-services.json", "w"), indent=1)
    res = {"issues": sorted(issues.values(), key=lambda x: (-rank[x["status"]], x["service"])), "service_count": len(names)}
    if grid:
        res["region_count"] = len(grid["regions"])
    return res

class _GridParser(html.parser.HTMLParser):
    """Collects table rows as lists of cells; each cell keeps its text and all attribute values."""
    def __init__(self):
        super().__init__(); self.rows, self.row, self.cell = [], None, None
    def handle_starttag(self, tag, attrs):
        if tag == "tr": self.row = []
        elif tag in ("td", "th") and self.row is not None: self.cell = {"text": "", "attrs": ""}
        if self.cell is not None:
            self.cell["attrs"] += " " + " ".join(v or "" for _, v in attrs)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(self.cell); self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row); self.row = None
    def handle_data(self, data):
        if self.cell is not None: self.cell["text"] += " " + data

def google_grid():
    """Google's Americas product x Region grid (status.cloud.google.com/regional/americas), North America only.
    Undocumented page layout: if it changes this raises and the dashboard keeps the product list and incidents."""
    p = _GridParser()
    p.feed(get("https://status.cloud.google.com/regional/americas", accept="text/html").decode("utf-8", "replace"))
    head = next((r for r in p.rows if any(re.search(r"\bus-central1\b", c["text"]) for c in r)), None)
    if not head:
        raise ValueError("no Region header row in page")
    cols = {}
    for i, c in enumerate(head):
        m = re.search(r"\b((?:us|northamerica)-[a-z]+\d+)\s*(.*)", re.sub(r"\s+", " ", c["text"]).strip())
        if m:
            cols[i] = (m.group(1), m.group(2).strip() or m.group(1))
    products = {}
    for r in p.rows:
        if r is head or len(r) != len(head):
            continue
        name = re.sub(r"\s+", " ", r[0]["text"]).strip()
        if not name:
            continue
        cells = {}
        for i, (rid, _) in cols.items():
            blob = (r[i]["attrs"] + " " + r[i]["text"]).lower()
            if "outage" in blob: cells[rid] = "down"
            elif "disruption" in blob: cells[rid] = "warn"
            elif "available" in blob: cells[rid] = "up"
        if cells:
            products[name] = cells
    if len(products) < 50:
        raise ValueError(f"only {len(products)} products parsed")
    regions = {rid: f"{label} ({rid})" for rid, label in cols.values()}
    print(f"Google grid: {len(products)} products, {len(regions)} North America Regions")
    return {"regions": regions, "products": products}

def fetch_vendor(aws_ev=None, aws_det=None, google=None):
    return fetch_microsoft() + fetch_aws(aws_ev, aws_det) + (google or fetch_google())

def main():
    if "--force" not in sys.argv and not due(datetime.now(ZoneInfo("America/Chicago"))):
        print("not due"); return
    res = {}
    aws_ev = aws_det = None
    try:
        aws_ev = aws_events()
        aws_det = aws_detail(aws_ev)
        json.dump({"generated_at": datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds").replace("+00:00", "Z"),
                   "regions": aws_det["regions"], "services": aws_det["services"]},
                  open("data/aws-services.json", "w"), indent=1)
    except Exception as e:
        aws_err = f"{type(e).__name__}: {e}"[:150]
        print("AWS feed failed:", aws_err)
    google = fetch_google()[0]                        # Google Cloud's own status page: row + vendor record
    for s in json.load(open("services.json")):
        if s.get("source") == "google":               # this row comes from Google's own status page, not StatusGator
            r = google_row(google)
            if "error" not in r:
                r["name"] = s["name"]
            res[s["id"]] = r
            continue
        if s.get("source") == "aws":                  # this row comes from AWS's own feed, not StatusGator
            if aws_det:
                r = aws_row(aws_det); r["name"] = s["name"]; res[s["id"]] = r
            else:
                res[s["id"]] = {"error": "AWS Health feed: " + aws_err}
            continue
        url = "https://statusgator.com/services/" + s["slug"]
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
            r = parse(urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace"))
            r["name"] = s["name"]; res[s["id"]] = r
        except Exception as e:
            res[s["id"]] = {"error": f"{type(e).__name__}: {e}"[:150]}
    json.dump(res, open("/tmp/results.json", "w"))
    json.dump(fetch_vendor(aws_ev, aws_det, [google]), open("/tmp/vendor.json", "w"))
    print(json.dumps(res, indent=1)[:1500])
    if all("error" in v for v in res.values()):
        print("ALL FAILED; leaving data untouched"); sys.exit(1)
    subprocess.run([sys.executable, "scripts/update.py", "/tmp/results.json", "/tmp/vendor.json"], check=True)

main()
# last manual refresh: 2026-11-19T03:26:31Z
