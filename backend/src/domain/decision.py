"""Handoff criterion and reconciled shift plan for the porosity workflow.

The review list (``review_ids``) is derived from the same per-coupon records
that feed triage, the release CSV and the work-plan, so the review roster and
the release conclusion can never disagree.  Caliber-pending coupons are listed
separately and never appear in the high-porosity review roster.
"""

from collections import Counter


RULE = {"metric": 'holdout_mae', "operator": '<=', "threshold": 3.5,
        "success_action": 'assign_saturation_bench', "fallback_action": 'repeat_capillary_measurement'}

# Operational lanes exposed to the receiving shifts.
LANE_ROUTINE = "routine_saturation"
LANE_PRIORITY = "priority_saturation"
LANE_REPEAT = "repeat_capillary"
LANE_PENDING = "caliber_pending"


def handoff(result, priority_slots=None):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    records = result["records"]

    review_records = [row for row in records if row.get("review")]
    review_ids = [row["id"] for row in review_records]
    pending_records = [
        row for row in records
        if row.get("caliber_pending") or row.get("bench_lane") == LANE_PENDING
        or row.get("caliber_status") == "ambiguous"
    ]
    pending_ids = [row["id"] for row in pending_records]

    lane_counts = dict(sorted(Counter(row["bench_lane"] for row in records).items()))
    caliber_counts = dict(sorted(Counter(
        row.get("caliber_status", "percent") for row in records
    ).items()))

    priority_ids = [row["id"] for row in records if row.get("bench_lane") == LANE_PRIORITY]
    repeat_ids = [row["id"] for row in records if row.get("bench_lane") == LANE_REPEAT]
    routine_ids = [row["id"] for row in records if row.get("bench_lane") == LANE_ROUTINE]
    priority_today_ids = [row["id"] for row in records if row.get("recheck_slot") == "today"]
    priority_overflow_ids = [
        row["id"] for row in records if row.get("recheck_slot") == "next_shift"
    ]

    return {
        **RULE,
        "observed": value,
        "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": review_ids,
        # Reconciliation counters and rosters for the downstream shifts.
        "total_records": len(records),
        "review_total": len(review_ids),
        "routine_total": len(routine_ids),
        "caliber_pending_total": len(pending_ids),
        "caliber_pending_ids": pending_ids,
        "lane_counts": lane_counts,
        "caliber_counts": caliber_counts,
        "priority_ids": priority_ids,
        "repeat_capillary_ids": repeat_ids,
        "routine_ids": routine_ids,
        "priority_capacity": priority_slots,
        "priority_today_ids": priority_today_ids,
        "priority_overflow_ids": priority_overflow_ids,
    }
