"""Input contract for 石材切片开放孔隙率外推."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.domain.porosity import CALIBER_CODES, normalize_batch


SLUG = 'yangyang-stone-porosity'
TITLE = '石材切片开放孔隙率外推'
METHOD = '折外堆叠回归'
TEAM = '蒙川石材工程实验站样片组'
WORKFLOW = '冷冻前按干密度、回波、吸液速率和细纹宽度推测孔隙率。缓砂片偏线性，开裂片在高吸液区出现非线性，单一模型在两端误差大。'
DOWNSTREAM = '向饱水复验岗交接孔隙率估计、两基模型分歧和需要重做吸液试验的样片。'
RESOURCE = 'stone-coupon-probes'
SAMPLE_FILE = 'limestone-coupon-a23.csv'
MIN_ROWS = 35

PRIMARY_OUTPUT = 'estimated_porosity_pct'


class Observation(BaseModel):
    """Canonical, validated observation after porosity convention resolution.

    The four physical readings and the canonical ``porosity_pct`` (always in
    percent) obey the documented ranges.  Lineage fields preserve the
    contractor's original porosity cell, recording caliber and sampling
    station so the saturation bench can match every physical coupon by id.
    """

    model_config = ConfigDict(
        extra="allow", str_strip_whitespace=True, allow_inf_nan=False, strict=True,
    )
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._\-一-鿿]+$")
    dry_density: float = Field(ge=1, le=3.8)
    echo_speed: float = Field(ge=500, le=7500)
    capillary_rate: float = Field(ge=0, le=12)
    fissure_mm: float = Field(ge=0, le=2)
    porosity_pct: float = Field(ge=0, le=55)
    station: str = Field(default="", max_length=120)
    porosity_raw: str | float | int | None = None
    caliber_status: str = Field(default="", pattern=r"^(percent|ratio|ambiguous)?$")
    caliber: str = Field(default="", max_length=120)


class IngestRow(BaseModel):
    """Raw intake row: porosity may arrive as a number or a marked text cell."""

    model_config = ConfigDict(
        extra="allow", str_strip_whitespace=True, allow_inf_nan=False, strict=True,
    )
    id: str = Field(min_length=1, max_length=48)
    dry_density: float = Field(ge=1, le=3.8)
    echo_speed: float = Field(ge=500, le=7500)
    capillary_rate: float = Field(ge=0, le=12)
    fissure_mm: float = Field(ge=0, le=2)
    # Mixed decimal-ratio / percent notations and optional '%' text are resolved
    # by src.domain.porosity before the canonical Observation validation.
    porosity_pct: float | str
    station: str = Field(default="", max_length=120)
    caliber: str = Field(default="", max_length=120)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    meta_alpha: float = Field(2, ge=0.01, le=30)
    # Same-day high-porosity recheck slots.  None means no scheduling cap; when
    # set, genuine priority coupons are ranked and annotated for today/next shift
    # without removing any id from the review list.
    priority_slots: int | None = Field(default=None, ge=0, le=5000)


def normalize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve porosity conventions, preserve lineage and enforce unique ids."""
    normalized = normalize_batch(rows)
    identifiers = {row["id"] for row in normalized}
    if len(identifiers) != len(normalized):
        raise ValueError("Observation IDs must be unique within a batch.")
    for row in normalized:
        if row.get("caliber_status") and row["caliber_status"] not in CALIBER_CODES:
            raise ValueError(f"Unknown caliber status for coupon {row['id']}.")
    return normalized
