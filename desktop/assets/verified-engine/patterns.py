from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class PatternType(StrEnum):
    IMPULSE = "impulse"
    LEADING_DIAGONAL = "leading_diagonal"
    ENDING_DIAGONAL = "ending_diagonal"
    ZIGZAG = "zigzag"
    DOUBLE_ZIGZAG = "double_zigzag"
    TRIPLE_ZIGZAG = "triple_zigzag"
    FLAT = "flat"
    DOUBLE_FLAT = "double_flat"
    TRIPLE_FLAT = "triple_flat"
    CONTRACTING_TRIANGLE = "contracting_triangle"
    EXPANDING_TRIANGLE = "expanding_triangle"


@dataclass(frozen=True, slots=True)
class PatternSpec:
    pattern_type: PatternType
    label_zh: str
    swing_count: int
    grammar: str
    composite: bool = False


PATTERN_SPECS: tuple[PatternSpec, ...] = (
    PatternSpec(PatternType.IMPULSE, "推动浪", 5, "1-2-3-4-5"),
    PatternSpec(PatternType.LEADING_DIAGONAL, "引导倾斜三角形", 5, "1-2-3-4-5"),
    PatternSpec(PatternType.ENDING_DIAGONAL, "终结倾斜三角形", 5, "1-2-3-4-5"),
    PatternSpec(PatternType.ZIGZAG, "锯齿形", 3, "A-B-C"),
    PatternSpec(PatternType.DOUBLE_ZIGZAG, "双重锯齿", 3, "W-X-Y", composite=True),
    PatternSpec(PatternType.TRIPLE_ZIGZAG, "三重锯齿", 5, "W-X-Y-X-Z", composite=True),
    PatternSpec(PatternType.FLAT, "平台形", 3, "A-B-C"),
    PatternSpec(PatternType.DOUBLE_FLAT, "双重平台", 3, "W-X-Y", composite=True),
    PatternSpec(PatternType.TRIPLE_FLAT, "三重平台", 5, "W-X-Y-X-Z", composite=True),
    PatternSpec(PatternType.CONTRACTING_TRIANGLE, "收敛三角形", 5, "A-B-C-D-E"),
    PatternSpec(PatternType.EXPANDING_TRIANGLE, "扩散三角形", 5, "A-B-C-D-E"),
)

PATTERN_REGISTRY: dict[PatternType, PatternSpec] = {
    spec.pattern_type: spec for spec in PATTERN_SPECS
}


def get_pattern(pattern_type: PatternType | str) -> PatternSpec:
    return PATTERN_REGISTRY[PatternType(pattern_type)]


def validate_registry() -> None:
    if len(PATTERN_REGISTRY) != 11:
        raise RuntimeError(f"Expected 11 registered pattern families, found {len(PATTERN_REGISTRY)}")
    if set(PATTERN_REGISTRY) != set(PatternType):
        raise RuntimeError("Pattern registry and enum members differ")
