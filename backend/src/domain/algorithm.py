"""Stack a linear physical baseline with a nonlinear saturation estimator.

The evaluation is order-independent: rows are resolved to canonical percent
units, ambiguous-caliber coupons are parked in ``caliber_pending`` (they are
kept in the handoff with their raw value and station but never enter the
review lanes), and the model split is taken after sorting coupons by id so a
shuffled contractor sheet cannot change anyone's disposition.

Every coupon receives a prediction record.  For caliber-clear coupons the two
base-model opinions and their disagreement are out-of-fold (each coupon is
scored by a model that did not train on it); the outer 25 % holdout still
drives the reviewer gate metric ``holdout_mae``.  Caliber-pending coupons get
an advisory feature-based estimate but are always routed to the pending lane.
"""
import numpy as np
from sklearn.ensemble import StackingRegressor
from sklearn.metrics import mean_absolute_error
from sklearn.model_selection import KFold, cross_val_predict, train_test_split
from sklearn.neighbors import KNeighborsRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import number
from src.domain.porosity import CALIBER_AMBIGUOUS, CALIBER_PERCENT, normalize_batch


FIELDS = ("dry_density", "echo_speed", "capillary_rate", "fissure_mm")
REPEAT_DISAGREEMENT = 2.7
PRIORITY_POROSITY = 28.0

LANE_ROUTINE = "routine_saturation"
LANE_PRIORITY = "priority_saturation"
LANE_REPEAT = "repeat_capillary"
LANE_PENDING = "caliber_pending"

_HOLDOUT_SEED = 51
_OOF_SEED = 36
_OOF_FOLDS = 5


def _linear_baseline(meta_alpha=None):
    return make_pipeline(StandardScaler(), Ridge(alpha=1.4))


def _local_baseline():
    return make_pipeline(StandardScaler(), KNeighborsRegressor(n_neighbors=5, weights="distance"))


def assign_priority_slots(records, capacity):
    """Annotate same-day recheck slots for genuine high-porosity coupons.

    All priority records stay ``review=True`` (the review list is the full
    list of recheck candidates); only the slot scheduling annotation changes.
    """
    for record in records:
        record["recheck_slot"] = None
    if capacity is None or capacity <= 0:
        return records
    priority = [r for r in records if r["bench_lane"] == LANE_PRIORITY]
    priority.sort(key=lambda r: (-float(r["estimated_porosity_pct"]), str(r["id"])))
    today = {r["id"] for r in priority[: int(capacity)]}
    for record in records:
        if record["bench_lane"] == LANE_PRIORITY:
            record["recheck_slot"] = "today" if record["id"] in today else "next_shift"
    return records


