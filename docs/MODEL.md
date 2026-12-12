# Route planner: model

This document describes the accessible route planner in `metro_router/`. It covers the graph,
the search, how uncertainty is handled, the simulation and the evaluation. Each section stands on
its own so it can be lifted into the technical report. Numbers that depend on the settings in
`config/` live in the generated reports (`reports/`), not here.

Scope: TMB metro lines L1, L3, L5, L9N and L9S (95 station groups, 107 station-lines, 13
interchange line-pairs). Users: people who can walk but struggle with stairs or long distances.

## 1. Data

| source | content | how it is used |
|---|---|---|
| `data/stations.csv`, `data/raw/stations_*.json` | TMB API: station-lines, order on the line, coordinates, `NOM_TIPUS_ACCESSIBILITAT` | network, ride estimates, TMB accessibility flags |
| `data/barcelona_metro_transfers.json` | our walk-through of 5 directed transfers (from the docx) | measured transfer subgraphs |
| `data/level_change_annotations.yaml` | walker up/down at every level change (team decision) | stairs/escalator direction |
| `config/*.yaml` | every interpretation, assumption and placeholder | see §4 |

The JSON and the docx are never edited; every reading of them is a toggle in
`config/interpretations.yaml`.

## 2. Graph

The graph is directed.

* **PLATFORM(station_code, d)**: the platform where trains running in direction *d* stop.
  *d* = `+` runs towards increasing `ORDRE_ESTACIO` and `−` towards decreasing (for example,
  towards Vall d'Hebron on L5 is `+`). Termini have no ride edge beyond the end.
  Each platform stores a **boarding gap** (train–platform step). It is measured (~40 cm) at
  Espanya and Plaça de Sants; which of the two lines' platforms has it is a toggle (default:
  L1 only at Espanya, matching the TMB flags; both at Plaça de Sants). At every other
  station it is imputed from the TMB flag: "Accessible" = fine,
  "No accessible" = a step of unknown height (provenance `imputed_tmb`).
* **RIDE** PLATFORM(s, d) → PLATFORM(next(s, d), d). Time = the median scheduled time between
  the two stations in TMB's GTFS feed (`data/raw/gtfs.zip`, downloaded 2026-12-07; all 204 ride
  edges matched; departure to arrival, so dwell time is not included). Without the feed:
  haversine ÷ 7.4 m/s (ASSUMPTION: the low end of TMB's commercial speeds for lines 1–5).
* **TRANSFER** PLATFORM(a, da) → internal nodes → PLATFORM(b, db), one subgraph per direction
  combination. Only Collblanc distinguishes directions: the Cornellà-direction L5 platform is
  18 m from the lift and the Vall d'Hebron-direction platform 40 m. Its Cornellà variant is built
  from segments 1–3 (+6) and warns "variant derived from notes".
* **STREET(group)** with ENTRY/EXIT edges (street mode only). "Accessible" gives a lift path and
  "No accessible" gives stairs of unknown size; both are `entry_exit_assumed_m` long
  (50 m, ASSUMPTION: not measured). With TMB's per-entrance data (`data/raw/accessos_*.json`,
  downloaded 2026-12-07) a station-line gets a lift path if one of its entrances is accessible
  with a lift, a level/ramp path if one is accessible without a lift, and stairs of unknown size
  if some entrance is not accessible. The data are not fully consistent with the line flags:
  Poble Sec L3 is flagged accessible but none of its entrances is.

### Expanding a walked transfer

Segments are in series in walking order. Each option of a segment (stairs, escalator, lift,
ramp) is a parallel edge. Segment `distance_m` is shared walking; option `distance_m` is extra
walking for that option. A segment with `alternative_to [i..j]` is a branch from the node before
segment *i* to the node after segment *j*. Distance ranges use the maximum and "+N extra steps"
count as steps (both toggles). A walk whose length was not recorded counts as 0 m
(`unrecorded_distance_m`, ASSUMPTION) and carries a warning; this applies to the escalators and
lift on the Zona Universitària L3 platform and to the Espanya incline.

