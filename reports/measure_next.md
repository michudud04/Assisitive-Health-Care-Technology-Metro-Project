# What to measure next

Value of information of each of the 16 unmeasured (imputed) directed transfers: the
transfer alone is replaced by plausible versions drawn from the prior (everything else
nominal), and we count the share of (origin–destination pair, profile) combinations whose
route (rides and transfers) or feasibility changes. Higher = walking this transfer is
more likely to change what the planner tells people.

Seed 20261130, 20 samples per transfer, 24 seeded origins × every destination, 3 profiles. The prior rests on 5 walked transfers.

## Policy `conservative`

| rank | station | transfer | share changed | feasibility changed | TMB both accessible | straight line |
|---|---|---|---|---|---|---|
| 1 | Catalunya | L1 126 → L3 326 | 4.3 % | 4.0 % | yes | 158.8 m |
| 2 | Catalunya | L3 326 → L1 126 | 3.9 % | 3.5 % | yes | 158.8 m |
| 3 | La Sagrera | L1 133 → L5 526 | 3.9 % | 3.7 % | yes | 123.7 m |
| 4 | Torrassa | L1 117 → L9S 915 | 3.8 % | 3.7 % | yes | 72.5 m |
| 5 | Torrassa | L9S 915 → L1 117 | 3.5 % | 3.2 % | yes | 72.5 m |
| 6 | La Sagrera | L5 526 → L1 133 | 3.4 % | 3.2 % | yes | 123.7 m |
| 7 | La Sagrera | L9N 930 → L5 526 | 2.1 % | 1.4 % | yes | 90 m |
| 8 | La Sagrera | L5 526 → L9N 930 | 1.9 % | 1.2 % | yes | 90 m |
| 9 | Fondo | L9N 942 → L1 140 | 0.8 % | 0.7 % | yes | 32.8 m |
| 10 | La Sagrera | L9N 930 → L1 133 | 0.8 % | 0.8 % | yes | 209.5 m |
| 11 | Vall d'Hebron | L3 333 → L5 534 | 0.8 % | 0.0 % | yes | 36.6 m |
| 12 | Diagonal | L3 328 → L5 521 | 0.8 % | 0.0 % | yes | 190.9 m |
| 13 | Vall d'Hebron | L5 534 → L3 333 | 0.6 % | 0.0 % | yes | 36.6 m |
| 14 | Diagonal | L5 521 → L3 328 | 0.5 % | 0.0 % | yes | 190.9 m |
| 15 | La Sagrera | L1 133 → L9N 930 | 0.4 % | 0.4 % | yes | 209.5 m |
| 16 | Fondo | L1 140 → L9N 942 | 0.4 % | 0.3 % | yes | 32.8 m |

## Policy `tmb_trust`

| rank | station | transfer | share changed | feasibility changed | TMB both accessible | straight line |
|---|---|---|---|---|---|---|
| 1 | La Sagrera | L9N 930 → L5 526 | 1.8 % | 0.0 % | yes | 90 m |
| 2 | Catalunya | L3 326 → L1 126 | 1.2 % | 0.0 % | yes | 158.8 m |
| 3 | La Sagrera | L5 526 → L9N 930 | 1.2 % | 0.0 % | yes | 90 m |
| 4 | La Sagrera | L1 133 → L5 526 | 1.0 % | 0.0 % | yes | 123.7 m |
| 5 | Vall d'Hebron | L3 333 → L5 534 | 1.0 % | 0.0 % | yes | 36.6 m |
| 6 | Catalunya | L1 126 → L3 326 | 0.9 % | 0.0 % | yes | 158.8 m |
| 7 | Torrassa | L9S 915 → L1 117 | 0.8 % | 0.0 % | yes | 72.5 m |
| 8 | La Sagrera | L5 526 → L1 133 | 0.8 % | 0.0 % | yes | 123.7 m |
| 9 | Torrassa | L1 117 → L9S 915 | 0.8 % | 0.0 % | yes | 72.5 m |
| 10 | Fondo | L1 140 → L9N 942 | 0.6 % | 0.0 % | yes | 32.8 m |
| 11 | Fondo | L9N 942 → L1 140 | 0.6 % | 0.0 % | yes | 32.8 m |
| 12 | Diagonal | L3 328 → L5 521 | 0.4 % | 0.0 % | yes | 190.9 m |
| 13 | Vall d'Hebron | L5 534 → L3 333 | 0.3 % | 0.0 % | yes | 36.6 m |
| 14 | Diagonal | L5 521 → L3 328 | 0.3 % | 0.0 % | yes | 190.9 m |
| 15 | La Sagrera | L1 133 → L9N 930 | 0.2 % | 0.0 % | yes | 209.5 m |
| 16 | La Sagrera | L9N 930 → L1 133 | 0.2 % | 0.0 % | yes | 209.5 m |

