# CP4 — Grupări, anomalii și structura din combinarea surselor (U8, Q8.1)

Generat cu `python run_cp4.py` (v1.0) la 2026-12-01 14:02 UTC. Evenimente: Arhiva completă EMS activations/api/activations (2012-01-01 -> 2026-12-01).

**Set de date:** 212 evenimente EMS Flood din Europa (arhiva completă, nu doar fereastra 2024 folosită la CP1–CP3) → **211 în X** după validare meteo. Perioadă: 2012-07-09 – 2026-10-19.

## 1. Protocol

- **Vederi:** S1 (context EMS: poziție, sezon), S2 (meteo antecedent), Combinat (S1+S2), Combinat echilibrat (fiecare bloc împărțit la √d, ca la CP3, pentru variantă egală pe sursă).
- **Reducere:** PCA liniar, păstrăm atâtea componente cât să acopere ≥80% din varianță (min. 2).
- **Grupare:** k-means, k ales din {2,…,6} după silhouette maxim în spațiul redus.
- **Prag de structură:** p<0.05 față de un nul gaussian (200 simulări) ȘI ARI bootstrap mediu ≥0.6 ȘI Jaccard minim pe cluster ≥0.6 (200 reeșantionări). Dacă singura partiție stabilă separă doar 1-2 evenimente de restul, marchez „doar outlieri”, nu structură.
- **Anomalii:** Local Outlier Factor (LOF) în spațiul redus al vederii Combinat.
- **Ablație:** scot pe rând un grup de trăsături din Combinat (ploaie, temperatură, umiditate sol, zăpadă, context) și recalculez silhouette.

## 2. Rezultate pe vedere

| Vedere | d | comp. | var.% | k | silhouette | zgomot p95 | p | ARI bootstrap μ [IC 95%] | Jaccard min | structură |
|---|---|---|---|---|---|---|---|---|---|---|
| S1 | 4 | 3 | 85 | 4 | 0.36 | 0.28 | 0.005 | 0.78 [0.53–0.96] | 0.60 | da |
| S2 | 10 | 4 | 82 | 2 | 0.37 | 0.27 | 0.005 | 0.65 [0.03–0.98] | 0.70 | da |
| Combinat | 14 | 6 | 82 | 2 | 0.29 | 0.21 | 0.005 | 0.50 [0.05–0.96] | 0.57 | nu |
| Comb. echilibrat | 14 | 6 | 86 | 5 | 0.22 | 0.19 | 0.005 | 0.60 [0.42–0.91] | 0.51 | nu |

## 3. Dovada centrală

Partiția din Combinat (k=2, dimensiuni 52/159) are silhouette S1 0.08, S2 0.38, Combinat 0.29, Comb. echilibrat 0.23.
ARI între partițiile fiecărei vederi: S1–S2 0.01; S1–Combinat 0.04; S2–Combinat 0.65.
Anomalii (LOF, Combinat): EMSR283 (Norway), EMSR284 (Finland; Sweden), EMSR414 (Austria), EMSR441 (Finland), EMSR442 (Norway), EMSR511 (Finland), EMSR557 (Norway), EMSR725 (Sweden).

## 4. Ablație (Combinat)

| Grup eliminat | d rămase | silhouette | Δ față de complet |
|---|---|---|---|
| context (S1) | 10 | 0.37 | 0.081 |
| umiditate sol | 12 | 0.32 | 0.024 |
| (complet) | 14 | 0.29 | 0.000 |
| ploaie | 10 | 0.29 | -0.003 |
| temperatură | 13 | 0.28 | -0.011 |
| zăpadă | 11 | 0.28 | -0.012 |

## Limite

- k-means presupune clustere convexe de dimensiune similară; la n mare, dar la d/n încă modest, rezultatele rămân exploratorii.
- EMS Flood nu e un eșantion aleator al inundațiilor europene (activările depind de cereri ale utilizatorilor autorizați).
- Nu toate evenimentele sunt independente temporal: episoadele regionale mari (ex. inundațiile din Europa Centrală, septembrie 2024) pot produce mai multe activări apropiate ca dată și poziție.
- „Structură” aici înseamnă: silhouette peste zgomotul gaussian ȘI stabilă la bootstrap — nu înseamnă cauzalitate.

## Cum se reproduce

```bash
pip install -r requirements_cp4.txt
python run_cp4.py
```