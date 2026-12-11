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
| 1 | Torrassa | L9S 915 → L1 117 | 5.9 % | 5.5 % | yes | 72.5 m |
| 2 | Torrassa | L1 117 → L9S 915 | 4.9 % | 4.7 % | yes | 72.5 m |
| 3 | Catalunya | L1 126 → L3 326 | 4.6 % | 4.0 % | yes | 158.8 m |
| 4 | Catalunya | L3 326 → L1 126 | 4.2 % | 3.5 % | yes | 158.8 m |
| 5 | La Sagrera | L1 133 → L5 526 | 3.9 % | 3.7 % | yes | 123.7 m |
| 6 | La Sagrera | L5 526 → L1 133 | 3.5 % | 3.2 % | yes | 123.7 m |
| 7 | La Sagrera | L5 526 → L9N 930 | 1.6 % | 1.5 % | yes | 90 m |
| 8 | La Sagrera | L9N 930 → L5 526 | 1.6 % | 1.4 % | yes | 90 m |
| 9 | Diagonal | L3 328 → L5 521 | 0.9 % | 0.0 % | yes | 190.9 m |
| 10 | La Sagrera | L9N 930 → L1 133 | 0.8 % | 0.8 % | yes | 209.5 m |
| 11 | Fondo | L9N 942 → L1 140 | 0.8 % | 0.7 % | yes | 32.8 m |
| 12 | Vall d'Hebron | L5 534 → L3 333 | 0.8 % | 0.0 % | yes | 36.6 m |
| 13 | Diagonal | L5 521 → L3 328 | 0.8 % | 0.0 % | yes | 190.9 m |
| 14 | Vall d'Hebron | L3 333 → L5 534 | 0.7 % | 0.0 % | yes | 36.6 m |
| 15 | Fondo | L1 140 → L9N 942 | 0.5 % | 0.3 % | yes | 32.8 m |
| 16 | La Sagrera | L1 133 → L9N 930 | 0.4 % | 0.4 % | yes | 209.5 m |

## Policy `tmb_trust`

| rank | station | transfer | share changed | feasibility changed | TMB both accessible | straight line |
|---|---|---|---|---|---|---|
| 1 | Torrassa | L9S 915 → L1 117 | 3.0 % | 2.3 % | yes | 72.5 m |
| 2 | Torrassa | L1 117 → L9S 915 | 2.5 % | 1.7 % | yes | 72.5 m |
| 3 | Catalunya | L3 326 → L1 126 | 1.6 % | 0.0 % | yes | 158.8 m |
| 4 | La Sagrera | L5 526 → L9N 930 | 1.5 % | 1.1 % | yes | 90 m |
| 5 | La Sagrera | L9N 930 → L5 526 | 1.4 % | 0.4 % | yes | 90 m |
| 6 | Catalunya | L1 126 → L3 326 | 1.3 % | 0.0 % | yes | 158.8 m |
| 7 | La Sagrera | L1 133 → L5 526 | 1.2 % | 0.0 % | yes | 123.7 m |
| 8 | La Sagrera | L5 526 → L1 133 | 1.1 % | 0.0 % | yes | 123.7 m |
| 9 | Vall d'Hebron | L3 333 → L5 534 | 1.0 % | 0.0 % | yes | 36.6 m |
| 10 | Diagonal | L5 521 → L3 328 | 0.8 % | 0.0 % | yes | 190.9 m |
| 11 | Fondo | L9N 942 → L1 140 | 0.8 % | 0.0 % | yes | 32.8 m |
| 12 | Vall d'Hebron | L5 534 → L3 333 | 0.7 % | 0.0 % | yes | 36.6 m |
| 13 | Fondo | L1 140 → L9N 942 | 0.7 % | 0.0 % | yes | 32.8 m |
| 14 | Diagonal | L3 328 → L5 521 | 0.6 % | 0.0 % | yes | 190.9 m |
| 15 | La Sagrera | L9N 930 → L1 133 | 0.3 % | 0.0 % | yes | 209.5 m |
| 16 | La Sagrera | L1 133 → L9N 930 | 0.1 % | 0.0 % | yes | 209.5 m |

