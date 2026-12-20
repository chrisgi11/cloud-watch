#!/usr/bin/env python3
"""Refresh news.json: Google News RSS search ("items") and, if configured, a Google Alerts
Atom feed ("alerts").

Runs on GitHub Actions (.github/workflows/news.yml), hourly. The alert feed address is private, so it
comes from the ALERTS_FEED_URL environment variable (a GitHub Actions secret), never from the
repo. Each section is refreshed independently: if one fetch fails, its last good copy stays.

Offline tests:  fetch_news.py news sample_rss.xml   |   fetch_news.py alerts sample_atom.xml
"""
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "news.json"
BLOCKLIST = ROOT / "blocked_sources.txt"   # sites to hide; see the notes at the top of that file
# "outage" must be in the headline (intitle:), plus a product name anywhere. Bare words like
# Teams/Outlook without that matched sports teams, power outages and other noise.
QUERY = ('intitle:outage ("Microsoft 365" OR "Microsoft Teams" OR Outlook OR "Exchange Online" OR '
         'Azure OR Entra OR Microsoft OR AWS OR "Amazon Web Services" OR "Google Cloud" OR Cloudflare) '
         'when:2d')
MAX_ITEMS = 15
MAX_AGE_HOURS = 48   # Google doesn't always honor when:2d, so old stories are dropped here too
ATOM = "{http://www.w3.org/2005/Atom}"


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "cloud-watch/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def parse_rss(xml_bytes):
    root = ET.fromstring(xml_bytes)
    items, seen = [], set()
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if src_el is not None and is_blocked(src_el.get("url", "")):
            continue
        if source and title.endswith(" - " + source):      # Google appends " - Source"
            title = title[: -len(source) - 3].rstrip()
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "").astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if (datetime.now(timezone.utc) - when).total_seconds() > MAX_AGE_HOURS * 3600:
            continue
        key = title.lower()
        if not title or not link.startswith("https://") or key in seen:
            continue
        seen.add(key)
        items.append({"title": title, "source": source, "link": link,
                      "published": when.isoformat().replace("+00:00", "Z")})
    items.sort(key=lambda x: x["published"], reverse=True)
    return items[:MAX_ITEMS]


def real_link(href):
    """Google Alerts wraps links as google.com/url?...&url=<real>&...; unwrap to the real URL."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
    return (q.get("url") or q.get("q") or [href])[0]


LAST_STATS = {}


def domain_of(text):
    """'https://www.Example.com/path' or 'www.example.com' -> 'example.com'."""
    text = text.strip().lower()
    host = urllib.parse.urlparse(text if "://" in text else "//" + text).hostname or ""
    return host[4:] if host.startswith("www.") else host


def load_blocked():
    try:
        lines = BLOCKLIST.read_text().splitlines()
    except FileNotFoundError:
        return set()
    return {d for d in (domain_of(line.split("#", 1)[0]) for line in lines) if d}


BLOCKED = load_blocked()


def is_blocked(host):
    host = domain_of(host) if host else ""
    return any(host == d or host.endswith("." + d) for d in BLOCKED)


def parse_atom(xml_bytes):
    root = ET.fromstring(xml_bytes)
    items, seen = [], set()
    # Counts only (no feed content) so an empty result can be diagnosed from news.json.
    LAST_STATS.clear()
    LAST_STATS.update({"bytes": len(xml_bytes), "root": root.tag.split("}")[-1],
                       "atom_entries": len(list(root.iter(ATOM + "entry"))),
                       "any_entries": len([e for e in root.iter() if e.tag.split("}")[-1] in ("entry", "item")]),
                       "skipped_bad_date": 0, "skipped_bad_link_or_title": 0, "skipped_blocked": 0})
    for e in root.iter(ATOM + "entry"):
        title = plain(e.findtext(ATOM + "title"))
        link_el = e.find(ATOM + "link")
        link = real_link(link_el.get("href", "")) if link_el is not None else ""
        stamp = e.findtext(ATOM + "published") or e.findtext(ATOM + "updated") or ""
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            LAST_STATS["skipped_bad_date"] += 1
            continue
        host = urllib.parse.urlparse(link).hostname or ""
        source = host[4:] if host.startswith("www.") else host
        if is_blocked(host):
            LAST_STATS["skipped_blocked"] += 1
            continue
        key = title.lower()
        if not title or not link.startswith("https://") or key in seen:
            LAST_STATS["skipped_bad_link_or_title"] += 1
            continue
        seen.add(key)
        items.append({"title": title, "source": source, "link": link,
                      "published": when.isoformat().replace("+00:00", "Z")})
    items.sort(key=lambda x: x["published"], reverse=True)
    return items[:MAX_ITEMS]


def load_existing():
    try:
        return json.loads(OUT.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def refresh(label, fetch_and_parse):
    """Return a fresh section dict, or None (keep the old one) on any failure."""
    try:
        items = fetch_and_parse()
    except Exception as e:  # network, HTTP or XML problems: keep last good copy, don't fail the job
        print(f"{label}: failed, keeping previous copy ({type(e).__name__})")
        return None
    print(f"{label}: {len(items)} items")
    return {"fetched_at": now_iso(), "items": items}


def main():
    if len(sys.argv) == 3 and sys.argv[1] in ("news", "alerts"):                                  # offline test mode
        parser = {"news": parse_rss, "alerts": parse_atom}[sys.argv[1]]
        for it in parser(Path(sys.argv[2]).read_bytes()):
            print(json.dumps(it))
        return

    data = load_existing()

    # GitHub often drops scheduled runs, so the workflow fires every 10 minutes and
    # we refresh only when the data is at least 50 minutes old (or when forced).
    if "--force" not in sys.argv[1:]:
        try:
            age = (datetime.now(timezone.utc) -
                   datetime.fromisoformat(data["fetched_at"].replace("Z", "+00:00"))).total_seconds() / 60
            if age < 50:
                print(f"data is {age:.0f} min old, not due")
                return
        except Exception:
            pass

    news_url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": QUERY, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    news = refresh("news", lambda: parse_rss(http_get(news_url)))
    if news:
        data.update({"fetched_at": news["fetched_at"], "source": "Google News RSS",
                     "query": QUERY, "items": news["items"]})

    alerts_url = os.environ.get("ALERTS_FEED_URL", "").strip()
    if alerts_url.startswith("https://"):
        alerts = refresh("alerts", lambda: parse_atom(http_get(alerts_url)))
        if alerts:
            alerts["debug"] = dict(LAST_STATS)
            data["alerts"] = alerts
    else:
        print("alerts: ALERTS_FEED_URL not set, skipping")

    data.setdefault("items", [])
    OUT.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
# last manual refresh: 2026-11-19T03:26:31Z