def evaluate(rows, params):
    resolved = normalize_batch([dict(row) for row in rows])

    # Only caliber-clear coupons provide trustworthy supervision labels.
    clear = [r for r in resolved if r.get("caliber_status") != CALIBER_AMBIGUOUS]
    pending = [r for r in resolved if r.get("caliber_status") == CALIBER_AMBIGUOUS]
    if len(clear) < 8:
        raise ValueError(
            "At least 8 coupons with a clear porosity recording convention are "
            "required to fit the extrapolation model."
        )

    # Sort by id so every positional split/fold is independent of the order
    # in which the shuffled contractor sheet arrived.
    clear_sorted = sorted(clear, key=lambda r: str(r["id"]))
    clear_ids = [str(r["id"]) for r in clear_sorted]
    readings_clear = np.asarray(
        [[r[field] for field in FIELDS] for r in clear_sorted], dtype=float,
    )
    pore_space = np.asarray([float(r["porosity_pct"]) for r in clear_sorted], dtype=float)
    if np.ptp(pore_space) < 1:
        raise ValueError("Reference porosity must span at least one percentage point.")

    train_idx, test_idx = train_test_split(
        np.arange(len(clear_sorted)), test_size=0.25, random_state=_HOLDOUT_SEED,
    )

    meta_alpha = getattr(params, "meta_alpha", 2)
    capacity = getattr(params, "priority_slots", None)

    # --- Gate model: stacked fit on the outer train split, scored on holdout.
    model = StackingRegressor(
        estimators=[("linear", _linear_baseline()), ("local", _local_baseline())],
        final_estimator=Ridge(alpha=meta_alpha),
        cv=KFold(n_splits=_OOF_FOLDS, shuffle=True, random_state=_OOF_SEED),
        n_jobs=1,
    )
    model.fit(readings_clear[train_idx], pore_space[train_idx])

    linear_holdout, local_holdout = model.transform(readings_clear[test_idx]).T
    combined_holdout = np.clip(model.predict(readings_clear[test_idx]), 0, 100)
    disagreement_holdout = np.abs(linear_holdout - local_holdout)
    holdout_mae = number(mean_absolute_error(pore_space[test_idx], combined_holdout))

    # --- Honest out-of-fold opinions for every clear coupon (routing input).
    oof_cv = KFold(n_splits=_OOF_FOLDS, shuffle=True, random_state=_OOF_SEED)
    linear_oof = cross_val_predict(_linear_baseline(), readings_clear, pore_space, cv=oof_cv)
    local_oof = cross_val_predict(_local_baseline(), readings_clear, pore_space, cv=oof_cv)
    oof_meta = Ridge(alpha=meta_alpha).fit(
        np.column_stack([linear_oof, local_oof]), pore_space,
    )
    combined_oof = np.clip(
        oof_meta.predict(np.column_stack([linear_oof, local_oof])), 0, 100,
    )
    disagreement_oof = np.abs(linear_oof - local_oof)

    prediction_by_id: dict[str, tuple[float, float, float, float]] = {
        coupon_id: (float(est), float(a), float(b), float(diff))
        for coupon_id, est, a, b, diff in zip(
            clear_ids, combined_oof, linear_oof, local_oof, disagreement_oof,
        )
    }

    # --- Advisory estimates for caliber-pending coupons from the gate model.
    if pending:
        pending_readings = np.asarray(
            [[r[field] for field in FIELDS] for r in pending], dtype=float,
        )
        p_linear, p_local = model.transform(pending_readings).T
        p_combined = np.clip(model.predict(pending_readings), 0, 100)
        p_diff = np.abs(p_linear - p_local)
        for row, est, a, b, diff in zip(pending, p_combined, p_linear, p_local, p_diff):
            prediction_by_id[str(row["id"])] = (float(est), float(a), float(b), float(diff))

    records = []
    for row in resolved:
        coupon_id = str(row["id"])
        estimate, linear_value, local_value, diff = prediction_by_id[coupon_id]
        is_pending = row.get("caliber_status") == CALIBER_AMBIGUOUS
        canonical_measured = float(row["porosity_pct"])
        if is_pending:
            # Unclear convention -> explicit next-shift pending lane.  Never
            # let an estimate or a model disagreement silently promote it.
            lane = LANE_PENDING
            review = False
        elif diff >= REPEAT_DISAGREEMENT:
            lane = LANE_REPEAT
            review = True
        elif estimate >= PRIORITY_POROSITY:
            lane = LANE_PRIORITY
            review = True
        else:
            lane = LANE_ROUTINE
            review = False
        records.append({
            "id": coupon_id,
            "station": str(row.get("station") or ""),
            "porosity_raw": row.get("porosity_raw"),
            "caliber_status": row.get("caliber_status") or CALIBER_PERCENT,
            "caliber": row.get("caliber") or row.get("caliber_status") or CALIBER_PERCENT,
            "caliber_raw": str(row.get("caliber_raw") or ""),
            "caliber_pending": bool(is_pending),
            "estimated_porosity_pct": number(estimate),
            "linear_porosity_pct": number(linear_value),
            "local_porosity_pct": number(local_value),
            "measured_porosity_pct": number(canonical_measured),
            "base_disagreement_pct": number(diff),
            "bench_lane": lane,
            "review": bool(review),
            "recheck_slot": None,
        })

    # Publish the handoff in stable coupon-id order so pagination and the review
    # roster reconcile across shuffled deliveries and repeated imports.
    records.sort(key=lambda record: record["id"])
    assign_priority_slots(records, capacity)

    repeat_count = int(np.count_nonzero(disagreement_holdout >= REPEAT_DISAGREEMENT))
    return {
        "metrics": {
            "holdout_mae": holdout_mae,
            "linear_only_mae": number(mean_absolute_error(pore_space[test_idx], linear_holdout)),
            "neighbors_only_mae": number(mean_absolute_error(pore_space[test_idx], local_holdout)),
            "repeat_measurements": repeat_count,
            "caliber_clear": len(clear),
            "caliber_pending": len(pending),
            "records_total": len(records),
        },
        "diagnostics": {
            "base_meta_weights": dict(zip(("linear", "local"), map(number, model.final_estimator_.coef_))),
            "meta_intercept": number(model.final_estimator_.intercept_),
            "out_of_fold_splits": _OOF_FOLDS,
            "repeat_above_difference_pct": REPEAT_DISAGREEMENT,
            "priority_at_porosity_pct": PRIORITY_POROSITY,
            "routing_predictions": "out_of_fold_base_models",
            "priority_slots": capacity,
        },
        "records": records,
    }
