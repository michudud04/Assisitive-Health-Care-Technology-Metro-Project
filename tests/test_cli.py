"""CLI and route explanations."""
import json

import pytest

from metro_router.cli import StationNameError, main, match_station
from metro_router.explain import describe_route
from metro_router.profiles import load_profiles
from metro_router.search import Planner


def test_station_matching(network):
    n = network.group_names
    assert n[match_station(network, "zona universitaria")] == "Zona Universitària"
    assert n[match_station(network, "SANTS ESTACIO")] == "Sants Estació"
    assert n[match_station(network, "placa de sants")] == "Plaça de Sants"
    assert n[match_station(network, "Paral.lel".replace(".", "·"))] == "Paral·lel"
    with pytest.raises(StationNameError, match="Plaça de Sants; Sants Estació"):
        match_station(network, "Sants")
    with pytest.raises(StationNameError, match="Fondo"):
        match_station(network, "Fundo")


def test_route_text(capsys):
    assert main(["route", "--from", "Zona Universitària", "--to", "Hospital Clínic",
                 "--profile", "walker_or_rollator"]) == 0
    out = capsys.readouterr().out
    assert "Change at Collblanc" in out and "lifts 2 (status not checked)" in out
    assert "Assumptions and placeholders" in out
    from metro_router.network import GTFS_PATH
    if GTFS_PATH.exists():          # timetable ride times: no speed assumption, no "(estimated)"
        assert "network.ride_speed_mps" not in out and "(estimated)" not in out
    else:
        assert "network.ride_speed_mps" in out


def test_route_json_and_no_route(capsys):
    assert main(["route", "--from", "Placa de Sants", "--to", "Hospital Clinic", "--profile",
                 "walker_or_rollator", "--json"]) == 1
    d = json.loads(capsys.readouterr().out)
    assert d["feasible"] is False and len(d["cheapest_no_limitation_routes"]) == 3
    for alt in d["cheapest_no_limitation_routes"]:
        assert alt["breaks"] and all({"where", "element", "reason"} <= set(b) for b in alt["breaks"])


def test_street_mode(capsys):
    assert main(["route", "--from", "Catalunya", "--to", "Diagonal", "--profile", "no_limitation",
                 "--mode", "street", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["legs"][0]["type"] == "entry" and d["legs"][-1]["type"] == "exit"
    assert any(a["id"] == "network.entry_exit_assumed_m" for a in d["assumptions"])


def test_disable_lift_reroutes(capsys):
    args = ["route", "--from", "Zona Universitària", "--to", "Hospital Clínic", "--profile",
            "walker_or_rollator", "--json"]
    assert main(args) == 0
    before = json.loads(capsys.readouterr().out)
    main(args + ["--disable", "collblanc_L9_L5#6.3"])
    after = json.loads(capsys.readouterr().out)
    used = lambda d: [e["ref"] for l in d.get("legs", []) if l["type"] == "transfer" for e in l["elements"]]
    assert "collblanc_L9_L5#6.3" in used(before)
    assert after["feasible"] is True and "collblanc_L9_L5#6.3" not in used(after)
    assert "sants_estacio_L3_L5#2.1" in used(after)      # rerouted through Sants Estació


def test_explanation_lists_every_warning_and_assumption(network):
    profiles = load_profiles()
    for name in profiles.profiles:
        planner = Planner(network, profiles[name])
        for o in network.groups[::9]:
            for d, r in planner.routes_from(o).items():
                if r is None:
                    continue
                desc = describe_route(network, r, profiles, network.policy)
                listed = {a["id"] for a in desc["assumptions"]}
                text = "\n".join(desc["warnings"])
                for s in r.steps:
                    if s[0] == "transfer":
                        for e in s[4].edges:
                            assert set(e.attrs.assumptions) <= listed
                            if e.attrs.provenance != "measured":
                                assert e.attrs.warnings and e.attrs.source_ref in text
                    if s[0] == "ride":
                        assert set(s[1].assumptions) <= listed
                assert all(a["tag"] in ("PLACEHOLDER", "ASSUMPTION") for a in desc["assumptions"])


def test_transfer_command(capsys):
    assert main(["transfer", "--station", "Collblanc", "--from-line", "L9S", "--to-line", "L5",
                 "--profile", "no_limitation"]) == 0
    out = capsys.readouterr().out
    assert "towards Vall d'Hebron" in out and "towards Cornellà Centre" in out
