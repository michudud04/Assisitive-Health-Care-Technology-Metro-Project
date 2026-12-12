"""Mobility profiles: thresholds, cost weights, and the rules that turn them into edge checks.

The rule functions here are the single definition of "this element is excluded for this
profile"; the search, the explanations and the diagnostics all call them.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Optional

import yaml

from .load import CONFIG
from .model import EdgeAttrs

THRESHOLDS = (
    "max_steps_up_per_flight", "max_steps_down_per_flight", "escalator_up_ok",
    "escalator_down_ok", "max_step_height_cm", "push_doors_ok", "unknown_inclines_ok",
    "max_walk_per_transfer_m", "max_walk_total_m", "max_transfers", "allow_unverified",
)
WEIGHTS = ("w_metre", "w_step_up", "w_step_down", "w_escalator", "w_lift", "w_transfer",
           "w_ride_second", "w_unverified")
EPS = 1e-6


@dataclass(frozen=True)
class Profile:
    name: str
    max_steps_up_per_flight: Optional[int] = None
    max_steps_down_per_flight: Optional[int] = None
    escalator_up_ok: bool = True
    escalator_down_ok: bool = True
    max_step_height_cm: Optional[float] = None
    push_doors_ok: bool = True
    unknown_inclines_ok: bool = True
    max_walk_per_transfer_m: Optional[float] = None
    max_walk_total_m: Optional[float] = None
    max_transfers: int = 3
    allow_unverified: bool = True
    w_metre: float = 1.0
    w_step_up: float = 2.0
    w_step_down: float = 2.0
    w_escalator: float = 10.0
    w_lift: float = 30.0
    w_transfer: float = 60.0
    w_ride_second: float = 0.5
    w_unverified: float = 25.0

    def with_(self, **kw) -> "Profile":
        return replace(self, **kw)

    @property
    def avoids_any_step(self) -> bool:
        return self.max_steps_up_per_flight == 0 or self.max_steps_down_per_flight == 0


@dataclass(frozen=True)
class ProfileSet:
    profiles: dict          # name -> Profile
    tags: dict              # (name, field) -> (tag, note)

    def __getitem__(self, name: str) -> Profile:
        return self.profiles[name]

    def assumptions(self, name: str) -> list:
        """(id, value, tag, note) for every threshold and weight of a profile."""
        p = self.profiles[name]
        out = []
        for f in THRESHOLDS + WEIGHTS:
            tag, note = self.tags.get((name, f), ("PLACEHOLDER", ""))
            out.append((f"profile.{name}.{f}", getattr(p, f), tag, note))
        return out


def load_profiles(path: Path = CONFIG / "profiles.yaml") -> ProfileSet:
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    profiles, tags = {}, {}
    names = {f.name for f in fields(Profile)}
    for name, body in raw["profiles"].items():
        kw = {}
        for k, v in body.items():
            if k not in names:
                raise KeyError(f"profiles.yaml: unknown field {k} in {name}")
            kw[k] = v["value"]
            tags[(name, k)] = (v.get("tag", "PLACEHOLDER"), v.get("note", ""))
        missing = (set(THRESHOLDS) | set(WEIGHTS)) - set(kw)
        if missing:
            raise KeyError(f"profiles.yaml: {name} is missing {sorted(missing)}")
        profiles[name] = Profile(name=name, **kw)
    return ProfileSet(profiles, tags)


# ------------------------------------------------------------------ rules

def _limit_violations(steps: Optional[int], vertical: str, p: Profile, what: str) -> list:
    """Stair-flight limits. Unknown size or unknown direction never passes a limit."""
    dirs = ("up", "down") if vertical == "unknown" else (vertical,)
    broken = []
    for d in dirs:
        lim = p.max_steps_up_per_flight if d == "up" else p.max_steps_down_per_flight
        if lim is not None and (steps is None or steps > lim):
            broken.append((d, lim))
    if not broken:
        return []
    size = "of unknown size" if steps is None else f"({steps} step{'s' if steps != 1 else ''})"
    where = "in an unknown direction" if vertical == "unknown" else f"going {vertical}"
    limits = " and ".join(f"{lim} steps {d}" for d, lim in broken)
    return [f"{what} {size} {where}; limit {limits}"]


def high_step_violations(height_cm: Optional[float], p: Profile, what: str) -> list:
    """A single high step of unknown direction (e.g. the train-platform gap). height None =
    unknown. Counts as one step for the stair limits and is checked against max_step_height_cm."""
    if height_cm is not None and height_cm <= 0:
        return []
    out = _limit_violations(1, "unknown", p, what)
    if p.max_step_height_cm is not None:
        if height_cm is None:
            out.append(f"{what} of unknown height; limit is {p.max_step_height_cm:g} cm")
        elif height_cm > p.max_step_height_cm + EPS:
            out.append(f"{what} ≈{height_cm:g} cm; limit is {p.max_step_height_cm:g} cm")
    return out


def is_unverified(a: EdgeAttrs) -> bool:
    return a.provenance != "measured"


def counts_as_unverified_element(a: EdgeAttrs) -> bool:
    """For cost and tie-breaks: every non-measured edge, except a flat walk that was only
    reversed (its length is the measured one; the reversal warning stays on the route)."""
    if a.provenance == "measured":
        return False
    return not (a.provenance == "derived_reverse" and a.mode == "walk")


def edge_violations(a: EdgeAttrs, p: Profile, disabled: frozenset = frozenset()) -> list:
    """Reasons this edge is excluded for profile p (empty list = allowed)."""
    out = []
    if a.source_ref in disabled:
        out.append("out of service (simulated outage)")
    if not p.allow_unverified and is_unverified(a):
        out.append(f"not measured ({a.provenance}) and the profile excludes unverified elements")
    if a.mode == "stairs":
        out += _limit_violations(a.steps, a.walker_vertical, p, "stairs")
    elif a.mode == "escalator":
        if not a.escalator_usable:
            if a.escalator_running is None:
                out.append("escalator running direction not recorded")
            else:
                out.append(f"escalator runs {a.escalator_running}, walker goes {a.walker_vertical}")
        else:
            dirs = ("up", "down") if a.walker_vertical == "unknown" else (a.walker_vertical,)
            for d in dirs:
                if d == "up" and not p.escalator_up_ok:
                    out.append("escalator up not allowed by the profile")
                if d == "down" and not p.escalator_down_ok:
                    out.append("escalator down not allowed by the profile")
    elif a.mode == "incline":
        if not p.unknown_inclines_ok:
            out.append("incline with unknown gradient")
    if a.high_step_cm is not None:
        out += high_step_violations(a.high_step_cm, p, "high step")
    for b in a.barriers:
        if not p.push_doors_ok:
            out.append("push door" if b == "push_door" else f"barrier: {b}")
    return out


def edge_cost(a: EdgeAttrs, p: Profile, unknown_flight_steps: float) -> float:
    c = p.w_metre * a.metres
    if a.mode == "stairs":
        n = a.steps if a.steps is not None else unknown_flight_steps
        if a.walker_vertical == "up":
            c += p.w_step_up * n
        elif a.walker_vertical == "down":
            c += p.w_step_down * n
        else:
            c += max(p.w_step_up, p.w_step_down) * n
    elif a.mode == "escalator":
        c += p.w_escalator * a.escalator_count
    elif a.mode == "elevator":
        c += p.w_lift
    if a.high_step_cm:
        c += max(p.w_step_up, p.w_step_down)
    if counts_as_unverified_element(a):
        c += p.w_unverified
    return c


def gap_cost(height_cm: Optional[float], provenance: str, p: Profile) -> tuple:
    """(cost, unverified count) of boarding or alighting at a platform."""
    c, u = 0.0, 0
    if height_cm is None or height_cm > 0:
        c += max(p.w_step_up, p.w_step_down)
    if provenance != "measured":
        c += p.w_unverified
        u = 1
    return c, u


def gap_violations(height_cm: Optional[float], provenance: str, p: Profile, what: str) -> list:
    out = high_step_violations(height_cm, p, what)
    if not p.allow_unverified and provenance != "measured":
        out.append(f"{what}: not measured ({provenance}) and the profile excludes unverified elements")
    return out
