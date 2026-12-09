"""Return bounded, ordered review candidates from a completed computation."""
from src.enums import RunState
from src.errors import Problem
from src.services.runs import detail


def _is_pending(record):
    return bool(record.get("caliber_pending")) or record.get("bench_lane") == "caliber_pending" \
        or record.get("caliber_status") == "ambiguous"


def candidates(run_id, limit, offset, lane=None):
    run = detail(run_id)
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "triage_not_ready", "Triage requires a successful run.")
    result = run["report"]
    records = result["artifact"]["records"]
    flagged = [record for record in records if record["review"]]
    if lane:
        flagged = [record for record in flagged if record.get("bench_lane") == lane]
    lane_counts: dict[str, int] = {}
    for record in records:
        lane_name = record.get("bench_lane", "unknown")
        lane_counts[lane_name] = lane_counts.get(lane_name, 0) + 1
    return {
        "run_id": run["id"],
        "next_action": result["handoff"]["action"],
        "total": len(flagged),
        "offset": offset,
        "limit": limit,
        "review_total": sum(bool(r["review"]) for r in records),
        "caliber_pending_total": sum(_is_pending(r) for r in records),
        "lane_counts": lane_counts,
        "handoff_review_ids": result["handoff"].get("review_ids", []),
        "items": flagged[offset:offset + limit],
    }
