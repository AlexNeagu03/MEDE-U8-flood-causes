# CP2 — Alinierea surselor și matricea de trăsături (U8, Q8.1)

Generat cu `python run_cp2.py` (v2.0) la 2026-11-03 18:33 UTC. Evenimente: CSV local: data\processed\joined_event_daily.csv.

## 1. Cum am adus sursele pe aceeași unitate și același pas de timp

| Aspect | Decizia | Cifre din rulare |
|---|---|---|
| Unitatea | evenimentul de inundație = o activare EMS Rapid Mapping de tip Flood | 20 evenimente de intrare |
| Grid (spațial) | centroidul EMS → celula cea mai apropiată; fără reproiectare, fără medie pe zonă. Precipitații/ninsoare: `era5_seamless`; temperatură, umiditate sol, adâncime zăpadă: `era5_land` (0,1°) | era5_land: mediană 3.5 km, max 5.8 km; era5_seamless: mediană 3.5 km, max 5.8 km |
| Agregare (temporal) | orar UTC → zilnic: **sumă** pentru precipitații și ninsoare, **medie** pentru temperatură, umiditate sol, adâncime zăpadă. O zi e validă doar cu 24/24 ore | 14880 valori orare procesate |
| Ferestre | 1/3/7/30 zile care se termină la ziua evenimentului − 0 zile; umiditatea antecedentă = media zilei dinaintea evenimentului | – |
| Interpolare | niciuna făcută de noi (celula returnată de API, cu distanța măsurată; fără reeșantionare) | – |
| Goluri | niciun fel de imputare: zi incompletă → NaN → fereastră NaN → eveniment scos din X, cu motivul în `status` | ok: 20 |
| Scalare | `log1p` pe mărimile cumulate (precipitații, ninsoare), apoi standardizare; parametri în `scaler.json` | log1p pe: precip_1d_mm, precip_3d_mm, precip_7d_mm, precip_30d_mm, snowfall_30d_cm |

Valorile lipsă din API (ore): precipitation: 0, snowfall: 0, temperature_2m: 0, soil_moisture_0_to_7cm: 0, snow_depth: 0.

## 2. Matricea finală unitate × trăsături

**X are 20 evenimente × 14 trăsături** (4 din S1 – EMS, 10 din S2 – ERA5). Fișiere: `X_features.csv` (valori brute), `X_scaled.csv`, `scaler.json`, `feature_dictionary.csv`.

### Dicționarul trăsăturilor (grupat pe sursă)

| feature | grup | sursa | variabila_API | unitate | definitie | transformare |
|---|---|---|---|---|---|---|
| lat | S1 | Copernicus EMS | centroid | grade | latitudinea centroidului activării | standardizare |
| lon | S1 | Copernicus EMS | centroid | grade | longitudinea centroidului activării | standardizare |
| season_sin | S1 | Copernicus EMS | eventTime | – | sin(2π·zi_din_an/365,25), ziua evenimentului | standardizare |
| season_cos | S1 | Copernicus EMS | eventTime | – | cos(2π·zi_din_an/365,25), ziua evenimentului | standardizare |
| precip_1d_mm | S2 | ERA5 (seamless) | precipitation | mm | precipitație cumulată în ziua evenimentului (fereastră de 1 zi) | log1p + standardizare |
| precip_3d_mm | S2 | ERA5 (seamless) | precipitation | mm | precipitație cumulată în ultimele 3 zile | log1p + standardizare |
| precip_7d_mm | S2 | ERA5 (seamless) | precipitation | mm | precipitație cumulată în ultimele 7 zile | log1p + standardizare |
| precip_30d_mm | S2 | ERA5 (seamless) | precipitation | mm | precipitație cumulată în ultimele 30 de zile | log1p + standardizare |
| t2m_mean_7d_c | S2 | ERA5-Land | temperature_2m | °C | temperatura medie a aerului (2 m), ultimele 7 zile | standardizare |
| soil_moisture_antecedent | S2 | ERA5-Land | soil_moisture_0_to_7cm | m³/m³ | umiditatea solului 0–7 cm, media zilei dinaintea evenimentului | standardizare |
| soil_moisture_30d_mean | S2 | ERA5-Land | soil_moisture_0_to_7cm | m³/m³ | umiditatea medie a solului 0–7 cm, ultimele 30 de zile | standardizare |
| snowfall_30d_cm | S2 | ERA5 (seamless) | snowfall | cm | ninsoare cumulată în ultimele 30 de zile | log1p + standardizare |
| snow_depth_antecedent_m | S2 | ERA5-Land | snow_depth | m | adâncimea zăpezii, media zilei dinaintea evenimentului | standardizare |
| snow_depth_drop_7d_m | S2 | ERA5-Land | snow_depth | m | PROXY de topire: max(0, adâncime[zi−8] − adâncime[zi−1]); include și tasarea/sublimarea | standardizare |

