"""Route explanations: structured description (JSON) and text rendering."""
from __future__ import annotations

from .network import Network
from .profiles import ProfileSet
from .search import Route, k_cheapest_routes, route_violations


# ------------------------------------------------------------------ helpers

def _terminus(net: Network, line: str, direction: str) -> str:
    seq = [s for s in net.stations.values() if s.line == line]
    seq.sort(key=lambda s: s.order)
    return (seq[-1] if direction == "+" else seq[0]).name


def _platform_desc(net: Network, key) -> dict:
    pl = net.platforms[key]
    return {"station": pl.name, "line": pl.line, "station_code": pl.station_code,
            "towards": _terminus(net, pl.line, pl.direction)}


def _gap_desc(net: Network, key) -> dict:
    pl = net.platforms[key]
    return {"gap_cm": pl.boarding_gap_cm, "provenance": pl.gap_provenance,
            "warnings": list(pl.warnings), "assumptions": list(pl.gap_assumptions)}


def _element(a) -> dict:
    return {"ref": a.source_ref, "mode": a.mode, "metres": round(a.metres, 1), "steps": a.steps,
            "walker": a.walker_vertical, "escalator_running": a.escalator_running,
            "barriers": list(a.barriers), "outdoor": a.outdoor, "provenance": a.provenance,
            "warnings": list(a.warnings)}


def _steps_summary(attrs_list) -> dict:
    up = down = 0
    unknown = []
    for a in attrs_list:
        if a.mode != "stairs":
            continue
        if a.steps is None or a.walker_vertical == "unknown":
            unknown.append(a.source_ref)
        elif a.walker_vertical == "up":
            up += a.steps
        else:
            down += a.steps
    return {"steps_up": up, "steps_down": down, "unknown_flights": unknown}


# ------------------------------------------------------------------ description

