"""End-to-end domain scenario for the mixed-caliber contractor batch.

These tests encode the shift-handover acceptance conditions from the incident:
decimal-only batches must compute, mixed/shuffled batches must reconcile with
the canonical percent batch, clear normal coupons must be routable same day,
lineage (raw value + station) must survive per coupon id, unclear-caliber low
coupons must stay out of the high-porosity recheck roster, and a 180-coupon
handoff must complete inside the 5 second budget.
"""
import random
import time

import pytest

from src.domain import algorithm, decision
from src.domain.contract import Parameters, normalize
from src.domain.fixture import sample_rows


AMBIGUOUS_IDS = {"stone-poro-007", "stone-poro-042", "stone-poro-133"}


def station_for(coupon_id: str) -> str:
    number = int(coupon_id.split("-")[-1])
    return f"蒙川第{(number - 1) % 3 + 1}站"


def build_batch(*, mixed_notation: bool, shuffle_seed=None, ambiguous_marker=True):
    """Build a 180-coupon delivery from the deterministic fixture.

    When ``mixed_notation`` is true even-numbered coupons are written as decimal
    ratios and the rest as percent; three coupons carry an unclear caliber.
    """
    base = sample_rows()
    canonical_p = {row["id"]: round(row["porosity_pct"], 6) for row in base}
    rows = []
    for source in base:
        cid = source["id"]
        number = int(cid.split("-")[-1])
        row = {
            "id": cid,
            "station": station_for(cid),
            "dry_density": source["dry_density"],
            "echo_speed": source["echo_speed"],
            "capillary_rate": source["capillary_rate"],
            "fissure_mm": source["fissure_mm"],
        }
        if cid in AMBIGUOUS_IDS:
            # Small low-porosity readings whose convention is explicitly unclear.
            row["porosity_pct"] = 0.30 if cid != "stone-poro-042" else 0.8
            if ambiguous_marker:
                row["caliber"] = "口径不明，补口径等下一班"
        elif mixed_notation and number % 2 == 0:
            row["porosity_pct"] = canonical_p[cid] / 100.0
        else:
            row["porosity_pct"] = canonical_p[cid]
        rows.append(row)
    if shuffle_seed is not None:
        random.Random(shuffle_seed).shuffle(rows)
    return rows, canonical_p


def run_handoff(rows, **params):
    result = algorithm.evaluate(rows, Parameters(**params))
    plan = decision.handoff(result, params.get("priority_slots"))
    return result, plan


def test_clean_demo_batch_still_meets_review_gate():
    rows = sample_rows()
    result, plan = run_handoff(rows)
    assert result["metrics"]["holdout_mae"] <= decision.RULE["threshold"]
    assert plan["eligible"] is True
    assert plan["action"] == decision.RULE["success_action"]
    # Uniform record shape so compute.py's consistency check passes.
    assert result["records"] and all(set(r) == set(result["records"][0]) for r in result["records"])


def test_decimal_only_180_batch_computes_estimates():
    base = sample_rows()
    decimal_rows = [
        {**r, "porosity_pct": round(r["porosity_pct"] / 100.0, 6), "station": station_for(r["id"])}
        for r in base
    ]
    started = time.perf_counter()
    result, plan = run_handoff(decimal_rows)
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0, f"180-coupon handoff took {elapsed:.2f}s"
    assert len(result["records"]) == 180
    assert all(r["caliber_status"] == "ratio" for r in result["records"])
    assert all(r["estimated_porosity_pct"] == r["estimated_porosity_pct"] for r in result["records"])
    assert plan["eligible"] is True
    assert result["metrics"]["holdout_mae"] <= 3.5


def test_mixed_shuffled_batch_reconciles_with_canonical_percent_batch():
    mixed, _ = build_batch(mixed_notation=True, shuffle_seed=20261209)
    canonical, _ = build_batch(mixed_notation=False, shuffle_seed=None)

    res_mix, plan_mix = run_handoff(mixed)
    res_can, plan_can = run_handoff(canonical)

    by_mix = {r["id"]: r for r in res_mix["records"]}
    by_can = {r["id"]: r for r in res_can["records"]}
    assert set(by_mix) == set(by_can) == {f"stone-poro-{i:03d}" for i in range(1, 181)}

    # The review roster and the release conclusion must match across notations.
    assert plan_mix["review_ids"] == plan_can["review_ids"]
    assert plan_mix["eligible"] == plan_can["eligible"] is True
    assert plan_mix["action"] == plan_can["action"]
    assert plan_mix["review_total"] == plan_can["review_total"]

    # Every caliber-clear coupon gets the same lane/review decision regardless
    # of whether its cell was written as a ratio or percent.
    for cid, canonical_record in by_can.items():
        mixed_record = by_mix[cid]
        if canonical_record["caliber_status"] == "ambiguous":
            continue
        assert mixed_record["bench_lane"] == canonical_record["bench_lane"], cid
        assert mixed_record["review"] == canonical_record["review"], cid
        assert mixed_record["measured_porosity_pct"] == pytest.approx(
            canonical_record["measured_porosity_pct"], abs=1e-5,
        )


