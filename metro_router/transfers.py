"""Parse the hand-measured transfers (data/barcelona_metro_transfers.json) into subgraphs.

Expansion rules:
  * Segments are in series, in `order`.
  * Each option of a segment is a parallel edge; a plain walk/exit/incline segment is one edge.
  * Segment distance_m is shared walking (added to every option); option distance_m is extra
    walking for that option only.
  * A segment with alternative_to [i..j] (as set in config/interpretations.yaml) runs from the
    node before segment min(i) to the node after segment max(j), in parallel with those segments.
  * Distance ranges use distance_choice (default max); '+N extra steps' count as steps by
    default.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Callable, Optional

import heapq
import yaml

from .load import DATA, Config, load_stations, load_transfers_json, normalise_name
from .model import (WARN_LIFT, WARN_VARIANT, EdgeAttrs, TEdge, TransferGraph,
                    StationLine)

ANNOTATIONS_PATH = DATA / "level_change_annotations.yaml"

# Station codes the JSON transfers must resolve to (from the task table).
EXPECTED_CODES = {
    "zona_universitaria_L3_L9": (("L3", 314), ("L9S", 918)),
    "collblanc_L9_L5": (("L9S", 916), ("L5", 515)),
    "placa_de_sants_L5_L1": (("L5", 517), ("L1", 120)),
    "espanya_L1_L3": (("L1", 122), ("L3", 321)),
    "sants_estacio_L3_L5": (("L3", 319), ("L5", 518)),
}

# interpretations.yaml namespace -> transfer id
NAMESPACE = {
    "collblanc": "collblanc_L9_L5",
    "placa_de_sants": "placa_de_sants_L5_L1",
    "espanya": "espanya_L1_L3",
    "sants_estacio": "sants_estacio_L3_L5",
}

# Allowed values per toggle; the first value is the default (it must match config). Evaluation
# runs every combination. Only readings that no recorded statement contradicts are listed:
#   collblanc.seg5_replaces   [4] and null dropped: "+5 m if coming from the escalator" puts the
#                             start of segment 5 at the escalator/lift, i.e. before segment 3,
#                             and "Alternative route" rules out walking it in series.
#   espanya.seg6_replaces     [7] reads "+30 m" as relative to the previous row (as Collblanc's
#                             "+22 m (40 m total)"). [5] and null dropped: the source lists the lift
#                             as the step-free option, i.e. the alternative to segment 7's stairs.
#   sants_estacio.seg2_replaces  only [3]: the lift is listed as the step-free option to the stairs.
#   placa_de_sants.seg8_walker_vertical  "unknown" dropped: directions are fixed by team decision.
TOGGLE_CHOICES = {
    "interp.collblanc.seg5_replaces": [[3, 4], [3]],
    "interp.collblanc.seg6_on_route": [True, False],
    "interp.placa_de_sants.seg8_walker_vertical": ["down", "up"],
    "interp.placa_de_sants.seg9_seg11_alternatives": ["none", "unrecorded"],
    "interp.placa_de_sants.gap_platform": ["both", "L5", "L1"],
    "interp.espanya.seg6_replaces": [[5, 7], [7]],
    "interp.espanya.seg2_elevator_on_route": [False, True],
    "interp.espanya.gap_platform": ["L1", "both", "L3"],
    "interp.sants_estacio.seg2_replaces": [[3]],
    "interp.sants_estacio.seg5_lift_on_route": [False, True],
}
PARSING_CHOICES = {
    "interp.parsing.distance_choice": ["max", "min"],
    "interp.parsing.extra_steps_as_steps": [True, False],
}

# What each toggle may change: (transfer_id, segment orders) or ("platform", station name).
TOGGLE_AFFECTS = {
    "interp.collblanc.seg5_replaces": ("collblanc_L9_L5", {5}),
    "interp.collblanc.seg6_on_route": ("collblanc_L9_L5", {6}),
    "interp.placa_de_sants.seg8_walker_vertical": ("placa_de_sants_L5_L1", {8}),
    "interp.placa_de_sants.seg9_seg11_alternatives": ("placa_de_sants_L5_L1", {9, 11}),
    "interp.placa_de_sants.gap_platform": ("platform", "Plaça de Sants"),
    "interp.espanya.seg6_replaces": ("espanya_L1_L3", {6}),
    "interp.espanya.seg2_elevator_on_route": ("espanya_L1_L3", {2}),
    "interp.espanya.gap_platform": ("platform", "Espanya"),
    "interp.sants_estacio.seg2_replaces": ("sants_estacio_L3_L5", {2}),
    "interp.sants_estacio.seg5_lift_on_route": ("sants_estacio_L3_L5", {5}),
}

# Open questions ("<id>#q<n>", 1-based index into the JSON list) -> segments they concern.
# "platform" = the train-platform gap / boarding point; "all" = every edge of the transfer.
OPEN_QUESTION_SEGMENTS = {
    "collblanc_L9_L5#q1": {3, 4, 5},
    "collblanc_L9_L5#q2": {2, 6},
    "collblanc_L9_L5#q3": "platform",
    "placa_de_sants_L5_L1#q1": {8},
    "placa_de_sants_L5_L1#q2": {9, 11},
    "placa_de_sants_L5_L1#q3": "platform",
    "espanya_L1_L3#q1": "all",
    "espanya_L1_L3#q2": {5, 6, 7},
    "espanya_L1_L3#q3": "platform",
    "espanya_L1_L3#q4": "platform",
    "espanya_L1_L3#x1": {2},
    "sants_estacio_L3_L5#q1": "all",
    "sants_estacio_L3_L5#q2": {2, 3},
    "sants_estacio_L3_L5#q3": {3},
    "sants_estacio_L3_L5#q4": {5},
}
# Open questions raised while parsing, not present in the JSON.
EXTRA_OPEN_QUESTIONS = {
    "espanya_L1_L3#x1": "Segment 2 mentions a lift that 'isn't needed'; its location and walking "
                        "distance were not recorded, so it is not used as a route option by default.",
}

# Walker direction per level-change segment (team decision, 2026-11-30).
# No online source gave per-staircase directions (searched TMB news, Wikipedia, Transit), so:
#   recorded       the direction is in the walk-through itself (e.g. "Elevator (3 -> -1)")
#   platform_rule  team rule: steps connected to a platform have their lower side at the
#                  platform, so the walker goes UP when leaving a platform and DOWN when
#                  reaching one
#   data_cue       a level change between two passages; chosen from cues in the notes
DIRECTION_BASES = ("recorded", "platform_rule", "data_cue", "online_source", "estimated", "arbitrary")
DIRECTION_DECISIONS = {
    ("zona_universitaria_L3_L9", 1): ("up", "platform_rule",
                                      "first level change after the L3 platform"),
    ("zona_universitaria_L3_L9", 3): ("up", "data_cue",
                                      "between segment 1 (up) and segment 4 ('escalator going up'); "
                                      "the route rises to the top of the level-3 lift"),
    ("zona_universitaria_L3_L9", 4): ("up", "data_cue",
                                      "'escalator going up' is offered as the step-free option"),
    ("zona_universitaria_L3_L9", 6): ("down", "recorded",
                                      "'Elevator (3 -> -1)'; also the last level change before the "
                                      "L9S platform (platform rule agrees)"),
    ("collblanc_L9_L5", 2): ("up", "platform_rule",
                             "first level change after the L9S platform (segment 1 walks along it)"),
    ("collblanc_L9_L5", 6): ("down", "platform_rule",
                             "last level change before the L5 platform as recorded; the up "
                             "escalator then serves the opposite direction (L5 -> L9S)"),
    ("placa_de_sants_L5_L1", 2): ("up", "platform_rule",
                                  "first level change after the L5 platform"),
    ("placa_de_sants_L5_L1", 3): ("up", "data_cue",
                                  "after segment 2 (up) and before the exit door (segment 4); the "
                                  "route is heading out to the street"),
    ("placa_de_sants_L5_L1", 6): ("up", "data_cue",
                                  "stairs between the ticket machine (segment 5) and the outdoor "
                                  "walk (segment 7): the street is above the station"),
    ("placa_de_sants_L5_L1", 8): ("down", "data_cue",
                                  "first level change after the outdoor walk, entering the L1 "
                                  "station (JSON open question 1); overridable in interpretations.yaml"),
    ("placa_de_sants_L5_L1", 9): ("down", "data_cue",
                                  "between the street entrance (segment 8) and the L1 platform"),
    ("placa_de_sants_L5_L1", 11): ("down", "platform_rule",
                                   "last level change before the L1 platform"),
    ("espanya_L1_L3", 2): ("up", "platform_rule",
                           "first level change after the L1 platform (segment 1 walks its full length)"),
    ("espanya_L1_L3", 6): ("down", "platform_rule",
                           "last level change before the L3 platform (segment 8: walk to the train). "
                           "Consistent with a TMB news item (seen only as a search summary) that "
                           "describes lifts linking each L3 track to an intermediate vestibule level "
                           "with the L1-L3 corridor"),
    ("espanya_L1_L3", 7): ("down", "platform_rule",
                           "last level change before the L3 platform (segment 8: walk to the train)"),
    ("sants_estacio_L3_L5", 2): ("up", "platform_rule",
                                 "lift branch replacing segment 3 (same level change)"),
    ("sants_estacio_L3_L5", 3): ("up", "platform_rule",
                                 "first level change after the L3 platform (segment 1 walks along it "
                                 "towards L5)"),
}


# ------------------------------------------------------------------ resolving codes

def json_line_to_line(json_line: str) -> str:
    """'L9' in the JSON means L9S at both of its stations."""
    return "L9S" if json_line == "L9" else json_line


def resolve_codes(t: dict, stations: list) -> tuple:
    """((from_line, from_code), (to_line, to_code)) resolved by (name, line) from stations.csv."""
    out = []
    for key in ("from_line", "to_line"):
        line = json_line_to_line(t[key])
        hits = [s for s in stations
                if s.line == line and normalise_name(s.name) == normalise_name(t["station"])]
        assert len(hits) == 1, f"{t['id']}: cannot resolve {t['station']} on {line}: {hits}"
        out.append((line, hits[0].station_code))
    res = tuple(out)
    if t["id"] in EXPECTED_CODES:
        assert res == EXPECTED_CODES[t["id"]], f"{t['id']}: resolved {res}, expected {EXPECTED_CODES[t['id']]}"
    return res


# ------------------------------------------------------------------ annotations

def default_annotations(transfers_json: dict) -> list:
    entries = []
    for t in transfers_json["transfers"]:
        for s in t["segments"]:
            if s["type"] != "level_change":
                continue
            decided = DIRECTION_DECISIONS.get((t["id"], s["order"]))
            vert, basis, cue = decided if decided else ("unknown", "arbitrary", "no decision")
            entries.append({
                "transfer_id": t["id"],
                "order": s["order"],
                "description": s["description"],
                "walker_vertical": vert,
                "basis": basis,
                "inferred_from": cue,
                "confirmed": decided is not None,
            })
    return entries


ANNOTATION_HEADER = """\
# Direction of travel of the WALKER (not the escalator) at every level-change segment,
# in the measured direction of each transfer (from_line -> to_line).
# Generated by `python -m metro_router annotations`. Edit by hand:
#   walker_vertical: up | down | unknown
#   basis: recorded | platform_rule | data_cue | online_source | estimated | arbitrary
#     platform_rule = team rule (2026-11-30): steps connected to a platform have their lower
#     side at the platform (walker goes up when leaving a platform, down when reaching one).
#   confirmed: true = accepted by the team for routing. Every route that uses a direction whose
#     basis is not "recorded" carries a warning saying so.
# While network.trust_unconfirmed_directions is false, unconfirmed entries count as "unknown".
"""

BASIS_LABEL = {
    "recorded": "recorded in the walk-through",
    "platform_rule": "platform rule (platform is the lower side), not recorded on site",
    "data_cue": "inferred from the notes, not recorded on site",
    "online_source": "online source, not recorded on site",
    "estimated": "estimated by the team (notes, photos, station plans), not recorded on site",
    "arbitrary": "chosen arbitrarily, not recorded on site",
}


def write_annotations(path: Path = ANNOTATIONS_PATH, force: bool = False) -> bool:
    if path.exists() and not force:
        return False
    entries = default_annotations(load_transfers_json())
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(ANNOTATION_HEADER)
        yaml.safe_dump({"annotations": entries}, fh, sort_keys=False, allow_unicode=True, width=100)
    return True


def load_annotations(path: Path = ANNOTATIONS_PATH) -> dict:
    """(transfer_id, order) -> entry. Falls back to the inferred defaults if the file is absent."""
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            entries = (yaml.safe_load(fh) or {}).get("annotations", [])
    else:
        entries = default_annotations(load_transfers_json())
    return {(e["transfer_id"], int(e["order"])): e for e in entries}


# ------------------------------------------------------------------ expansion helpers

def _dist(d: Optional[dict], choice: str) -> tuple:
    """(metres, warnings, used_range) for a {min,max,approx} distance or None."""
    if not d:
        return 0.0, (), False
    lo, hi = float(d["min"]), float(d["max"])
    m = hi if choice == "max" else lo
    warns = []
    if d.get("approx"):
        warns.append("distance approximate (≈)")
    if lo != hi:
        warns.append(f"distance recorded as {lo:g}-{hi:g} m; using {choice}")
    return m, tuple(warns), lo != hi


def _segment_question_ids(tid: str, order: int) -> tuple:
    out = []
    for qid, segs in OPEN_QUESTION_SEGMENTS.items():
        if not qid.startswith(tid + "#"):
            continue
        if segs == "all" or (isinstance(segs, set) and order in segs):
            out.append(qid)
    return tuple(out)


def platform_question_ids(tid: str) -> tuple:
    return tuple(q for q, s in OPEN_QUESTION_SEGMENTS.items()
                 if q.startswith(tid + "#") and s == "platform")


def open_question_text(transfers_json: dict) -> dict:
    out = dict(EXTRA_OPEN_QUESTIONS)
    for t in transfers_json["transfers"]:
        for i, q in enumerate(t["open_questions"], 1):
            out[f"{t['id']}#q{i}"] = q
    return out


def _toggle_keys_for(tid: str, order: int) -> tuple:
    return tuple(k for k, (t, segs) in TOGGLE_AFFECTS.items()
                 if t == tid and isinstance(segs, set) and order in segs)


def _apply_toggles(t: dict, cfg: Config, variant: str) -> list:
    """Return the segment list after applying interpretation toggles. Each seg gets 'alt'."""
    tid = t["id"]
    segs = copy.deepcopy(sorted(t["segments"], key=lambda s: s["order"]))
    for s in segs:
        s["alt"] = s.get("alternative_to")
        s["extra_warnings"] = []
    by = {s["order"]: s for s in segs}

    if tid == "collblanc_L9_L5":
        by[5]["alt"] = cfg.get("interp.collblanc.seg5_replaces")
        if not cfg.get("interp.collblanc.seg6_on_route"):
            segs = [s for s in segs if s["order"] != 6]
        if variant == "other_direction":
            keep = {1, 2, 3, 6}
            alt5 = by[5]["alt"]
            if alt5 and set(alt5) <= keep:
                keep.add(5)
            segs = [s for s in segs if s["order"] in keep]
            for s in segs:
                s["extra_warnings"].append(WARN_VARIANT)
    elif tid == "espanya_L1_L3":
        by[6]["alt"] = cfg.get("interp.espanya.seg6_replaces")
        if not cfg.get("interp.espanya.seg2_elevator_on_route"):
            by[2]["options"] = [o for o in by[2]["options"] if o["mode"] != "elevator"]
        else:
            for o in by[2]["options"]:
                if o["mode"] == "elevator":
                    o["_unrecorded_distance"] = True
    elif tid == "sants_estacio_L3_L5":
        by[2]["alt"] = cfg.get("interp.sants_estacio.seg2_replaces")
        if cfg.get("interp.sants_estacio.seg5_lift_on_route"):
            by[5]["options"] = [{"mode": "elevator"}]
            by[5]["type"] = "level_change"
    elif tid == "placa_de_sants_L5_L1":
        if cfg.get("interp.placa_de_sants.seg9_seg11_alternatives") == "unrecorded":
            for o in (9, 11):
                by[o]["options"] = by[o]["options"] + [{"mode": "elevator", "_hypothetical": True}]
    for s in segs:
        if s["alt"] is not None:
            s["alt"] = [int(x) for x in s["alt"]]
    return segs


def _vertical(tid: str, order: int, annotations: dict, cfg: Config) -> tuple:
    """(effective, annotated, confirmed, basis, assumption_ids, warnings) for one segment."""
    entry = annotations.get((tid, order))
    if entry is None:
        return "unknown", "unknown", False, "unknown", (), ()
    annotated = entry["walker_vertical"]
    basis = entry.get("basis", "arbitrary")
    assumptions, warnings = [], []
    if tid == "placa_de_sants_L5_L1" and order == 8:
        key = "interp.placa_de_sants.seg8_walker_vertical"
        if cfg.get(key) != annotated:
            basis = "interpretation"
        annotated = cfg.get(key)
        assumptions.append(key)
    confirmed = bool(entry.get("confirmed"))
    trust = bool(cfg.get("network.trust_unconfirmed_directions"))
    if confirmed or annotated == "unknown":
        effective = annotated
        if annotated != "unknown" and basis != "recorded":
            label = BASIS_LABEL.get(basis, "set in config/interpretations.yaml, not recorded on site")
            warnings.append(f"walker goes {annotated} here: {label}")
    else:
        assumptions.append("network.trust_unconfirmed_directions")
        effective = annotated if trust else "unknown"
        warnings.append("walker direction inferred, not confirmed"
                        + ("" if trust else " (treated as unknown)"))
    return effective, annotated, confirmed, basis, tuple(assumptions), tuple(warnings)


def _unrecorded_distance(seg: dict, option: Optional[dict], first_order: int) -> bool:
    """True where a walk exists but its length was not recorded (counted as
    interp.parsing.unrecorded_distance_m): ramps and inclines without a distance, facilities
    whose position is given but not their distance at the first segment, and options flagged
    while applying toggles."""
    if seg.get("distance_m") is not None:
        return False
    if option is None:
        return seg["type"] == "incline"
    if option.get("distance_m") is not None:
        return False
    if option.get("_unrecorded_distance"):
        return True
    if option["mode"] == "ramp":
        return True
    return bool(option.get("location")) and seg["order"] == first_order


# ------------------------------------------------------------------ expansion

def expand_transfer(t: dict, cfg: Config, annotations: dict, variant: str = "default",
                    codes: Optional[tuple] = None) -> TransferGraph:
    """Expand one JSON transfer into a TransferGraph (measured direction)."""
    tid = t["id"]
    choice = cfg.get("interp.parsing.distance_choice", "max")
    count_extra = cfg.get("interp.parsing.extra_steps_as_steps", True)
    segs = _apply_toggles(t, cfg, variant)

    main = [s for s in segs if s["alt"] is None]
    main_orders = [s["order"] for s in main]
    node_before, node_after = {}, {}
    prev = "SRC"
    for i, s in enumerate(main):
        node_before[s["order"]] = prev
        nxt = "SNK" if i == len(main) - 1 else f"{tid}:after{s['order']}"
        node_after[s["order"]] = nxt
        prev = nxt

    base_warn = []
    if not t.get("lines_verified", True):
        base_warn.append("lines deduced from route order, not written in the notes")
    unrecorded_m = float(cfg.get("interp.parsing.unrecorded_distance_m", 0.0))
    first_order = min(s["order"] for s in t["segments"])

    edges = []
    for s in segs:
        order = s["order"]
        if s["alt"] is None:
            u, v = node_before[order], node_after[order]
        else:
            if not set(s["alt"]) <= set(main_orders):
                continue  # replaced segments not on this variant
            idx = [main_orders.index(o) for o in s["alt"]]
            if sorted(idx) != list(range(min(idx), max(idx) + 1)):
                raise ValueError(f"{tid} segment {order}: alternative_to {s['alt']} not contiguous")
            u = node_before[main_orders[min(idx)]]
            v = node_after[main_orders[max(idx)]]

        shared, shared_warn, shared_range = _dist(s.get("distance_m"), choice)
        eff, annotated, confirmed, basis, v_assump, v_warn = _vertical(tid, order, annotations, cfg)
        qids = _segment_question_ids(tid, order)
        toggles = _toggle_keys_for(tid, order)
        barriers = tuple(b["type"] for b in s.get("barriers", []))
        seg_warn = list(base_warn) + list(s["extra_warnings"]) + list(shared_warn)
        for b in s.get("barriers", []):
            seg_warn.append(f"barrier: {b['type']}" + (f" ({b['notes']})" if b.get("notes") else ""))
        if s.get("outdoor"):
            seg_warn.append("outdoor walk")
        common = dict(barriers=barriers, outdoor=bool(s.get("outdoor")), provenance="measured",
                      open_question_ids=qids, annotated_vertical=annotated,
                      vertical_confirmed=confirmed, vertical_basis=basis)
        base_assump = list(toggles) + (["interp.parsing.distance_choice"] if shared_range else [])
        unrec_warn = f"walking distance not recorded (counted as {unrecorded_m:g} m)"

        options = s.get("options") or []
        if not options:
            mode = {"walk": "walk", "exit": "exit", "incline": "incline",
                    "arrival": "walk"}.get(s["type"], "walk")
            w = list(seg_warn)
            metres = shared
            assump = list(base_assump)
            if mode == "incline":
                w.append("incline: gradient and length not recorded")
                w.extend(v_warn)
                assump.extend(v_assump)
            est_key = f"est.distances.{tid}#{order}"
            if _unrecorded_distance(s, None, first_order) and cfg.get(est_key) is not None:
                metres = float(cfg.get(est_key))
                w.append(f"walking distance estimated ({metres:g} m), not measured")
                assump.append(est_key)
            elif _unrecorded_distance(s, None, first_order):
                metres = unrecorded_m
                w.append(unrec_warn)
                assump.append("interp.parsing.unrecorded_distance_m")
            edges.append(TEdge(u, v, EdgeAttrs(
                metres=metres, steps=0, walker_vertical=eff if mode == "incline" else "unknown",
                mode=mode, source_ref=f"{tid}#{order}", warnings=tuple(w),
                assumptions=tuple(assump), **common)))
            continue

        for i, o in enumerate(options, 1):
            extra, extra_warn, extra_range = _dist(o.get("distance_m"), choice)
            w = list(seg_warn) + list(extra_warn) + list(v_warn)
            assump = list(base_assump) + list(v_assump)
            if extra_range and "interp.parsing.distance_choice" not in assump:
                assump.append("interp.parsing.distance_choice")
            est_key = f"est.distances.{tid}#{order}.{i}"
            if _unrecorded_distance(s, o, first_order) and cfg.get(est_key) is not None:
                extra = float(cfg.get(est_key))
                w.append(f"walking distance estimated ({extra:g} m), not measured")
                assump.append(est_key)
            elif _unrecorded_distance(s, o, first_order):
                extra = unrecorded_m
                w.append(unrec_warn)
                assump.append("interp.parsing.unrecorded_distance_m")
            mode = o["mode"]
            steps, running, chain = 0, None, 1
            prov = "measured"
            ref = f"{tid}#{order}.{i}"
            if mode == "stairs":
                steps = int(o["steps"])
                if o.get("extra_steps"):
                    assump.append("interp.parsing.extra_steps_as_steps")
                    if count_extra:
                        steps += int(o["extra_steps"])
                    w.append(f"'+{o['extra_steps']}' recorded as extra step(s)/paces; "
                             f"{'counted' if count_extra else 'not counted'} as steps")
            elif mode == "escalator":
                running = o.get("direction")
                est_run = cfg.get(f"est.escalator_running.{tid}#{order}.{i}")
                if running is None and est_run is not None:
                    running = est_run
                    w.append(f"escalator running direction estimated ({est_run}), not recorded")
                    assump.append(f"est.escalator_running.{tid}#{order}.{i}")
                elif running is None:
                    w.append("escalator running direction not recorded (unusable)")
                if o.get("count", 1) > 1 and "chain" in s["description"].lower():
                    chain = int(o["count"])
                    w.append(f"chain of {o['count']} escalators")
            elif mode == "elevator":
                w.append(WARN_LIFT)
                if o.get("_hypothetical"):
                    prov = "imputed_default"
                    ref = f"{tid}#{order}.h"
                    w.append("hypothetical step-free option: not recorded (sensitivity only)")
            edges.append(TEdge(u, v, EdgeAttrs(
                metres=shared + extra, steps=steps, walker_vertical=eff, mode=mode,
                escalator_running=running, escalator_count=chain, source_ref=ref, warnings=tuple(w),
                assumptions=tuple(dict.fromkeys(assump)),
                **{**common, "provenance": prov})))

    if codes is None:
        codes = EXPECTED_CODES[tid]
    from_code, to_code = codes[0][1], codes[1][1]
    return TransferGraph(
        transfer_id=tid, station=t["station"], from_code=from_code, to_code=to_code,
        source="SRC", sink="SNK", edges=tuple(edges), provenance="measured", variant=variant,
        warnings=tuple(base_warn) + ((WARN_VARIANT,) if variant != "default" else ()),
    )


def level_change_positions(t: dict) -> dict:
    """order -> (is_first, is_last) among the level changes on the main path of a JSON
    transfer; an alternative branch takes the position of the segments it replaces."""
    segs = sorted(t["segments"], key=lambda s: s["order"])
    main = [s["order"] for s in segs if s["type"] == "level_change" and not s.get("alternative_to")]
    pos = {o: (o == main[0], o == main[-1]) for o in main}
    for s in segs:
        alt = s.get("alternative_to")
        if s["type"] == "level_change" and alt:
            replaced = [o for o in alt if o in pos]
            pos[s["order"]] = (any(pos[o][0] for o in replaced), any(pos[o][1] for o in replaced))
    return pos


# ------------------------------------------------------------------ path helpers

def step_free_edge(e: TEdge) -> bool:
    """No stairs and no escalators (the regression 'step-free walk')."""
    return e.attrs.mode not in ("stairs", "escalator") and not e.attrs.high_step_cm


def shortest_path(g: TransferGraph, edge_ok: Callable = lambda e: True) -> Optional[tuple]:
    """(metres, [TEdge]) of the shortest SRC->SNK path using only edges with edge_ok, or None."""
    dist = {g.source: 0.0}
    prev = {}
    heap = [(0.0, 0, g.source)]
    tie = 0
    while heap:
        d, _, n = heapq.heappop(heap)
        if d > dist.get(n, float("inf")):
            continue
        if n == g.sink:
            path, cur = [], n
            while cur != g.source:
                e = prev[cur]
                path.append(e)
                cur = e.u
            return d, path[::-1]
        for e in g.out_edges(n):
            if not edge_ok(e):
                continue
            nd = d + e.attrs.metres
            if nd < dist.get(e.v, float("inf")):
                dist[e.v] = nd
                prev[e.v] = e
                tie += 1
                heapq.heappush(heap, (nd, tie, e.v))
    return None


def all_paths(g: TransferGraph) -> list:
    """Every SRC->SNK path (transfer subgraphs are small DAGs)."""
    out = []

    def rec(n, acc):
        if n == g.sink:
            out.append(list(acc))
            return
        for e in g.out_edges(n):
            acc.append(e)
            rec(e.v, acc)
            acc.pop()
    rec(g.source, [])
    return out


def load_measured(cfg: Config, annotations: Optional[dict] = None,
                  stations: Optional[list] = None) -> dict:
    """transfer_id -> (json transfer, codes, default TransferGraph)."""
    data = load_transfers_json()
    stations = stations if stations is not None else load_stations()
    annotations = annotations if annotations is not None else load_annotations()
    out = {}
    for t in data["transfers"]:
        codes = resolve_codes(t, stations)
        out[t["id"]] = (t, codes, expand_transfer(t, cfg, annotations, codes=codes))
    return out
