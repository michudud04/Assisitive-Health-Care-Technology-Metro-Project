"""Build the directed network: PLATFORM nodes, RIDE edges and TRANSFER subgraphs."""
from __future__ import annotations

import csv
import io
import statistics
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .impute import (detour_ratios, imputed_graph, register_ratios, summarise_ratios,
                     write_prior_params)
from .load import RAW, Config, load_stations, normalise_name
from .model import (DirectedTransfer, PlatformNode, RideEdge, StationLine, StreetNode,
                    haversine_m)
from .transfers import (expand_transfer, load_annotations, load_measured,
                        platform_question_ids)

GTFS_PATH = RAW / "gtfs.zip"

# Stations with a recorded train-platform gap: transfer id -> interpretation key for gap_platform.
GAP_TOGGLES = {
    "placa_de_sants_L5_L1": "interp.placa_de_sants.gap_platform",
    "espanya_L1_L3": "interp.espanya.gap_platform",
}


@dataclass
class Network:
    cfg: Config
    policy: str
    stations: dict                      # station_code -> StationLine
    platforms: dict                     # (code, dir) -> PlatformNode
    rides: list
    ride_out: dict                      # (code, dir) -> [RideEdge]
    transfers: dict                     # (from_code, to_code) -> DirectedTransfer
    transfer_out: dict                  # (code, dir) -> [((code, dir), TransferGraph)]
    streets: dict = field(default_factory=dict)   # group_code -> StreetNode
    ride_source: str = "haversine"
    ratio_rows: dict = field(default_factory=dict)

    def group_platforms(self, group_code: int) -> list:
        return [k for k, p in self.platforms.items() if p.group_code == group_code]


# ------------------------------------------------------------------ directions

def line_sequences(stations: list) -> dict:
    seqs = defaultdict(list)
    for s in stations:
        seqs[s.line].append(s)
    return {line: sorted(v, key=lambda s: s.order) for line, v in seqs.items()}


def direction_towards(line: str, terminus_name: str, seqs: dict) -> str:
    """'+' if trains towards `terminus_name` run in increasing order, else '-'."""
    seq = seqs[line]
    n = normalise_name(terminus_name)
    if normalise_name(seq[-1].name) == n:
        return "+"
    if normalise_name(seq[0].name) == n:
        return "-"
    raise ValueError(f"{terminus_name} is not a terminus of {line}")


def arriving_dirs(s: StationLine, seqs: dict) -> list:
    """Directions of trains that can arrive at s (have a previous station)."""
    seq = seqs[s.line]
    out = []
    if s.order > seq[0].order:
        out.append("+")
    if s.order < seq[-1].order:
        out.append("-")
    return out


def departing_dirs(s: StationLine, seqs: dict) -> list:
    seq = seqs[s.line]
    out = []
    if s.order < seq[-1].order:
        out.append("+")
    if s.order > seq[0].order:
        out.append("-")
    return out


# ------------------------------------------------------------------ rides