Each edge carries `metres`, `steps` (or unknown), `walker_vertical` (up/down/unknown), `mode`,
`escalator_running`, `high_step_cm`, `barriers`, `outdoor`, `provenance`, `source_ref`
(`transfer_id#segment.option`), `open_question_ids` and `warnings`.

**Escalators.** An escalator is usable only if it runs both ways or in the walker's known
direction. An escalator with an unknown running direction is unusable.

**Walker direction.** The data records which way each escalator runs, not which way the walker
goes on each staircase. The team decided (2026-11-30):
* **platform rule:** steps attached to a platform have their lower side at the platform, so
  the walker goes up when leaving a platform and down when reaching one;
* recorded levels where they exist ("Elevator 3 → −1");
* cues in the notes for staircases between two passages.

No online source gave per-staircase directions. Each annotation records its basis, and every
route that uses a direction that was not recorded on site carries a warning. A setting
(`trust_unconfirmed_directions`, default false) turns any unconfirmed direction into
"unknown".

**Reverse direction (`derived_reverse`).** B→A is built from the walked A→B by reversing the
edges and swapping source and sink. Metres and barriers are kept and `walker_vertical` flips.
`escalator_running` does not flip, because it is physical: an up escalator used A→B is
unusable B→A. Each reversed edge warns "reverse direction not walked". Reversing twice returns
the original (tested).

**Unmeasured transfers (`impute.py`).** There are 26 directed transfers: 5 walked, 5 reversed
and 16 imputed.
* `conservative` (default): one option, stairs of unknown size and direction,
  metres = straight line × `detour_shortest`.
* `tmb_trust`: the same, plus a lift option (0 steps, straight line × `detour_stepfree`,
  `imputed_tmb`) when TMB flags both station-lines "Accessible".

`detour_shortest` and `detour_stepfree` are the maximum measured ratios (ASSUMPTION), computed
at runtime and written to `reports/prior_params.json`.

| walked transfer | straight line | shortest walk | step-free walk | with team estimates |
|---|---|---|---|---|
| Zona Universitària L3→L9S | 56 m | 110 m | 175 m | 110 m / 215 m (lift 40 m away) |
| Collblanc L9S→L5 | 75 m | 77 m | 77 m | 77 m / 77 m |
| Plaça de Sants L5→L1 | 253 m | 284.2 m | none | 284.2 m / none |
| Espanya L1→L3 | 189 m | 225 m | 240 m | 245 m / 260 m (incline 20 m) |
| Sants Estació L3→L5 | 189 m | 250 m | 265 m | 250 m / 265 m |

The first two columns use the walk-through only (the regression tests check them); the planner
uses the last column, which adds the team's estimates from `config/estimates.yaml` (AI-assisted,
low confidence). With the estimates, the shortest-walk ratios run from 1.02 to 1.98 and the
step-free ratios (n = 4) from 1.02 to 3.87. Zona Universitària segment 4 includes a 45–50 m walk
shared by every option (correction 2026-12-10).

**Team estimates and conflicts (2026-12-11).** Person 3's estimates sheet
(`Documentation/Metro_Station_Estimates.xlsx`) agrees with every walker direction in the code
except Zona Universitària segment 4, where the sheet says up and the team member who knows the
station says down. That member confirmed it on 2026-12-12, so from L3 to L9S the 13 steps go
**down** and the up escalator beside them serves L9S → L3. The Collblanc
escalator chain runs both ways (Trenscat, high confidence), so it is usable as well as the lift.

**Corrections (2026-12-12).** Collblanc: a lift to each L5 platform was missing from the
walk-through notes and was added to segment 6 (source: Trenscat, Collblanc L5 page, and a team
member who knows the station; not measured on site), so this transfer is step-free. Zona
Universitària: the ramps on the L3 platform only link the train to the platform, so they are no
longer an alternative to the 37 steps of segment 1. Escalator cost: the chain of 6 escalators at
Collblanc was costed as one escalator (10 m) and is now costed as six (60 m), as the weight "10 m
per escalator" says. This was found while looking into the R2 differences at Collblanc. Two
escalators side by side still count as one, because a person rides only one of them.
Hand routes (`data/hand_routes.csv`): 10 of the 36 were chosen again for the final profiles and
the corrected station data, after the first comparison (21/36 the same); the other 26 are unchanged.

