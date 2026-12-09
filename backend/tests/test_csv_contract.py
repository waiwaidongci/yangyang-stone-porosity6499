"""CSV upload parsing for the contractor's mixed-notation submission sheet."""
import pytest

from src.domain.contract import Observation, normalize
from src.errors import Problem
from src.services import csv_ingest


CONTRACTOR_CSV = """\
片号,站别,干密度,回波速度,吸液速率,细纹宽度,孔隙率,口径
stone-poro-001,蒙川第一站,2.31,2600,3.2,0.4,0.2881,清楚
stone-poro-002,蒙川第二站,2.10,2200,4.1,0.9,18.5,
stone-poro-007,蒙川第一站,2.40,3100,2.2,0.1,0.30,口径不明
stone-poro-042,蒙川第三站,1.90,1800,6.4,1.2,0.8,unknown
stone-poro-100,蒙川第二站,2.60,4200,1.1,0.0,22.1%,percent
"""


def test_contractor_csv_with_chinese_headers_mixed_units_and_caliber():
    payload = csv_ingest.read_upload("外协石灰岩混批.csv", CONTRACTOR_CSV.encode("utf-8"))
    assert payload.name == "外协石灰岩混批.csv"
    rows = normalize([row.model_dump() for row in payload.rows])
    by_id = {row["id"]: row for row in rows}

    assert set(by_id) == {
        "stone-poro-001", "stone-poro-002", "stone-poro-007",
        "stone-poro-042", "stone-poro-100",
    }
    # Decimal ratio cell -> canonical percent, raw text/number preserved.
    assert by_id["stone-poro-001"]["porosity_pct"] == pytest.approx(28.81)
    assert by_id["stone-poro-001"]["caliber_status"] == "ratio"
    assert by_id["stone-poro-001"]["porosity_raw"] == "0.2881"
    assert by_id["stone-poro-001"]["station"] == "蒙川第一站"
    # Bare percent stays percent; blank caliber column is not forced unknown
    # when the magnitude is unambiguously percent.
    assert by_id["stone-poro-002"]["porosity_pct"] == 18.5
    assert by_id["stone-poro-002"]["caliber_status"] == "percent"
    # Explicit unclear markers -> pending, not inflated to 30 % / 80 %.
    assert by_id["stone-poro-007"]["caliber_status"] == "ambiguous"
    assert by_id["stone-poro-007"]["porosity_pct"] == pytest.approx(0.3)
    assert by_id["stone-poro-042"]["caliber_status"] == "ambiguous"
    assert by_id["stone-poro-042"]["porosity_pct"] == pytest.approx(0.8)
    # Percent-suffixed cell and unit marker.
    assert by_id["stone-poro-100"]["porosity_pct"] == 22.1
    assert by_id["stone-poro-100"]["caliber_status"] == "percent"
    assert by_id["stone-poro-100"]["porosity_raw"] == "22.1%"

    # Every canonical row still satisfies the strict observation contract.
    for row in rows:
        Observation.model_validate(row)


def test_standard_english_csv_still_accepted():
    csv_text = (
        "id,dry_density,echo_speed,capillary_rate,fissure_mm,porosity_pct\n"
        "a1,2.3,2600,3.2,0.4,18.5\n"
        "a2,2.1,2200,4.1,0.9,0.21\n"
    )
    payload = csv_ingest.read_upload("standard.csv", csv_text.encode())
    rows = normalize([row.model_dump() for row in payload.rows])
    by_id = {r["id"]: r for r in rows}
    assert by_id["a1"]["caliber_status"] == "percent"
    assert by_id["a2"]["caliber_status"] == "ratio"
    assert by_id["a2"]["porosity_pct"] == pytest.approx(21.0)


def test_csv_missing_required_column_is_422():
    bad = "id,station,dry_density\nx1,东站,2.3\n"
    with pytest.raises(Problem) as exc:
        csv_ingest.read_upload("bad.csv", bad.encode())
    assert exc.value.status == 422
    assert "missing required columns" in exc.value.detail


def test_csv_wrong_column_count_is_422():
    bad = (
        "id,dry_density,echo_speed,capillary_rate,fissure_mm,porosity_pct\n"
        "x1,2.3,2600,3.2,0.4\n"
    )
    with pytest.raises(Problem) as exc:
        csv_ingest.read_upload("bad.csv", bad.encode())
    assert exc.value.status == 422
