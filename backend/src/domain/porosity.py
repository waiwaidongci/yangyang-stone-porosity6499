"""Resolve mixed porosity recording conventions.

An external delivery may record the same open porosity as a decimal ratio
(``0.183``), as a percent number (``18.3``) or as an explicit percent cell
(``"18.3%"``).  The pipeline always works in canonical *percent* units,
while the original cell value and the sampling station are retained on every
coupon keyed by its batch id.

A few coupons arrive with an unclear recording convention (``口径不明``);
clarifying them waits for the next shift.  Such rows are flagged
``ambiguous`` and routed to the explicit ``caliber_pending`` lane.  They are
never guessed into the high-porosity recheck list: a small bare number such
as ``0.3`` may be a low 0.3 % reading or a 30 % ratio, and silently multiplying
it by one hundred would flood the scarce same-day high-porosity slots.
"""
from __future__ import annotations

import math
from typing import Any

# Canonical caliber codes used throughout the report and handoff plan.
CALIBER_PERCENT = "percent"
CALIBER_RATIO = "ratio"
CALIBER_AMBIGUOUS = "ambiguous"
CALIBER_CODES = (CALIBER_PERCENT, CALIBER_RATIO, CALIBER_AMBIGUOUS)

# A bare ratio is confined to [0, 1]; any larger bare number is percent.
RATIO_CEILING = 1.0
# The observation contract accepts porosity percentages up to 55.
PERCENT_MAX = 55.0

# --- Header / field aliases -------------------------------------------------
# The contractor's sheet and JSON rows may use the documented English keys or
# the Chinese labels printed on the submission form.
ID_KEYS = (
    "id", "coupon_id", "sample_id", "stone_id", "probe_id",
    "片号", "编号", "样片编号", "试片编号", "样品编号",
)
STATION_KEYS = (
    "station", "station_name", "station_code", "station_id", "station_label",
    "site", "site_name", "sampling_station",
    "站别", "站点", "采样站", "取样站", "送样站",
)
RAW_POROSITY_KEYS = (
    "porosity_raw", "raw_porosity", "porosity_text", "porosity_value",
    "raw_value", "raw_porosity_value",
    "原始孔隙率", "孔隙率原值", "原始数值",
)
CALIBER_KEYS = (
    "caliber_status", "caliber_unit", "porosity_unit", "porosity_convention",
    "record_caliber", "unit", "units", "caliber", "caliber_mark",
    "口径", "记录口径", "口径状态", "单位", "孔隙率单位",
)
POROSITY_KEYS = (
    "porosity_pct", "porosity", "porosity_rate", "porosity_percent",
    "porosity_pct_value", "open_porosity",
    "孔隙率", "孔隙率(%)", "孔隙率（%）", "开放孔隙率",
)
FEATURE_KEYS = ("dry_density", "echo_speed", "capillary_rate", "fissure_mm")
NUMERIC_FEATURE_KEYS = FEATURE_KEYS


def _normalize_header_text(header: Any) -> str:
    text = str(header if header is not None else "").strip().lstrip("﻿")  # strip UTF-8 BOM
    # Collapse whitespace and treat spaces/hyphens as underscores so
    # "Porosity Pct", "porosity-pct" and "porosity_pct" all map alike.
    text = " ".join(text.split()).replace(" ", "_").replace("-", "_")
    return text.lower()


_HEADER_ALIASES: dict[str, str] = {}
for _canonical, _aliases in {
    "id": ID_KEYS,
    "station": STATION_KEYS,
    "porosity_raw": RAW_POROSITY_KEYS,
    "caliber": CALIBER_KEYS,
    "porosity_pct": POROSITY_KEYS,
    "dry_density": ("dry_density", "dry-density", "density", "干密度", "密度"),
    "echo_speed": ("echo_speed", "echo-speed", "echo", "echo_velocity",
                   "回波速度", "回波", "波速", "声速"),
    "capillary_rate": ("capillary_rate", "capillary-rate", "capillary",
                       "capillary_absorption", "吸液速率", "吸液速度", "吸液率"),
    "fissure_mm": ("fissure_mm", "fissure-mm", "fissure", "crack_mm",
                   "fissure_width", "细纹宽度", "裂缝宽度", "裂纹宽度", "细纹"),
}.items():
    for _alias in _aliases:
        _HEADER_ALIASES[_normalize_header_text(_alias)] = _canonical


