#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MEDE · U8 · CP2 — Aliniere și trăsături (Q8.1: cauzele inundațiilor europene)

UN SINGUR FIȘIER, UNA SINGURĂ COMANDĂ:

    python run_cp2.py

Ce face (fără cont, fără cheie API):
  1. ia evenimentele din CSV-ul de la CP1 (data/processed/joined_event_daily.csv) sau, dacă nu-l găsește,
     le descarcă din API-ul public Copernicus EMS (Flood, Europa);
  2. descarcă meteo orar din API-ul public Open-Meteo (ERA5-Land / ERA5-seamless) pentru [ziua evenimentului − 30 zile, ziua evenimentului];
  3. aduce cele două surse pe același pas: centroid EMS -> celula cea mai apropiată, orar UTC -> zilnic, ferestre de 1/3/7/30 zile;
  4. construiește matricea unitate × trăsături (grupată pe sursă), statistici descriptive, corelații între surse, PCA de bază;
  5. scrie tot în outputs/cp2/ și docs/, plus prezentarea CP2_U8.pptx completată cu numerele rulării.

Opțiuni utile:   --demo (date SINTETICE, fără rețea, doar ca test)   --max-events 5 (test rapid)   --end-offset 1
Dependențe:      pip install pandas numpy matplotlib python-pptx
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

__version__ = "2.0"

# ----------------------------------------------------------------------------------------------
# Constante
# ----------------------------------------------------------------------------------------------
EMS_LIST_URL = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations-info/"
OM_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
USER_AGENT = "MEDE-U8-student-pipeline/2.0 (proiect universitar)"
REPO_URL_DEFAULT = "https://github.com/AlexNeagu03/MEDE-U8-flood-causes"

# Variabile orare cerute de la Open-Meteo: nume -> (model preferat, model de rezervă)
# Precipitațiile și zăpada vin din era5_seamless (ca la CP1), restul din era5_land.
HOURLY_VARS = {
    "precipitation": ("era5_seamless", "era5_land"),
    "snowfall": ("era5_seamless", "era5_land"),
    "temperature_2m": ("era5_land", "era5_seamless"),
    "soil_moisture_0_to_7cm": ("era5_land", "era5_seamless"),
    "snow_depth": ("era5_land", "era5_seamless"),
}
SUM_VARS = ["precipitation", "snowfall"]                              # agregare zilnică = sumă
MEAN_VARS = ["temperature_2m", "soil_moisture_0_to_7cm", "snow_depth"]  # agregare zilnică = medie
HOURS_PER_DAY = 24

PRECIP_WINDOWS = (1, 3, 7, 30)

EUROPE = {
    "albania", "andorra", "austria", "belarus", "belgium", "bosnia and herzegovina", "bulgaria", "croatia", "cyprus",
    "czechia", "czech republic", "denmark", "estonia", "finland", "france", "germany", "greece", "hungary", "iceland",
    "ireland", "italy", "kosovo", "latvia", "liechtenstein", "lithuania", "luxembourg", "malta", "moldova",
    "republic of moldova", "monaco", "montenegro", "netherlands", "the netherlands", "north macedonia", "macedonia",
    "norway", "poland", "portugal", "romania", "russia", "san marino", "serbia", "slovakia", "slovenia", "spain",
    "sweden", "switzerland", "ukraine", "united kingdom", "uk", "vatican", "faroe islands", "gibraltar",
}

# Dicționar de trăsături: nume -> (grup, sursă, variabilă, unitate (None = din API), definiție)
FEATURES: dict[str, dict] = {
    "lat": dict(group="S1", source="Copernicus EMS", var="centroid", unit="grade",
                text="latitudinea centroidului activării"),
    "lon": dict(group="S1", source="Copernicus EMS", var="centroid", unit="grade",
                text="longitudinea centroidului activării"),
    "season_sin": dict(group="S1", source="Copernicus EMS", var="eventTime", unit="–",
                       text="sin(2π·zi_din_an/365,25), ziua evenimentului"),
    "season_cos": dict(group="S1", source="Copernicus EMS", var="eventTime", unit="–",
                       text="cos(2π·zi_din_an/365,25), ziua evenimentului"),
    "precip_1d_mm": dict(group="S2", source="ERA5 (seamless)", var="precipitation", unit=None,
                         text="precipitație cumulată în ziua evenimentului (fereastră de 1 zi)"),
    "precip_3d_mm": dict(group="S2", source="ERA5 (seamless)", var="precipitation", unit=None,
                         text="precipitație cumulată în ultimele 3 zile"),
    "precip_7d_mm": dict(group="S2", source="ERA5 (seamless)", var="precipitation", unit=None,
                         text="precipitație cumulată în ultimele 7 zile"),
    "precip_30d_mm": dict(group="S2", source="ERA5 (seamless)", var="precipitation", unit=None,
                          text="precipitație cumulată în ultimele 30 de zile"),
    "t2m_mean_7d_c": dict(group="S2", source="ERA5-Land", var="temperature_2m", unit=None,
                          text="temperatura medie a aerului (2 m), ultimele 7 zile"),
    "soil_moisture_antecedent": dict(group="S2", source="ERA5-Land", var="soil_moisture_0_to_7cm", unit=None,
                                     text="umiditatea solului 0–7 cm, media zilei dinaintea evenimentului"),
    "soil_moisture_30d_mean": dict(group="S2", source="ERA5-Land", var="soil_moisture_0_to_7cm", unit=None,
                                   text="umiditatea medie a solului 0–7 cm, ultimele 30 de zile"),
    "snowfall_30d_cm": dict(group="S2", source="ERA5 (seamless)", var="snowfall", unit=None,
                            text="ninsoare cumulată în ultimele 30 de zile"),
    "snow_depth_antecedent_m": dict(group="S2", source="ERA5-Land", var="snow_depth", unit=None,
                                    text="adâncimea zăpezii, media zilei dinaintea evenimentului"),
    "snow_depth_drop_7d_m": dict(group="S2", source="ERA5-Land", var="snow_depth", unit=None,
                                 text="PROXY de topire: max(0, adâncime[zi−8] − adâncime[zi−1]); include și tasarea/sublimarea"),
}
LOG_FEATURES = ["precip_1d_mm", "precip_3d_mm", "precip_7d_mm", "precip_30d_mm", "snowfall_30d_cm"]
S1_FEATURES = [f for f, m in FEATURES.items() if m["group"] == "S1"]
S2_FEATURES = [f for f, m in FEATURES.items() if m["group"] == "S2"]

NAVY, ORANGE = "#1B2A41", "#C8702A"


