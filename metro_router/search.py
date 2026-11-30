"""Exact constrained route search.

Level 1  For each transfer subgraph (one direction combination of one directed transfer) and
         each profile: label-setting over the internal DAG. Result: the Pareto set of
         (cost, metres, unverified) over feasible internal paths with
         metres <= max_walk_per_transfer_m.
Level 2  Multi-criteria label-setting (Dijkstra with Pareto labels) over platform states,
         using RIDE edges and the Level 1 Pareto sets as macro-edges. A label is
         (cost, walk, transfers, unverified); labels are pruned by dominance, max_walk_total_m
         and max_transfers are enforced while searching. The cheapest feasible route wins;
         ties go to fewer unverified elements, then fewer transfers.

All criteria are additive and non-negative and the limits are upper bounds on them, so no
feasible route is ever pruned: the search never reports "no route" while a feasible one exists.

States are (platform key, onboard): onboard=True means the user arrived on a train (they may
change lines or finish); onboard=False means they just boarded or changed lines and must ride.
Boarding and alighting apply the platform's train-platform gap.
"""
from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from .model import TEdge, TransferGraph
from .network import Network
from .profiles import (EPS, Profile, counts_as_unverified_element, edge_cost, edge_violations,
                       gap_cost, gap_violations)

MODES = ("platform", "street")


@dataclass(frozen=True)
class L1Label:
    cost: float
    metres: float
    unverified: int
    edges: tuple            # (TEdge, ...)

    @property
    def refs(self) -> tuple:
        return tuple(e.attrs.source_ref for e in self.edges)


def _l1_dominates(a: L1Label, b: L1Label) -> bool:
    return a.cost <= b.cost + EPS and a.metres <= b.metres + EPS and a.unverified <= b.unverified


def transfer_pareto(g: TransferGraph, p: Profile, unknown_steps: float,
                    disabled: frozenset = frozenset()) -> tuple:
    """Level 1: Pareto set of (cost, metres, unverified) over feasible SRC->SNK paths."""
    adj = defaultdict(list)
    for e in g.edges:
        adj[e.u].append(e)
    start = L1Label(0.0, 0.0, 0, ())
    live = defaultdict(list)
    live[g.source].append(start)
    heap = [(0.0, 0, 0.0, 0, g.source, start)]
    counter = 0
    limit = p.max_walk_per_transfer_m
    while heap:
        _c, _u, _m, _, node, lab = heapq.heappop(heap)
        if not any(x is lab for x in live[node]) or node == g.sink:
            continue
        for e in adj[node]:
            if edge_violations(e.attrs, p, disabled):
                continue
            new = L1Label(lab.cost + edge_cost(e.attrs, p, unknown_steps),
                          lab.metres + e.attrs.metres,
                          lab.unverified + int(counts_as_unverified_element(e.attrs)),
                          lab.edges + (e,))
            if limit is not None and new.metres > limit + EPS:
                continue
            here = live[e.v]
            if any(_l1_dominates(x, new) for x in here):
                continue
            live[e.v] = [x for x in here if not _l1_dominates(new, x)] + [new]
            counter += 1
            heapq.heappush(heap, (new.cost, new.unverified, new.metres, counter, e.v, new))
    return tuple(sorted(live[g.sink], key=lambda l: (round(l.cost, 6), l.unverified, l.metres, l.refs)))


# ------------------------------------------------------------------ level 2

@dataclass(eq=False)
class Label:
    cost: float
    walk: float
    transfers: int
    unverified: int
    state: tuple                 # (platform key, onboard)
    prev: Optional["Label"]
    step: tuple                  # see Planner._push callers
    alive: bool = True

    def sort_key(self) -> tuple:
        return (round(self.cost, 6), self.unverified, self.transfers, round(self.walk, 6))


def _dominates(a: Label, b: Label, use_walk: bool) -> bool:
    return (a.cost <= b.cost + EPS and a.transfers <= b.transfers and a.unverified <= b.unverified
            and (not use_walk or a.walk <= b.walk + EPS))


def unwind(label: Label) -> list:
    steps = []
    while label is not None:
        steps.append(label.step)
        label = label.prev
    return steps[::-1]