def describe_route(net: Network, route: Route, profiles: ProfileSet, policy: str) -> dict:
    legs, assumption_ids = [], []
    warnings = []
    elements_all = []
    ride_buf = []

    def flush_rides():
        if not ride_buf:
            return
        first, last = ride_buf[0], ride_buf[-1]
        line, d = first.line, first.from_key[1]
        stations = [net.stations[first.from_key[0]].name] + [net.stations[r.to_key[0]].name for r in ride_buf]
        secs = sum(r.seconds for r in ride_buf)
        legs.append({"type": "ride", "line": line, "towards": _terminus(net, line, d),
                     "from": stations[0], "to": stations[-1], "stops": len(ride_buf),
                     "stations": stations, "minutes": round(secs / 60, 1),
                     "time_source": "gtfs" if all(r.source == "gtfs" for r in ride_buf) else "estimate"})
        for r in ride_buf:
            assumption_ids.extend(r.assumptions)
        ride_buf.clear()

    def gap_leg(kind, key):
        pl = net.platforms[key]
        g = _gap_desc(net, key)
        assumption_ids.extend(pl.gap_assumptions)
        if pl.gap_provenance != "measured" or (pl.boarding_gap_cm or 0) > 0 or pl.boarding_gap_cm is None:
            for w in pl.warnings:
                warnings.append(f"{pl.name} {pl.line} ({kind}): {w}")
        return g

    for s in route.steps:
        kind = s[0]
        if kind == "ride":
            ride_buf.append(s[1])
            continue
        flush_rides()
        if kind in ("board", "entry"):
            key = s[1]
            leg = {"type": "board", **_platform_desc(net, key), "gap": gap_leg("boarding", key)}
            if kind == "entry":
                a = s[2]
                elements_all.append(a)
                assumption_ids.extend(a.assumptions)
                legs.append({"type": "entry", "station": net.platforms[key].name,
                             "line": net.platforms[key].line, "element": _element(a),
                             **_steps_summary([a])})
                for w in a.warnings:
                    warnings.append(f"street entrance {net.platforms[key].name} {net.platforms[key].line}: {w}")
            legs.append(leg)
        elif kind in ("alight", "exit"):
            key = s[1]
            legs.append({"type": "alight", **_platform_desc(net, key), "gap": gap_leg("alighting", key)})
            if kind == "exit":
                a = s[2]
                elements_all.append(a)
                assumption_ids.extend(a.assumptions)
                legs.append({"type": "exit", "station": net.platforms[key].name,
                             "line": net.platforms[key].line, "element": _element(a),
                             **_steps_summary([a])})
                for w in a.warnings:
                    warnings.append(f"street exit {net.platforms[key].name} {net.platforms[key].line}: {w}")
        elif kind == "transfer":
            _, a_key, b_key, g, l1 = s
            attrs = [e.attrs for e in l1.edges]
            elements_all.extend(attrs)
            for a in attrs:
                assumption_ids.extend(a.assumptions)
            esc = [{"ref": a.source_ref, "running": a.escalator_running} for a in attrs if a.mode == "escalator"]
            lifts = [a.source_ref for a in attrs if a.mode == "elevator"]
            leg = {
                "type": "transfer", "station": g.station, "transfer_id": g.transfer_id,
                "from": _platform_desc(net, a_key), "to": _platform_desc(net, b_key),
                "provenance": g.provenance, "variant": g.variant,
                **_steps_summary(attrs),
                "metres": round(l1.metres, 1),
                "lifts": lifts, "escalators": esc,
                "barriers": sorted({b for a in attrs for b in a.barriers}),
                "outdoor_m": round(sum(a.metres for a in attrs if a.outdoor), 1),
                "alight_gap": gap_leg("alighting", a_key), "board_gap": gap_leg("boarding", b_key),
                "elements": [_element(a) for a in attrs],
                "warnings": sorted({w for a in attrs for w in a.warnings}),
            }
            legs.append(leg)
            for a in attrs:
                if a.provenance != "measured" or a.warnings:
                    for w in a.warnings:
                        warnings.append(f"{a.source_ref}: {w}")
    flush_rides()

    used_unknown_steps = any(a.mode == "stairs" and a.steps is None for a in elements_all)
    if used_unknown_steps:
        assumption_ids.append("network.unknown_flight_steps_cost")
    totals = {
        "walk_m": round(route.walk, 1),
        **_steps_summary(elements_all),
        "lifts": sum(1 for a in elements_all if a.mode == "elevator"),
        "escalators": sum(a.escalator_count for a in elements_all if a.mode == "escalator"),
        "transfers": route.transfers,
        "ride_minutes": round(sum(l["minutes"] for l in legs if l["type"] == "ride"), 1),
        "unverified_elements": route.unverified,
        "cost": round(route.cost, 1),
    }
    totals["high_steps"] = [
        {"station": l["station"], "line": l["line"], "gap_cm": l["gap"]["gap_cm"]}
        for l in legs if l["type"] in ("board", "alight") and l["gap"]["gap_cm"] != 0]
    totals["high_steps"] += [
        {"station": l[f"{side}"]["station"], "line": l[f"{side}"]["line"], "gap_cm": l[f"{gap}"]["gap_cm"]}
        for l in legs if l["type"] == "transfer"
        for side, gap in (("from", "alight_gap"), ("to", "board_gap")) if l[gap]["gap_cm"] != 0]

    assumptions = []
    for aid in dict.fromkeys(assumption_ids):
        p = net.cfg.params.get(aid)
        if p is not None:
            assumptions.append({"id": aid, "value": p["value"], "tag": p["tag"],
                                "note": str(p.get("note", "")).strip()})
    bases = sorted({a.vertical_basis for a in elements_all
                    if a.mode in ("stairs", "escalator", "elevator", "ramp")
                    and a.vertical_basis not in ("recorded", "unknown")})
    if bases:
        assumptions.append({"id": "data/level_change_annotations.yaml", "value": ", ".join(bases),
                            "tag": "ASSUMPTION",
                            "note": "walker up/down at level changes decided by the team, not recorded on site"})
    for aid, value, tag, note in profiles.assumptions(route.profile):
        assumptions.append({"id": aid, "value": value, "tag": tag, "note": note})

    return {
        "feasible": True,
        "from": net.group_names[route.origin_group], "to": net.group_names[route.dest_group],
        "profile": route.profile, "mode": route.mode, "policy": policy,
        "legs": legs, "totals": totals,
        "warnings": list(dict.fromkeys(warnings)),
        "assumptions": assumptions,
    }