## 3. Statistici descriptive

| feature | grup | unitate | n | lipsa | medie | mediana | min | max | pct_zero |
|---|---|---|---|---|---|---|---|---|---|
| lat | S1 | grade | 20 | 0 | 49.3 | 48.3 | 39.3 | 65.8 | 0 |
| lon | S1 | grade | 20 | 0 | 13.4 | 14.7 | -3.92 | 27.7 | 0 |
| season_sin | S1 | – | 20 | 0 | -0.589 | -0.958 | -0.998 | 0.731 | 0 |
| season_cos | S1 | – | 20 | 0 | -0.147 | -0.237 | -0.856 | 1 | 0 |
| precip_1d_mm | S2 | mm | 20 | 0 | 27.1 | 23.7 | 0 | 76.4 | 15 |
| precip_3d_mm | S2 | mm | 20 | 0 | 50.6 | 46.2 | 0 | 139 | 5 |
| precip_7d_mm | S2 | mm | 20 | 0 | 71.3 | 70.7 | 2.1 | 165 | 0 |
| precip_30d_mm | S2 | mm | 20 | 0 | 141 | 133 | 32.1 | 311 | 0 |
| t2m_mean_7d_c | S2 | °C | 20 | 0 | 14.9 | 16.5 | 1.42 | 20.1 | 0 |
| soil_moisture_antecedent | S2 | m³/m³ | 20 | 0 | 0.367 | 0.38 | 0.246 | 0.493 | 0 |
| soil_moisture_30d_mean | S2 | m³/m³ | 20 | 0 | 0.296 | 0.294 | 0.19 | 0.462 | 0 |
| snowfall_30d_cm | S2 | cm | 20 | 0 | 1.89 | 0 | 0 | 24.2 | 85 |
| snow_depth_antecedent_m | S2 | m | 20 | 0 | 0.00377 | 0 | 0 | 0.0754 | 95 |
| snow_depth_drop_7d_m | S2 | m | 20 | 0 | 0.0145 | 0 | 0 | 0.255 | 90 |

## 4. Corelații între surse (Spearman, S1 × S2)

Cea mai mare corelație între surse: `lat` – `soil_moisture_antecedent`, ρ = -0.58. Perechi cu |ρ| ≥ 0,5: 4 din 40. Cu n = 20, valorile sunt orientative și nu arată cauzalitate.

## 5. PCA de bază (doar S2, scalat)

PC1 explică 42% din varianță, PC2 26%, PC3 16%. Este un baseline, nu o grupare.

## Limite

- n este mic: corelațiile și PCA sunt descriptive.
- Valorile sunt din celula meteo cea mai apropiată de centroid, nu media pe zona inundată.
- `snow_depth_drop_7d_m` este un proxy de topire și include tasarea/sublimarea zăpezii.
- Open-Meteo aplică downscaling pe baza unui model digital de elevație (~90 m), iar temperatura depinde de această corecție altimetrică; parametrul `elevation=nan` dezactivează downscaling-ul și folosește elevația medie a celulei.
- Activările EMS nu sunt un eșantion aleator al inundațiilor europene.

## Cum se reproduce

```bash
pip install pandas numpy matplotlib python-pptx
python run_cp2.py
```