@dataclass
class Route:
    origin_group: int
    dest_group: int
    profile: str
    mode: str
    cost: float
    walk: float
    transfers: int
    unverified: int
    steps: list                  # ("board"|"entry"|"ride"|"transfer"|"alight"|"exit", ...)

    def signature(self) -> tuple:
        """Macro route identity: rides and transfers with their internal paths."""
        out = []
        for s in self.steps:
            if s[0] == "ride":
                out.append(("ride", s[1].from_key, s[1].to_key))
            elif s[0] == "transfer":
                out.append(("transfer", s[1], s[2], s[4].refs))
            elif s[0] in ("entry", "exit"):
                out.append((s[0], s[1], s[2].source_ref))
            else:
                out.append((s[0], s[1]))
        return tuple(out)

    def macro_signature(self) -> tuple:
        """Line/transfer sequence without internal paths."""
        return tuple(x[:3] for x in self.signature() if x[0] in ("ride", "transfer"))

    def transfer_steps(self) -> list:
        return [s for s in self.steps if s[0] == "transfer"]


class Planner:
    """One profile, one mode, one network. Level 1 results are cached per subgraph."""

    def __init__(self, net: Network, profile: Profile, mode: str = "platform",
                 disabled: frozenset = frozenset()):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.net, self.p, self.mode, self.disabled = net, profile, mode, frozenset(disabled)
        self._l1 = {}
        self.use_walk = profile.max_walk_total_m is not None

    # -- level 1
    def l1(self, g: TransferGraph) -> tuple:
        key = id(g)
        if key not in self._l1:
            self._l1[key] = (g, transfer_pareto(g, self.p, self.net.unknown_flight_steps, self.disabled))
        return self._l1[key][1]

    # -- elements at platforms and street
    def _gap(self, key, what: str):
        pl = self.net.platforms[key]
        if gap_violations(pl.boarding_gap_cm, pl.gap_provenance, self.p, what):
            return None
        return gap_cost(pl.boarding_gap_cm, pl.gap_provenance, self.p)

    def _access_options(self, code: int) -> list:
        out = []
        for a in self.net.access.get(code, ()):
            if edge_violations(a, self.p, self.disabled):
                continue
            out.append((a, edge_cost(a, self.p, self.net.unknown_flight_steps),
                        int(counts_as_unverified_element(a))))
        return out

    # -- level 2
    def search_from(self, origin_group: int) -> dict:
        """One-to-all label-setting. Returns state -> live labels."""
        p, net = self.p, self.net
        labels = defaultdict(list)
        heap = []
        counter = [0]

        def push(lab: Label):
            if p.max_walk_total_m is not None and lab.walk > p.max_walk_total_m + EPS:
                return
            if lab.transfers > p.max_transfers:
                return
            here = labels[lab.state]
            for x in here:
                if x.alive and _dominates(x, lab, self.use_walk):
                    return
            for x in here:
                if x.alive and _dominates(lab, x, self.use_walk):
                    x.alive = False
            labels[lab.state] = [x for x in here if x.alive] + [lab]
            counter[0] += 1
            heapq.heappush(heap, (lab.sort_key(), counter[0], lab))

        for key in net.group_platforms(origin_group):
            if not net.departing(key):
                continue
            board = self._gap(key, "train-platform step when boarding")
            if board is None:
                continue
            if self.mode == "platform":
                push(Label(board[0], 0.0, 0, board[1], (key, False), None, ("board", key)))
            else:
                for a, c, u in self._access_options(key[0]):
                    push(Label(c + board[0], a.metres, 0, u + board[1], (key, False), None,
                               ("entry", key, a)))

        while heap:
            _k, _n, lab = heapq.heappop(heap)
            if not lab.alive:
                continue
            key, onboard = lab.state
            for r in net.ride_out.get(key, ()):
                push(Label(lab.cost + p.w_ride_second * r.seconds, lab.walk, lab.transfers,
                           lab.unverified, (r.to_key, True), lab, ("ride", r)))
            if not onboard or lab.transfers >= p.max_transfers:
                continue
            alight = self._gap(key, "train-platform step when alighting")
            if alight is None:
                continue
            for to_key, g in net.transfer_out.get(key, ()):
                board = self._gap(to_key, "train-platform step when boarding")
                if board is None:
                    continue
                for l1 in self.l1(g):
                    push(Label(lab.cost + l1.cost + p.w_transfer + alight[0] + board[0],
                               lab.walk + l1.metres, lab.transfers + 1,
                               lab.unverified + l1.unverified + alight[1] + board[1],
                               (to_key, False), lab, ("transfer", key, to_key, g, l1)))
        return labels

    def finish(self, labels: dict, origin_group: int, dest_group: int) -> Optional[Route]:
        """Best route ending at dest_group from the labels of search_from(origin_group)."""
        p, net = self.p, self.net
        best, best_key = None, None
        for key in net.group_platforms(dest_group):
            here = [x for x in labels.get((key, True), ()) if x.alive]
            if not here:
                continue
            alight = self._gap(key, "train-platform step when alighting")
            if alight is None:
                continue
            ends = [(alight[0], 0.0, alight[1], ("alight", key))]
            if self.mode == "street":
                ends = [(alight[0] + c, a.metres, alight[1] + u, ("exit", key, a))
                        for a, c, u in self._access_options(key[0])]
            for lab in here:
                for c, m, u, step in ends:
                    walk = lab.walk + m
                    if p.max_walk_total_m is not None and walk > p.max_walk_total_m + EPS:
                        continue
                    cand = (round(lab.cost + c, 6), lab.unverified + u, lab.transfers, round(walk, 6))
                    if best_key is None or cand < best_key:
                        best_key = cand
                        best = Route(origin_group, dest_group, p.name, self.mode, lab.cost + c, walk,
                                     lab.transfers, lab.unverified + u, unwind(lab) + [step])
        return best

    def route(self, origin_group: int, dest_group: int) -> Optional[Route]:
        return self.finish(self.search_from(origin_group), origin_group, dest_group)

    def routes_from(self, origin_group: int, dests=None) -> dict:
        labels = self.search_from(origin_group)
        dests = dests if dests is not None else [g for g in self.net.groups if g != origin_group]
        return {d: self.finish(labels, origin_group, d) for d in dests}