def describe_no_route(net: Network, origin: int, dest: int, profiles: ProfileSet, profile: str,
                      mode: str, policy: str, k: int = 3) -> dict:
    alts = k_cheapest_routes(net, profiles["no_limitation"], origin, dest, mode, k)
    out = []
    for r in alts:
        d = describe_route(net, r, profiles, policy)
        out.append({"route": _one_line(d), "cost_no_limitation": round(r.cost, 1),
                    "breaks": [{"where": w, "element": e, "reason": why}
                               for w, e, why in route_violations(net, r, profiles[profile], mode)]})
    return {"feasible": False, "from": net.group_names[origin], "to": net.group_names[dest],
            "profile": profile, "mode": mode, "policy": policy, "cheapest_no_limitation_routes": out}


def _one_line(d: dict) -> str:
    parts = []
    for l in d["legs"]:
        if l["type"] == "ride":
            parts.append(f"{l['line']} {l['from']}→{l['to']}")
        elif l["type"] == "transfer":
            parts.append(f"change at {l['station']}")
    return ", ".join(parts)


# ------------------------------------------------------------------ text

def _gap_text(g: dict) -> str:
    if g["gap_cm"] is None:
        return "train-platform step of unknown height"
    if g["gap_cm"] > 0:
        return f"train-platform step ≈{g['gap_cm']:g} cm"
    return "no train-platform step expected"


def _steps_text(x: dict) -> str:
    s = f"steps up {x['steps_up']} · steps down {x['steps_down']}"
    if x["unknown_flights"]:
        s += f" · {len(x['unknown_flights'])} flight(s) of unknown size/direction"
    return s