def test_shuffle_does_not_change_per_coupon_disposition():
    first, _ = build_batch(mixed_notation=True, shuffle_seed=11)
    second, _ = build_batch(mixed_notation=True, shuffle_seed=99)
    r1, _ = run_handoff(first)
    r2, _ = run_handoff(second)
    m1 = {r["id"]: r for r in r1["records"]}
    m2 = {r["id"]: r for r in r2["records"]}
    for cid in m1:
        assert m1[cid]["bench_lane"] == m2[cid]["bench_lane"], cid
        assert m1[cid]["review"] == m2[cid]["review"], cid
        assert m1[cid]["estimated_porosity_pct"] == m2[cid]["estimated_porosity_pct"], cid


def test_unclear_caliber_low_coupons_are_not_silently_prioritized():
    mixed, _ = build_batch(mixed_notation=True, shuffle_seed=7)
    result, plan = run_handoff(mixed)
    by_id = {r["id"]: r for r in result["records"]}

    assert plan["caliber_pending_total"] == len(AMBIGUOUS_IDS)
    assert set(plan["caliber_pending_ids"]) == AMBIGUOUS_IDS
    for cid in AMBIGUOUS_IDS:
        record = by_id[cid]
        assert record["caliber_status"] == "ambiguous"
        assert record["bench_lane"] == algorithm.LANE_PENDING
        assert record["review"] is False
        # The small raw reading was not multiplied into the high band.
        assert record["measured_porosity_pct"] < 1.0
        assert cid not in plan["review_ids"]
        assert cid not in plan["priority_ids"]
        assert cid not in plan["repeat_capillary_ids"]

    # Roster partitions the whole batch exactly once.
    assert (
        plan["review_total"]
        + plan["routine_total"]
        + plan["caliber_pending_total"]
        == 180
    )
    assert set(plan["review_ids"]).isdisjoint(plan["caliber_pending_ids"])


def test_raw_value_and_station_preserved_per_coupon_id():
    mixed, canonical_p = build_batch(mixed_notation=True, shuffle_seed=3)
    normalized = normalize([dict(row) for row in mixed])
    stored = {r["id"]: r for r in normalized}
    result, _ = run_handoff(mixed)
    by_id = {r["id"]: r for r in result["records"]}

    for row in mixed:
        cid = row["id"]
        record = by_id[cid]
        assert record["station"] == station_for(cid)
        assert record["station"] == stored[cid]["station"]
        # The original delivered cell (decimal or percent or marker value) is
        # carried through to the handoff record.
        assert record["porosity_raw"] == stored[cid]["porosity_raw"]
        assert record["porosity_raw"] is not None


def test_review_roster_matches_record_filter_and_lane_counts():
    mixed, _ = build_batch(mixed_notation=True, shuffle_seed=5)
    result, plan = run_handoff(mixed)
    flagged = [r["id"] for r in result["records"] if r["review"]]
    assert flagged == plan["review_ids"]
    priority = [r["id"] for r in result["records"] if r["bench_lane"] == "priority_saturation"]
    repeat = [r["id"] for r in result["records"] if r["bench_lane"] == "repeat_capillary"]
    assert priority == plan["priority_ids"]
    assert repeat == plan["repeat_capillary_ids"]
    assert sum(plan["lane_counts"].values()) == 180


def test_priority_slots_cap_schedules_today_but_keeps_roster():
    mixed, _ = build_batch(mixed_notation=True, shuffle_seed=8)
    result, plan = run_handoff(mixed, priority_slots=3)
    priority_records = [r for r in result["records"] if r["bench_lane"] == "priority_saturation"]
    assert len(plan["priority_today_ids"]) == min(3, len(priority_records))
    assert len(plan["priority_overflow_ids"]) == max(0, len(priority_records) - 3)
    # Slotting never removes a coupon from the review roster.
    assert len(plan["review_ids"]) == sum(r["review"] for r in result["records"])
    today_estimates = [r["estimated_porosity_pct"] for r in result["records"]
                       if r["id"] in plan["priority_today_ids"]]
    overflow_estimates = [r["estimated_porosity_pct"] for r in result["records"]
                           if r["id"] in plan["priority_overflow_ids"]]
    if overflow_estimates and today_estimates:
        assert min(today_estimates) >= max(overflow_estimates)


def test_handoff_budget_for_180_rows_is_under_five_seconds():
    rows, _ = build_batch(mixed_notation=True, shuffle_seed=13)
    # Warm up any lazy state, then time the complete domain handoff path.
    run_handoff(rows[:40])
    started = time.perf_counter()
    result = algorithm.evaluate(rows, Parameters())
    decision.handoff(result)
    assert time.perf_counter() - started < 5.0
