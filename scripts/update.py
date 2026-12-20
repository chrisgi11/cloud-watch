#!/usr/bin/env python3
"""Merge one round of fetched StatusGator results into status.json and history.json.

Usage: python3 scripts/update.py results.json [vendor.json]

vendor.json (optional) is a list of records from vendors' own public status pages
(see fetch_vendor in fetch_status.py); it is stored in status.json under "vendor" and
archived in data/vendor/YYYY-MM.csv.

results.json is a JSON object keyed by service id (see services.json). Each value is
either the record extracted from the service's StatusGator page:
  {"status": "up|warn|down|maintenance|unknown", "status_text": str,
   "last_checked": str, "reports_24h": int|null,
   "active_incident": str|null,
   "latest_incident": {"title","start","severity","duration"}|null}
or {"error": "why the fetch failed"}.
"""
import csv
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HISTORY_DAYS = 7          # history.json: short rolling window that feeds the "Last 24 checks" strip
ARCHIVE_DIR = ROOT / "data" / "checks"        # permanent record: one CSV per month, one row per service per run
INCIDENTS = ROOT / "data" / "incidents.json"  # permanent incident log, one entry per incident
CSV_FIELDS = ["t", "id", "status", "status_text", "reports_24h", "active_incident",
              "sg_last_checked", "fetch_ok", "scope"]
VALID = {"up", "warn", "down", "maintenance", "unknown"}
ALIASES = {
    "operational": "up", "ok": "up", "good": "up",
    "warning": "warn", "degraded": "warn", "minor": "warn", "partial": "warn",
    "outage": "down", "major": "down", "critical": "down",
    "maint": "maintenance",
}


def norm_status(value):
    s = str(value or "").strip().lower()
    s = ALIASES.get(s, s)
    return s if s in VALID else "unknown"


TS_RE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}(?: at)? \d{1,2}:\d{2} ?[AP]M(?: UTC)?")


