# Demo script (final presentation)

## Before the presentation (once, on the presenting laptop)

1. Get the latest code: `git pull` in the project folder (or download the repository as a ZIP from GitHub and unzip it).
2. Open a terminal in the project folder (the one that contains `metro_router/` and `requirements.txt`).
3. Install the dependencies: `pip install -r requirements.txt` (on a Mac, `pip3` / `python3` if `python` is not found).
4. Test it: `python -m metro_router ui`. A browser tab opens at http://127.0.0.1:8765/. If it does not, open that address by hand.
5. Run the four examples below once, so nothing surprises you on stage.

No internet is needed: the TMB data is already in `data/raw/`.
If the browser does not open or the port is taken: `python -m metro_router ui --port 8800 --no-browser`, then open http://127.0.0.1:8800/.
Backup if the live demo fails: the screenshots in this folder show the same results.

## On stage

Start: `python -m metro_router ui`. Leave "Start and end at street level" unticked.
For each example: choose start, destination and profile, click **Find route**, then change only the profile and click **Find route** again.

### Example 1: one trip, three profiles, three answers. Les Corts → El Carmel

| Profile | Change at | Steps | Walking | Lifts / escalators | On the train |
|---|---|---|---|---|---|
| No limitation | Sants Estació | 0 | 250 m | 1 escalator | 20.1 min |
| Crutches or cast | Vall d'Hebron | unknown (not walked) | 72 m | 0 | 23.8 min |
| Walker or rollator | Sants Estació, by the lift | 0 | 265 m | 1 lift | 20.1 min |

What to say: the same trip gets three different answers. Crutches: the 250 m change at Sants Estació is over the 100 m limit, so the planner rides 3.7 min longer to a shorter change. Walker: same station, but the lift instead of the escalator.
Be honest: the crutches route uses a change we did not walk; the planner says so in "Good to know" ("not walked by us: estimated from TMB data"). That warning is part of the point.

### Example 2: the walker route avoids a whole station. Tarragona → Torrassa

| Profile | Change at | Steps | Walking | Lifts / escalators | On the train |
|---|---|---|---|---|---|
| No limitation | Espanya | 4 down | 245 m | 1 escalator | 6.7 min |
| Walker or rollator | Zona Universitària | 0 | 215 m | 2 lifts | 11.7 min |

What to say: at Espanya the L1 platform has a ≈40 cm step into the train, plus 4 steps and an escalator. A standard planner sends everyone there. For a walker the planner rides 5 min longer to change at Zona Universitària, step-free.

### Example 3: same station, different path inside it. Palau Reial → Collblanc

| Profile | Change at | Steps | Walking | Lifts / escalators | On the train |
|---|---|---|---|---|---|
| No limitation | Zona Universitària | 8 up, 13 down | 125 m | 1 lift, 1 escalator | 3.1 min |
| Walker or rollator | Zona Universitària | 0 | 215 m | 2 lifts | 3.1 min |

What to say: an "accessible station" label would treat both as the same. Inside the station the walker route uses 2 lifts and two ramps: 90 m more walking, but 21 fewer steps. This is the transfer-level detail TMB's labels do not give.

### Optional example 4: "no route" is an answer. Plaça de Sants → Hospital Clínic, Walker or rollator

The planner says no route is possible and names why: both platforms at Plaça de Sants have a ≈40 cm step into the train. Better to say "no" before the trip than to send the person there.

## If someone asks

* Where do the numbers come from? Our walk-through of 5 transfers; everything else is from TMB data and marked in "Good to know".
* Are lifts checked? No live data exists; every route with a lift says "Lift status is not checked".
* Why not the fastest route? Each profile turns into rules (what is not allowed) and costs (steps cost extra metres), and the planner picks the cheapest allowed route.