# ------------------------------------------------------------------ diagnostics

def k_cheapest_routes(net: Network, profile: Profile, origin_group: int, dest_group: int,
                      mode: str = "platform", k: int = 3) -> list:
    """The k cheapest routes under `profile` (normally no_limitation), distinct at the level of
    rides and transfers. Uses the cheapest internal path of each transfer. Diagnostics only:
    k-shortest walks (each state expanded at most k*3 times), walks that revisit a platform
    are dropped."""
    planner = Planner(net, profile, mode)
    p = profile
    per_state_limit = 3 * k
    pops = defaultdict(int)
    heap, counter = [], 0
    settled = defaultdict(list)

    def push(lab):
        nonlocal counter
        if lab.transfers > p.max_transfers:
            return
        if p.max_walk_total_m is not None and lab.walk > p.max_walk_total_m + EPS:
            return
        counter += 1
        heapq.heappush(heap, (lab.sort_key(), counter, lab))

    for key in net.group_platforms(origin_group):
        if not net.departing(key):
            continue
        board = planner._gap(key, "boarding")
        if board is None:
            continue
        if mode == "platform":
            push(Label(board[0], 0.0, 0, board[1], (key, False), None, ("board", key)))
        else:
            for a, c, u in planner._access_options(key[0]):
                push(Label(c + board[0], a.metres, 0, u + board[1], (key, False), None, ("entry", key, a)))

    while heap:
        _k, _n, lab = heapq.heappop(heap)
        if pops[lab.state] >= per_state_limit:
            continue
        pops[lab.state] += 1
        settled[lab.state].append(lab)
        key, onboard = lab.state
        for r in net.ride_out.get(key, ()):
            push(Label(lab.cost + p.w_ride_second * r.seconds, lab.walk, lab.transfers,
                       lab.unverified, (r.to_key, True), lab, ("ride", r)))
        if not onboard or lab.transfers >= p.max_transfers:
            continue
        alight = planner._gap(key, "alighting")
        if alight is None:
            continue
        for to_key, g in net.transfer_out.get(key, ()):
            board = planner._gap(to_key, "boarding")
            l1s = planner.l1(g)
            if board is None or not l1s:
                continue
            l1 = l1s[0]
            push(Label(lab.cost + l1.cost + p.w_transfer + alight[0] + board[0],
                       lab.walk + l1.metres, lab.transfers + 1,
                       lab.unverified + l1.unverified + alight[1] + board[1],
                       (to_key, False), lab, ("transfer", key, to_key, g, l1)))

    routes = []
    for key in net.group_platforms(dest_group):
        alight = planner._gap(key, "alighting")
        if alight is None:
            continue
        ends = [(alight[0], 0.0, alight[1], ("alight", key))]
        if mode == "street":
            ends = [(alight[0] + c, a.metres, alight[1] + u, ("exit", key, a))
                    for a, c, u in planner._access_options(key[0])]
        for lab in settled.get((key, True), ()):
            steps = unwind(lab)
            visited = [s[1].to_key for s in steps if s[0] == "ride"]
            if len(visited) != len(set(visited)):
                continue
            for c, m, u, step in ends:
                routes.append(Route(origin_group, dest_group, p.name, mode, lab.cost + c, lab.walk + m,
                                    lab.transfers, lab.unverified + u, steps + [step]))
    routes.sort(key=lambda r: (round(r.cost, 6), r.unverified, r.transfers))
    out, seen = [], set()
    for r in routes:
        sig = r.macro_signature()
        if sig in seen:
            continue
        seen.add(sig)
        out.append(r)
        if len(out) == k:
            break
    return out


