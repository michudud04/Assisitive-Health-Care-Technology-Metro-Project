# Assistive Health Care Technology — Metro Project

## Route planner

An accessible route planner for the Barcelona metro (TMB lines L1, L3, L5, L9N and L9S). You give
it a start station, an end station and a mobility profile. It returns the cheapest route that
profile can physically manage, and before the trip it shows:

- steps up and steps down
- metres walked
- lifts and escalators
- barriers
- train–platform steps
- a warning for everything that was not measured

If no route fits, it says so and shows what the three cheapest unrestricted routes would break.

`docs/MODEL.md` describes the graph, the search, the uncertainty policy, the simulation and the
evaluation.

### Setup

Python 3.10 or newer.

```bash
pip install -r requirements.txt
```

```bash
python -m pytest
```

No code path used by the tests or the evaluation makes network calls.

### Simple interface

```bash
python -m metro_router ui
```

Opens a page in your browser (http://127.0.0.1:8765, this computer only, no internet needed).
Choose the start station, the destination and the profile, and it shows only what the traveller
needs: the steps of the route, steps up and down, metres walked, lifts and short warnings. If no
route fits the profile, it says what blocks the usual routes. Stop it with Ctrl+C.

### Plan a route

```bash
python -m metro_router route --from "Zona Universitària" --to "Hospital Clínic" --profile walker_or_rollator
```

```bash
python -m metro_router route --from "Placa de Sants" --to "Hospital Clinic" --profile walker_or_rollator --json
```

```bash
python -m metro_router route --from "Catalunya" --to "Diagonal" --profile crutches_or_cast --mode street --policy tmb_trust
```

```bash
python -m metro_router route --from "Zona Universitària" --to "Hospital Clínic" --profile walker_or_rollator --disable sants_estacio_L3_L5#2.1
```

The second and fourth examples have no feasible route (the ~40 cm train–platform step at Plaça
de Sants; the Sants Estació lift switched off). They show the "no route" explanation and exit
with code 1.

Station names are matched ignoring case and accents. An ambiguous name, such as `Sants`, lists
the candidates.

The options are:

- `--mode platform` (default): the route starts and ends on platforms, as in requirement R2.
- `--mode street`: adds the walk between the street and the platform.
- `--policy`: how unmeasured transfers are treated (`conservative` or `tmb_trust`; see below).
- `--disable`: treats elements as out of service, for "what if this lift is broken" checks.

To see the best path through one transfer (the R2 check):

```bash
python -m metro_router transfer --station Collblanc --from-line L9S --to-line L5 --profile no_limitation
```

### Reports

```bash
python -m metro_router evaluate
```

This takes about 5 minutes and writes `reports/`:

| file | contents |
|---|---|
| `evaluation.md` | coverage, brute-force oracle, hand routes (R2), baseline, TMB agreement, interpretation sensitivity, leave-one-out, predictions |
| `simulation.md` | robustness to the unmeasured transfers, R2 measurement tolerance, lift outages (R3) |
| `measure_next.md` | which unmeasured transfer to walk next |
| `prior_params.json` | everything derived from the walk-through at runtime |
| `r2_planner_answers.md` | the planner's R2 answers (read only after filling the hand routes) |
| `transfer_summary.md` | every transfer, edge by edge (`python -m metro_router transfers`) |

`python -m metro_router evaluate --quick` takes about 2 minutes. `python -m metro_router simulate`
runs the simulation part only.

### For the team

- **Hand routes (R2).** Copy `data/hand_routes_template.csv` to `data/hand_routes.csv`. Fill in
  `expected_route` using the walk-through's `segment.option` numbers in walking order (for example
  `1;2.2;5;6.1`, or `NO ROUTE`), plus `steps_up`, `steps_down`, `metres` and `chooser`. Do this
  without looking at the planner. Then run `evaluate`.
- **Profiles.** Every threshold and weight in `config/profiles.yaml` was set on 2026-12-06,
  with its reason in the `note` next to it. If you change one, rerun `evaluate`.
- **Walker directions.** Each level change has an entry in `data/level_change_annotations.yaml`
  with its basis. Correct an entry after checking it on site.
- **Before walking a new transfer,** run
  `python -m metro_router predict --station "La Sagrera" --from-line L1 --to-line L5` and commit
  the file it writes to `predictions/`. After the walk-through, run
  `python -m metro_router score --prediction <file> --walkthrough <json>`.
- **TMB data.** `data/raw/` holds the per-entrance accessibility (`accessos_*.json`, 95 station
  groups) and the GTFS timetables (`gtfs.zip`), both downloaded on 2026-12-07. To refresh them
  (needs `TMB_APP_ID` and `TMB_APP_KEY`): `python data/fetch_tmb_metro.py --accessos` and
  `python data/fetch_tmb_metro.py --gtfs`. Without these files everything still works, with
  TMB line flags for street access and estimated ride times.

### Config files

| file | contents |
|---|---|
| `config/interpretations.yaml` | one toggle per open question in the walk-through (defaults = what the JSON says), distance-range rule, extra steps, unrecorded distances |
| `config/profiles.yaml` | the 3 test profiles: thresholds and cost weights (ASSUMPTION, each with its reason) |
| `config/network.yaml` | ride speed (7.4 m/s, ASSUMPTION), gap rule for unmeasured stations, `trust_unconfirmed_directions`, street-access metres (50 m, ASSUMPTION) |
| `config/imputation.yaml` | policy for unmeasured transfers: `conservative` (default) or `tmb_trust` |
| `config/simulation.yaml` | seeds, sample sizes (PLACEHOLDER), lift outage probability (0.21, ASSUMPTION) |
| `config/evaluation.yaml` | seed, oracle sample size, baseline transfer penalty (300 s, ASSUMPTION) |

Every assumed number is tagged `PLACEHOLDER` (a value picked only so the code runs) or
`ASSUMPTION` (a reasoned choice). Every route lists the ones it relied on.

### What is measured and what is assumed

| element | provenance | basis |
|---|---|---|
| the 5 walked transfers (Zona Universitària, Collblanc, Plaça de Sants, Espanya, Sants Estació) | `measured` | our walk-through: steps, metres, escalator running directions, lifts, ramps, door, outdoor walk |
| the same 5 transfers in the opposite direction | `derived_reverse` | reversed: metres kept, walker up/down flipped, escalator directions kept (an up escalator is unusable the other way) |
| the other 16 directed transfers | `imputed_default` / `imputed_tmb` | stairs of unknown size and direction; with `tmb_trust`, also a lift where TMB flags both lines accessible; metres = straight line × the largest measured detour ratio |
| walker up/down at each staircase | team decision | the platform rule (platforms are the lower side of attached steps), recorded lift levels, or cues in the notes; every route warns when it relies on one |
| train–platform step | `measured` at Espanya (~40 cm, L1 platform only) and Plaça de Sants (~40 cm, both lines' platforms) | elsewhere `imputed_tmb`: TMB "Accessible" = fine, "No accessible" = a step of unknown height |
| ride times | TMB GTFS timetable | median scheduled time between consecutive stations (departure to arrival, so stops are not included); straight-line ÷ 7.4 m/s only if `gtfs.zip` is missing |
| street access (street mode) | `imputed_tmb` | TMB per-entrance data: a lift path where an entrance is accessible with a lift, a level/ramp path where it is accessible without one, stairs of unknown size otherwise; 50 m (ASSUMPTION, not measured) |
| lifts | — | always flagged "status not checked"; there is no live lift feed |