def gtfs_ride_seconds(stations: list, path: Path = GTFS_PATH) -> dict:
    """(code_a, code_b) -> median scheduled seconds between consecutive stations, from GTFS.

    Returns {} if the file is absent. Stops are matched to station-lines by line name and
    nearest coordinate (<= 300 m). Untested against the real TMB feed: check the match
    counts printed by `python -m metro_router transfers` once gtfs.zip is downloaded.
    """
    if not path.exists():
        return {}
    by_line = line_sequences(stations)

    def rows(z, name):
        with z.open(name) as fh:
            return list(csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig")))

    def secs(t):
        h, m, s = (int(x) for x in t.split(":"))
        return h * 3600 + m * 60 + s

    with zipfile.ZipFile(path) as z:
        routes = {r["route_id"]: r.get("route_short_name", "") for r in rows(z, "routes.txt")
                  if r.get("route_type") == "1"}
        trips = {r["trip_id"]: routes[r["route_id"]] for r in rows(z, "trips.txt")
                 if r["route_id"] in routes}
        stops = {r["stop_id"]: (float(r["stop_lon"]), float(r["stop_lat"]))
                 for r in rows(z, "stops.txt")}
        per_trip = defaultdict(list)
        for r in rows(z, "stop_times.txt"):
            if r["trip_id"] in trips:
                per_trip[r["trip_id"]].append(r)

    def match(line_name, stop_id):
        cands = [l for l in by_line if l == line_name or (line_name == "L9" and l.startswith("L9"))]
        lon, lat = stops[stop_id]
        best = None
        for l in cands:
            for s in by_line[l]:
                d = haversine_m(lon, lat, s.lon, s.lat)
                if d <= 300 and (best is None or d < best[0]):
                    best = (d, s)
        return best[1] if best else None

    cache = {}
    samples = defaultdict(list)
    for trip_id, sts in per_trip.items():
        line_name = trips[trip_id]
        sts.sort(key=lambda r: int(r["stop_sequence"]))
        prev = None
        for r in sts:
            key = (line_name, r["stop_id"])
            if key not in cache:
                cache[key] = match(line_name, r["stop_id"])
            s = cache[key]
            if s is not None and prev is not None and prev[0].line == s.line \
                    and abs(prev[0].order - s.order) == 1:
                samples[(prev[0].station_code, s.station_code)].append(
                    secs(r["arrival_time"]) - secs(prev[1]["departure_time"]))
            prev = (s, r) if s is not None else None
    return {k: statistics.median(v) for k, v in samples.items() if v}


def build_rides(stations: list, seqs: dict, cfg: Config) -> tuple:
    gtfs = gtfs_ride_seconds(stations)
    speed = cfg.get("network.ride_speed_mps")
    rides = []
    used_gtfs = False
    for line, seq in seqs.items():
        for a, b in zip(seq, seq[1:]):
            for d, x, y in (("+", a, b), ("-", b, a)):
                if (x.station_code, y.station_code) in gtfs:
                    sec, src, ass = gtfs[(x.station_code, y.station_code)], "gtfs", ()
                    used_gtfs = True
                else:
                    sec = haversine_m(x.lon, x.lat, y.lon, y.lat) / speed
                    src, ass = "haversine", ("network.ride_speed_mps",)
                rides.append(RideEdge(line, (x.station_code, d), (y.station_code, d),
                                      round(sec, 1), src, ass))
    return rides, ("gtfs" if used_gtfs else "haversine")


# ------------------------------------------------------------------ platforms / gaps

def build_platforms(stations: list, measured: dict, cfg: Config) -> dict:
    # Recorded gaps: station_code -> (height_cm, assumption ids, question ids)
    recorded = {}
    for tid, (t, codes, _g) in measured.items():
        gap = (t.get("platform") or {}).get("train_gap")
        qids = platform_question_ids(tid)
        if gap is None:
            for _line, code in codes:
                recorded.setdefault(code, (None, (), qids))
            continue
        which = cfg.get(GAP_TOGGLES[tid])
        for line, code in codes:
            if which == "both" or which == line:
                recorded[code] = (float(gap["height_cm"]), (GAP_TOGGLES[tid],), qids)
            else:
                recorded[code] = (None, (GAP_TOGGLES[tid],), qids)

    out = {}
    for s in stations:
        height, ass, qids = recorded.get(s.station_code, (None, (), ()))
        warnings = []
        if height is not None:
            gap, prov = height, "measured"
            warnings.append(f"train-platform step ≈{height:g} cm (which platform: {cfg.get(ass[0])})")
        else:
            prov = "imputed_tmb"
            ass = tuple(ass) + ("network.gap_unknown_tmb_accessible_ok",)
            if s.tmb_accessible and cfg.get("network.gap_unknown_tmb_accessible_ok"):
                gap = 0.0
                warnings.append("train-platform gap not measured; TMB flags this station-line "
                                "accessible, treated as fine")
            else:
                gap = None
                warnings.append("train-platform gap not measured; TMB flags this station-line "
                                "'No accessible', treated as a step of unknown height")
        for d in ("+", "-"):
            out[(s.station_code, d)] = PlatformNode(
                station_code=s.station_code, direction=d, line=s.line, group_code=s.group_code,
                name=s.name, boarding_gap_cm=gap, gap_provenance=prov, gap_assumptions=tuple(ass),
                open_question_ids=tuple(qids), warnings=tuple(warnings))
    return out


# ------------------------------------------------------------------ transfers

def measured_variant(t: dict, codes: tuple, from_dir: str, to_dir: str, cfg: Config,
                     annotations: dict, seqs: dict):
    """TransferGraph for one direction combination of a measured transfer."""
    variant = "default"
    if t.get("direction_towards"):
        towards = direction_towards(codes[1][0], t["direction_towards"], seqs)
        if to_dir != towards:
            variant = "other_direction"
    return expand_transfer(t, cfg, annotations, variant=variant, codes=codes)


def build_network(cfg: Optional[Config] = None, policy: Optional[str] = None,
                  annotations: Optional[dict] = None, write_reports: bool = False) -> Network:
    cfg = cfg if cfg is not None else Config.load()
    policy = policy or cfg.get("imputation.policy", "conservative")
    annotations = annotations if annotations is not None else load_annotations()
    stations = load_stations()
    by_code = {s.station_code: s for s in stations}
    seqs = line_sequences(stations)

    measured = load_measured(cfg, annotations, stations)
    rows = detour_ratios(measured, by_code)
    summary = summarise_ratios(rows)
    register_ratios(cfg, summary)
    if write_reports:
        write_prior_params(rows, summary)

    platforms = build_platforms(stations, measured, cfg)
    rides, ride_source = build_rides(stations, seqs, cfg)
    ride_out = defaultdict(list)
    for r in rides:
        ride_out[r.from_key].append(r)

    measured_by_codes = {(codes[0][1], codes[1][1]): (t, codes)
                         for t, codes, _g in measured.values()}
    groups = defaultdict(list)
    for s in stations:
        groups[s.group_code].append(s)

    transfers = {}
    transfer_out = defaultdict(list)
    for gcode, members in groups.items():
        for a in members:
            for b in members:
                if a.line == b.line:
                    continue
                key = (a.station_code, b.station_code)
                if key in measured_by_codes:
                    prov = "measured"
                elif (key[1], key[0]) in measured_by_codes:
                    prov = "derived_reverse"
                else:
                    prov = None
                dt = DirectedTransfer(a.station_code, b.station_code, gcode, a.name,
                                      prov or "imputed")
                for da in arriving_dirs(a, seqs):
                    for db in departing_dirs(b, seqs):
                        if prov == "measured":
                            t, codes = measured_by_codes[key]
                            g = measured_variant(t, codes, da, db, cfg, annotations, seqs)
                        elif prov == "derived_reverse":
                            t, codes = measured_by_codes[(key[1], key[0])]
                            # The measured walk A->B arrived on B's platform db_m = our da.
                            g = measured_variant(t, codes, db, da, cfg, annotations, seqs).reversed()
                        else:
                            g = imputed_graph(a, b, policy, cfg)
                        dt.variants[(da, db)] = g
                        transfer_out[(a.station_code, da)].append(((b.station_code, db), g))
                if prov is None:
                    dt.provenance = next(iter(dt.variants.values())).provenance \
                        if dt.variants else "imputed_default"
                transfers[key] = dt

    streets = {g: StreetNode(g, members[0].name) for g, members in groups.items()}
    return Network(cfg=cfg, policy=policy, stations=by_code, platforms=platforms, rides=rides,
                   ride_out=dict(ride_out), transfers=transfers, transfer_out=dict(transfer_out),
                   streets=streets, ride_source=ride_source, ratio_rows=rows)
