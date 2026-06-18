"""
cloud_sync.py — AlwaysON Technologies
Cloud-only Jobber sync for GitHub Actions. No Excel required.

Reads Jobber credentials from environment variables (GitHub Secrets):
  JOBBER_CLIENT_ID
  JOBBER_CLIENT_SECRET
  JOBBER_REFRESH_TOKEN

Generates:
  docs/index.html          — patched dashboard (served by GitHub Pages)
  docs/projects_data.json  — all jobs
  docs/capacity_data.json  — capacity summary
  docs/opps_data.json      — pipeline & forecast

DEPENDENCIES:  pip install requests
"""

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import requests as http

# ── CREDENTIALS ───────────────────────────────────────────────────────────────
CLIENT_ID     = os.environ.get("JOBBER_CLIENT_ID",     "41f60263-44bd-465d-bc84-f7ad295b3881")
CLIENT_SECRET = os.environ.get("JOBBER_CLIENT_SECRET", "fb43650ab21f931e196e421058503073c634eb6eb38245c956975176f67eb66f")
REFRESH_TOKEN = os.environ.get("JOBBER_REFRESH_TOKEN", "")  # Required via secret

if not REFRESH_TOKEN:
    # Fall back to local token file when running on Mac
    from pathlib import Path as _Path
    _vm   = next(_Path("/sessions").glob("*/mnt/Preferences"), None) if _Path("/sessions").exists() else None
    _mac  = _Path("/Users/andrewdillion/Library/Preferences")
    _file = (_vm or _mac) / "com.alwayson.jobber_tokens.json"
    if _file.exists():
        _tok = json.loads(_file.read_text())
        REFRESH_TOKEN = _tok.get("refresh_token", "")

if not REFRESH_TOKEN:
    print("❌  JOBBER_REFRESH_TOKEN not set.")
    sys.exit(1)

# ── CONSTANTS ─────────────────────────────────────────────────────────────────
TOKEN_URL  = "https://api.getjobber.com/api/oauth/token"
JOBBER_API = "https://api.getjobber.com/api/graphql"
GQL_VER    = "2026-05-12"

STATUS_MAP = {
    "active":      "Active",
    "awaiting":    "Pending",
    "quote":       "Pending",
    "scheduled":   "Approved",
    "in_progress": "Active",
    "completed":   "Completed",
    "archived":    "Completed",
    "on_hold":     "On Hold",
    "cancelled":   "On Hold",
    "draft":       "Pending",
    "converted":   "Approved",
}
ACTIVE_STATUSES   = {"Active", "Approved", "Pending", "On Hold"}
PIPELINE_STATUSES = {"Pending", "Approved", "Active"}

# ── TOKEN ─────────────────────────────────────────────────────────────────────
def get_access_token():
    resp = http.post(TOKEN_URL, data={
        "grant_type":    "refresh_token",
        "client_id":     CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH_TOKEN,
    }, timeout=30)
    if resp.status_code != 200:
        print(f"❌  Token refresh failed {resp.status_code}: {resp.text[:300]}")
        sys.exit(1)
    data = resp.json()
    new_rt = data.get("refresh_token")
    if new_rt and new_rt != REFRESH_TOKEN:
        print("⚠️   Refresh token rotated — update JOBBER_REFRESH_TOKEN secret in GitHub.")
        print(f"    New value: {new_rt}")
    print(f"   ✓ Token ready (expires in {data.get('expires_in', 3600)//60} min)")
    return data["access_token"]


# ── GRAPHQL ───────────────────────────────────────────────────────────────────
def gql_all(token, query, root_key):
    headers = {
        "Authorization":            f"Bearer {token}",
        "Content-Type":             "application/json",
        "X-JOBBER-GRAPHQL-VERSION": GQL_VER,
    }
    nodes, cursor, retries = [], None, 0
    while True:
        resp = http.post(JOBBER_API, headers=headers,
                         json={"query": query, "variables": {"after": cursor} if cursor else {}},
                         timeout=30)
        if resp.status_code == 401:
            print("❌  Unauthorized — check credentials.")
            sys.exit(1)
        if resp.status_code != 200:
            print(f"❌  API error {resp.status_code}: {resp.text[:200]}")
            sys.exit(1)
        data = resp.json()
        if "errors" in data:
            throttled = any((e.get("extensions") or {}).get("code") == "THROTTLED"
                            for e in data["errors"])
            if throttled and retries < 3:
                retries += 1
                wait = 30 * retries
                print(f"   ⏳ Rate limited, waiting {wait}s (retry {retries}/3)...")
                time.sleep(wait)
                continue
            print(f"   ⚠️  GraphQL errors ({root_key}): {data['errors']}")
            return nodes
        retries = 0
        page   = data.get("data", {}).get(root_key, {})
        nodes += page.get("nodes", [])
        pi     = page.get("pageInfo", {})
        if pi.get("hasNextPage"):
            cursor = pi["endCursor"]
        else:
            break
    return nodes