def log(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------------------------
def http_get_json(url: str, params: dict | None = None, retries: int = 5, timeout: int = 90) -> dict:
    """GET JSON cu reîncercări la 429/5xx/rețea. Erorile 4xx se ridică imediat, cu textul serverului."""
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params, safe=",")
    last: Exception | None = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            if e.code == 429 or e.code >= 500:
                last = RuntimeError(f"HTTP {e.code}: {body}")
                time.sleep(15 * (i + 1) if e.code == 429 else 3 * (i + 1))
                continue
            raise RuntimeError(f"HTTP {e.code} la {url[:160]} :: {body}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"Cerere eșuată după {retries} încercări: {url[:160]} ({last})")


# ----------------------------------------------------------------------------------------------
# S1: evenimente EMS
# ----------------------------------------------------------------------------------------------
def parse_point(wkt) -> tuple[float, float] | None:
    """'POINT (lon lat)' sau GeoJSON {'coordinates': [lon, lat]} -> (lat, lon)."""
    if isinstance(wkt, dict) and "coordinates" in wkt:
        lon, lat = wkt["coordinates"][:2]
        return float(lat), float(lon)
    if not isinstance(wkt, str):
        return None
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", wkt)
    if len(nums) < 2:
        return None
    lon, lat = float(nums[0]), float(nums[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _country_names(countries) -> list[str]:
    out = []
    for c in countries or []:
        if isinstance(c, dict):
            c = c.get("name") or c.get("short_name") or ""
        out.append(str(c))
    return out


def fetch_events_ems(since: str, until: str, http_get=http_get_json) -> pd.DataFrame:
    """Activări Rapid Mapping de tip Flood, în țări europene, cu eventTime în [since, until]."""
    rows, url, params = [], EMS_LIST_URL, {"limit": 100, "offset": 0}
    while url:
        data = http_get(url, params)
        for r in data.get("results", []):
            cat = r.get("category")
            cat = cat.get("name") if isinstance(cat, dict) else cat
            if not str(r.get("code", "")).startswith("EMSR") or "flood" not in str(cat or "").lower():
                continue
            names = _country_names(r.get("countries"))
            if not any(n.lower() in EUROPE for n in names):
                continue
            t = pd.to_datetime(r.get("eventTime") or r.get("activationTime"), errors="coerce", utc=True)
            pt = parse_point(r.get("centroid"))
            d0 = pd.NaT if pd.isna(t) else pd.Timestamp(t).tz_localize(None).normalize()
            rows.append({"event_id": r["code"], "name": r.get("name"), "country": "; ".join(names),
                         "lat": pt[0] if pt else np.nan, "lon": pt[1] if pt else np.nan, "d0": d0,
                         "n_aois": r.get("n_aois")})
        nxt = data.get("next")
        if nxt and nxt.startswith("http://"):
            nxt = "https://" + nxt[len("http://"):]
        url, params = nxt, None
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    lo, hi = pd.Timestamp(since), pd.Timestamp(until)
    df = df[df["d0"].isna() | ((df["d0"] >= lo) & (df["d0"] <= hi))]
    return df.sort_values("event_id").reset_index(drop=True)


def load_events_csv(path: Path) -> pd.DataFrame | None:
    """Citește un CSV cu evenimente (un rând per eveniment SAU un rând per eveniment×zi) și îl reduce la
    câte un rând per eveniment. Returnează None dacă fișierul nu are coloanele necesare."""
    try:
        df = pd.read_csv(path)
    except Exception:  # noqa: BLE001
        return None
    low = {c.lower().strip(): c for c in df.columns}

    def pick(*names):
        return next((low[n] for n in names if n in low), None)

    c_id = pick("event_id", "activation_code", "code")
    c_lat = pick("event_lat", "lat", "latitude")
    c_lon = pick("event_lon", "lon", "longitude")
    c_start = pick("start_date", "event_date", "eventtime", "event_time_utc", "event_time")
    c_day = pick("date")
    if not (c_id and c_lat and c_lon and (c_start or c_day)):
        return None
    c_name, c_ctry = pick("event_name", "name"), pick("country", "countries")
    c_cont = pick("continent")
    if c_cont is not None:
        df = df[df[c_cont].fillna("Europe").astype(str).str.lower() == "europe"]
    if df.empty:
        return None
    key = df[c_id].astype(str)
    out = pd.DataFrame({"event_id": key.groupby(key).first().index})
    out["lat"] = pd.to_numeric(df[c_lat], errors="coerce").groupby(key).first().reindex(out["event_id"]).to_numpy()
    out["lon"] = pd.to_numeric(df[c_lon], errors="coerce").groupby(key).first().reindex(out["event_id"]).to_numpy()
    dates = pd.to_datetime(df[c_start or c_day], errors="coerce", utc=True)
    d0 = dates.groupby(key).min().reindex(out["event_id"])
    out["d0"] = pd.to_datetime(d0.dt.tz_localize(None).dt.normalize().to_numpy())
    out["name"] = df[c_name].astype(str).groupby(key).first().reindex(out["event_id"]).to_numpy() if c_name else ""
    out["country"] = df[c_ctry].astype(str).groupby(key).first().reindex(out["event_id"]).to_numpy() if c_ctry else ""
    out["n_aois"] = np.nan
    return out.reset_index(drop=True)


def find_events(root: Path, explicit: str | None, since: str, until: str, http_get=http_get_json):
    """Returnează (events, descrierea sursei). Ordine: --events, CSV-ul CP1, alt CSV potrivit din data/, descărcare EMS."""
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    cands.append(root / "data" / "processed" / "joined_event_daily.csv")
    for sub in ("processed", "interim", "raw"):
        cands += sorted((root / "data" / sub).rglob("*.csv")) if (root / "data" / sub).exists() else []
    seen = set()
    for p in cands:
        if p in seen or not p.exists():
            continue
        seen.add(p)
        ev = load_events_csv(p)
        if ev is not None and len(ev) > 0:
            return ev, f"CSV local: {p.relative_to(root) if p.is_relative_to(root) else p}"
    log("Nu am găsit un CSV cu evenimente în data/. Descarc din API-ul public EMS "
        f"(Flood, Europa, {since} → {until}).")
    ev = fetch_events_ems(since, until, http_get)
    return ev, f"API EMS public-activations-info ({since} → {until})"


# ----------------------------------------------------------------------------------------------
# S2: meteo orar de la Open-Meteo
# ----------------------------------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_hourly(resp: dict, variables: list[str], model: str) -> pd.DataFrame:
    h = resp.get("hourly") or {}
    idx = pd.to_datetime(h.get("time", []))
    df = pd.DataFrame(index=idx)
    for v in variables:
        key = v if v in h else (f"{v}_{model}" if f"{v}_{model}" in h else None)
        vals = h[key] if key else [None] * len(idx)
        df[v] = pd.to_numeric(pd.Series(vals, index=idx), errors="coerce")
    return df


def _units(resp: dict, variables: list[str], model: str) -> dict:
    u = resp.get("hourly_units") or {}
    return {v: u.get(v) or u.get(f"{v}_{model}") for v in variables}


def om_call(cache_dir: Path | None, event_id: str, lat: float, lon: float, start: pd.Timestamp, end: pd.Timestamp,
            variables: list[str], model: str, http_get) -> dict:
    tag = hashlib.sha1(",".join(sorted(variables)).encode()).hexdigest()[:6]
    path = None
    if cache_dir is not None:
        path = cache_dir / f"{event_id}_{model}_{start:%Y%m%d}_{end:%Y%m%d}_{tag}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    params = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "start_date": f"{start:%Y-%m-%d}",
              "end_date": f"{end:%Y-%m-%d}", "hourly": ",".join(variables), "models": model, "timezone": "GMT"}
    resp = http_get(OM_ARCHIVE_URL, params)
    if isinstance(resp, dict) and resp.get("error"):
        raise RuntimeError(f"Open-Meteo: {resp.get('reason')}")
    if path is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(resp), encoding="utf-8")
    return resp


def fetch_event_hourly(ev, start: pd.Timestamp, end: pd.Timestamp, http_get, cache_dir: Path | None) -> dict:
    """Meteo orar pentru un eveniment: câte un apel per model; dacă o variabilă vine goală, încearcă modelul de rezervă."""
    hourly = pd.DataFrame()
    units, used, cells, nulls = {}, {}, {}, {}
    plan: dict[str, list[str]] = {}
    for v, (pref, _) in HOURLY_VARS.items():
        plan.setdefault(pref, []).append(v)

    def run(model: str, variables: list[str]):
        resp = om_call(cache_dir, ev.event_id, ev.lat, ev.lon, start, end, variables, model, http_get)
        df = parse_hourly(resp, variables, model)
        u = _units(resp, variables, model)
        if resp.get("latitude") is not None and resp.get("longitude") is not None:
            cells[model] = (float(resp["latitude"]), float(resp["longitude"]),
                            haversine_km(ev.lat, ev.lon, float(resp["latitude"]), float(resp["longitude"])))
        return df, u

    for model, variables in plan.items():
        df, u = run(model, variables)
        for v in variables:
            hourly[v] = df[v] if hourly.empty else df[v].reindex(hourly.index)
            units[v], used[v] = u.get(v), model
        if hourly.empty:
            hourly = df.copy()
    for v, (_, fb) in HOURLY_VARS.items():
        if hourly[v].isna().all():
            df, u = run(fb, [v])
            hourly[v] = df[v].reindex(hourly.index)
            units[v], used[v] = u.get(v), fb
    for v in HOURLY_VARS:
        nulls[v] = int(hourly[v].isna().sum())
    return {"hourly": hourly, "units": units, "used": used, "cells": cells, "nulls": nulls, "n_hours": len(hourly)}


def to_daily(hourly: pd.DataFrame) -> pd.DataFrame:
    """Orar UTC -> zilnic. Sumă pentru precipitații/ninsoare, medie pentru T, umiditate sol, adâncime zăpadă.
    O zi este validă doar dacă are toate cele 24 de valori orare; altfel NaN (nu se imputează)."""
    g = hourly.groupby(hourly.index.normalize())
    cnt = g.count()
    out = pd.DataFrame(index=cnt.index)
    for v in SUM_VARS:
        out[v] = g[v].sum(min_count=1)
    for v in MEAN_VARS:
        out[v] = g[v].mean()
    for v in HOURLY_VARS:
        out.loc[cnt[v] < HOURS_PER_DAY, v] = np.nan
    out.index.name = "date"
    return out


# ----------------------------------------------------------------------------------------------
# Trăsături
# ----------------------------------------------------------------------------------------------
def _wsum(s: pd.Series, d_end: pd.Timestamp, k: int) -> float:
    v = s.reindex(pd.date_range(d_end - pd.Timedelta(days=k - 1), d_end, freq="D"))
    return np.nan if v.isna().any() else float(v.sum())


def _wmean(s: pd.Series, d_end: pd.Timestamp, k: int) -> float:
    v = s.reindex(pd.date_range(d_end - pd.Timedelta(days=k - 1), d_end, freq="D"))
    return np.nan if v.isna().any() else float(v.mean())


def event_features(daily: pd.DataFrame, d0: pd.Timestamp, lat: float, lon: float, end_offset: int = 0) -> dict:
    d0 = pd.Timestamp(d0).normalize()
    d_end = d0 - pd.Timedelta(days=end_offset)
    doy = d0.dayofyear
    f = {"lat": float(lat), "lon": float(lon),
         "season_sin": math.sin(2 * math.pi * doy / 365.25), "season_cos": math.cos(2 * math.pi * doy / 365.25)}
    p = daily["precipitation"]
    for k in PRECIP_WINDOWS:
        f[f"precip_{k}d_mm"] = _wsum(p, d_end, k)
    f["t2m_mean_7d_c"] = _wmean(daily["temperature_2m"], d_end, 7)
    sm = daily["soil_moisture_0_to_7cm"]
    f["soil_moisture_antecedent"] = float(sm.get(d0 - pd.Timedelta(days=1), np.nan))
    f["soil_moisture_30d_mean"] = _wmean(sm, d_end, 30)
    f["snowfall_30d_cm"] = _wsum(daily["snowfall"], d_end, 30)
    sd = daily["snow_depth"]
    a, b = sd.get(d0 - pd.Timedelta(days=1), np.nan), sd.get(d0 - pd.Timedelta(days=8), np.nan)
    f["snow_depth_antecedent_m"] = float(a)
    f["snow_depth_drop_7d_m"] = np.nan if (pd.isna(a) or pd.isna(b)) else float(max(0.0, b - a))
    return f


def build_table(events: pd.DataFrame, http_get, cache_dir: Path | None, end_offset: int, max_events: int | None):
    """Un rând per eveniment: metadate + trăsături + status. Returnează (tabel, info despre aliniere, zilnic-exemplu)."""
    if max_events:
        events = events.head(max_events)
    rows, units, used_models, grid, nulls = [], {}, {}, [], {v: 0 for v in HOURLY_VARS}
    errors, n_hours, example = [], 0, None
    for i, ev in enumerate(events.itertuples(index=False), 1):
        base = {"event_id": ev.event_id, "name": getattr(ev, "name", ""), "country": getattr(ev, "country", ""),
                "d0": ev.d0, "status": "ok", "detail": ""}
        feats_nan = {f: np.nan for f in FEATURES}
        if pd.isna(ev.d0):
            rows.append({**base, "status": "no_date", **feats_nan})
            continue
        if pd.isna(ev.lat) or pd.isna(ev.lon):
            rows.append({**base, "status": "no_geometry", **feats_nan})
            continue
        try:
            start, end = ev.d0 - pd.Timedelta(days=30), ev.d0
            w = fetch_event_hourly(ev, start, end, http_get, cache_dir)
        except Exception as e:  # noqa: BLE001
            msg = f"{type(e).__name__}: {e}"[:300]
            errors.append({"event_id": ev.event_id, "error": msg})
            rows.append({**base, "status": "weather_error", "detail": msg, **feats_nan})
            if len(errors) <= 3:
                log(f"  ! {ev.event_id}: {msg}")
            continue
        units.update({k: v for k, v in w["units"].items() if v})
        for k, m in w["used"].items():
            used_models.setdefault(k, {}).setdefault(m, 0)
            used_models[k][m] += 1
        for k, n in w["nulls"].items():
            nulls[k] += n
        n_hours += w["n_hours"]
        cell = {"event_id": ev.event_id}
        for m, (la, lo, d) in w["cells"].items():
            cell[f"cell_lat_{m}"], cell[f"cell_lon_{m}"], cell[f"dist_km_{m}"] = la, lo, d
        grid.append(cell)
        daily = to_daily(w["hourly"])
        if example is None:
            example = (ev.event_id, ev.d0, w["hourly"].copy(), daily.copy())
        feats = event_features(daily, ev.d0, ev.lat, ev.lon, end_offset)
        rows.append({**base, **feats})
        if i % 5 == 0:
            log(f"  {i}/{len(events)} evenimente procesate")
        time.sleep(0.15)
    info = {"units": units, "used_models": used_models, "grid": pd.DataFrame(grid), "hourly_nulls": nulls,
            "n_hourly_values": n_hours, "errors": errors}
    return pd.DataFrame(rows), info, example


def finalize_matrix(tab: pd.DataFrame, max_missing_frac: float = 0.5):
    """Păstrează trăsăturile cu cel mult 50% valori lipsă, apoi scoate evenimentele cu orice valoare lipsă rămasă."""
    cand = tab[tab["status"] == "ok"]
    kept, dropped = [], []
    for f in FEATURES:
        frac = cand[f].isna().mean() if len(cand) else 1.0
        (dropped if frac > max_missing_frac else kept).append(f)
    tab = tab.copy()
    bad = tab["status"].eq("ok") & tab[kept].isna().any(axis=1)
    tab.loc[bad, "detail"] = tab.loc[bad, kept].apply(lambda r: ";".join(c for c in kept if pd.isna(r[c])), axis=1)
    tab.loc[bad, "status"] = "weather_incomplete"
    return tab, kept, dropped


def make_scaled(X: pd.DataFrame, feats: list[str]):
    """log1p pe mărimile cumulate (≥ 0), apoi standardizare (medie 0, abatere 1). Scalerul se potrivește pe toate rândurile
    din X, fiindcă la CP2 nu există încă split; la CP3 se refă pe antrenare."""
    T = X[feats].astype(float).copy()
    logged = [f for f in LOG_FEATURES if f in feats and (T[f] >= 0).all()]
    for f in logged:
        T[f] = np.log1p(T[f])
    mean, std = T.mean(), T.std(ddof=0)
    const = [f for f in feats if std[f] == 0 or pd.isna(std[f])]
    Z = (T - mean) / std.replace(0.0, 1.0)
    scaler = {"log1p": logged, "mean": {f: float(mean[f]) for f in feats}, "std": {f: float(std[f]) for f in feats},
              "constant_features": const, "fit_on": "toate rândurile din X (fără split la CP2)", "n_rows": int(len(T))}
    return Z, scaler


# ----------------------------------------------------------------------------------------------
# Statistici, corelații, PCA
# ----------------------------------------------------------------------------------------------
def describe(X: pd.DataFrame, feats: list[str], units: dict) -> pd.DataFrame:
    rows = []
    for f in feats:
        s = X[f].astype(float)
        v = s.dropna()
        meta = FEATURES[f]
        unit = meta["unit"] if meta["unit"] else units.get(meta["var"]) or ""
        rows.append({"feature": f, "grup": meta["group"], "sursa": meta["source"], "unitate": unit, "n": int(v.size),
                     "lipsa": int(s.isna().sum()), "medie": v.mean(), "abatere": v.std(ddof=0), "mediana": v.median(),
                     "min": v.min(), "p25": v.quantile(.25), "p75": v.quantile(.75), "max": v.max(),
                     "pct_zero": float((v == 0).mean() * 100)})
    return pd.DataFrame(rows)


def spearman(X: pd.DataFrame, feats: list[str]) -> pd.DataFrame:
    return X[feats].astype(float).corr(method="spearman")


def pca_baseline(Z: pd.DataFrame, feats: list[str], const: list[str]):
    use = [f for f in feats if f in S2_FEATURES and f not in const]
    if len(Z) < 5 or len(use) < 2:
        return None
    M = Z[use].to_numpy(dtype=float)
    M = M - M.mean(axis=0)
    _, S, Vt = np.linalg.svd(M, full_matrices=False)
    var = (S ** 2) / len(M)
    ratio = var / var.sum()
    comps = pd.DataFrame(Vt[:3].T, index=use, columns=["PC1", "PC2", "PC3"][:min(3, Vt.shape[0])])
    return {"features": use, "ratio": ratio, "loadings": comps}


# ----------------------------------------------------------------------------------------------
# Figuri
# ----------------------------------------------------------------------------------------------
def _heat(ax, mat: pd.DataFrame, title: str, vmin=-1, vmax=1, fs=7):
    im = ax.imshow(mat.to_numpy(dtype=float), vmin=vmin, vmax=vmax, cmap="RdBu_r", aspect="auto")
    ax.set_xticks(range(mat.shape[1]), labels=list(mat.columns), rotation=55, ha="right", fontsize=fs)
    ax.set_yticks(range(mat.shape[0]), labels=list(mat.index), fontsize=fs)
    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            v = mat.iat[i, j]
            if not pd.isna(v):
                ax.text(j, i, f"{v:.2f}", ha="center", va="center", fontsize=fs - 1,
                        color="white" if abs(v) > 0.6 else "black")
    ax.set_title(title, fontsize=fs + 2)
    return im


def make_figures(out: Path, X, Z, feats, stats, corr, cross, pca, example, end_offset, tag):
    figs = []
    n = len(X)
    # 1. distribuții, grupate pe sursă
    cols = 5
    rows = math.ceil(len(feats) / cols)
    fig, axes = plt.subplots(rows, cols, figsize=(14, 2.5 * rows))
    for ax, f in zip(np.array(axes).ravel(), feats):
        meta = FEATURES[f]
        unit = stats.loc[stats.feature == f, "unitate"].iloc[0]
        ax.hist(X[f].dropna(), bins=min(12, max(4, n // 3)), color=ORANGE if meta["group"] == "S1" else NAVY)
        ax.set_title(f"[{meta['group']}] {f}\n({unit})", fontsize=8)
        ax.tick_params(labelsize=7)
    for ax in np.array(axes).ravel()[len(feats):]:
        ax.axis("off")
    fig.suptitle(f"Distribuțiile trăsăturilor, grupate pe sursă (n={n}){tag}", fontsize=11)
    fig.tight_layout()
    fig.savefig(out / "fig_distributions.png", dpi=150)
    plt.close(fig)
    figs.append("fig_distributions.png")
    # 2. corelații Spearman complete
    fig, ax = plt.subplots(figsize=(9, 8))
    im = _heat(ax, corr, f"Corelația Spearman, toate trăsăturile (n={n}){tag}")
    n1 = sum(1 for f in feats if f in S1_FEATURES)
    ax.axhline(n1 - .5, color="k", lw=1)
    ax.axvline(n1 - .5, color="k", lw=1)
    fig.colorbar(im, ax=ax, shrink=.8)
    fig.tight_layout()
    fig.savefig(out / "fig_corr_all.png", dpi=150)
    plt.close(fig)
    figs.append("fig_corr_all.png")
    # 3. corelații între surse (S2 pe rânduri × S1 pe coloane), lizibilă pe slide
    if cross is not None and cross.size:
        fig, ax = plt.subplots(figsize=(5.0, 3.0))
        im = _heat(ax, cross.T, f"S2 (ERA5) × S1 (EMS), Spearman, n={n}{tag}", fs=8)
        ax.set_xticks(range(cross.shape[0]), labels=list(cross.index), rotation=30, ha="right", fontsize=8)
        fig.colorbar(im, ax=ax, shrink=.9)
        fig.tight_layout()
        fig.savefig(out / "fig_corr_cross_source.png", dpi=220)
        plt.close(fig)
        figs.append("fig_corr_cross_source.png")
    # 4. PCA
    if pca is not None:
        fig, axes = plt.subplots(1, 2, figsize=(11, 3.8))
        r = pca["ratio"]
        axes[0].bar(range(1, len(r) + 1), r * 100, color=NAVY)
        axes[0].plot(range(1, len(r) + 1), np.cumsum(r) * 100, "o-", color=ORANGE)
        axes[0].set_xlabel("Componenta")
        axes[0].set_ylabel("% din varianță (bare) / cumulat (linie)")
        axes[0].set_title(f"Scree, PCA pe S2 scalat{tag}", fontsize=9)
        L = pca["loadings"][["PC1", "PC2"]]
        L.plot.barh(ax=axes[1], color=[NAVY, ORANGE], width=.8)
        axes[1].tick_params(labelsize=7)
        axes[1].set_title("Loadings PC1, PC2", fontsize=9)
        fig.tight_layout()
        fig.savefig(out / "fig_pca.png", dpi=150)
        plt.close(fig)
        figs.append("fig_pca.png")
    # 5. exemplu de aliniere: orar -> zilnic -> ferestre
    if example is not None:
        eid, d0, hourly, daily = example
        fig, axes = plt.subplots(2, 1, figsize=(10, 5), sharex=True)
        axes[0].bar(hourly.index, hourly["precipitation"].fillna(0), width=1 / 24, color=NAVY)
        axes[0].set_ylabel("mm/oră")
        axes[0].set_title(f"Exemplu {eid}: precipitații orare (UTC){tag}", fontsize=9)
        axes[1].bar(daily.index + pd.Timedelta(hours=12), daily["precipitation"], width=.9, color=ORANGE)
        axes[1].set_ylabel("mm/zi")
        axes[1].set_title("după agregare zilnică (sumă, doar zile cu 24/24 ore)", fontsize=9)
        d_end = d0 - pd.Timedelta(days=end_offset)
        for k, c in zip(PRECIP_WINDOWS, ["#2E8B57", "#8B4513", "#7B68EE", "#999999"]):
            axes[1].axvspan(d_end - pd.Timedelta(days=k - 1), d_end + pd.Timedelta(days=1), color=c, alpha=.12,
                            label=f"fereastra de {k} zile")
        axes[1].axvline(d0 + pd.Timedelta(hours=12), color="r", ls="--", lw=1, label="ziua evenimentului")
        axes[1].legend(fontsize=7, loc="upper left")
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(out / "fig_alignment_example.png", dpi=150)
        plt.close(fig)
        figs.append("fig_alignment_example.png")
    return figs


# ----------------------------------------------------------------------------------------------
# Rapoarte
# ----------------------------------------------------------------------------------------------
def md_table(df: pd.DataFrame, fmt: dict | None = None) -> str:
    fmt = fmt or {}
    head = "| " + " | ".join(df.columns) + " |\n|" + "---|" * len(df.columns)
    body = []
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            if isinstance(v, (float, np.floating)):
                cells.append("–" if pd.isna(v) else (fmt.get(c, "{:.3g}")).format(v))
            else:
                cells.append("" if v is None else str(v))
        body.append("| " + " | ".join(cells) + " |")
    return head + "\n" + "\n".join(body)


def top_cross_pair(cross: pd.DataFrame):
    best = None
    for a in cross.index:
        for b in cross.columns:
            v = cross.loc[a, b]
            if pd.notna(v) and (best is None or abs(v) > abs(best[2])):
                best = (a, b, float(v))
    return best


def summarize(tab, kept, dropped, info, stats, corr, cross, pca, params, source_desc, tag):
    n_in = len(tab)
    n_ok = int((tab["status"] == "ok").sum())
    st = {k: int(v) for k, v in tab["status"].value_counts().items()}
    g = info["grid"]
    dist = {}
    for m in ("era5_land", "era5_seamless"):
        c = f"dist_km_{m}"
        if c in g.columns and g[c].notna().any():
            dist[m] = {"mediana_km": float(g[c].median()), "max_km": float(g[c].max())}
    cross_pairs = int((cross.abs() >= 0.5).to_numpy().sum()) if cross is not None else 0
    dates = pd.to_datetime(tab["d0"], errors="coerce")
    return {
        "version": __version__, "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "demo": bool(tag), "events_source": source_desc, "params": params, "n_events_input": n_in, "n_in_X": n_ok,
        "pct_in_X": round(100 * n_ok / n_in, 1) if n_in else 0.0, "status_counts": st,
        "n_features": len(kept), "features_kept": kept, "features_dropped_missing": dropped,
        "n_S1": sum(1 for f in kept if f in S1_FEATURES), "n_S2": sum(1 for f in kept if f in S2_FEATURES),
        "date_min": None if dates.isna().all() else dates.min().date().isoformat(),
        "date_max": None if dates.isna().all() else dates.max().date().isoformat(),
        "grid_distance": dist, "units": info["units"], "models_used": info["used_models"],
        "hourly_nulls": info["hourly_nulls"], "n_hourly_values": info["n_hourly_values"],
        "constant_features": [f for f in kept if stats.loc[stats.feature == f, "abatere"].iloc[0] == 0],
        "pct_zero": {r.feature: round(float(r.pct_zero), 1) for r in stats.itertuples()},
        "top_cross_source_pair": top_cross_pair(cross) if cross is not None and cross.size else None,
        "cross_pairs_abs_ge_0_5": cross_pairs,
        "pca_ratio": None if pca is None else [float(x) for x in pca["ratio"][:3]],
        "errors_sample": info["errors"][:5],
        "environment": {"python": sys.version.split()[0], "platform": platform.platform(), "pandas": pd.__version__,
                        "numpy": np.__version__},
    }


def write_docs(root: Path, out: Path, S: dict, stats, dictionary, corr, cross, tag):
    u = S["units"]
    md = []
    if tag:
        md += ["> **DEMO — DATE SINTETICE.** Numerele nu descriu inundații reale.", ""]
    md += [f"# CP2 — Alinierea surselor și matricea de trăsături (U8, Q8.1)", "",
           f"Generat cu `python run_cp2.py` (v{S['version']}) la {S['generated_utc']}. Evenimente: {S['events_source']}.", "",
           "## 1. Cum am adus sursele pe aceeași unitate și același pas de timp", "",
           "| Aspect | Decizia | Cifre din rulare |", "|---|---|---|",
           f"| Unitatea | evenimentul de inundație = o activare EMS Rapid Mapping de tip Flood | {S['n_events_input']} evenimente de intrare |",
           "| Grid (spațial) | centroidul EMS → celula cea mai apropiată; fără reproiectare, fără medie pe zonă. "
           "Precipitații/ninsoare: `era5_seamless`; temperatură, umiditate sol, adâncime zăpadă: `era5_land` (0,1°) | "
           + "; ".join(f"{m}: mediană {d['mediana_km']:.1f} km, max {d['max_km']:.1f} km" for m, d in S["grid_distance"].items()) + " |",
           "| Agregare (temporal) | orar UTC → zilnic: **sumă** pentru precipitații și ninsoare, **medie** pentru temperatură, umiditate "
           f"sol, adâncime zăpadă. O zi e validă doar cu 24/24 ore | {S['n_hourly_values']} valori orare procesate |",
           f"| Ferestre | 1/3/7/30 zile care se termină la ziua evenimentului − {S['params']['end_offset']} zile; umiditatea "
           "antecedentă = media zilei dinaintea evenimentului | – |",
           "| Interpolare | niciuna făcută de noi (celula returnată de API, cu distanța măsurată; fără reeșantionare) | – |",
           "| Goluri | niciun fel de imputare: zi incompletă → NaN → fereastră NaN → eveniment scos din X, cu motivul în `status` | "
           + ", ".join(f"{k}: {v}" for k, v in S["status_counts"].items()) + " |",
           "| Scalare | `log1p` pe mărimile cumulate (precipitații, ninsoare), apoi standardizare; parametri în `scaler.json` | "
           f"log1p pe: {', '.join(S['scaler']['log1p']) or '–'} |", "",
           f"Valorile lipsă din API (ore): {', '.join(f'{k}: {v}' for k, v in S['hourly_nulls'].items())}.", "",
           "## 2. Matricea finală unitate × trăsături",
           "", f"**X are {S['n_in_X']} evenimente × {S['n_features']} trăsături** "
           f"({S['n_S1']} din S1 – EMS, {S['n_S2']} din S2 – ERA5). Fișiere: `X_features.csv` (valori brute), `X_scaled.csv`, "
           "`scaler.json`, `feature_dictionary.csv`.", ""]
    if S["features_dropped_missing"]:
        md += [f"Trăsături scoase (peste 50% valori lipsă): {', '.join(S['features_dropped_missing'])}.", ""]
    md += ["### Dicționarul trăsăturilor (grupat pe sursă)", "", md_table(dictionary), "",
           "## 3. Statistici descriptive", "", md_table(stats[["feature", "grup", "unitate", "n", "lipsa", "medie", "mediana",
                                                            "min", "max", "pct_zero"]]), ""]
    if cross is not None and cross.size:
        tp = S["top_cross_source_pair"]
        md += ["## 4. Corelații între surse (Spearman, S1 × S2)", "",
               f"Cea mai mare corelație între surse: `{tp[0]}` – `{tp[1]}`, ρ = {tp[2]:.2f}. "
               f"Perechi cu |ρ| ≥ 0,5: {S['cross_pairs_abs_ge_0_5']} din {cross.size}. "
               f"Cu n = {S['n_in_X']}, valorile sunt orientative și nu arată cauzalitate.", ""]
    if S["pca_ratio"]:
        r = S["pca_ratio"]
        md += ["## 5. PCA de bază (doar S2, scalat)", "",
               f"PC1 explică {100 * r[0]:.0f}% din varianță, PC2 {100 * r[1]:.0f}%" +
               (f", PC3 {100 * r[2]:.0f}%" if len(r) > 2 else "") + ". Este un baseline, nu o grupare.", ""]
    md += ["## Limite", "",
           "- n este mic: corelațiile și PCA sunt descriptive.",
           "- Valorile sunt din celula meteo cea mai apropiată de centroid, nu media pe zona inundată.",
           "- `snow_depth_drop_7d_m` este un proxy de topire și include tasarea/sublimarea zăpezii.",
           "- API-ul Open-Meteo poate aplica o corecție de altitudine la temperatură; detaliul nu a fost verificat aici: "
           "citește documentația Historical Weather API și notează-l în data card.",
           "- Activările EMS nu sunt un eșantion aleator al inundațiilor europene.", "",
           "## Cum se reproduce", "", "```bash", "pip install pandas numpy matplotlib python-pptx", "python run_cp2.py", "```"]
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / ("CP2_alignment_and_features_DEMO.md" if tag else "CP2_alignment_and_features.md")).write_text(
        "\n".join(md), encoding="utf-8")


# ----------------------------------------------------------------------------------------------
# Prezentarea CP2_U8.pptx (completată automat)
# ----------------------------------------------------------------------------------------------
def build_pptx(path: Path, S: dict, stats: pd.DataFrame, cross_png: Path | None, repo_url: str, tag: str):
    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.enum.text import MSO_ANCHOR
        from pptx.oxml.ns import qn
        from pptx.util import Inches, Pt
        from lxml import etree
    except ImportError:
        log("! python-pptx lipsește: pip install python-pptx  (restul fișierelor au fost generate)")
        return False

    C_NAVY, C_GREY, C_OR = RGBColor(0x1B, 0x2A, 0x41), RGBColor(0x6B, 0x76, 0x84), RGBColor(0xC8, 0x70, 0x2A)
    C_BEIGE, C_BG, C_WHITE, C_LIGHT = (RGBColor(0xE9, 0xE3, 0xD6), RGBColor(0xF4, 0xF0, 0xE7), RGBColor(255, 255, 255),
                                      RGBColor(0xC9, 0xD1, 0xDC))
    prs = Presentation()
    prs.slide_width, prs.slide_height = 9144000, 5143500

    def slide():
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = C_BG
        return s

    def tb(s, x, y, w, h, anchor=MSO_ANCHOR.TOP):
        t = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = t.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        tf.vertical_anchor = anchor
        return t

    def para(tf, text, size=10, color=C_GREY, bold=False, after=4, first=False, font=None, spc=None):
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        pPr = p._p.get_or_add_pPr()
        pPr.set("marL", "0")
        pPr.set("indent", "0")
        etree.SubElement(pPr, qn("a:buNone"))
        p.space_after = Pt(after)
        for part in re.split(r"(\*\*.*?\*\*)", text):
            if not part:
                continue
            r = p.add_run()
            b = part.startswith("**")
            r.text = part[2:-2] if b else part
            r.font.size, r.font.bold = Pt(size), (b or bold)
            r.font.color.rgb = color if not b else (C_NAVY if color == C_GREY else color)
            if font:
                r.font.name = font
            if spc:
                r._r.get_or_add_rPr().set("spc", str(spc))

    def header(s, kicker, title, size=24, h=0.6):
        t = tb(s, 0.6, 0.4, 8.8, 0.3, MSO_ANCHOR.MIDDLE)
        para(t.text_frame, kicker, 9, C_OR, first=True, after=0, spc=200)
        t = tb(s, 0.6, 0.78, 8.8, h, MSO_ANCHOR.MIDDLE)
        para(t.text_frame, title, size, C_NAVY, first=True, after=0, font="Cambria")

    def footer(s, text):
        t = tb(s, 0.6, 5.2, 8.8, 0.3, MSO_ANCHOR.MIDDLE)
        para(t.text_frame, text, 8.5, C_GREY, first=True, after=0)

    def box(s, x, y, w, h, fill):
        b = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        b.fill.solid()
        b.fill.fore_color.rgb = fill
        b.line.fill.background()
        b.shadow.inherit = False

    n_in, n_x, d = S["n_events_input"], S["n_in_X"], S["n_features"]
    pct = S["pct_in_X"]
    bad = {k: v for k, v in S["status_counts"].items() if k != "ok"}
    bad_txt = ", ".join(f"{v} {k}" for k, v in bad.items()) or "niciunul"
    gd = S["grid_distance"]
    gtxt = "; ".join(f"{m.replace('era5_', 'ERA5-')}: mediană {x['mediana_km']:.0f} km, max {x['max_km']:.0f} km"
                     for m, x in gd.items()) or "–"
    proxy = "snow_depth_drop_7d_m" in S["features_kept"]

    # ---- slide 1
    s1 = slide()
    header(s1, f"MEDE · CP2 · TRĂSĂTURI ȘI ALINIERE · SĂPTĂMÂNA 6{tag}", "Alexandru Neagu · U8 · Cauzele inundațiilor europene")
    t = tb(s1, 0.6, 1.55, 4.25, 0.8)
    para(t.text_frame, "Întrebarea mea", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Q8.1 — Inundațiile din Europa se grupează după cauză (ploaie intensă / fluvial / topire)?", after=0)
    t = tb(s1, 0.6, 2.42, 4.25, 1.6)
    para(t.text_frame, "Unitatea și sursele", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Evenimentul de inundație (1 rând = 1 activare EMS Flood din Europa) → **S1** Copernicus EMS + **S2** "
         "ERA5-Land / ERA5 (prin API-ul Open-Meteo); pas de timp: o zi (UTC), ferestre de 1–30 zile până la ziua evenimentului.",
         size=9.5, after=3)
    para(t.text_frame, "De ce ambele: EMS spune ce a fost inundat, când și unde; ERA5 spune ce a precedat evenimentul.",
         size=9.5, after=0)
    t = tb(s1, 0.6, 4.15, 4.25, 0.9)
    para(t.text_frame, "Cui îi folosește răspunsul", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Hidrologului / planificatorului de risc: ce înseamnă „clusterul 3” — de ex. evenimente cu sol saturat "
         "și topire, unde avertizarea se bazează pe zăpadă, nu pe ploaie.", size=9.5, after=0)
    box(s1, 5.1, 1.55, 4.3, 3.0, C_BEIGE)
    t = tb(s1, 5.3, 1.72, 3.9, 2.75)
    para(t.text_frame, "Unde am ajuns", 11, C_NAVY, True, first=True, after=5)
    para(t.text_frame, "**Etapa curentă:** trăsături (surse aliniate → matrice X)", size=9.5, after=5)
    para(t.text_frame, f"**Făcut de la CP1:** {n_in} evenimente de intrare → **{n_x} în X ({pct:.0f}%)**; X are {n_x} × {d} "
         f"trăsături ({S['n_S1']} din S1, {S['n_S2']} din S2); statistici descriptive, corelații între surse și PCA de bază.",
         size=9.5, after=5)
    chg = ("meteo prin API-ul Open-Meteo (ERA5-Land / ERA5), fără cont CDS" +
           ("; topirea zăpezii = proxy din adâncimea zăpezii, nu variabila „snowmelt”" if proxy else ""))
    para(t.text_frame, f"**Ce am schimbat față de plan:** {chg}.", size=9.5, after=5)
    para(t.text_frame, "**Următorul pas:** CP3 — harta relațiilor dintre trăsături + protocolul (split, scalare pe antrenare).",
         size=9.5, after=0)
    footer(s1, "Slide 1 din 3 · Fișier Moodle: CP2_U8.pdf · Prezentare: 3 minute")

    # ---- slide 2
    s2 = slide()
    header(s2, f"DOVADA ETAPEI · ALINIERE ȘI MATRICEA UNITATE × TRĂSĂTURI{tag}",
           f"Două surse, un singur pas zilnic: X are {n_x} evenimente × {d} trăsături, grupate pe sursă", size=16, h=0.5)
    # tabel cu statistici descriptive, grupat pe sursă
    kept = S["features_kept"]
    by = stats.set_index("feature")
    rows = [("Trăsătură", "Unit.", "n", "Mediană", "Min – max", "% zero")]
    marks = []
    for grp, label in (("S1", "S1 · Copernicus EMS (context)"), ("S2", "S2 · ERA5-Land / ERA5 (meteo)")):
        fs = [f for f in kept if FEATURES[f]["group"] == grp]
        if not fs:
            continue
        marks.append(len(rows))
        rows.append((label, "", "", "", "", ""))
        for f in fs:
            r = by.loc[f]
            rows.append((f, str(r.unitate), f"{int(r.n)}", f"{r.mediana:.3g}", f"{r['min']:.3g} – {r['max']:.3g}",
                         f"{r.pct_zero:.0f}"))
    colw = [1.85, 0.55, 0.3, 0.6, 1.0, 0.45]
    rh = 0.185
    gt = s2.shapes.add_table(len(rows), len(colw), Inches(0.6), Inches(1.4), Inches(sum(colw)), Inches(rh * len(rows)))
    tbl = gt.table
    tbl._tbl.tblPr.set("bandRow", "0")
    tbl._tbl.tblPr.set("firstRow", "0")
    for j, w in enumerate(colw):
        tbl.columns[j].width = Inches(w)
    for i, row in enumerate(rows):
        tbl.rows[i].height = Inches(rh)
        for j, val in enumerate(row):
            c = tbl.cell(i, j)
            c.margin_left = c.margin_right = Inches(0.04)
            c.margin_top = c.margin_bottom = Inches(0.01)
            c.vertical_anchor = MSO_ANCHOR.MIDDLE
            c.fill.solid()
            head, grp_row = i == 0, i in marks
            c.fill.fore_color.rgb = C_NAVY if head else (C_BEIGE if grp_row else (C_WHITE if i % 2 else C_BG))
            p = c.text_frame.paragraphs[0]
            r = p.add_run()
            r.text = val
            r.font.size = Pt(7)
            r.font.bold = head or grp_row or j == 0
            r.font.color.rgb = C_WHITE if head else (C_NAVY if (grp_row or j == 0) else C_GREY)
        if i in marks:
            tbl.cell(i, 0).merge(tbl.cell(i, len(colw) - 1))
    # coloana dreaptă
    x0 = 0.6 + sum(colw) + 0.2
    w0 = 9.4 - x0
    t = tb(s2, x0, 1.4, w0, 1.3)
    para(t.text_frame, "Cum am adus sursele pe același pas", 10, C_NAVY, True, first=True, after=3)
    for line in [
        f"**Grid:** centroid EMS → celula cea mai apropiată returnată de API ({gtxt}); fără interpolare proprie.",
        "**Agregare:** orar UTC → zilnic: sumă (ploaie, ninsoare), medie (T, sol, zăpadă); zi validă doar cu 24/24 ore.",
        f"**Ferestre:** 1/3/7/30 zile până la ziua evenimentului − {S['params']['end_offset']}.",
        f"**Goluri:** fără imputare; fereastră cu zi lipsă → eveniment scos ({bad_txt}).",
        "**Scalare:** log1p pe cumulate + standardizare.",
    ]:
        para(t.text_frame, line, size=7, after=2)
    if cross_png and cross_png.exists():
        s2.shapes.add_picture(str(cross_png), Inches(x0), Inches(2.72), width=Inches(w0))
    tp = S["top_cross_source_pair"]
    t = tb(s2, 0.6, 4.66, 8.8, 0.45)
    pca_txt = (f" PC1+PC2 explică {100 * (S['pca_ratio'][0] + S['pca_ratio'][1]):.0f}% din varianța S2."
               if S["pca_ratio"] and len(S["pca_ratio"]) > 1 else "")
    seas = (" (așteptat: sezonul determină temperatura)" if tp and tp[0].startswith("season") and tp[1].startswith("t2m") else "")
    meaning = (f"**Ce înseamnă:** n={n_x} e mic, deci corelațiile sunt orientative; "
               + (f"cea mai mare între surse: {tp[0]} – {tp[1]}, ρ={tp[2]:.2f}{seas}." if tp else "")
               + pca_txt)
    para(t.text_frame, meaning, size=8, after=0)
    footer(s2, f"Slide 2 din 3 · Repo: {repo_url} · detalii: docs/CP2_alignment_and_features.md")

    # ---- slide 3
    s3 = slide()
    header(s3, f"BLOCAJE ȘI URMĂTOARELE DOUĂ SĂPTĂMÂNI · CP3{tag}", "Blocaje și planul până la CP3")
    t = tb(s3, 0.6, 1.55, 4.25, 3.4)
    para(t.text_frame, "Blocaje / riscuri", 11, C_NAVY, True, first=True, after=5)
    snow_zero = [f for f in kept if f.startswith(("snowfall", "snow_depth")) and S["pct_zero"].get(f, 0) >= 80]
    items = [
        f"**1. n mic ({n_x} evenimente)** → corelațiile și PCA sunt descriptive; nu trag concluzii despre cauze → "
        "propun extinderea setului EMS la mai multe luni (am nevoie de acordul titularului).",
        "**2. Fără etichetă de cauză în EMS** → subtipul și textul rapoartelor servesc doar la interpretare.",
        f"**3. Rezoluția meteo** ({gtxt}) față de zona inundată → centroid vs. medie pe zonă; testez la CP3.",
    ]
    if snow_zero:
        items.append(f"**4. Zăpadă aproape constantă** ({', '.join(snow_zero)}: ≥80% zerouri) → trăsăturile nivale nu "
                     "separă evenimentele din sezonul cald; verific după extinderea setului.")
    elif bad:
        items.append(f"**4. Evenimente scoase din X:** {bad_txt} → păstrez regula strictă, fără imputare.")
    for it in items:
        para(t.text_frame, it, size=9, after=4)
    box(s3, 5.1, 1.55, 4.3, 3.0, C_NAVY)
    t = tb(s3, 5.3, 1.72, 3.9, 2.75)
    para(t.text_frame, "Planul pe 2 săptămâni", 11, C_OR, True, first=True, after=5)
    for it in [
        "**Săpt. 7:** harta relațiilor dintre trăsături (Spearman + informație mutuală), grupuri de trăsături redundante, "
        "decizia centroid vs. medie pe zonă.",
        "**Săpt. 8:** protocolul de evaluare (split, scalare doar pe antrenare, baseline PCA vs. clustering) și rularea lui.",
        "**La CP3 arăt:** harta relațiilor + protocolul.",
        f"**Repo:** {repo_url}",
    ]:
        para(t.text_frame, it, color=C_LIGHT, size=9, after=5)
    footer(s3, "Slide 3 din 3 · Întrebare pentru profesor: pot extinde setul EMS peste cele "
               f"{n_in} evenimente actuale pentru a depăși n={n_x}?")
    prs.save(path)
    return True


# ----------------------------------------------------------------------------------------------
# DEMO: server Open-Meteo / EMS simulat (DATE SINTETICE)
# ----------------------------------------------------------------------------------------------
def make_fake_http():
    rng = np.random.default_rng(11)
    events = []
    for i in range(1, 27):
        d = pd.Timestamp("2024-05-14") + pd.Timedelta(days=int(rng.integers(0, 230)))
        events.append({"code": f"EMSR{800 + i}", "countries": [["Romania", "Italy", "Germany", "Spain", "Greece"][i % 5]],
                       "eventTime": d.strftime("%Y-%m-%dT%H:00:00"), "name": f"Inundație sintetică {i}",
                       "centroid": f"POINT ({rng.uniform(-8, 28):.5f} {rng.uniform(38, 55):.5f})",
                       "activationTime": d.strftime("%Y-%m-%dT%H:30:00"), "category": "Flood", "n_aois": int(rng.integers(1, 5))})
    events.append({**events[0], "code": "EMSR899", "countries": ["Nepal"]})
    events.append({**events[0], "code": "EMSR898", "category": "Wildfire"})

    def get(url, params=None):
        if url.startswith(EMS_LIST_URL):
            return {"count": len(events), "next": None, "previous": None, "results": events}
        p = params or {}
        model = p["models"]
        snap = 0.1 if model == "era5_land" else 0.25
        lat, lon = round(float(p["latitude"]) / snap) * snap, round(float(p["longitude"]) / snap) * snap
        idx = pd.date_range(p["start_date"], pd.Timestamp(p["end_date"]) + pd.Timedelta(hours=23), freq="60min")
        seed = int(hashlib.sha1(f"{lat:.2f}{lon:.2f}{p['end_date']}".encode()).hexdigest()[:8], 16)
        r = np.random.default_rng(seed)
        n = len(idx)
        doy = idx.dayofyear.to_numpy()
        warm = np.cos(2 * np.pi * (doy - 200) / 365.25)
        t2m = 8 + 12 * warm + r.normal(0, 2, n)
        rain = np.where(r.random(n) < 0.12, r.gamma(1.2, 1.5, n), 0.0)
        rain[-24:] += np.where(r.random(24) < 0.4, r.gamma(2, 4, 24), 0.0)
        snow = np.where(t2m < 1, rain * 0.9, 0.0)
        depth = np.clip(np.cumsum(snow * 0.01) - np.cumsum(np.where(t2m > 2, 0.0004, 0)), 0, None)
        soil = np.clip(0.25 + 0.01 * np.cumsum(rain - 0.3) / 24 + r.normal(0, 0.003, n), 0.1, 0.5)
        data = {"temperature_2m": t2m, "precipitation": rain, "snowfall": snow * 0.7, "snow_depth": depth,
                "soil_moisture_0_to_7cm": soil}
        units = {"temperature_2m": "°C", "precipitation": "mm", "snowfall": "cm", "snow_depth": "m",
                 "soil_moisture_0_to_7cm": "m³/m³"}
        want = p["hourly"].split(",")
        hourly = {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in idx]}
        for v in want:
            vals = [None if (model == "era5_land" and v == "precipitation") else float(x) for x in data[v]]
            hourly[v] = vals
        if p["end_date"].endswith("-17") and "soil_moisture_0_to_7cm" in want:   # gol simulat pe câteva evenimente
            hourly["soil_moisture_0_to_7cm"][10:40] = [None] * 30
        return {"latitude": lat, "longitude": lon, "elevation": 120.0, "hourly_units": {"time": "iso8601", **{v: units[v] for v in want}},
                "hourly": hourly}

    return get


# ----------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------
def run(args) -> dict:
    root = Path(args.root).resolve()
    tag = " [DEMO — DATE SINTETICE]" if args.demo else ""
    out = root / "outputs" / ("cp2_demo" if args.demo else "cp2")
    out.mkdir(parents=True, exist_ok=True)
    http_get = make_fake_http() if args.demo else http_get_json
    cache = None if args.demo else root / "data" / "raw" / "openmeteo"

    log(f"== CP2 U8 · v{__version__}{tag} ==")
    events, src = find_events(root, args.events, args.since, args.until, http_get)
    if events is None or events.empty:
        raise SystemExit("Nu am găsit niciun eveniment. Rulează cu --events calea\\către\\evenimente.csv sau verifică rețeaua.")
    events = events.drop_duplicates("event_id").reset_index(drop=True)
    log(f"Evenimente: {len(events)} ({src})")
    log("Descarc meteo orar de la Open-Meteo (o cerere per eveniment și model; se salvează în cache)…" if not args.demo
        else "DEMO: meteo sintetic, fără rețea.")
    tab, info, example = build_table(events, http_get, cache, args.end_offset, args.max_events)
    tab, kept, dropped = finalize_matrix(tab)
    ok = tab[tab["status"] == "ok"].reset_index(drop=True)
    if len(ok) < 3:
        tab.to_csv(out / "events_cp2.csv", index=False, encoding="utf-8")
        err = tab["detail"][tab["status"] == "weather_error"].head(3).tolist()
        raise SystemExit(f"Prea puține evenimente complete ({len(ok)}). Statusuri: {tab['status'].value_counts().to_dict()}. "
                         f"Primele erori: {err}. Detalii în {out / 'events_cp2.csv'}.")
    log(f"X: {len(ok)} evenimente × {len(kept)} trăsături (din {len(tab)} de intrare)")

    Xraw = ok[["event_id", "name", "country", "d0"] + kept]
    Z, scaler = make_scaled(Xraw, kept)
    stats = describe(Xraw, kept, info["units"])
    corr = spearman(Xraw, kept)
    s1k, s2k = [f for f in kept if f in S1_FEATURES], [f for f in kept if f in S2_FEATURES]
    cross = corr.loc[s1k, s2k] if s1k and s2k else None
    pca = pca_baseline(Z, kept, scaler["constant_features"])

    dictionary = pd.DataFrame([{"feature": f, "grup": FEATURES[f]["group"], "sursa": FEATURES[f]["source"],
                                "variabila_API": FEATURES[f]["var"],
                                "unitate": FEATURES[f]["unit"] or info["units"].get(FEATURES[f]["var"], ""),
                                "definitie": FEATURES[f]["text"],
                                "transformare": "log1p + standardizare" if f in scaler["log1p"] else "standardizare"}
                               for f in kept])
    params = {"end_offset": args.end_offset, "windows_days": list(PRECIP_WINDOWS), "max_events": args.max_events,
              "hourly_vars": {k: v[0] for k, v in HOURLY_VARS.items()}, "demo": bool(args.demo)}
    S = summarize(tab, kept, dropped, info, stats, corr, cross, pca, params, src, tag)
    S["scaler"] = scaler

    # fișiere
    tab.to_csv(out / "events_cp2.csv", index=False, encoding="utf-8")
    Xraw.to_csv(out / "X_features.csv", index=False, encoding="utf-8")
    pd.concat([Xraw[["event_id"]], Z], axis=1).to_csv(out / "X_scaled.csv", index=False, encoding="utf-8")
    (out / "scaler.json").write_text(json.dumps(scaler, indent=2, ensure_ascii=False), encoding="utf-8")
    dictionary.to_csv(out / "feature_dictionary.csv", index=False, encoding="utf-8")
    stats.to_csv(out / "feature_stats.csv", index=False, encoding="utf-8")
    corr.to_csv(out / "corr_spearman.csv", encoding="utf-8")
    if cross is not None:
        cross.to_csv(out / "corr_cross_source.csv", encoding="utf-8")
    if pca is not None:
        pca["loadings"].to_csv(out / "pca_loadings.csv", encoding="utf-8")
    if not info["grid"].empty:
        info["grid"].to_csv(out / "grid_cells.csv", index=False, encoding="utf-8")
    if info["errors"]:
        pd.DataFrame(info["errors"]).to_csv(out / "errors.csv", index=False, encoding="utf-8")
    S["figures"] = make_figures(out, Xraw, Z, kept, stats, corr, cross, pca, example, args.end_offset, tag)
    cache_files = sorted(cache.glob("*.json")) if cache is not None and cache.exists() else []
    S["cache_files"] = len(cache_files)
    S["cache_sha256"] = hashlib.sha256("".join(hashlib.sha256(p.read_bytes()).hexdigest() for p in cache_files)
                                       .encode()).hexdigest() if cache_files else None
    (out / "alignment_report.json").write_text(json.dumps(S, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    write_docs(root, out, S, stats, dictionary, corr, cross, tag)

    pptx_path = root / "docs" / ("CP2_U8_DEMO.pptx" if args.demo else "CP2_U8.pptx")
    (root / "docs").mkdir(exist_ok=True)
    made = build_pptx(pptx_path, S, stats, out / "fig_corr_cross_source.png", args.repo_url, tag)

    log("\nGata. Fișiere create:")
    for p in sorted(out.iterdir()):
        log(f"  {p.relative_to(root)}")
    log(f"  docs/{'CP2_alignment_and_features_DEMO.md' if args.demo else 'CP2_alignment_and_features.md'}")
    if made:
        log(f"  {pptx_path.relative_to(root)}   <- deschide-l, verifică, apoi Fișier > Salvare ca PDF: CP2_U8.pdf")
    log(f"\nRezumat: {S['n_events_input']} evenimente de intrare → {S['n_in_X']} în X ({S['pct_in_X']}%), "
        f"{S['n_features']} trăsături. Statusuri: {S['status_counts']}")
    return S


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="MEDE U8 · CP2")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent), help="rădăcina repo-ului (implicit: folderul scriptului)")
    ap.add_argument("--events", default=None, help="CSV cu evenimente (altfel: CSV-ul CP1 sau descărcare EMS)")
    ap.add_argument("--since", default="2024-05-14", help="doar la descărcarea din EMS: de la data (ca la CP1)")
    ap.add_argument("--until", default="2024-12-30", help="doar la descărcarea din EMS: până la data")
    ap.add_argument("--end-offset", type=int, default=0, choices=[0, 1],
                    help="0: ferestrele includ ziua evenimentului; 1: se termină cu o zi înainte")
    ap.add_argument("--max-events", type=int, default=None, help="test rapid: doar primele N evenimente")
    ap.add_argument("--repo-url", default=REPO_URL_DEFAULT)
    ap.add_argument("--demo", action="store_true", help="DATE SINTETICE, fără rețea (doar verificare)")
    run(ap.parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
