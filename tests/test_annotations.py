"""Walker directions (team decision) and toggle defaults are consistent with the collected data."""
from metro_router.load import load_transfers_json
from metro_router.transfers import (DIRECTION_BASES, TOGGLE_CHOICES, PARSING_CHOICES,
                                    load_annotations, load_measured)


def _level_change_positions(t):
    """order -> (is_first, is_last) among level changes on the main path; an alternative
    branch takes the position of the segments it replaces."""
    segs = sorted(t["segments"], key=lambda s: s["order"])
    main = [s["order"] for s in segs if s["type"] == "level_change" and not s.get("alternative_to")]
    pos = {o: (o == main[0], o == main[-1]) for o in main}
    for s in segs:
        alt = s.get("alternative_to")
        if s["type"] == "level_change" and alt:
            replaced = [o for o in alt if o in pos]
            pos[s["order"]] = (any(pos[o][0] for o in replaced), any(pos[o][1] for o in replaced))
    return pos


def test_every_level_change_has_a_decided_direction():
    data = load_transfers_json()
    ann = load_annotations()
    for t in data["transfers"]:
        for s in t["segments"]:
            if s["type"] != "level_change":
                continue
            e = ann[(t["id"], s["order"])]
            if e["walker_vertical"] == "unknown":      # only where team sources conflict
                assert "CONFLICT" in e["inferred_from"], (t["id"], s["order"])
            else:
                assert e["walker_vertical"] in ("up", "down"), (t["id"], s["order"])
            assert e["basis"] in DIRECTION_BASES
            assert e["confirmed"] is True


def test_platform_rule_applied():
    """Steps connected to a platform have their lower side at the platform."""
    data = load_transfers_json()
    ann = load_annotations()
    for t in data["transfers"]:
        for order, (first, last) in _level_change_positions(t).items():
            e = ann[(t["id"], order)]
            if e["basis"] != "platform_rule":
                continue
            if first and not last:
                assert e["walker_vertical"] == "up", (t["id"], order)
            elif last and not first:
                assert e["walker_vertical"] == "down", (t["id"], order)
            else:
                assert first or last, f"{t['id']} #{order}: platform_rule on a middle segment"


def test_directions_reach_the_planner(measured):
    for _t, _c, g in measured.values():
        for e in g.edges:
            a = e.attrs
            if a.mode in ("stairs", "escalator", "elevator", "ramp") and a.annotated_vertical != "unknown":
                assert a.walker_vertical in ("up", "down")
                if a.vertical_basis != "recorded":
                    assert any(w.startswith(f"walker goes {a.walker_vertical} here") for w in a.warnings)