def canonical_header(header: Any) -> str:
    """Map an incoming CSV/JSON header to a canonical field name.

    Unknown headers are returned normalized (still preserved on the row).
    """
    key = _normalize_header_text(header)
    return _HEADER_ALIASES.get(key, key)


def _first_present(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in row and row[key] is not None and str(row[key]).strip() != "":
            return row[key]
    # Also accept aliases supplied under non-canonical (e.g. Chinese) keys.
    normalized = {canonical_header(k): v for k, v in row.items()}
    for key in keys:
        canon = canonical_header(key)
        if canon in normalized and normalized[canon] is not None and str(normalized[canon]).strip() != "":
            return normalized[canon]
    return None


# --- Cell parsing -----------------------------------------------------------
_PERCENT_TOKENS = ("%", "％", "pct", "percent", "percentage",
                   "百分比", "百分数", "百分号", "百分")
_RATIO_TOKENS = ("ratio", "decimal", "fraction", "proportion",
                 "小数比例", "小数", "比例", "比率", "比值")
_UNKNOWN_TOKENS = ("unknown", "unclear", "uncertain", "pending", "missing",
                   "tbd", "na", "n/a", "none", "?",
                   "不明", "不清", "未知", "待定", "待补", "缺失", "未明")
_CLEAR_TOKENS = ("clear", "known", "confirmed", "verified", "resolved",
                 "清楚", "明确", "已确认", "确认", "清晰")


def _contains_any(text: str, tokens: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(token in low if token.isascii() else token in text for token in tokens)


def parse_porosity_cell(value: Any) -> tuple[float | None, str | None, str]:
    """Parse one porosity cell.

    Returns ``(numeric_value, explicit_unit, original_text)`` where
    ``explicit_unit`` is ``"percent"``/``"ratio"``/``None``.  A non-finite or
    unparseable cell yields ``(None, explicit_unit, text)``.
    """
    if isinstance(value, bool):
        return None, None, str(value)
    if isinstance(value, (int, float)):
        number = float(value)
        return (number if math.isfinite(number) else None), None, str(value)
    text = str(value if value is not None else "").strip()
    if not text:
        return None, None, text

    explicit: str | None = None
    if "%" in text or "％" in text or _contains_any(text, _PERCENT_TOKENS):
        explicit = CALIBER_PERCENT
    if _contains_any(text, _RATIO_TOKENS):
        explicit = CALIBER_RATIO
    if explicit == CALIBER_RATIO and ("%" in text or "％" in text):
        # A cell cannot honestly be both; a percent sign is the stronger signal.
        explicit = CALIBER_PERCENT

    cleaned = text
    for mark in ("%", "％"):
        cleaned = cleaned.replace(mark, " ")
    for token in _PERCENT_TOKENS + _RATIO_TOKENS:
        cleaned = cleaned.replace(token, " ")
    cleaned = cleaned.replace(",", "").strip()
    try:
        number = float(cleaned)
    except ValueError:
        return None, explicit, text
    if not math.isfinite(number):
        return None, explicit, text
    return number, explicit, text


def read_caliber_marker(value: Any) -> str | None:
    """Interpret a caliber/status column.

    Returns ``ambiguous`` for an explicit unclear marker, ``percent``/
    ``ratio`` for a unit declaration, ``clear`` for a clarity assertion
    without a unit, or ``None`` when there is no usable marker.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A numeric caliber cell is the porosity number itself, not a marker.
        return None
    text = str(value).strip()
    if not text:
        return "empty"
    # Our own canonical status codes are authoritative declarations.
    if text in CALIBER_CODES:
        return text
    if _contains_any(text, _UNKNOWN_TOKENS) or text.lower() == "ambiguous":
        return CALIBER_AMBIGUOUS
    if _contains_any(text, _RATIO_TOKENS):
        return CALIBER_RATIO
    if _contains_any(text, _PERCENT_TOKENS) or "%" in text or "％" in text:
        return CALIBER_PERCENT
    if _contains_any(text, _CLEAR_TOKENS):
        return "clear"
    return None


def normalize_porosity_value(value: Any, unit: str | None = None) -> tuple[float, str]:
    """Resolve a single porosity value to canonical percent.

    This is the stateless rule used by batch resolution and by direct
    callers.  Explicit ``unit``/cell markers win; otherwise a bare number at
    or below one is read as a decimal ratio and multiplied by one hundred.
    Returns ``(canonical_percent, caliber_code)``; ambiguous input raises
    :class:`ValueError` so callers can route the coupon to pending.
    """
    number, cell_unit, _ = parse_porosity_cell(value)
    if number is None:
        raise ValueError(f"Unparseable porosity value: {value!r}")
    declared = unit or cell_unit
    if declared == CALIBER_PERCENT:
        return number, CALIBER_PERCENT
    if declared == CALIBER_RATIO:
        return number * 100.0, CALIBER_RATIO
    if number <= RATIO_CEILING:
        return number * 100.0, CALIBER_RATIO
    return number, CALIBER_PERCENT


# --- Batch resolution -------------------------------------------------------
def _station_of(row: dict[str, Any]) -> str:
    station = _first_present(row, STATION_KEYS)
    return "" if station is None else str(station).strip()


def _raw_porosity_of(row: dict[str, Any]) -> Any:
    raw = _first_present(row, RAW_POROSITY_KEYS)
    if raw is not None:
        return raw
    return _first_present(row, POROSITY_KEYS)


def _has_caliber_column(row: dict[str, Any]) -> bool:
    present = set(row.keys()) | {canonical_header(k) for k in row.keys()}
    return any(key in present or canonical_header(key) in present for key in CALIBER_KEYS)


def normalize_batch(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return rows with canonical ``porosity_pct`` plus lineage/caliber fields.

    The input list is not mutated.  Output rows keep every original key and
    add ``station``, ``porosity_raw`` and ``caliber_status``.  The function is
    idempotent on already-resolved rows (as stored in the dataset JSONB and
    re-read by the worker).
    """
    if not isinstance(rows, list):
        raise ValueError("Observation batch must be a list of rows.")

    resolved: list[dict[str, Any]] = [dict(row) for row in rows]

    # Idempotent fast path for rows already carrying our caliber code.
    if all(str(row.get("caliber_status", "")) in CALIBER_CODES for row in resolved):
        for row in resolved:
            row.setdefault("station", _station_of(row))
            row.setdefault("porosity_raw", row.get("porosity_pct"))
            row.setdefault("caliber_raw", "")
            row["caliber"] = row.get("caliber_status")
        return resolved

    # First pass: parse every porosity cell and gather batch scale evidence.
    parsed: list[dict[str, Any]] = []
    all_bare_low = True
    saw_parseable = False
    for row in resolved:
        coupon_id = str(_first_present(row, ID_KEYS) or row.get("id") or "?")
        raw_value = _raw_porosity_of(row)
        number, cell_unit, original_text = parse_porosity_cell(raw_value)
        marker_raw = _first_present(row, CALIBER_KEYS)
        marker = read_caliber_marker(marker_raw)
        bare = cell_unit is None and marker not in (CALIBER_PERCENT, CALIBER_RATIO)
        if number is not None:
            saw_parseable = True
            if not (bare and number <= RATIO_CEILING + 1e-12):
                all_bare_low = False
        parsed.append({
            "id": coupon_id, "raw": raw_value, "number": number,
            "cell_unit": cell_unit, "marker": marker, "marker_raw": marker_raw,
            "bare": bare,
            "has_caliber_column": _has_caliber_column(row),
        })

    # A whole sheet written in decimal ratio scale (e.g. the decimal-only
    # delivery): every parseable bare value is within [0, 1].
    uniform_ratio_batch = saw_parseable and all_bare_low

    for row, info in zip(resolved, parsed):
        coupon_id = info["id"]
        row["id"] = coupon_id
        row["station"] = _station_of(row)
        # Faithful original cell value (never the converted number).
        row["porosity_raw"] = info["raw"] if info["raw"] is not None else row.get("porosity_pct")
        # Preserve the contractor's original caliber/status wording alongside
        # the resolved canonical code (the code overwrites the ``caliber`` key).
        if info["marker_raw"] is not None:
            row["caliber_raw"] = str(info["marker_raw"])
        else:
            row.setdefault("caliber_raw", "")

        number = info["number"]
        marker = info["marker"]

        # 1) Explicit "口径不明" marker -> hold for next-shift clarification.
        if marker == CALIBER_AMBIGUOUS:
            row["caliber_status"] = CALIBER_AMBIGUOUS
            row["caliber"] = CALIBER_AMBIGUOUS
            row["porosity_pct"] = float(number) if number is not None else 0.0
            row["caliber_note"] = "caliber_unclear_pending_next_shift"
            continue

        # 2) Explicit unit on the cell or in the caliber column wins.
        explicit_unit = info["cell_unit"]
        if explicit_unit is None and marker in (CALIBER_PERCENT, CALIBER_RATIO):
            explicit_unit = marker
        if explicit_unit == CALIBER_PERCENT:
            if number is None:
                raise ValueError(f"Coupon {coupon_id}: percent porosity is not numeric: {info['raw']!r}")
            row["caliber_status"] = CALIBER_PERCENT
            row["caliber"] = CALIBER_PERCENT
            row["porosity_pct"] = float(number)
            continue
        if explicit_unit == CALIBER_RATIO:
            if number is None:
                raise ValueError(f"Coupon {coupon_id}: ratio porosity is not numeric: {info['raw']!r}")
            canonical = number * 100.0
            if canonical > PERCENT_MAX + 1e-9:
                raise ValueError(
                    f"Coupon {coupon_id}: ratio {number} converts to {canonical:.2f}% "
                    f"outside the 0-{PERCENT_MAX:.0f}% contract range."
                )
            row["caliber_status"] = CALIBER_RATIO
            row["caliber"] = CALIBER_RATIO
            row["porosity_pct"] = round(canonical, 6)
            continue

        # 3) Unparseable cell without an explicit marker: keep the record but
        #    park it in the pending lane so no coupon is lost.
        if number is None:
            row["caliber_status"] = CALIBER_AMBIGUOUS
            row["caliber"] = CALIBER_AMBIGUOUS
            row["porosity_pct"] = 0.0
            row["caliber_note"] = "porosity_unparseable_pending"
            continue

        # 4) Bare numeric value.
        if number > RATIO_CEILING + 1e-12:
            # Values above one cannot be ratios.
            row["caliber_status"] = CALIBER_PERCENT
            row["caliber"] = CALIBER_PERCENT
            row["porosity_pct"] = float(number)
            continue

        # Bare low value in [0, 1]: ratio notation is the default whether the
        # whole sheet is on the ratio scale or the sheet mixes both scales
        # (the documented contractor delivery).  Genuinely unclear coupons
        # already took the explicit-marker / unparseable / boundary paths above;
        # a blank optional caliber column on an otherwise readable cell is not
        # treated as ambiguity, so ordinary decimal rows keep flowing.
        if uniform_ratio_batch:
            canonical = number * 100.0
            if canonical > PERCENT_MAX + 1e-9:
                # A boundary value that cannot be a valid ratio is not guessed.
                row["caliber_status"] = CALIBER_AMBIGUOUS
                row["caliber"] = CALIBER_AMBIGUOUS
                row["porosity_pct"] = float(number)
                row["caliber_note"] = "ratio_out_of_range_pending"
                continue
            row["caliber_status"] = CALIBER_RATIO
            row["caliber"] = CALIBER_RATIO
            row["porosity_pct"] = round(canonical, 6)
            continue

        # Mixed-scale batch: the standard per-row convention rule restores the
        # percent scale (decimal cell -> x100).  Boundary values whose ratio
        # reading would exceed the contract ceiling stay pending.
        canonical = number * 100.0
        if canonical > PERCENT_MAX + 1e-9:
            row["caliber_status"] = CALIBER_AMBIGUOUS
            row["caliber"] = CALIBER_AMBIGUOUS
            row["porosity_pct"] = float(number)
            row["caliber_note"] = "ambiguous_boundary_pending"
            continue
        row["caliber_status"] = CALIBER_RATIO
        row["caliber"] = CALIBER_RATIO
        row["porosity_pct"] = round(canonical, 6)

    return resolved


def stable_holdout_flag(coupon_id: str, modulus: int = 100, percent: int = 25) -> bool:
    """Order-independent deterministic holdout assignment keyed by coupon id."""
    import hashlib

    digest = hashlib.sha256(f"stone-porosity-holdout-v1::{coupon_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulus < percent