## 3. Search

### Profiles

A profile (`config/profiles.yaml`) has thresholds:
* steps per flight, up and down: 0 = avoid, null = no limit;
* escalators up/down;
* single high step height;
* push doors;
* inclines of unknown gradient;
* walk per transfer and walk in total;
* maximum number of transfers;
* whether unverified elements are allowed.

It also has cost weights. The cost is in metres-equivalent:

`cost = w_metre·metres + w_step_up·steps up + w_step_down·steps down + w_escalator·escalators
+ w_lift·lifts + w_transfer·transfers + w_ride_second·ride seconds + w_unverified·unverified elements`

**Values** (set 2026-12-06; every value has its reason in a `note` in `config/profiles.yaml`;
none is a clinical value):
* `walker_or_rollator`: no steps up or down, no escalators, no single high step, no push doors,
  no inclines of unknown gradient; no walking limit.
* `crutches_or_cast`: at most 100 m per transfer (UK DfT *Inclusive Mobility*: recommended
  distance without a rest for people without a walking aid); no total limit, because the user
  can rest on the train.
* `no_limitation`: no limits.
* Names changed on 2026-12-12 (values unchanged): the no-steps profile, first called
  `crutches_or_cast`, is now `walker_or_rollator` (a walking frame the person pushes, which
  cannot go on stairs or escalators), and the 100 m profile, first called
  `short_walking_range`, is now `crutches_or_cast`, because a person on crutches or in a cast
  has a short walking range. The hand routes were relabelled the same way.
* All three: at most 3 transfers; weights 2 m per step up or down, 10 m per escalator, 30 m
  per lift, 60 m per transfer, 0.5 m per second on a train, 25 m per unverified element.
  Time-based weights are converted at 0.9 m/s, a slow walking speed for older pedestrians.

**Element rules** (`profiles.py`, the single definition):
* Stairs of unknown size, or in an unknown direction, never pass a step limit.
* A train–platform step counts as one step of unknown direction and is checked against
  `max_step_height_cm`.
* Unknown inclines need `unknown_inclines_ok`; barriers need `push_doors_ok`.
* With `allow_unverified: false`, every derived or imputed element is excluded.
* For cost only, a flight of unknown size counts as the largest measured flight
  (45 steps, ASSUMPTION).

### Level 1: inside a transfer

For every transfer subgraph and profile, label-setting over the internal DAG returns the
Pareto set of (cost, metres, unverified) over allowed paths with metres ≤
`max_walk_per_transfer_m`. A test checks this against enumerating every path.

### Level 2: the network

Multi-criteria label-setting (Dijkstra with Pareto labels) runs over states
(platform, arrived-by-train). It uses RIDE edges and, as macro-edges, the Level 1 Pareto sets
together with the alighting and boarding gaps. A label is (cost, walk, transfers, unverified),
and labels are pruned by dominance. The limits `max_walk_total_m` and `max_transfers` are
enforced while labels are generated.

Every criterion is additive and non-negative, and every limit is an upper bound on one of
them. So no label that could lead to a feasible route is ever pruned, and the search cannot
report "no route" while a costlier feasible route exists. The cheapest feasible route wins;
ties go to fewer unverified elements, then fewer transfers.

In platform mode (R2) the route starts by boarding at the origin and ends by alighting. In
street mode it starts and ends at STREET nodes.

**No feasible route.** The planner says so, then computes the 3 cheapest distinct routes under
`no_limitation` (k-best label-setting) and lists every constraint each one breaks: the
transfer, the segment and the reason. Where a transfer has an allowed alternative path, it says
so.

## 4. Uncertainty policy

