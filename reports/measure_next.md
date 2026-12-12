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
| 1 | Torrassa | L9S 915 → L1 117 | 8.7 % | 8.2 % | yes | 72.5 m |
| 2 | Torrassa | L1 117 → L9S 915 | 6.5 % | 6.3 % | yes | 72.5 m |
| 3 | Catalunya | L3 326 → L1 126 | 5.9 % | 5.0 % | yes | 158.8 m |
| 4 | Catalunya | L1 126 → L3 326 | 5.5 % | 5.0 % | yes | 158.8 m |
| 5 | La Sagrera | L5 526 → L1 133 | 5.2 % | 5.0 % | yes | 123.7 m |
| 6 | La Sagrera | L1 133 → L5 526 | 5.2 % | 5.0 % | yes | 123.7 m |
| 7 | La Sagrera | L9N 930 → L5 526 | 3.0 % | 3.0 % | yes | 90 m |
| 8 | La Sagrera | L5 526 → L9N 930 | 2.8 % | 2.7 % | yes | 90 m |
| 9 | Diagonal | L5 521 → L3 328 | 1.7 % | 0.0 % | yes | 190.9 m |
| 10 | Fondo | L9N 942 → L1 140 | 1.3 % | 1.1 % | yes | 32.8 m |
| 11 | Vall d'Hebron | L5 534 → L3 333 | 1.3 % | 0.0 % | yes | 36.6 m |
| 12 | La Sagrera | L9N 930 → L1 133 | 1.2 % | 1.1 % | yes | 209.5 m |
| 13 | Diagonal | L3 328 → L5 521 | 1.1 % | 0.0 % | yes | 190.9 m |
| 14 | Vall d'Hebron | L3 333 → L5 534 | 1.0 % | 0.0 % | yes | 36.6 m |
| 15 | Fondo | L1 140 → L9N 942 | 0.7 % | 0.6 % | yes | 32.8 m |
| 16 | La Sagrera | L1 133 → L9N 930 | 0.7 % | 0.6 % | yes | 209.5 m |

## Policy `tmb_trust`

| rank | station | transfer | share changed | feasibility changed | TMB both accessible | straight line |
|---|---|---|---|---|---|---|
| 1 | Torrassa | L1 117 → L9S 915 | 3.6 % | 2.7 % | yes | 72.5 m |
| 2 | Torrassa | L9S 915 → L1 117 | 2.7 % | 2.3 % | yes | 72.5 m |
| 3 | Diagonal | L5 521 → L3 328 | 1.4 % | 0.0 % | yes | 190.9 m |
| 4 | Catalunya | L3 326 → L1 126 | 1.3 % | 0.0 % | yes | 158.8 m |
| 5 | Diagonal | L3 328 → L5 521 | 0.9 % | 0.0 % | yes | 190.9 m |
| 6 | Catalunya | L1 126 → L3 326 | 0.9 % | 0.0 % | yes | 158.8 m |
| 7 | La Sagrera | L1 133 → L5 526 | 0.8 % | 0.0 % | yes | 123.7 m |
| 8 | La Sagrera | L5 526 → L1 133 | 0.8 % | 0.0 % | yes | 123.7 m |
| 9 | La Sagrera | L5 526 → L9N 930 | 0.8 % | 0.7 % | yes | 90 m |
| 10 | Vall d'Hebron | L5 534 → L3 333 | 0.6 % | 0.0 % | yes | 36.6 m |
| 11 | La Sagrera | L9N 930 → L5 526 | 0.6 % | 0.4 % | yes | 90 m |
| 12 | Fondo | L9N 942 → L1 140 | 0.6 % | 0.0 % | yes | 32.8 m |
| 13 | La Sagrera | L9N 930 → L1 133 | 0.2 % | 0.0 % | yes | 209.5 m |
| 14 | La Sagrera | L1 133 → L9N 930 | 0.2 % | 0.0 % | yes | 209.5 m |
| 15 | Vall d'Hebron | L3 333 → L5 534 | 0.1 % | 0.0 % | yes | 36.6 m |
| 16 | Fondo | L1 140 → L9N 942 | 0.1 % | 0.0 % | yes | 32.8 m |

