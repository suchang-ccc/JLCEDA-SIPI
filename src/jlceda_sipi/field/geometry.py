"""Internal N01 geometry for a symmetric pair; all coordinates are in meters."""

from dataclasses import dataclass
from enum import IntEnum
from math import isfinite
from numbers import Real
from typing import Literal


class GeometryError(ValueError):
    """A section input or a derived coordinate cannot be represented."""

    def __init__(self, field: str, message: str, *, code: str = "INVALID_GEOMETRY"):
        self.field = field
        self.code = code
        super().__init__(f"{field}: {message}")


class Material(IntEnum):
    """Cell labels; only AIR and DIELECTRIC carry field unknowns."""

    DIELECTRIC = 0
    AIR = 1
    P = 2
    N = 3


@dataclass(frozen=True, slots=True)
class Rectangle:
    x_min_m: float
    x_max_m: float
    y_min_m: float
    y_max_m: float


@dataclass(frozen=True, slots=True)
class Geometry:
    """Derived N01 geometry, not the public Section data contract.

    P is left of the symmetry axis and N is right. y=0 is the lower signal
    copper surface. Plane coordinates identify ideal grounded boundaries,
    not finite-thickness copper cells.
    """

    kind: Literal["microstrip", "stripline"]
    er: float
    p: Rectangle
    n: Rectangle
    lower_plane_m: float
    upper_plane_m: float | None
    air_interface_m: float | None
    scale_m: float
    suggested_step_m: float


def _number(name: str, value: float, minimum: float, *, inclusive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise GeometryError(name, "expected a real number")
    try:
        result = float(value)
    except OverflowError:
        raise GeometryError(name, "number is out of float64 range") from None
    if not isfinite(result) or result < minimum or (result == minimum and not inclusive):
        relation = "at least" if inclusive else "greater than"
        raise GeometryError(name, f"expected a finite value {relation} {minimum:g}")
    return result


def make_geometry(
    kind: Literal["microstrip", "stripline"],
    *,
    width_m: float,
    gap_m: float,
    trace_m: float,
    lower_m: float,
    coat_m: float,
    er: float,
    upper_m: float | None = None,
) -> Geometry:
    """Construct two equal copper rectangles from an edge-to-edge gap.

    Microstrip uses the substrate dielectric through the copper and the
    explicitly supplied uniform coating; above that interface is air.
    Stripline has one homogeneous dielectric between its two planes.
    """
    if kind not in ("microstrip", "stripline"):
        raise GeometryError("kind", "expected microstrip or stripline")
    width = _number("width_m", width_m, 0)
    gap = _number("gap_m", gap_m, 0)
    trace = _number("trace_m", trace_m, 0)
    lower = _number("lower_m", lower_m, 0)
    coat = _number("coat_m", coat_m, 0, inclusive=True)
    permittivity = _number("er", er, 1, inclusive=True)

    features = [width, gap, trace, lower]
    upper_plane = None
    air_interface = None
    if kind == "stripline":
        if upper_m is None:
            raise GeometryError("upper_m", "stripline requires an upper reference plane")
        if coat != 0.0:
            raise GeometryError("coat_m", "stripline cannot have a separate coating")
        upper = _number("upper_m", upper_m, 0)
        upper_plane = trace + upper
        if not isfinite(upper_plane) or upper_plane <= trace:
            raise GeometryError("upper_m", "upper plane collapses or overflows", code="PRECISION_LOSS")
        features.append(upper)
        top = upper_plane
    else:
        if upper_m is not None:
            raise GeometryError("upper_m", "microstrip cannot have an upper reference plane")
        air_interface = trace + coat
        if not isfinite(air_interface) or (coat > 0.0 and air_interface <= trace):
            raise GeometryError("coat_m", "air interface collapses or overflows", code="PRECISION_LOSS")
        if coat > 0.0:
            features.append(coat)
        top = air_interface

    inner = gap / 2
    outer = inner + width
    if inner == 0:
        raise GeometryError("gap_m", "half-gap is not positive in float64", code="PRECISION_LOSS")
    if outer <= inner or not isfinite(2 * outer):
        raise GeometryError("width_m", "copper side collapses or overflows", code="PRECISION_LOSS")
    scale = max(2 * outer, top + lower)
    suggested_step = min(features) / 4
    if not isfinite(scale) or suggested_step == 0:
        raise GeometryError("dimensions", "section exceeds float64 coordinate range", code="PRECISION_LOSS")

    return Geometry(
        kind=kind,
        er=permittivity,
        p=Rectangle(-outer, -inner, 0.0, trace),
        n=Rectangle(inner, outer, 0.0, trace),
        lower_plane_m=-lower,
        upper_plane_m=upper_plane,
        air_interface_m=air_interface,
        scale_m=scale,
        suggested_step_m=suggested_step,
    )
