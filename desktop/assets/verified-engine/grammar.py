"""Declared subdivision families; a compatible endpoint is not full proof.

References: EWI Waveopedia impulse, diagonals, flats and zigzags. Leading
diagonals expose two conventions rather than combining their legs silently.
"""
CORRECTIVE = frozenset({"zigzag", "flat", "contracting_triangle", "expanding_triangle",
                        "double_zigzag", "triple_zigzag", "double_flat", "triple_flat"})
TRIANGLES = frozenset({"contracting_triangle", "expanding_triangle"})
NON_TRIANGLE_CORRECTION = CORRECTIVE - TRIANGLES
FIRST_MOTIVE = frozenset({"impulse", "leading_diagonal"})
LAST_MOTIVE = frozenset({"impulse", "ending_diagonal"})
IMPULSE_ONLY = frozenset({"impulse"})


def subdivision_grammar(pattern_type, leading_convention="33333"):
    if pattern_type == "impulse":
        return "5-3-5-3-5", (FIRST_MOTIVE, NON_TRIANGLE_CORRECTION, IMPULSE_ONLY, CORRECTIVE, LAST_MOTIVE)
    if pattern_type == "leading_diagonal":
        if leading_convention == "53535":
            return "5-3-5-3-5", (FIRST_MOTIVE, NON_TRIANGLE_CORRECTION, IMPULSE_ONLY, CORRECTIVE, LAST_MOTIVE)
        return "3-3-3-3-3", (NON_TRIANGLE_CORRECTION,) * 5
    if pattern_type == "ending_diagonal":
        return "3-3-3-3-3", (NON_TRIANGLE_CORRECTION,) * 5
    if pattern_type == "zigzag":
        return "5-3-5", (FIRST_MOTIVE, CORRECTIVE, LAST_MOTIVE)
    if pattern_type == "flat":
        return "3-3-5", (NON_TRIANGLE_CORRECTION, CORRECTIVE, LAST_MOTIVE)
    if pattern_type in TRIANGLES:
        return "3-3-3-3-3", (NON_TRIANGLE_CORRECTION,) * 4 + (CORRECTIVE,)
    if pattern_type.startswith(("double_", "triple_")):
        count = 5 if pattern_type.startswith("triple_") else 3
        family = frozenset({"zigzag" if "zigzag" in pattern_type else "flat"})
        families = tuple(
            family if index % 2 == 0 else CORRECTIVE if index == count - 2 else NON_TRIANGLE_CORRECTION
            for index in range(count)
        )
        return "W-X-Y-X-Z" if count == 5 else "W-X-Y", families
    return "unknown", ()