def route_violations(net: Network, route: Route, profile: Profile, mode: str = "platform") -> list:
    """Every constraint of `profile` that `route` breaks: (where, element, reason)."""
    out = []
    target = Planner(net, profile, mode)
    p = profile

    def gap(key, what):
        pl = net.platforms[key]
        for r in gap_violations(pl.boarding_gap_cm, pl.gap_provenance, p, what):
            out.append((f"{pl.name} {pl.line}", "train-platform gap", r))

    for s in route.steps:
        kind = s[0]
        if kind in ("board", "entry"):
            gap(s[1], "train-platform step when boarding")
            if kind == "entry":
                for r in edge_violations(s[2], p):
                    out.append((f"street entrance {net.platforms[s[1]].name} {net.platforms[s[1]].line}",
                                s[2].source_ref, r))
        elif kind in ("alight", "exit"):
            gap(s[1], "train-platform step when alighting")
            if kind == "exit":
                for r in edge_violations(s[2], p):
                    out.append((f"street exit {net.platforms[s[1]].name} {net.platforms[s[1]].line}",
                                s[2].source_ref, r))
        elif kind == "transfer":
            _, a, b, g, l1 = s
            gap(a, "train-platform step when alighting")
            gap(b, "train-platform step when boarding")
            where = f"transfer {g.transfer_id} ({net.platforms[a].line} -> {net.platforms[b].line} at {g.station})"
            for e in l1.edges:
                for r in edge_violations(e.attrs, p):
                    out.append((where, e.attrs.source_ref, r))
            if p.max_walk_per_transfer_m is not None and l1.metres > p.max_walk_per_transfer_m + EPS:
                out.append((where, "transfer walk",
                            f"{l1.metres:g} m > limit {p.max_walk_per_transfer_m:g} m per transfer"))
            alt = target.l1(g)
            if alt and any(r for e in l1.edges for r in edge_violations(e.attrs, p)):
                out.append((where, "note", "an allowed path through this transfer exists: "
                            + ", ".join(x.split('#')[1] for x in alt[0].refs)))
    if p.max_walk_total_m is not None and route.walk > p.max_walk_total_m + EPS:
        out.append(("whole route", "total walk", f"{route.walk:g} m > limit {p.max_walk_total_m:g} m"))
    if route.transfers > p.max_transfers:
        out.append(("whole route", "transfers", f"{route.transfers} > limit {p.max_transfers}"))
    return out