# ── QUERIES ───────────────────────────────────────────────────────────────────
JOBS_QUERY = """
query GetJobs($after: String) {
  jobs(first: 50, after: $after) {
    nodes {
      id
      jobNumber
      title
      jobStatus
      startAt
      completedAt
      instructions
      total
      client { name companyName }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


# ── DATA MAPPING ──────────────────────────────────────────────────────────────
def map_job(raw, idx):
    client      = raw.get("client") or {}
    client_name = client.get("companyName") or client.get("name") or "Unknown"
    status      = STATUS_MAP.get((raw.get("jobStatus") or "").lower(), "Pending")
    labor       = raw.get("total") or 0
    return {
        "job_num":          f"EXT-{idx:03d}",
        "project_name":     raw.get("title") or f"Job #{raw.get('jobNumber')}",
        "client":           client_name,
        "int_ext":          "External",
        "type":             "Commercial",
        "status":           status,
        "priority":         None,
        "assigned_to":      None,
        "scope":            raw.get("instructions") or "",
        "start_date":       (raw.get("startAt") or "")[:10] or None,
        "target_complete":  (raw.get("completedAt") or "")[:10] or None,
        "actual_complete":  (raw.get("completedAt") or "")[:10] or None,
        "projected_hours":  None,
        "actual_hours":     None,
        "labor_cost":       labor,
        "materials_cost":   None,
        "total_bid":        labor,
        "actual_labor":     None,
        "actual_materials": None,
        "actual_total":     None,
        "profit_margin":    None,
        "invoiced":         None,
        "paid":             None,
        "outstanding":      labor,
        "notes":            f"JOBBER:{raw.get('id')}",
    }


def build_capacity_data(jobs):
    now     = datetime.utcnow().isoformat()
    active  = [j for j in jobs if j["status"] in ACTIVE_STATUSES]
    by_tech = {}
    for j in active:
        tech = j.get("assigned_to") or "Unassigned"
        if tech not in by_tech:
            by_tech[tech] = {
                "tech": tech, "active_jobs": 0, "backlog_hours": 0,
                "weeks_of_backlog": 0, "utilization_pct": 0,
                "overcapacity_flag": False, "hire_recommended": False,
                "weekly_schedule": {}, "over_capacity_weeks": [], "job_details": [],
            }
        by_tech[tech]["active_jobs"] += 1
        by_tech[tech]["job_details"].append({
            "job_num": j["job_num"], "name": j["project_name"],
            "hours": 0, "status": j["status"],
        })
    unassigned = sum(1 for j in active if not j.get("assigned_to"))
    return {
        "generated_at": now,
        "current_week": datetime.utcnow().strftime("%Y-W%W"),
        "config": {
            "hours_per_week": 40, "overcapacity_flag": 0.85,
            "hire_trigger_weeks": 3, "default_job_hours": 16,
        },
        "summary": {
            "known_techs":          max(len(by_tech) - (1 if "Unassigned" in by_tech else 0), 0),
            "total_weekly_capacity": 0,
            "total_backlog_hours":   0,
            "weeks_to_clear":        0,
            "hire_flags":            [],
            "unassigned_job_count":  unassigned,
        },
        "techs": by_tech,
    }


def build_opps_data(jobs):
    now      = datetime.utcnow().isoformat()
    STAGE    = {"Pending": "Proposal", "Approved": "Committed", "Active": "In Progress"}
    PROB     = {"Proposal": 0.4, "Committed": 0.9, "In Progress": 1.0}
    pipeline = [j for j in jobs if j["status"] in PIPELINE_STATUSES]

    by_stage = {}
    for j in pipeline:
        stage = STAGE.get(j["status"], j["status"])
        if stage not in by_stage:
            by_stage[stage] = {"count": 0, "value": 0.0, "hours": 0,
                               "weighted_value": 0.0, "weighted_hours": 0}
        val = j.get("total_bid") or 0
        by_stage[stage]["count"]          += 1
        by_stage[stage]["value"]          += val
        by_stage[stage]["weighted_value"] += val * PROB.get(stage, 0.5)

    best   = sum(s["value"]          for s in by_stage.values())
    likely = sum(s["weighted_value"] for s in by_stage.values())

    return {
        "generated_at":   now,
        "pipeline_count": len(pipeline),
        "forecast": {
            "best":   {"value": best,   "hours": 0, "count": len(pipeline)},
            "likely": {"value": likely, "hours": 0, "count": len(pipeline)},
            "worst":  {"value": 0,      "hours": 0, "count": 0},
            "by_stage": by_stage,
        },
        "if_won_impact": {"value": best, "hours": 0},
        "jobs": [
            {
                "job_num":        j["job_num"],
                "name":           j["project_name"],
                "client":         j["client"],
                "stage":          STAGE.get(j["status"], j["status"]),
                "value":          j.get("total_bid") or 0,
                "hours":          0,
                "prob":           int(PROB.get(STAGE.get(j["status"], ""), 0.5) * 100),
                "start_date":     j.get("start_date"),
                "target_complete":j.get("target_complete"),
                "assigned_to":    j.get("assigned_to"),
            }
            for j in pipeline
        ],
    }


# ── MAIN ──────────────────────────────────────────────────────────────────────
def main():
    print("=" * 55)
    print(f"AlwaysON Cloud Sync  —  {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC")
    print("=" * 55)

    script_dir = Path(__file__).parent
    docs_dir   = script_dir / "docs"
    docs_dir.mkdir(exist_ok=True)

    # 1. Token
    print("\n[1/4] Getting access token...")
    token = get_access_token()

    # 2. Fetch jobs
    print("\n[2/4] Fetching jobs from Jobber...")
    raw_jobs    = gql_all(token, JOBS_QUERY, "jobs")
    mapped_jobs = [map_job(raw, i + 1) for i, raw in enumerate(raw_jobs)]
    by_status   = {}
    for j in mapped_jobs:
        by_status[j["status"]] = by_status.get(j["status"], 0) + 1
    for s, n in sorted(by_status.items()):
        print(f"   {s:<15} {n}")
    print(f"   {'TOTAL':<15} {len(mapped_jobs)}")

    # 3. Build JSON
    print("\n[3/4] Building data files...")
    cap_data  = build_capacity_data(mapped_jobs)
    opps_data = build_opps_data(mapped_jobs)

    (docs_dir / "projects_data.json").write_text(json.dumps(mapped_jobs, indent=2))
    (docs_dir / "capacity_data.json").write_text(json.dumps(cap_data,    indent=2))
    (docs_dir / "opps_data.json").write_text(    json.dumps(opps_data,   indent=2))
    print(f"   ✓ projects_data.json  ({len(mapped_jobs)} jobs)")
    print(f"   ✓ capacity_data.json")
    print(f"   ✓ opps_data.json      ({opps_data['pipeline_count']} pipeline jobs)")

    # 4. Patch & copy dashboard HTML
    print("\n[4/4] Building dashboard HTML...")
    template = script_dir / "dashboard_template.html"
    if not template.exists():
        print(f"   ❌  {template} not found")
        sys.exit(1)
    html = template.read_text()
    (docs_dir / "index.html").write_text(html)
    print(f"   ✓ index.html")

    # Summary
    total_labor = sum(j.get("labor_cost") or 0 for j in mapped_jobs)
    active_n    = by_status.get("Active", 0)
    pending_n   = by_status.get("Pending", 0)
    print(f"""
✅  Done!
    {len(mapped_jobs)} jobs  |  {active_n} active  |  {pending_n} pending
    Pipeline: ${opps_data['forecast']['best']['value']:,.0f}
    Total labor: ${total_labor:,.0f}
    Output → {docs_dir}
""")


if __name__ == "__main__":
    main()
