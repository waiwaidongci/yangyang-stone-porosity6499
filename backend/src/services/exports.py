import csv
import io

from src.database import pool
from src.domain.contract import PRIMARY_OUTPUT, RESOURCE
from src.domain.decision import LANE_PENDING
from src.enums import Verdict
from src.errors import Problem
from src.models import reviews, runs


def publication(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "handoff": run["report"]["handoff"],
        "diagnostics": run["report"]["diagnostics"],
        "artifact": run["report"]["artifact"],
        "review": review,
    }


def render_csv(release):
    artifact = release["artifact"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def _is_pending(row):
    return bool(row.get("caliber_pending")) or row.get("bench_lane") == LANE_PENDING \
        or row.get("caliber_status") == "ambiguous"


def artifact_slice(run_id, mode, limit, offset):
    """Read a release's lineage and matching rows in their published order."""
    release = publication(run_id)
    artifact = release["artifact"]
    rows = artifact["records"]
    if mode == "review":
        rows = [row for row in rows if row["review"]]
    elif mode == "routine":
        # Caliber-pending coupons are not routine deliverables today.
        rows = [row for row in rows if not row["review"] and not _is_pending(row)]
    elif mode == "pending":
        rows = [row for row in rows if _is_pending(row)]
    elif mode != "all":
        raise Problem(422, "invalid_work_plan_mode", "mode must be all, review, routine or pending.")
    return release, artifact["columns"], rows, rows[offset:offset + limit]


def view_metadata(release, total, offset):
    return {"run_id": release["release_id"], "dataset_sha256": release["dataset_sha256"],
            "action": release["handoff"]["action"], "total": total, "offset": offset}


def workflow_view(run_id, mode, limit, offset, selecting):
    """Expose an approved prediction as a bounded worklist for the receiving shift."""
    release, _, rows, page = artifact_slice(run_id, mode, limit, offset)
    all_records = release["artifact"]["records"]
    if selecting and selecting != PRIMARY_OUTPUT:
        raise Problem(422, "invalid_work_plan_field", "Use this workflow's primary result for work planning.")

    def work(row):
        if _is_pending(row):
            disposition = "caliber_pending"
        elif row["review"]:
            disposition = "inspect"
        else:
            disposition = "routine"
        return {
            "id": row["id"],
            "station": row.get("station", ""),
            "porosity_raw": row.get("porosity_raw"),
            "caliber_status": row.get("caliber_status", "percent"),
            "lane": row.get("bench_lane"),
            "disposition": disposition,
            "estimate": row[PRIMARY_OUTPUT],
            "base_disagreement_pct": row.get("base_disagreement_pct"),
            "recheck_slot": row.get("recheck_slot"),
        }

    inspect = sum(bool(row["review"]) for row in all_records)
    pending = sum(_is_pending(row) for row in all_records)
    return {
        **view_metadata(release, len(rows), offset),
        "estimate_field": PRIMARY_OUTPUT,
        "inspect_total": inspect,
        "routine_total": len(all_records) - inspect - pending,
        "caliber_pending_total": pending,
        "handoff": release["handoff"],
        "items": [work(row) for row in page],
    }
