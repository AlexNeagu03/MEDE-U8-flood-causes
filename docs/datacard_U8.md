# Data card — U8 · Evenimentul de inundație (Q8.1)

**Autor:** Alexandru Neagu · **Checkpoint:** CP1 · **Repo:** https://github.com/[utilizator]/MEDE-U8-flood-causes
**Întrebarea:** Inundațiile din Europa se grupează după cauză (ploaie intensă / fluvial / topire)?
**Unitatea de analiză:** evenimentul de inundație (1 rând = 1 activare EMS Rapid Mapping de tip *Flood* din Europa).
**Cheia comună:** `event_id` = codul activării EMS (EMSR###).
**Generat cu** `python -m mede_u8 datacard` · versiune cod 0.1.0 · generat la 2026-10-20 19:01 UTC. Câmpurile `[rulează pipeline-ul]` se completează automat după rularea reală (`python -m mede_u8 all`); regenerează fișierul după fiecare rulare.

> Câmpurile marcate `[DE COMPLETAT]` nu pot fi deduse automat (licențe, citiri de documentație). Completează-le
> după ce citești sursele oficiale; nu scrie nimic ce nu ai verificat.

---

## Sursa 1 — Copernicus EMS, activări On Demand Mapping (Rapid Mapping)

| Câmp | Valoare |
|---|---|
| Proveniență | Copernicus Emergency Management Service (Rapid Mapping). Portal: https://mapping.emergency.copernicus.eu/ · Lista activărilor: `/activations/api/activations/` · Detaliu: `rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations/?code=EMSR###` |
| Versiune / acces | Nu există număr de versiune: lista crește în timp. Instantaneul meu: descărcat la **[rulează pipeline-ul]**, filtru de date [rulează pipeline-ul]. Amprenta fișierelor JSON brute: [rulează pipeline-ul] ([rulează pipeline-ul] fișiere). |
| Ce preiau | cod, nume, categorie, subcategorie (subtip), continent, țări, `eventTime`, `activationTime`, AOI-uri (poligoane WKT), text „reason”, `gdacsId`, link raport |
| Filtre | doar coduri `EMSR` (Rapid Mapping), categoria *Flood*, continent *Europe*. Codurile `EMSN` (Risk & Recovery, scenarii de pregătire) se exclud. |
| Perioadă acoperită | [rulează pipeline-ul] – [rulează pipeline-ul] (data evenimentului) |
| Rezoluție spațială | vectorială: un poligon per AOI (nu grilă). Mediana casetei care include AOI-urile: [rulează pipeline-ul] km² (margine superioară a ariei reale) |
| Rezoluție temporală | neregulată: un eveniment per activare, fără pas fix. Data = `eventTime`, cu `activationTime` ca rezervă (coloana `date_source`) |
| Unități / CRS | coordonate WKT lon/lat (grade); timp în UTC |
| n | **[rulează pipeline-ul]** activări Flood EMSR (toate continentele) · **[rulează pipeline-ul]** în Europa · **[rulează pipeline-ul]** țări |
| Goluri | statusuri: [rulează pipeline-ul] |
| Subtipuri EMS | [rulează pipeline-ul] |
| Licență / condiții | Portalul descrie serviciul ca gratuit. Termenii exacți: [DE COMPLETAT: copiază din pagina *Terms and Conditions* a portalului] |
| Limitări | Activările pot fi cerute doar de utilizatori autorizați, deci setul **nu este un eșantion aleator** al inundațiilor europene (risc de selecție). Nu există o etichetă de cauză: subtipul și textul `reason` servesc doar la interpretare, nu la definirea grupurilor. Evenimentele cu mai multe AOI-uri ([rulează pipeline-ul]) sunt reprezentate printr-un singur centroid. |

## Sursa 2 — ERA5-Land hourly (ECMWF / Copernicus C3S)

| Câmp | Valoare |
|---|---|
| Proveniență | ECMWF pentru Copernicus Climate Change Service, prin Climate Data Store: `reanalysis-era5-land`. Citare: Muñoz-Sabater et al. (2021), *ESSD* 13, 4349–4383, doi:10.5194/essd-13-4349-2021 |
| Versiune / acces | [rulează pipeline-ul] · cache NetCDF: [rulează pipeline-ul] fișiere, amprentă [rulează pipeline-ul] |
| Variabile folosite | `total_precipitation`, `snowmelt`, `volumetric_soil_water_layer_1`, doar la 00:00 UTC, în celula cea mai apropiată de centroid (caseta cerută: ±0,1°) |
| Perioadă acoperită | setul: 1950 – prezent; perioada mea: determinată de datele evenimentelor ([rulează pipeline-ul] – [rulează pipeline-ul]), cu ferestre de până la 30 de zile înainte |
| Rezoluție spațială | grilă 0,1° × 0,1° (rezoluție nativă ~9 km), acoperire globală |
| Rezoluție temporală | orară în set; eu folosesc 00:00 UTC și derivez totaluri zilnice (convenția acumulărilor: [DE COMPLETAT: confirmă în documentația ERA5-Land că 00:00 din ziua D+1 conține totalul zilei D]) |
| Unități | `tp`: m → convertit în mm; `smlt`: m echivalent apă → mm; `swvl1`: m³/m³. Confirmă atributul `units` din NetCDF: [DE COMPLETAT] |
| n / d | [rulează pipeline-ul] evenimente × [rulează pipeline-ul] trăsături în X |
| Goluri | doar uscat: evenimentele pe celule marine sau fără date devin `weather_incomplete`. Valori lipsă per trăsătură: [rulează pipeline-ul]. Latența setului față de timpul real: [DE COMPLETAT: verifică pe pagina CDS; catalogul Earth Engine indică până la 3 luni] |
| Licență / condiții | Licența Copernicus, acceptată pe pagina setului de date. [DE COMPLETAT: copiază condiția exactă din tab-ul *Download*] Termenii CDS se actualizează la 28 octombrie 2026. |
| Limitări | Reanaliză, nu observație. ~9 km poate netezi ploile convective locale. Câmpul de adâncime a zăpezii are performanță mixtă (depinde de locație și altitudine), deci trăsăturile de topire se interpretează cu prudență. Aliniere punctuală la centroid, nu medie pe zona inundată. Pentru ruta Open-Meteo, temperatura este afectată de downscaling altimetric pe DEM ~90 m; `elevation=nan` dezactivează downscaling-ul și folosește elevația medie a celulei. |

---

## Alinierea (de la cele două surse la tabelul X)

| Tip | Decizia mea |
|---|---|
| Cheie | `event_id` (cod EMSR) |
| Spațială | celula ERA5-Land cea mai apropiată de media centrelor AOI |
| Temporală | ziua d0 = data evenimentului (UTC). Ferestre de 1/3/7/30 zile care se termină la d0 − [rulează pipeline-ul] zile; umiditatea solului la sfârșitul zilei d0 − 1 |
| Semantică | mm, m³/m³, UTC, pas de o zi |
| Goluri | nu se imputează: orice trăsătură lipsă scoate evenimentul din X, cu motivul în `status` |
| Scalare | `log1p` pe mărimile cumulate, apoi standardizare (parametri în `scaler.json`). Scalerul se potrivește pe toate rândurile din X fiindcă nu există încă split; se reface pe antrenare când apare un split. |

## Tabelul aliniat X

| Câmp | Valoare |
|---|---|
| Fișiere | `data/processed/aligned_events.csv` (cu metadate și status), `data/processed/X_scaled.csv`, `data/processed/scaler.json` |
| Dimensiune | n = **[rulează pipeline-ul]**, d = **[rulează pipeline-ul]** |
| Trăsături | [rulează pipeline-ul] |
| Split | nu se aplică la CP1 (se stabilește la CP3) |

## Raport de acoperire

[rulează pipeline-ul]

## Cum se rulează

```bash
pip install -r requirements.txt
# cont CDS gratuit + ~/.cdsapirc + licența setului acceptată pe pagina CDS
python -m mede_u8 all --since 2012-01-01 --until 2026-10-19
# fără cont și fără rețea (DATE SINTETICE, doar verificare de pipeline):
python -m mede_u8 demo
python -m unittest discover -s tests -v
```

Rezultatele rulării: `outputs/` (`coverage_report.csv`, `quality_report.json`, `manifest.json`, `exploration_summary.md`, figuri).
Datele brute (`data/raw/`) nu se publică în Git.