def clean_ts(value):
    """The page extraction sometimes returns a whole sentence; keep only the date/time in it."""
    m = TS_RE.search(str(value or ""))
    return m.group(0) if m else None


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def load(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# Region scope, read from incident titles. "ours" = North America.
OURS_RE = re.compile(r"\b(north america|americas|united states|u\.s\.|usa|us-(east|west)|canada|nam)\b", re.I)
ELSEWHERE_RE = re.compile(r"\b(europe|european|emea|uk|united kingdom|germany|france|asia|apac|asia[- ]pacific|"
                          r"japan|india|australia|china|korea|singapore|latin america|south america|brazil|"
                          r"middle east|africa|eu-|ap-|sa-|me-|af-)", re.I)


def scope_of(title):
    """'ours' if the title names North America, 'elsewhere' if it names only other regions,
    'unspecified' if it names no region (treated as possibly ours), None if there is no title."""
    if not title:
        return None
    if OURS_RE.search(title) or re.search(r"\bUS\b", title):
        return "ours"
    if ELSEWHERE_RE.search(title):
        return "elsewhere"
    return "unspecified"


def archive_checks(now, out):
    """Append this run to data/checks/YYYY-MM.csv. Nothing in the archive is ever deleted."""
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    path = ARCHIVE_DIR / f"{now:%Y-%m}.csv"
    if path.exists():
        with path.open(newline="") as f:
            rows = list(csv.DictReader(f))
            old_fields = rows and list(rows[0].keys())
        if old_fields and old_fields != CSV_FIELDS:   # a column was added: rewrite with the new header
            with path.open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval="", extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if new:
            w.writeheader()
        t = now.isoformat().replace("+00:00", "Z")
        for rec in out:
            w.writerow({
                "t": t, "id": rec["id"],
                "status": rec["status"] if rec["fetch_ok"] else "unknown",
                "status_text": rec.get("status_text") if rec["fetch_ok"] else "",
                "reports_24h": "" if rec.get("reports_24h") is None or not rec["fetch_ok"] else rec["reports_24h"],
                "active_incident": (rec.get("active_incident") or "") if rec["fetch_ok"] else "",
                "sg_last_checked": (rec.get("sg_last_checked") or "") if rec["fetch_ok"] else "",
                "fetch_ok": "1" if rec["fetch_ok"] else "0",
                "scope": (rec.get("scope") or "") if rec["fetch_ok"] else "",
            })


def log_incidents(now_iso, out):
    """Keep one entry per incident in data/incidents.json: when this dashboard first and
    last saw it, and when it stopped being shown as active."""
    log = load(INCIDENTS, [])
    open_by_key = {(i["id"], i["title"]): i for i in log if i.get("active")}
    seen_active = set()
    for rec in out:
        if not rec["fetch_ok"]:
            continue
        sid = rec["id"]
        title = rec.get("active_incident")
        if title:
            key = (sid, title)
            seen_active.add(key)
            inc = open_by_key.get(key)
            if inc:
                inc["last_seen"] = now_iso
            else:
                inc = {"id": sid, "title": title, "scope": scope_of(title),
                       "first_seen": now_iso, "last_seen": now_iso,
                       "cleared_seen": None, "active": True,
                       "start": None, "severity": None, "duration": None}
                log.append(inc)
                open_by_key[key] = inc
        li = rec.get("latest_incident")
        if li and li.get("title"):
            match = next((i for i in reversed(log)
                          if i["id"] == sid and i["title"] == li["title"]
                          and (i.get("start") in (None, li.get("start")))), None)
            if match:
                for k in ("start", "severity", "duration"):
                    if li.get(k):
                        match[k] = li[k]
            else:
                log.append({"id": sid, "title": li["title"], "scope": scope_of(li["title"]),
                            "first_seen": now_iso,
                            "last_seen": now_iso, "cleared_seen": None, "active": False,
                            "start": li.get("start"), "severity": li.get("severity"),
                            "duration": li.get("duration")})
    fetched = {r["id"] for r in out if r["fetch_ok"]}
    for key, inc in open_by_key.items():
        if key not in seen_active and key[0] in fetched:
            inc["active"] = False
            inc["cleared_seen"] = now_iso
    INCIDENTS.parent.mkdir(parents=True, exist_ok=True)
    INCIDENTS.write_text(json.dumps(log, indent=1) + "\n")


VENDOR_DIR = ROOT / "data" / "vendor"
AWS_ISSUES_DIR = ROOT / "data" / "aws"   # permanent: one row per North America AWS service issue per run
AWS_ISSUE_FIELDS = ["t", "service", "key", "region", "status", "level_text", "event", "since"]


def archive_aws_issues(now_iso, now, recs):
    rec = next((r for r in recs if r.get("vendor") == "aws" and r.get("fetch_ok") and "issues" in r), None)
    if not rec:
        return
    AWS_ISSUES_DIR.mkdir(parents=True, exist_ok=True)
    f = AWS_ISSUES_DIR / f"{now:%Y-%m}.csv"
    new = not f.exists()
    with f.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=AWS_ISSUE_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        for i in rec["issues"]:
            w.writerow({**i, "t": now_iso,
                        "since": datetime.fromtimestamp(i["since"], timezone.utc).isoformat().replace("+00:00", "Z") if i.get("since") else ""})
VENDOR_FIELDS = ["t", "vendor", "id", "status", "raw_status", "title", "ours", "elsewhere", "elsewhere_detail", "fetch_ok"]


def vendor_status(raw):
    s = str(raw or "").strip().lower()
    if s in ("available", "operational", "healthy", "good", "no issues in north america", "information notice"):
        return "up"
    if not s:
        return "unknown"
    if "maint" in s:
        return "maintenance"
    if any(w in s for w in ("outage", "unavailable", "down")):
        return "down"
    return "warn"   # degraded, investigating, advisory, restoring, etc.


def merge_vendor(path, now, previous):
    """Normalize the vendors' own status records; on a failed fetch keep the previous one."""
    if not path:
        return previous
    try:
        recs = json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return previous
    prev = {(r["vendor"], r["id"]): r for r in previous or []}
    now_iso = now.isoformat().replace("+00:00", "Z")
    out = []
    for r in recs:
        if r.get("fetch_ok"):
            r["status"] = vendor_status(r.get("raw_status"))
            r["fetched_at"] = now_iso
        else:
            old = prev.get((r["vendor"], r["id"]))
            r = {**old, "fetch_ok": False, "error": r.get("error")} if old else {**r, "status": "unknown", "fetched_at": None}
        out.append(r)
    VENDOR_DIR.mkdir(parents=True, exist_ok=True)
    f = VENDOR_DIR / f"{now:%Y-%m}.csv"
    if f.exists():
        with f.open(newline="") as fh:
            rows = list(csv.DictReader(fh))
        if rows and list(rows[0].keys()) != VENDOR_FIELDS:
            with f.open("w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=VENDOR_FIELDS, restval="", extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
    new = not f.exists()
    with f.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=VENDOR_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in out:
            w.writerow({"t": now_iso, "vendor": r["vendor"], "id": r["id"],
                        "status": r["status"] if r.get("fetch_ok") else "unknown",
                        "raw_status": r.get("raw_status") if r.get("fetch_ok") else "",
                        "title": (r.get("title") or "") if r.get("fetch_ok") else "",
                        "ours": r.get("ours", "") if r.get("fetch_ok") else "",
                        "elsewhere": r.get("elsewhere", "") if r.get("fetch_ok") else "",
                        "elsewhere_detail": (r.get("elsewhere_detail") or "") if r.get("fetch_ok") else "",
                        "fetch_ok": "1" if r.get("fetch_ok") else "0"})
    archive_aws_issues(now_iso, now, out)
    return out


UPTIME = ROOT / "data" / "uptime.json"
UPTIME_WINDOWS = {"24h": 1, "7d": 7, "30d": 30}
MAX_HOLD = timedelta(hours=5)   # a status counts until the next check, at most this long (longest schedule gap is 4 h)


def write_uptime(now, services):
    """Time-weighted share of each status per service and for the core services combined.
    Uptime = share of time fully 'up'; 'warn' and 'down' both count against it.
    Time with no data (failed fetch or a gap longer than MAX_HOLD) is left out and reported."""
    rows = []
    for f in sorted(ARCHIVE_DIR.glob("*.csv"))[-2:]:
        with f.open(newline="") as fh:
            rows += list(csv.DictReader(fh))
    # A service whose data source changed is counted only from its "tracked_since" time
    # (AWS and Google Cloud: from when they moved to the vendor's own North America status).
    parse = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))
    tracked = {s["id"]: parse(s["tracked_since"]) for s in services if s.get("tracked_since")}
    by_id = {}
    for r in rows:
        t = parse(r["t"])
        if r["id"] in tracked and t < tracked[r["id"]]:
            continue
        by_id.setdefault(r["id"], []).append((t, r["status"]))
    first = min((pts[0][0] for pts in (sorted(v) for v in by_id.values())), default=now)
    since = {sid: min(pts)[0] for sid, pts in by_id.items()}

    def split(ids, days):
        start = now - timedelta(days=days)
        tot = {"up": 0.0, "warn": 0.0, "down": 0.0}
        for sid in ids:
            pts = sorted(by_id.get(sid, []))
            for i, (t, st) in enumerate(pts):
                end = min(pts[i + 1][0] if i + 1 < len(pts) else now, t + MAX_HOLD)
                a, b = max(t, start), end
                if b <= a:
                    continue
                key = "up" if st == "up" else "down" if st == "down" else "warn" if st == "warn" else None
                if key:   # maintenance / unknown: not counted either way
                    tot[key] += (b - a).total_seconds()
        known = sum(tot.values())
        if not known:
            return None
        pct = {k: 100 * v / known for k, v in tot.items()}
        return {k: round(v, 2) for k, v in pct.items()}

    core = [s["id"] for s in services if s.get("critical")]
    out = {"generated_at": now.isoformat().replace("+00:00", "Z"),
           "data_since": first.isoformat().replace("+00:00", "Z"),
           "core_ids": core,
           "since": {sid: t.isoformat().replace("+00:00", "Z") for sid, t in since.items()},
           "windows": {}}
    for label, days in UPTIME_WINDOWS.items():
        out["windows"][label] = {
            "days": days,
            "full": (now - first) >= timedelta(days=days),
            "core": split(core, days),
            "services": {s["id"]: split([s["id"]], days) for s in services},
            "services_full": {s["id"]: (now - since.get(s["id"], now)) >= timedelta(days=days) for s in services},
        }
    UPTIME.write_text(json.dumps(out, indent=1) + "\n")


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: update.py results.json [vendor.json]")
    results = json.loads(Path(sys.argv[1]).read_text())
    services = json.loads((ROOT / "services.json").read_text())
    prev_status = load(ROOT / "status.json", {})
    previous = {s["id"]: s for s in prev_status.get("services", [])}
    now = datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = now.isoformat().replace("+00:00", "Z")

    out, snapshot, failures = [], {}, []
    for svc in services:
        sid = svc["id"]
        url = svc.get("url") or f"https://statusgator.com/services/{svc['slug']}"
        r = results.get(sid)
        base = {"id": sid, "name": svc["name"], "covers": svc["covers"], "url": url, "group": svc.get("group", ""),
                "critical": bool(svc.get("critical"))}
        if not isinstance(r, dict) or "error" in r:
            failures.append(sid)
            prev = previous.get(sid)
            err = (r or {}).get("error", "no result") if isinstance(r, dict) else "no result"
            if prev:
                rec = {**prev, **base, "fetch_ok": False, "fetch_error": err}
            else:
                rec = {**base, "status": "unknown", "status_text": "No data yet",
                       "sg_last_checked": None, "reports_24h": None,
                       "active_incident": None, "latest_incident": None,
                       "fetched_at": None, "fetch_ok": False, "fetch_error": err}
            snapshot[sid] = "unknown"
        else:
            li = r.get("latest_incident")
            if isinstance(li, dict) and li.get("title"):
                li = {k: li.get(k) for k in ("title", "start", "severity", "duration")}
            else:
                li = None
            rec = {**base,
                   "status": norm_status(r.get("status")),
                   "status_text": r.get("status_text"),
                   "sg_last_checked": clean_ts(r.get("last_checked")),
                   "reports_24h": to_int(r.get("reports_24h")),
                   "active_incident": r.get("active_incident") or None,
                   "latest_incident": li,
                   "fetched_at": now_iso, "fetch_ok": True, "fetch_error": None}
            rec["scope"] = scope_of(rec["active_incident"])
            snapshot[sid] = rec["status"]
        out.append(rec)

    vendor = merge_vendor(sys.argv[2] if len(sys.argv) == 3 else None, now, prev_status.get("vendor"))
    (ROOT / "status.json").write_text(json.dumps(
        {"generated_at": now_iso, "source": "StatusGator public service pages",
         "services": out, "vendor": vendor or []}, indent=2) + "\n")

    history = load(ROOT / "history.json", [])
    cutoff = now - timedelta(days=HISTORY_DAYS)
    history = [h for h in history
               if datetime.fromisoformat(h["t"].replace("Z", "+00:00")) >= cutoff]
    history.append({"t": now_iso, "s": snapshot})
    (ROOT / "history.json").write_text(json.dumps(history, separators=(",", ":")) + "\n")

    archive_checks(now, out)
    log_incidents(now_iso, out)
    write_uptime(now, services)

    for rec in out:
        flag = "" if rec["fetch_ok"] else "  (FETCH FAILED: %s)" % rec["fetch_error"]
        print(f"{rec['id']:15} {rec['status']:12} reports24h={rec['reports_24h']}{flag}")
    print(f"history points: {len(history)}; failures: {len(failures)}")


if __name__ == "__main__":
    main()