def test_toggle_defaults_match_the_data(cfg):
    """Every interpretation default is the reading written in the JSON / its notes."""
    tr = {t["id"]: t for t in load_transfers_json()["transfers"]}
    seg = lambda tid, o: next(s for s in tr[tid]["segments"] if s["order"] == o)
    assert cfg.get("interp.collblanc.seg5_replaces") == seg("collblanc_L9_L5", 5)["alternative_to"]
    assert cfg.get("interp.espanya.seg6_replaces") == seg("espanya_L1_L3", 6)["alternative_to"]
    assert cfg.get("interp.sants_estacio.seg2_replaces") == seg("sants_estacio_L3_L5", 2)["alternative_to"]
    assert cfg.get("interp.collblanc.seg6_on_route") is True          # segment 6 is in the table
    assert [o["mode"] for o in seg("placa_de_sants_L5_L1", 9)["options"]] == ["stairs"]
    assert [o["mode"] for o in seg("placa_de_sants_L5_L1", 11)["options"]] == ["stairs"]
    assert cfg.get("interp.placa_de_sants.seg9_seg11_alternatives") == "none"
    assert "down" in tr["placa_de_sants_L5_L1"]["open_questions"][0]
    assert cfg.get("interp.placa_de_sants.seg8_walker_vertical") == \
        load_annotations()[("placa_de_sants_L5_L1", 8)]["walker_vertical"] == "down"
    for tid in ("placa_de_sants_L5_L1", "espanya_L1_L3"):
        assert tr[tid]["platform"]["line"] is None          # not recorded which platform
    assert cfg.get("interp.placa_de_sants.gap_platform") == "both"
    assert cfg.get("interp.espanya.gap_platform") == "L1"   # team decision, matches the TMB flags
    elevator = [o for o in seg("espanya_L1_L3", 2)["options"] if o["mode"] == "elevator"][0]
    assert "isn't needed" in elevator["notes"] and "distance_m" not in elevator
    assert cfg.get("interp.espanya.seg2_elevator_on_route") is False
    assert seg("sants_estacio_L3_L5", 5)["type"] == "arrival" and not seg("sants_estacio_L3_L5", 5)["options"]
    assert cfg.get("interp.sants_estacio.seg5_lift_on_route") is False
    caveats = " ".join(load_transfers_json()["metadata"]["caveats"])
    assert "distance_m.max" in caveats and cfg.get("interp.parsing.distance_choice") == "max"
    assert "treat them as steps" in caveats and cfg.get("interp.parsing.extra_steps_as_steps") is True
    for k, vs in {**TOGGLE_CHOICES, **PARSING_CHOICES}.items():
        assert cfg.get(k) == vs[0], k


def test_unrecorded_distance_rule(cfg):
    from metro_router.load import Config
    measured = load_measured(Config({k: v for k, v in cfg.params.items() if not k.startswith("est.")}))
    cfg = Config({k: v for k, v in cfg.params.items() if not k.startswith("est.")})
    flagged = {e.attrs.source_ref for _t, _c, g in measured.values() for e in g.edges
               if "interp.parsing.unrecorded_distance_m" in e.attrs.assumptions}
    assert flagged == {"zona_universitaria_L3_L9#1.2", "zona_universitaria_L3_L9#1.3",
                       "zona_universitaria_L3_L9#1.4", "espanya_L1_L3#3"}
    m5 = load_measured(cfg.with_overrides({"interp.parsing.unrecorded_distance_m": 5}))
    for tid, (_t, _c, g) in m5.items():
        base = {e.attrs.source_ref: e.attrs.metres for e in measured[tid][2].edges}
        for e in g.edges:
            delta = e.attrs.metres - base[e.attrs.source_ref]
            assert delta == (5 if e.attrs.source_ref in flagged else 0)


def test_estimated_values_are_labelled(cfg, measured):
    from metro_router.load import Config
    c = Config(dict(cfg.params))
    c.set_runtime("est.distances.zona_universitaria_L3_L9#1.4", 25, "ASSUMPTION", "test")
    c.set_runtime("est.distances.espanya_L1_L3#3", 40, "ASSUMPTION", "test")
    c.set_runtime("est.escalator_running.collblanc_L9_L5#2.1", "up", "ASSUMPTION", "test")
    m = load_measured(c)
    for tid, (_t, _c, g) in m.items():
        base = {e.attrs.source_ref: e.attrs for e in measured[tid][2].edges}
        for e in g.edges:
            a, b = e.attrs, base[e.attrs.source_ref]
            ref = a.source_ref
            if ref == "zona_universitaria_L3_L9#1.4":
                assert a.metres == 25 and any("estimated" in w for w in a.warnings)
                assert "est.distances.zona_universitaria_L3_L9#1.4" in a.assumptions
            elif ref == "espanya_L1_L3#3":
                assert a.metres == 40
            elif ref == "collblanc_L9_L5#2.1":
                assert a.escalator_running == "up" and a.escalator_usable   # walker goes up there
            else:
                assert a == b, ref


def test_estimated_basis_is_allowed():
    from metro_router.transfers import BASIS_LABEL, DIRECTION_BASES
    assert "estimated" in DIRECTION_BASES and "estimated" in BASIS_LABEL
