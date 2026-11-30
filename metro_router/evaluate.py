"""Evaluation (Phase 5). This file starts with the brute-force oracle used by the tests."""
from __future__ import annotations

from collections import defaultdict

from .network import Network
from .profiles import (EPS, Profile, counts_as_unverified_element, edge_cost, edge_violations,
                       gap_cost, gap_violations)
from .transfers import all_paths


# ------------------------------------------------------------------ oracle

class Oracle:
    """Brute force: enumerate every simple path (no platform node repeated) with at most
    max_transfers transfers on the expanded graph (every internal path of every transfer),
    and keep the cheapest feasible one per destination. Shares only the per-element cost and
    feasibility rules with the planner, none of its search logic."""

    def __init__(self, net: Network, profile: Profile, mode: str = "platform"):
        self.net, self.p, self.mode = net, profile, mode
        self._paths = {}

    def _internal_paths(self, g) -> list:
        """All feasible internal paths of g as (cost, metres, unverified); exact duplicates merged."""
        if id(g) not in self._paths:
            p = self.p
            seen = set()
            for path in all_paths(g):
                if any(edge_violations(e.attrs, p) for e in path):
                    continue
                m = sum(e.attrs.metres for e in path)
                if p.max_walk_per_transfer_m is not None and m > p.max_walk_per_transfer_m + EPS:
                    continue
                c = sum(edge_cost(e.attrs, p, self.net.unknown_flight_steps) for e in path)
                u = sum(int(counts_as_unverified_element(e.attrs)) for e in path)
                seen.add((round(c, 9), round(m, 9), u))
            self._paths[id(g)] = (g, sorted(seen))
        return self._paths[id(g)][1]

    def _gap(self, key):
        pl = self.net.platforms[key]
        if gap_violations(pl.boarding_gap_cm, pl.gap_provenance, self.p, "gap"):
            return None
        return gap_cost(pl.boarding_gap_cm, pl.gap_provenance, self.p)

    def _access(self, code):
        out = []
        for a in self.net.access.get(code, ()):
            if not edge_violations(a, self.p):
                out.append((edge_cost(a, self.p, self.net.unknown_flight_steps), a.metres,
                            int(counts_as_unverified_element(a))))
        return out

    def best_from(self, origin_group: int) -> dict:
        """dest_group -> (cost, unverified, transfers) of the cheapest feasible route."""
        net, p = self.net, self.p
        best = {}

        def walk_ok(w):
            return p.max_walk_total_m is None or w <= p.max_walk_total_m + EPS

        def record(key, cost, walk, transfers, unv):
            group = net.platforms[key].group_code
            if group == origin_group:
                return
            alight = self._gap(key)
            if alight is None:
                return
            ends = [(alight[0], 0.0, alight[1])]
            if self.mode == "street":
                ends = [(alight[0] + c, m, alight[1] + u) for c, m, u in self._access(key[0])]
            for c, m, u in ends:
                if not walk_ok(walk + m):
                    continue
                cand = (round(cost + c, 6), unv + u, transfers)
                if group not in best or cand < best[group]:
                    best[group] = cand

        def dfs(key, onboard, cost, walk, transfers, unv, visited):
            if onboard:
                record(key, cost, walk, transfers, unv)
            for r in net.ride_out.get(key, ()):
                if r.to_key in visited:
                    continue
                visited.add(r.to_key)
                dfs(r.to_key, True, cost + p.w_ride_second * r.seconds, walk, transfers, unv, visited)
                visited.discard(r.to_key)
            if not onboard or transfers >= p.max_transfers:
                return
            alight = self._gap(key)
            if alight is None:
                return
            for to_key, g in net.transfer_out.get(key, ()):
                if to_key in visited:
                    continue
                board = self._gap(to_key)
                if board is None:
                    continue
                for c, m, u in self._internal_paths(g):
                    if not walk_ok(walk + m):
                        continue
                    visited.add(to_key)
                    dfs(to_key, False, cost + c + p.w_transfer + alight[0] + board[0], walk + m,
                        transfers + 1, unv + u + alight[1] + board[1], visited)
                    visited.discard(to_key)

        for key in net.group_platforms(origin_group):
            if not net.departing(key):
                continue
            board = self._gap(key)
            if board is None:
                continue
            starts = [(board[0], 0.0, board[1])]
            if self.mode == "street":
                starts = [(board[0] + c, m, board[1] + u) for c, m, u in self._access(key[0])]
            for c, m, u in starts:
                if walk_ok(m):
                    dfs(key, False, c, m, 0, u, {key})
        return best
