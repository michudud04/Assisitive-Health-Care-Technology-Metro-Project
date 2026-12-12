"""Data model: stations, platform nodes, ride edges and transfer subgraphs.

Directed graph:
  PLATFORM(station_code, direction)  direction "+" = increasing ORDRE_ESTACIO, "-" = decreasing.
                                     The platform where trains running in that direction stop.
  STREET(group_code)                 street level of a physical station (street mode only).
  RIDE edge                          PLATFORM(s, d) -> PLATFORM(next station in direction d, d).
  TRANSFER                           PLATFORM(a, da) -> internal nodes -> PLATFORM(b, db),
                                     stored as a TransferGraph per (da, db) combination.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional

PROVENANCES = ("measured", "derived_reverse", "imputed_tmb", "imputed_default")
MODES = ("walk", "stairs", "escalator", "elevator", "ramp", "incline", "exit")
VERTICALS = ("up", "down", "unknown")
DIRECTIONS = ("+", "-")

WARN_LIFT = "lift status not checked"
WARN_REVERSE = "reverse direction not walked"
WARN_VARIANT = "variant derived from notes"


def flip_vertical(v: str) -> str:
    return {"up": "down", "down": "up"}.get(v, v)


def flip_direction(d: str) -> str:
    return "-" if d == "+" else "+"


@dataclass(frozen=True)
class StationLine:
    line: str
    station_code: int
    group_code: int
    name: str
    order: int
    lon: float
    lat: float
    tmb_accessible: Optional[bool]  # NOM_TIPUS_ACCESSIBILITAT == "Accessible"; None if unknown


@dataclass(frozen=True)
class EdgeAttrs:
    metres: float
    steps: Optional[int]            # stair steps; None = unknown
    walker_vertical: str            # effective direction used by the planner: up | down | unknown
    mode: str                       # one of MODES
    escalator_running: Optional[str] = None   # up | down | both | None (not recorded)
    high_step_cm: Optional[float] = None
    barriers: tuple = ()
    outdoor: bool = False
    provenance: str = "measured"
    source_ref: str = ""            # "transfer_id#segment.option"
    open_question_ids: tuple = ()
    warnings: tuple = ()
    assumptions: tuple = ()         # ids of PLACEHOLDER / ASSUMPTION values this edge relies on
    annotated_vertical: str = "unknown"   # direction as annotated, before trust rule
    vertical_confirmed: bool = False
    vertical_basis: str = "unknown"       # recorded | platform_rule | data_cue | ... (annotations)
    escalator_count: int = 1              # escalators ridden one after the other (a chain); 1 for parallel ones

    def __post_init__(self):
        assert self.mode in MODES, self.mode
        assert self.walker_vertical in VERTICALS, self.walker_vertical
        assert self.provenance in PROVENANCES, self.provenance
        assert self.escalator_running in (None, "up", "down", "both"), self.escalator_running

    @property
    def escalator_usable(self) -> bool:
        """An escalator is usable only if it runs both ways or in the walker's (known) direction."""
        if self.mode != "escalator":
            return True
        if self.escalator_running == "both":
            return True
        return self.walker_vertical != "unknown" and self.escalator_running == self.walker_vertical

    @property
    def is_verified(self) -> bool:
        return self.provenance == "measured"

    def reversed(self) -> "EdgeAttrs":
        """Attributes for walking this edge the other way.

        walker_vertical flips (unknown stays unknown); escalator_running does not (physical
        property). Measured <-> derived_reverse toggles so reversing twice is the identity.
        """
        warnings = self.warnings
        prov = self.provenance
        if prov == "measured":
            prov = "derived_reverse"
            warnings = warnings + (WARN_REVERSE,)
        elif prov == "derived_reverse":
            prov = "measured"
            warnings = tuple(w for w in warnings if w != WARN_REVERSE)
        return replace(
            self,
            walker_vertical=flip_vertical(self.walker_vertical),
            annotated_vertical=flip_vertical(self.annotated_vertical),
            provenance=prov,
            warnings=warnings,
        )


@dataclass(frozen=True)
class TEdge:
    u: str
    v: str
    attrs: EdgeAttrs


@dataclass(frozen=True)
class TransferGraph:
    """Internal subgraph of one directed transfer for one (from_dir, to_dir) combination."""
    transfer_id: str
    station: str
    from_code: int
    to_code: int
    source: str
    sink: str
    edges: tuple            # tuple[TEdge, ...]
    provenance: str         # overall: measured | derived_reverse | imputed_tmb | imputed_default
    variant: str = "default"
    is_reversed: bool = False
    warnings: tuple = ()

    @property
    def nodes(self) -> list:
        seen = [self.source]
        for e in self.edges:
            for n in (e.u, e.v):
                if n not in seen:
                    seen.append(n)
        return seen

    def out_edges(self, node: str) -> list:
        return [e for e in self.edges if e.u == node]

    def reversed(self) -> "TransferGraph":
        prov = {"measured": "derived_reverse", "derived_reverse": "measured"}.get(
            self.provenance, self.provenance)
        return replace(
            self,
            from_code=self.to_code,
            to_code=self.from_code,
            source=self.sink,
            sink=self.source,
            edges=tuple(TEdge(e.v, e.u, e.attrs.reversed()) for e in self.edges),
            provenance=prov,
            is_reversed=not self.is_reversed,
        )


@dataclass(frozen=True)
class PlatformNode:
    station_code: int
    direction: str
    line: str
    group_code: int
    name: str
    boarding_gap_cm: Optional[float]   # None = unknown height (treat as a problem)
    gap_provenance: str                 # measured | imputed_tmb
    gap_assumptions: tuple = ()
    open_question_ids: tuple = ()
    warnings: tuple = ()

    @property
    def key(self) -> tuple:
        return (self.station_code, self.direction)


@dataclass(frozen=True)
class RideEdge:
    line: str
    from_key: tuple
    to_key: tuple
    seconds: float
    source: str                 # "gtfs" | "haversine"
    assumptions: tuple = ()


@dataclass(frozen=True)
class StreetNode:
    group_code: int
    name: str


@dataclass(frozen=True)
class Assumption:
    id: str
    value: object
    tag: str        # PLACEHOLDER | ASSUMPTION
    note: str = ""


@dataclass
class DirectedTransfer:
    """All (from_dir, to_dir) variants of one directed line-pair transfer at one station."""
    from_code: int
    to_code: int
    group_code: int
    station: str
    provenance: str
    variants: dict = field(default_factory=dict)   # (from_dir, to_dir) -> TransferGraph


def haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance in metres (WGS84 mean radius)."""
    import math
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    s = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(s))


def straight_line_m(a: StationLine, b: StationLine) -> float:
    return haversine_m(a.lon, a.lat, b.lon, b.lat)
