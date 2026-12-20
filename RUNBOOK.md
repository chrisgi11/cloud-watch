# Cloud Service Watch — scheduled check runbook

Each scheduled run refreshes `status.json` and `history.json`. GitHub Pages serves
`index.html`, which reads them. No API keys are used: data comes from StatusGator's
public service pages.

## Steps for one run

1. For every entry in `services.json`, fetch `https://statusgator.com/services/<slug>`
   with WebFetch, all fetches in parallel, using exactly this prompt:

   > Return only JSON: {"name":..., "status": "up|warn|down|maintenance|unknown" exactly as
   > the page's main status says, "status_text": the headline sentence, "last_checked":
   > the timestamp only, e.g. "November 17, 2026 at 1:32 PM UTC" (not a sentence), "reports_24h": number or null, "active_incident": title or null,
   > "latest_incident": {"title","start","severity","duration"} or null}.
   > "active_incident" is only an incident the page shows as ongoing/unresolved.

2. Write `/tmp/results.json`: an object keyed by service `id`. Each value is the JSON
   returned for that service. If a fetch failed or returned no usable JSON, use
   `{"error": "<short reason>"}` for that id — never invent values.
3. Run `python3 scripts/update.py /tmp/results.json` from the repo root.
4. Commit `status.json`, `history.json` and `data/` with message
   `status: <UTC timestamp>` and push to `main`.
5. If 3 or more services failed to fetch, still commit (the page shows the failure),
   and report the failures in the run's final message.

## Files

- `services.json` — watched services (id, display name, StatusGator slug, what it covers)
- `scripts/update.py` — merges one round of results; keeps 7 days in history.json and appends to the permanent archive in data/
- `status.json` — latest snapshot (written by update.py)
- `history.json` — one entry per run, 7-day rolling window (feeds the "Last 24 checks" strip)
- `data/checks/YYYY-MM.csv` — permanent archive: one row per service per run (status, status text, user reports, active incident, StatusGator check time, whether the fetch worked, and region scope). Never pruned.
- Region scope (`scope`), read from incident titles: `ours` = names North America; `elsewhere` = names only other regions; `unspecified` = names no region (treated as possibly ours); blank = no incident title available.
- `data/incidents.json` — permanent incident log: provider, title, when this dashboard first and last saw it, when it cleared, and StatusGator's start/severity/duration when shown.
- `index.html` — the dashboard
- `data/vendor/YYYY-MM.csv` — each vendor's own public status page per run (Microsoft: status.cloud.microsoft — one status each for Microsoft 365 business, Azure, Power Platform; AWS: health.aws.amazon.com/public/currentevents, UTF-16 JSON; Google: status.cloud.google.com/incidents.json, open = no `end`). AWS and Google events are split into North America (us/ca/mx/northamerica/global/no region) vs elsewhere; only North America sets the dot's color, elsewhere is counted. Microsoft says its M365 entry is updated only when issues stop tenant admins from reaching Service health. Shown on the group header row; stored in `status.json` under `vendor`.
- User report counts are still archived in `data/checks/` but are no longer shown on the page.
- `data/uptime.json` — written every run: time-weighted share of Up / Warn / Down per service and for the core services combined (`critical: true` in services.json), for the past 24 h, 7 d and 30 d. Uptime = fully Up; Warn and Down both count against it. A status holds until the next check, at most 5 h; unknown/maintenance time is left out. Feeds the uptime tiles. A service with `tracked_since` in services.json (AWS, Google Cloud: when each moved to the vendor's own North America status) is counted only from that time; earlier checks are treated as missing, on the page too.
- Amazon Web Services row (`"source": "aws"` in services.json) does not use StatusGator. It comes from AWS's own Health Dashboard: the service catalog `servicedata-us-west-2-prod.s3.amazonaws.com/services.json` (one entry per service per Region; North America = locale `NA`, GovCloud excluded, not-yet-launched entries excluded) and `health.aws.amazon.com/public/currentevents`, matched by service key (e.g. `lambda-us-east-1`). AWS levels: 1 informational, 2 degraded, 3 disrupted (all count against uptime; 3 = Down). Writes `data/aws-services.json` (service list) and `data/aws/YYYY-MM.csv` (one row per North America service issue per run, never pruned). Both AWS sources are undocumented and may change format.
- Google Cloud product list: `status.cloud.google.com/products.json` (current product names); North America Regions per product and per-Region status are read from the Americas grid on `status.cloud.google.com/regional/americas` (page layout, not a data file — if parsing fails the product list and incidents still show) written to `data/gcp-services.json`. Products named in open Google incidents that affect North America (or state no location) are listed under the Google Cloud row and stored in `status.json` under `vendor` → google → `issues`. Google Cloud Platform row (`"source": "google"` in services.json) does not use StatusGator: its status comes from the same Google data (Warn for a disruption or information notice, Down for an outage, North America or no stated location only).
