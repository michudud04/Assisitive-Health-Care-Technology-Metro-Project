# Assistive Health Care Technology — Metro Project

## Route planner

Accessible route planner for the Barcelona metro (TMB L1, L3, L5, L9N, L9S). Given a start
station, an end station and a mobility profile, it returns the best route that user can
physically manage, with steps up/down, metres, lifts, escalators and warnings.

**Status:** Phase 0 (housekeeping) and Phase 1 (data model, transfer parsing, imputation)
are done. Profiles, search, route output, simulation and evaluation are not implemented yet.

### Setup

```bash
pip install -r requirements.txt
```

```bash
python -m pytest
```

### Commands (Phase 1)

```bash
python -m metro_router transfers
```

Prints a summary of all 26 directed transfers and writes `reports/transfer_summary.md` and
`reports/prior_params.json`.

```bash
python -m metro_router annotations
```

Generates `data/level_change_annotations.yaml` (walker up/down per level change; to be
confirmed by hand). It won't overwrite an existing file unless you pass `--force`.

### Config files

| file | contents |
|---|---|
| `config/interpretations.yaml` | readings of the open questions in the transfer JSON (one toggle each), distance range choice, extra-steps rule |
| `config/network.yaml` | ride speed (PLACEHOLDER), `trust_unconfirmed_directions`, gap rule for unmeasured stations |
| `config/imputation.yaml` | imputation policy for unmeasured transfers (`conservative` / `tmb_trust`) |

Every assumed value is tagged `PLACEHOLDER` or `ASSUMPTION`.

### Measured vs assumed

* **measured**: the 5 walked transfers in `data/barcelona_metro_transfers.json`.
* **derived_reverse**: the opposite direction of those 5 transfers. Metres are kept, the walker's
  up/down is flipped, and escalator running directions are kept.
* **imputed_default / imputed_tmb**: the other 16 directed transfers, estimated from
  straight-line distance × a detour ratio taken from the measured transfers.
* Ride times: haversine ÷ 7.5 m/s (PLACEHOLDER) unless `data/raw/gtfs.zip` is present.