def format_text(d: dict) -> str:
    head = f"{d['from']} → {d['to']}   profile: {d['profile']}   mode: {d['mode']}   policy: {d['policy']}"
    if not d["feasible"]:
        out = [head, "", f"NO FEASIBLE ROUTE for profile {d['profile']}.", ""]
        alts = d["cheapest_no_limitation_routes"]
        if not alts:
            out.append("No route exists even without limitations.")
            return "\n".join(out)
        out.append(f"The {len(alts)} cheapest routes without limitations, and what each breaks:")
        for i, a in enumerate(alts, 1):
            out.append(f"  {i}. {a['route']}  (cost {a['cost_no_limitation']})")
            for b in a["breaks"]:
                out.append(f"       - {b['where']} [{b['element']}]: {b['reason']}")
        return "\n".join(out)

    out = [head, ""]
    n = 0
    for l in d["legs"]:
        n += 1
        t = l["type"]
        if t == "entry":
            e = l["element"]
            what = "lift" if e["mode"] == "elevator" else ("stairs of unknown size" if e["steps"] is None else e["mode"])
            out.append(f"{n:2d}. Enter {l['station']} ({l['line']}) from the street by {what}, {e['metres']:g} m  [{e['provenance']}]")
        elif t == "board":
            out.append(f"{n:2d}. Board {l['line']} at {l['station']} towards {l['towards']}"
                       f"  ({_gap_text(l['gap'])}, {l['gap']['provenance']})")
        elif t == "ride":
            out.append(f"{n:2d}. Ride {l['line']} towards {l['towards']}: {l['from']} → {l['to']}, "
                       f"{l['stops']} stop{'s' if l['stops'] != 1 else ''}, {l['minutes']:g} min"
                       + ("" if l["time_source"] == "gtfs" else " (estimated)"))
        elif t == "alight":
            out.append(f"{n:2d}. Alight at {l['station']} ({l['line']})"
                       f"  ({_gap_text(l['gap'])}, {l['gap']['provenance']})")
        elif t == "exit":
            e = l["element"]
            what = "lift" if e["mode"] == "elevator" else ("stairs of unknown size" if e["steps"] is None else e["mode"])
            out.append(f"{n:2d}. Exit {l['station']} ({l['line']}) to the street by {what}, {e['metres']:g} m  [{e['provenance']}]")
        elif t == "transfer":
            out.append(f"{n:2d}. Change at {l['station']}: {l['from']['line']} → {l['to']['line']} "
                       f"(towards {l['to']['towards']})  [{l['provenance']}]")
            out.append(f"      alight: {_gap_text(l['alight_gap'])} ({l['alight_gap']['provenance']}); "
                       f"board: {_gap_text(l['board_gap'])} ({l['board_gap']['provenance']})")
            lifts = f"{len(l['lifts'])} (status not checked)" if l["lifts"] else "0"
            esc = ", ".join(f"{e['ref'].split('#')[1]} runs {e['running']}" for e in l["escalators"]) or "0"
            out.append(f"      {_steps_text(l)} · walk {l['metres']:g} m · lifts {lifts} · escalators {esc}")
            out.append(f"      barriers: {', '.join(l['barriers']) or 'none'} · outdoor {l['outdoor_m']:g} m")
            path = []
            for e in l["elements"]:
                ref = e["ref"].split("#")[1]
                bit = f"{ref} {e['mode']}"
                if e["mode"] == "stairs":
                    bit += f" {e['steps'] if e['steps'] is not None else '?'} steps {e['walker']}"
                if e["metres"]:
                    bit += f" {e['metres']:g} m"
                path.append(bit)
            out.append(f"      path: {' → '.join(path)}")
    t = d["totals"]
    out += ["", "Totals: " + " · ".join([
        f"walk {t['walk_m']:g} m", _steps_text(t), f"lifts {t['lifts']}", f"escalators {t['escalators']}",
        f"transfers {t['transfers']}", f"ride {t['ride_minutes']:g} min",
        f"unverified elements {t['unverified_elements']}", f"cost {t['cost']:g}"])]
    if t["high_steps"]:
        out.append("Train-platform steps: " + "; ".join(
            f"{h['station']} {h['line']} " + ("unknown height" if h["gap_cm"] is None else f"≈{h['gap_cm']:g} cm")
            for h in t["high_steps"]))
    if d["warnings"]:
        out += ["", "Warnings (elements not measured, interpretations, lifts):"]
        out += [f"  - {w}" for w in d["warnings"]]
    out += ["", "Assumptions and placeholders this route relies on:"]
    profile_bits, profile_tags = [], set()
    for a in d["assumptions"]:
        if a["id"].startswith("profile."):
            profile_bits.append(f"{a['id'].split('.')[-1]}={a['value']}")
            profile_tags.add(a["tag"])
            continue
        out.append(f"  {a['tag']:<11s} {a['id']} = {a['value']}" + (f"  ({a['note']})" if a["note"] else ""))
    if profile_bits:
        tag = "PLACEHOLDER" if "PLACEHOLDER" in profile_tags else "ASSUMPTION"
        out.append(f"  {tag:<11s} profile {d['profile']}: " + ", ".join(profile_bits)
                   + "  (reasons in config/profiles.yaml)")
    return "\n".join(out)


def route_summary(net: Network, route: Route) -> str:
    """One line: rides and transfers with the internal path taken."""
    parts, ride = [], []

    def flush():
        if ride:
            a, b = ride[0], ride[-1]
            parts.append(f"{a.line} {net.stations[a.from_key[0]].name}→{net.stations[b.to_key[0]].name}")
            ride.clear()
    for s in route.steps:
        if s[0] == "ride":
            if ride and (ride[-1].line != s[1].line or ride[-1].to_key != s[1].from_key):
                flush()
            ride.append(s[1])
            continue
        flush()
        if s[0] == "transfer":
            refs = ",".join(r.split("#")[1] for r in s[4].refs)
            parts.append(f"change at {s[3].station} ({refs})")
        elif s[0] in ("entry", "exit"):
            parts.append(f"{s[0]} by {s[2].mode}")
    flush()
    return " ; ".join(parts)
