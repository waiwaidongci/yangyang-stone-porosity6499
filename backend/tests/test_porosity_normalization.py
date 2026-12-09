"""Unit tests for mixed porosity recording conventions and caliber handling."""
import pytest

from src.domain.contract import normalize
from src.domain.porosity import (
    CALIBER_AMBIGUOUS,
    CALIBER_PERCENT,
    CALIBER_RATIO,
    canonical_header,
    normalize_batch,
    parse_porosity_cell,
)


def _row(cid, porosity, **extra):
    row = {
        "id": cid,
        "dry_density": 2.3,
        "echo_speed": 2600.0,
        "capillary_rate": 3.2,
        "fissure_mm": 0.4,
        "porosity_pct": porosity,
    }
    row.update(extra)
    return row


def test_header_aliases_cover_contract_and_chinese_sheet():
    assert canonical_header("porosity_pct") == "porosity_pct"
    assert canonical_header("Porosity Pct") == "porosity_pct"
    assert canonical_header("孔隙率（%）") == "porosity_pct"
    assert canonical_header("站别") == "station"
    assert canonical_header("口径") == "caliber"
    assert canonical_header("片号") == "id"
    assert canonical_header("干密度") == "dry_density"


@pytest.mark.parametrize(
    "cell,value,unit",
    [
        ("18.5%", 18.5, CALIBER_PERCENT),
        ("18.5％", 18.5, CALIBER_PERCENT),
        ("22.1 百分比", 22.1, CALIBER_PERCENT),
        ("0.183", 0.183, None),
        (0.183, 0.183, None),
        ("0.183 小数比例", 0.183, CALIBER_RATIO),
        ("12", 12.0, None),
    ],
)
def test_parse_porosity_cell(cell, value, unit):
    number, explicit, _ = parse_porosity_cell(cell)
    assert number == pytest.approx(value)
    assert explicit == unit


def test_decimal_only_batch_is_converted_to_percent():
    rows = [_row(f"D{i:03d}", round(0.12 + i * 0.001, 4), station="东站") for i in range(40)]
    out = normalize_batch(rows)
    assert all(r["caliber_status"] == CALIBER_RATIO for r in out)
    assert min(r["porosity_pct"] for r in out) == pytest.approx(12.0, abs=0.01)
    assert max(r["porosity_pct"] for r in out) > 15.0
    # Original decimal value and station are retained per id.
    first = out[0]
    assert first["porosity_raw"] == pytest.approx(0.12)
    assert first["station"] == "东站"


def test_mixed_batch_resolves_each_row_by_convention():
    rows = [
        _row("P1", 18.5, station="蒙川一站"),          # bare percent
        _row("P2", 0.185, station="蒙川二站"),          # bare ratio
        _row("P3", "21.0%", station="蒙川一站"),        # explicit percent cell
        _row("P4", 0.21, caliber="小数比例"),            # explicit ratio marker
    ]
    out = {r["id"]: r for r in normalize_batch(rows)}
    assert out["P1"]["caliber_status"] == CALIBER_PERCENT
    assert out["P1"]["porosity_pct"] == 18.5
    assert out["P2"]["caliber_status"] == CALIBER_RATIO
    assert out["P2"]["porosity_pct"] == pytest.approx(18.5)
    assert out["P3"]["porosity_pct"] == 21.0
    assert out["P4"]["porosity_pct"] == pytest.approx(21.0)
    # Raw cells survive untouched.
    assert out["P3"]["porosity_raw"] == "21.0%"
    assert out["P2"]["porosity_raw"] == 0.185


def test_explicit_unclear_marker_is_parked_ambiguous_never_converted():
    rows = [
        _row("U1", 0.30, caliber="口径不明，等下一班补", station="西站"),
        _row("U2", "0.30", caliber_status="ambiguous"),
        _row("U3", 0.30, 口径="未知"),
    ]
    out = {r["id"]: r for r in normalize_batch(rows)}
    for cid in ("U1", "U2", "U3"):
        assert out[cid]["caliber_status"] == CALIBER_AMBIGUOUS
        # The small low reading is kept as the provisional percent value and the
        # original raw number is preserved; it is never multiplied to 30 %.
        assert out[cid]["porosity_pct"] == pytest.approx(0.3)
        assert out[cid]["porosity_raw"] in (0.3, "0.30")
    # The contractor's original caliber wording is retained, not overwritten.
    assert out["U1"]["caliber_raw"] == "口径不明，等下一班补"
    assert out["U3"]["caliber_raw"] == "未知"


def test_ambiguous_row_does_not_block_batch_and_function_is_idempotent():
    rows = [_row(f"N{i}", 15 + i * 0.3) for i in range(40)]
    rows.append(_row("UNKN", 0.3, caliber="不明"))
    once = normalize(rows)
    twice = normalize_batch([dict(r) for r in once])
    assert [(r["id"], r["porosity_pct"], r["caliber_status"]) for r in twice] == \
           [(r["id"], r["porosity_pct"], r["caliber_status"]) for r in once]


def test_duplicate_ids_rejected():
    rows = [_row("DUP", 18.0), _row("DUP", 20.0)]
    with pytest.raises(ValueError, match="unique"):
        normalize(rows)


def test_resolution_does_not_mutate_input():
    rows = [_row("K1", 0.18), _row("K2", 19.0)]
    snapshot = [dict(r) for r in rows]
    normalize_batch(rows)
    assert rows == snapshot
