"""Translate contractor CSV observations into the same intake contract.

The delivery sheet may use the documented English headers or Chinese labels,
may carry extra lineage columns (``station`` / 站别, ``caliber`` / 口径) and
may write porosity as decimal ratios, percent numbers or ``"18.3%"`` cells.
Header aliases are mapped to canonical fields; every original value is kept so
the domain resolver can preserve raw porosity and station per coupon id.
"""
import csv
import io

from src.domain.porosity import (
    FEATURE_KEYS,
    POROSITY_KEYS,
    canonical_header,
)
from src.errors import Problem
from src.schemas.datasets import DatasetInput


def parse_numeric_cell(raw, field):
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Field {field} must be numeric, got {raw!r}.") from None


def read_upload(name, content):
    try:
        decoded = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(decoded, newline=""), strict=True)
        raw_headers = reader.fieldnames
        if not raw_headers:
            raise ValueError("CSV has no header row.")

        # Map each physical header to a canonical key; unknown headers are kept
        # under their normalized name and survive as lineage/extra columns.
        header_map = {header: canonical_header(header) for header in raw_headers}
        canonical_headers = set(header_map.values())

        required = {"id", *FEATURE_KEYS}
        missing = required - canonical_headers
        if not (set(POROSITY_KEYS) & canonical_headers or "porosity_pct" in canonical_headers):
            missing.add("porosity (porosity_pct / 孔隙率)")
        if missing:
            raise ValueError(
                "CSV is missing required columns: " + ", ".join(sorted(missing))
            )

        rows = []
        for line, row in enumerate(reader, 2):
            if len(rows) >= 5000:
                raise ValueError("CSV exceeds 5000 observations.")
            if None in row:
                raise ValueError(f"CSV line {line} has the wrong number of columns.")
            values: dict[str, object] = {}
            for header, cell in row.items():
                if header is None:
                    raise ValueError(f"CSV line {line} has the wrong number of columns.")
                if cell is None:
                    raise ValueError(f"CSV line {line} has an empty cell for column {header!r}.")
                key = header_map[header]
                if key in FEATURE_KEYS:
                    values[key] = parse_numeric_cell(cell, key)
                else:
                    # Keep id, porosity (mixed notation), station and caliber
                    # cells as text; the domain resolver parses porosity.
                    values[key] = cell.strip() if isinstance(cell, str) else cell
            if not str(values.get("id", "")).strip():
                raise ValueError(f"CSV line {line} is missing the coupon id.")
            rows.append(values)
        if not rows:
            raise ValueError("CSV contains no observation rows.")
        return DatasetInput(name=name, rows=rows)
    except Problem:
        raise
    except (ValueError, csv.Error) as error:
        raise Problem(422, "invalid_csv", str(error)) from None