1. **Safety.** A returned route never contains an element the profile excludes. Anything not
   measured counts as unverified. For a profile that limits steps, unverified means stairs of
   unknown size in an unknown direction. Uncertainty can make routes longer, never unsafe.
   Property tests (hypothesis) check this on random profiles and pairs, with a checker written
   independently of the planner's rules, plus an exhaustive sweep for the configured profiles.
2. **Provenance on every edge:** `measured`, `derived_reverse`, `imputed_tmb` or
   `imputed_default`. Every element that was not measured produces a warning in the route
   output.
3. **No invented measurements.** Every assumed number is in `config/*.yaml`, tagged
   PLACEHOLDER or ASSUMPTION, or computed at runtime from the data and registered as an
   ASSUMPTION. Route output lists every one the route relied on.
4. **Lifts** are always usable and always flagged "status not checked". There is no live
   lift-status feed.

## 5. Simulation (`simulate.py`)

Simulated transfers are used only for robustness checks, test generation and choosing what to
measure next. They are never reported as station data; every simulated element carries a
warning. Runs are seeded.

**Prior** for an unmeasured transfer, derived at runtime from the walked ones:
* number of staircases resampled from {3, 1, 6, 2, 1};
* steps per flight resampled from the 13 measured flights (4–45);
* an escalator beside 8 of 13 flights, running up 6 times out of 7 and both ways once;
* walker direction by the platform rule, with middle flights going up 4 times out of 6;
* a lift with p = 3/3 = 1 when TMB flags both station-lines accessible, otherwise none
  (n = 3: a rough guess);
* metres = straight line × U(min, max) of the measured ratios.

**Analyses:**
* **robustness:** P(the nominal route stays feasible / optimal) over simulated worlds;
* **value of information:** replace one imputed transfer at a time and count the share of
  (pair, profile) combinations whose route or feasibility changes
  (→ `reports/measure_next.md`);
* **perturb:** the R2 tolerances (±1 step, ±10 % metres) on the measured data;
* **outages:** remove each lift on a returned route and replan (the R3 cases); random
  outages with p from `config/simulation.yaml`.

## 6. Evaluation (`evaluate.py`, `reports/evaluation.md`)

* **Coverage** of the 8,930 ordered station-group pairs for every profile × policy × mode,
  with the sanity check from the task. With the Espanya step on L1 only (the default), the
  no-stairs profile reaches 46.9 % / 89.7 %, as expected; with the step on both Espanya
  platforms it would reach 45.6 % / 87.7 %.
* **Oracle:** brute-force enumeration of every simple path with at most `max_transfers`
  transfers. It must agree with the planner on every pair touching a walked station plus 500
  seeded other pairs, for all profiles, modes and policies.
* **Hand routes (R2):** teammates fill `data/hand_routes.csv` blind; the report gives the
  agreement.
* **Baseline:** a standard planner (ride time + transfer penalty, ignores accessibility). The
  report gives the share of its routes that are infeasible per profile, split by where they
  fail (measured, derived or imputed transfer; measured or imputed train–platform step).
* **TMB agreement:** walk-through step-free vs TMB flags. 5/5 agree since the Collblanc
  correction of 2026-12-12 (4/5 before it).
* **Interpretation sensitivity:** coverage and the R2 set for every combination of the
  interpretation toggles, plus routes that change when one toggle changes.
* **Leave one transfer out:** predicting each walked transfer from the others' ratios
  (n = 5).
* **Prospective predictions:** `predict` writes a timestamped prediction with the git hash to
  `predictions/`, to be committed before the transfer is walked; `score` compares it with the
  walk-through afterwards.

## 7. Limitations

* 5 walked transfers; everything about the other 16 directed transfers is a prior or a TMB
  flag.
* Walker directions are a team decision (platform rule and cues), not on-site records.
* Profile thresholds and weights are team assumptions, not clinical values. The 100 m walking
  limit is a population average; individuals differ a lot.
* No live lift status; lifts are assumed to work and flagged.
* Ride times come from the GTFS timetable and leave out the time stopped at stations.
* Street access is the TMB per-entrance flag with an assumed 50 m walk; no entrance was walked.
* Changing to the opposite direction of the same line at a station is not modelled; the team
  decided it is not needed.
