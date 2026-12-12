"""Evaluation pieces: coverage sanity, TMB agreement, R2 template/agreement, baseline,
leave-one-out, sensitivity (reduced toggle set), predictions and scoring."""
import csv
import json

import metro_router.evaluate as ev
from metro_router.load import Config
from metro_router.network import build_network
from metro_router.profiles import load_profiles
from metro_router.transfers import TOGGLE_CHOICES


def test_tmb_agreement(network):
    rows = ev.tmb_agreement(network)
    # Collblanc agrees since the lifts to the L5 platforms were added (correction 2026-12-12)
    assert [r["transfer"] for r in rows if not r["agree"]] == []
    assert len(rows) == 5


def test_coverage_sanity_check():
    cfg = Config.load()
    for policy, expected in (("conservative", 0.47), ("tmb_trust", 0.90)):
        net = build_network(cfg, policy=policy, street_access="tmb_flags")
        share = len(ev.feasible_pairs(net, ev.SANITY, "street")) / 8930
        assert abs(share - expected) < 0.015, (policy, share)
        both = build_network(cfg.with_overrides({"interp.espanya.gap_platform": "both"}), policy=policy,
                             street_access="tmb_flags")
        assert len(ev.feasible_pairs(both, ev.SANITY, "street")) < share * 8930   # 'both' is stricter


def test_hand_template_and_agreement(tmp_path, network):
    profiles = load_profiles()
    tpl = tmp_path / "template.csv"
    ev.write_hand_template(network, profiles, tpl)
    rows = list(csv.DictReader(open(tpl, encoding="utf-8")))
    assert len(rows) == 12 * 3
    assert set(rows[0]) == {"from", "to", "profile", "expected_route", "steps_up", "steps_down", "metres", "chooser"}
    answers = ev.r2_answers(network, profiles)
    filled = tmp_path / "filled.csv"
    with open(filled, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            a = answers[(r["from"], r["to"], r["profile"])]
            r.update(expected_route=a["route"], chooser="test")
            if a["feasible"]:
                r.update(steps_up=a["steps_up"], steps_down=a["steps_down"], metres=a["metres"])
            w.writerow(r)
    res = ev.hand_route_agreement(network, profiles, filled)
    assert res["n"] == 36 and res["same_route"] == 36


def test_baseline_ignores_accessibility():
    res = ev.baseline_eval(Config.load(), load_profiles())
    assert res["conservative"]["no_limitation"]["infeasible"] == 0
    assert res["conservative"]["walker_or_rollator"]["share"] > 0.3


def test_leave_one_out(network):
    rows = ev.leave_one_out(network)
    assert {r["transfer"] for r in rows} == set(network.ratio_rows)
    assert all(r["n_others"] == 4 for r in rows if r["walk"] == "shortest")


def test_toggle_combinations_cover_every_value():
    combos = ev.toggle_combinations()
    n = 1
    for v in TOGGLE_CHOICES.values():
        n *= len(v)
    assert len(combos) == n
    for k, vs in TOGGLE_CHOICES.items():
        assert {json.dumps(c[k]) for c in combos} == {json.dumps(v) for v in vs}


def test_sensitivity_reduced(monkeypatch):
    small = {k: TOGGLE_CHOICES[k] for k in ("interp.collblanc.seg6_on_route", "interp.espanya.gap_platform")}
    monkeypatch.setattr(ev, "TOGGLE_CHOICES", small)
    res = ev.sensitivity(Config.load(), load_profiles())
    assert res["n_combinations"] == 6
    changes = [r for r in res["r2_changes"] if r["profile"] == "walker_or_rollator"
               and r["from"] == "Collblanc L9S" and r["policy"] == "conservative"]
    assert changes and "NO ROUTE" not in changes[0]["default"] and "seg6_on_route=False" in changes[0]["example_toggles"]
    cov = [r for r in res["coverage"] if r["profile"] == "walker_or_rollator"]
    assert all(r["min_share"] <= r["default_share"] <= r["max_share"] for r in cov)


def test_prediction_and_score(tmp_path, network):
    pred = ev.predict_transfer(network, 126, 326, seed=1, n_mc=300)      # Catalunya L1 -> L3
    assert pred["git_hash"] and pred["created_utc"].endswith("Z")
    p = pred["prediction"]
    assert p["shortest_walk_m"]["low"] <= p["shortest_walk_m"]["point"] <= p["shortest_walk_m"]["high"]
    assert 0 <= p["step_free_route_probability"] <= 1
    path = ev.write_prediction(pred, tmp_path)
    assert path.exists()
    # score a prediction for Espanya L1 -> L3 against the real walk-through of that transfer
    pred_e = ev.predict_transfer(network, 122, 321, seed=1, n_mc=300)
    pe = ev.write_prediction(pred_e, tmp_path)
    s = ev.score_prediction(pe, ev.DATA / "barcelona_metro_transfers.json", "espanya_L1_L3")
    assert s["actual_shortest_m"] == 245 and s["actual_step_free"] is True   # incl. 20 m incline estimate
    assert s["predicted_p_step_free"] == 0.0 and s["brier"] == 1.0     # TMB flags Espanya L1 'No accessible'
