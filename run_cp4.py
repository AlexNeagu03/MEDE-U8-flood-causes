#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MEDE · U8 · CP4 — Relații, structuri și anomalii (Q8.1: cauzele inundațiilor europene)

UN SINGUR FIȘIER, O SINGURĂ COMANDĂ:

    python run_cp4.py

Ce face (fără cont, fără cheie API):
  1. ia evenimentele EMS Flood din Europa din ARHIVA COMPLETĂ Copernicus EMS
     (`.../activations/api/activations/`, 2012 → prezent) — mult mai multe
     evenimente decât lista scurtă folosită la CP1–CP3 (care acoperea doar
     2024);
  2. reutilizează pipeline-ul CP2 (`run_cp2.py`) pentru meteo orar Open-Meteo
     (ERA5-Land / ERA5-seamless) și construcția matricei de trăsături X
     (S1 = context EMS, S2 = meteo antecedent);
  3. PCA pe 4 „vederi” (S1, S2, Combinat, Combinat echilibrat — bloc ponderat
     1/√d), k-means cu k ales prin silhouette, test față de un nul gaussian
     (200 simulări), stabilitate bootstrap (ARI + Jaccard, 200 eșantionări),
     anomalii (LOF) în spațiul redus al vederii Combinat, ablație pe 5
     grupuri de trăsături;
  4. scrie tot în outputs/cp4/ și docs/, plus prezentarea CP4_U8.pptx
     completată automat cu numerele rulării (3 slide-uri, aceeași structură
     ca la CP1–CP3).

Opțiuni utile:   --max-events 20 (test rapid)   --since 2020-01-01 (restrânge arhiva)
Dependențe:      pip install pandas numpy matplotlib python-pptx scikit-learn
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from sklearn.cluster import KMeans  # noqa: E402
from sklearn.metrics import adjusted_rand_score, silhouette_score  # noqa: E402
from sklearn.neighbors import LocalOutlierFactor  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_cp2 as cp2  # noqa: E402

__version__ = "1.0"

ARCHIVE_URL = "https://mapping.emergency.copernicus.eu/activations/api/activations/"
REPO_URL_DEFAULT = cp2.REPO_URL_DEFAULT
NAVY, ORANGE = cp2.NAVY, cp2.ORANGE

ABLATION_GROUPS = {
    "ploaie": ["precip_1d_mm", "precip_3d_mm", "precip_7d_mm", "precip_30d_mm"],
    "temperatură": ["t2m_mean_7d_c"],
    "umiditate sol": ["soil_moisture_antecedent", "soil_moisture_30d_mean"],
    "zăpadă": ["snowfall_30d_cm", "snow_depth_antecedent_m", "snow_depth_drop_7d_m"],
    "context (S1)": ["lat", "lon", "season_sin", "season_cos"],
}

STRUCTURE_P_MAX = 0.05
STRUCTURE_ARI_MIN = 0.6
STRUCTURE_JACCARD_MIN = 0.6


def log(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------------------------------------
# S1: evenimente EMS din arhiva completă (2012 -> prezent), nu doar lista "dashboard" recentă
# ----------------------------------------------------------------------------------------------
def _country_names_full(countries) -> list[str]:
    out = []
    for c in countries or []:
        if isinstance(c, dict):
            c = c.get("short_name") or c.get("name") or ""
        out.append(str(c))
    return out


def fetch_events_ems_archive(since: str | None, until: str | None, http_get=cp2.http_get_json,
                              page_size: int = 200) -> pd.DataFrame:
    """Toate activările EMSR de tip Flood din Europa, din arhiva completă (nu doar ultimele ~270)."""
    rows, url, params = [], ARCHIVE_URL, {"limit": page_size, "offset": 0}
    while url:
        data = http_get(url, params)
        for r in data.get("results", []):
            code = str(r.get("code", ""))
            if not code.startswith("EMSR"):
                continue
            cat = r.get("category")
            slug = cat.get("slug") if isinstance(cat, dict) else cat
            if str(slug or "").strip().lower() != "flood":
                continue
            names = _country_names_full(r.get("countries"))
            if not any(n.lower() in cp2.EUROPE for n in names):
                continue
            pt = cp2.parse_point(r.get("centroid"))
            if pt is None:
                continue
            t = pd.to_datetime(r.get("activationTime"), errors="coerce", utc=True)
            d0 = pd.NaT if pd.isna(t) else pd.Timestamp(t).tz_localize(None).normalize()
            rows.append({"event_id": code, "name": r.get("name"), "country": "; ".join(names),
                         "lat": pt[0], "lon": pt[1], "d0": d0, "n_aois": r.get("n_aois")})
        nxt = data.get("next")
        if nxt and nxt.startswith("http://"):
            nxt = "https://" + nxt[len("http://"):]
        url, params = nxt, None
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.dropna(subset=["d0"])
    if since:
        df = df[df["d0"] >= pd.Timestamp(since)]
    if until:
        df = df[df["d0"] <= pd.Timestamp(until)]
    return df.drop_duplicates("event_id").sort_values("event_id").reset_index(drop=True)


def find_events_cp4(root: Path, explicit: str | None, since: str, until: str, http_get=cp2.http_get_json):
    if explicit:
        ev = cp2.load_events_csv(Path(explicit))
        if ev is not None and len(ev) > 0:
            return ev, f"CSV explicit: {explicit}"
    log(f"Descarc arhiva completă de activări Copernicus EMS (Flood, Europa, {since} -> {until})…")
    ev = fetch_events_ems_archive(since, until, http_get)
    return ev, f"Arhiva completă EMS activations/api/activations ({since} -> {until})"


# ----------------------------------------------------------------------------------------------
# PCA + k-means + silhouette (per "vedere")
# ----------------------------------------------------------------------------------------------
def pca_reduce(M: np.ndarray, var_target: float = 0.8, max_comp: int = 8):
    """SVD pe matricea deja standardizată M; întoarce scorurile (n x ncomp) care ating var_target."""
    n, d = M.shape
    if d == 0 or n < 4:
        return np.zeros((n, 0)), np.array([]), 0
    Mc = M - M.mean(axis=0)
    U, S, Vt = np.linalg.svd(Mc, full_matrices=False)
    var = S ** 2
    total = var.sum()
    ratio = var / total if total > 0 else var
    cum = np.cumsum(ratio)
    ncomp = int(np.searchsorted(cum, var_target) + 1) if len(cum) else 0
    ncomp = max(2, min(ncomp, max_comp, Mc.shape[1], n - 1))
    scores = Mc @ Vt[:ncomp].T
    return scores, ratio, ncomp


def best_kmeans(scores: np.ndarray, kmax: int, seed: int = 42):
    """Caută k în [2, kmax] care maximizează silhouette. Întoarce None dacă nu se poate clusteriza."""
    n = scores.shape[0]
    if n < 6 or scores.shape[1] == 0:
        return None
    kmax = min(kmax, n - 2)
    best = None
    for k in range(2, max(2, kmax) + 1):
        if k >= n:
            continue
        km = KMeans(n_clusters=k, n_init=10, random_state=seed)
        labels = km.fit_predict(scores)
        if len(set(labels)) < 2:
            continue
        sil = float(silhouette_score(scores, labels))
        if best is None or sil > best[0]:
            best = (sil, k, labels, km)
    return best


def null_test(scores: np.ndarray, observed_sil: float, kmax: int, nsims: int = 200, seed: int = 0):
    """Nul gaussian (aceeași formă, aceeași abatere pe fiecare componentă): distribuția celui mai bun
    silhouette din 200 de seturi aleatoare, pentru a compara structura observată cu zgomotul pur."""
    rng = np.random.default_rng(seed)
    n, d = scores.shape
    stds = scores.std(axis=0)
    stds = np.where(stds == 0, 1.0, stds)
    null_best = []
    for i in range(nsims):
        sim = rng.normal(0.0, stds, size=(n, d))
        res = best_kmeans(sim, kmax, seed=10_000 + i)
        null_best.append(res[0] if res else 0.0)
    null_best = np.array(null_best, dtype=float)
    p95 = float(np.percentile(null_best, 95)) if len(null_best) else float("nan")
    p = float((np.sum(null_best >= observed_sil) + 1) / (nsims + 1))
    return p95, p, null_best


def bootstrap_stability(scores: np.ndarray, labels_obs: np.ndarray, k: int, nboot: int = 200, seed: int = 0):
    """Reesantionare cu revenire: antrenează k-means pe reesantionare, apoi clasifică TOATE evenimentele
    originale (predict) cu acel model -> ARI față de partiția observată + stabilitate Jaccard pe cluster."""
    n = scores.shape[0]
    rng = np.random.default_rng(seed)
    clusters_obs = {c: set(np.where(labels_obs == c)[0].tolist()) for c in np.unique(labels_obs)}
    cluster_jacc: dict[int, list[float]] = {c: [] for c in clusters_obs}
    aris = []
    for b in range(nboot):
        idx = rng.integers(0, n, size=n)
        if len(np.unique(idx)) < k:
            continue
        Xb = scores[idx]
        km = KMeans(n_clusters=k, n_init=5, random_state=20_000 + b)
        km.fit(Xb)
        labels_full = km.predict(scores)
        aris.append(adjusted_rand_score(labels_obs, labels_full))
        clusters_b = {c: set(np.where(labels_full == c)[0].tolist()) for c in np.unique(labels_full)}
        for c_obs, set_obs in clusters_obs.items():
            best_j = 0.0
            for set_b in clusters_b.values():
                inter = len(set_obs & set_b)
                union = len(set_obs | set_b)
                best_j = max(best_j, inter / union if union else 0.0)
            cluster_jacc[c_obs].append(best_j)
    aris = np.array(aris, dtype=float) if aris else np.array([0.0])
    ari_mean = float(aris.mean())
    ari_ci = (float(np.percentile(aris, 2.5)), float(np.percentile(aris, 97.5))) if len(aris) else (0.0, 0.0)
    jacc_means = {c: (float(np.mean(v)) if v else 0.0) for c, v in cluster_jacc.items()}
    jacc_min = float(min(jacc_means.values())) if jacc_means else 0.0
    return ari_mean, ari_ci, jacc_min


def structure_label(n: int, labels: np.ndarray, p: float, ari_mean: float, jacc_min: float) -> str:
    sizes = pd.Series(labels).value_counts()
    min_frac = sizes.min() / n
    if len(sizes) == 2 and min_frac <= max(2 / n, 0.1):
        return "doar outlieri"
    if p < STRUCTURE_P_MAX and ari_mean >= STRUCTURE_ARI_MIN and jacc_min >= STRUCTURE_JACCARD_MIN:
        return "da"
    return "nu"


def analyze_view(name: str, M: np.ndarray, kmax: int, nsims: int, nboot: int, seed: int = 42):
    scores, ratio, ncomp = pca_reduce(M, 0.8, max_comp=kmax + 2)
    n = scores.shape[0]
    best = best_kmeans(scores, kmax, seed=seed)
    if best is None:
        return None
    sil, k, labels, _ = best
    p95, p, null_dist = null_test(scores, sil, kmax, nsims=nsims, seed=seed)
    ari_mean, ari_ci, jacc_min = bootstrap_stability(scores, labels, k, nboot=nboot, seed=seed)
    struct = structure_label(n, labels, p, ari_mean, jacc_min)
    sizes = pd.Series(labels).value_counts().sort_index()
    return {
        "view": name, "d": int(M.shape[1]), "n_comp": ncomp,
        "var_explained": float(np.cumsum(ratio)[ncomp - 1]) if len(ratio) and ncomp else float("nan"),
        "k": k, "silhouette": sil, "noise_p95": p95, "p": p,
        "ari_mean": ari_mean, "ari_ci": ari_ci, "jaccard_min": jacc_min, "structure": struct,
        "sizes": {int(c): int(v) for c, v in sizes.items()}, "labels": labels, "scores": scores,
        "null_dist": null_dist,
    }


def run_ablation(Z: pd.DataFrame, kept: list[str], kmax: int, seed: int = 42) -> pd.DataFrame:
    base = [f for f in kept]
    base_scores, _, _ = pca_reduce(Z[base].to_numpy(dtype=float), 0.8, max_comp=kmax + 2)
    base_best = best_kmeans(base_scores, kmax, seed=seed)
    base_sil = base_best[0] if base_best else float("nan")
    rows = [{"grup_eliminat": "(complet)", "d": len(base), "silhouette": base_sil,
             "delta_vs_complet": 0.0}]
    for group, feats in ABLATION_GROUPS.items():
        present = [f for f in feats if f in base]
        if not present:
            continue
        remain = [f for f in base if f not in present]
        if len(remain) < 2:
            continue
        sc, _, _ = pca_reduce(Z[remain].to_numpy(dtype=float), 0.8, max_comp=kmax + 2)
        best = best_kmeans(sc, kmax, seed=seed)
        sil = best[0] if best else float("nan")
        rows.append({"grup_eliminat": group, "d": len(remain), "silhouette": sil,
                     "delta_vs_complet": (sil - base_sil) if not (np.isnan(sil) or np.isnan(base_sil)) else float("nan")})
    df = pd.DataFrame(rows)
    return df.sort_values("delta_vs_complet", ascending=False).reset_index(drop=True)


def lof_anomalies(scores: np.ndarray, n_neighbors: int = 20):
    n = scores.shape[0]
    if n < 6 or scores.shape[1] == 0:
        return np.ones(n, dtype=int)
    nn = max(2, min(n_neighbors, n - 1))
    lof = LocalOutlierFactor(n_neighbors=nn, contamination="auto")
    return lof.fit_predict(scores)


# ----------------------------------------------------------------------------------------------
# Figuri
# ----------------------------------------------------------------------------------------------
def make_figures(out: Path, results: dict, order: list[str], anomaly_mask: np.ndarray,
                 ablation: pd.DataFrame, repo_tag: str) -> list[str]:
    figs = []
    # 1. clustere pe fiecare vedere (primele 2 componente), cu anomaliile (din Combinat) incercuite
    n_views = len(order)
    fig, axes = plt.subplots(1, n_views, figsize=(4.4 * n_views, 4.2))
    if n_views == 1:
        axes = [axes]
    for ax, name in zip(axes, order):
        r = results.get(name)
        if r is None or r["scores"].shape[1] < 2:
            ax.axis("off")
            ax.set_title(f"{name}: fără structură testabilă", fontsize=9)
            continue
        sc = r["scores"]
        labels = r["labels"]
        sca = ax.scatter(sc[:, 0], sc[:, 1], c=labels, cmap="tab10", s=26, alpha=0.85)
        if anomaly_mask is not None and len(anomaly_mask) == sc.shape[0]:
            idx = np.where(anomaly_mask == -1)[0]
            ax.scatter(sc[idx, 0], sc[idx, 1], s=140, facecolors="none", edgecolors="red", linewidths=1.6)
        ax.set_title(f"{name} (k={r['k']}, sil={r['silhouette']:.2f}, {r['structure']})", fontsize=9)
        ax.set_xlabel("PC1", fontsize=8)
        ax.set_ylabel("PC2", fontsize=8)
        ax.tick_params(labelsize=7)
    fig.suptitle(f"Grupări pe fiecare vedere (PCA, ≥80% varianță); cercuri roșii = anomalii din Combinat{repo_tag}",
                 fontsize=10)
    fig.tight_layout()
    fig.savefig(out / "fig_clusters_views.png", dpi=150)
    plt.close(fig)
    figs.append("fig_clusters_views.png")

    # 2. nul gaussian + bootstrap ARI, pentru vederea Combinat
    central = results.get("Combinat")
    if central is not None:
        fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
        axes[0].hist(central["null_dist"], bins=20, color=NAVY, alpha=0.85)
        axes[0].axvline(central["silhouette"], color=ORANGE, lw=2, label="observat")
        axes[0].axvline(central["noise_p95"], color="grey", ls="--", lw=1.2, label="nul p95")
        axes[0].set_title(f"Nul gaussian (200 simulări), Combinat (p={central['p']:.3f})", fontsize=9)
        axes[0].set_xlabel("cel mai bun silhouette")
        axes[0].legend(fontsize=7)
        ci = central["ari_ci"]
        axes[1].axvspan(ci[0], ci[1], color=NAVY, alpha=0.15, label="IC 95% bootstrap")
        axes[1].axvline(central["ari_mean"], color=ORANGE, lw=2, label="ARI mediu")
        axes[1].set_xlim(-0.2, 1.05)
        axes[1].set_yticks([])
        axes[1].set_title("Stabilitate bootstrap (ARI, 200 reeșantionări), Combinat", fontsize=9)
        axes[1].legend(fontsize=7, loc="upper left")
        fig.tight_layout()
        fig.savefig(out / "fig_null_bootstrap.png", dpi=150)
        plt.close(fig)
        figs.append("fig_null_bootstrap.png")

    # 3. ablatie
    if not ablation.empty:
        fig, ax = plt.subplots(figsize=(7.2, 3.4))
        colors = [ORANGE if g != "(complet)" else NAVY for g in ablation["grup_eliminat"]]
        ax.bar(ablation["grup_eliminat"], ablation["silhouette"], color=colors)
        ax.set_ylabel("silhouette (Combinat, fără grupul X)")
        ax.set_title("Ablație pe grupuri de trăsături (Combinat)", fontsize=10)
        ax.tick_params(axis="x", labelrotation=20, labelsize=8)
        fig.tight_layout()
        fig.savefig(out / "fig_ablation.png", dpi=150)
        plt.close(fig)
        figs.append("fig_ablation.png")
    return figs


# ----------------------------------------------------------------------------------------------
# Rapoarte
# ----------------------------------------------------------------------------------------------
def _fmt(x, nd=2):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "–"
    return f"{x:.{nd}f}"


def _best_ablation(ablation_records: list[dict]):
    """(silhouette complet, cel mai bun grup de scos + silhouette lui + delta), sau (base, None, None, None)
    dacă nicio eliminare nu crește silhouette fata de modelul complet."""
    base_row = next((r for r in ablation_records if r["grup_eliminat"] == "(complet)"), None)
    base_sil = base_row["silhouette"] if base_row else float("nan")
    candidates = [r for r in ablation_records if r["grup_eliminat"] != "(complet)"
                 and not (isinstance(r["delta_vs_complet"], float) and np.isnan(r["delta_vs_complet"]))]
    if not candidates:
        return base_sil, None, None, None
    best = max(candidates, key=lambda r: r["delta_vs_complet"])
    if best["delta_vs_complet"] <= 0:
        return base_sil, None, None, None
    return base_sil, best["grup_eliminat"], best["silhouette"], best["delta_vs_complet"]


def summarize(root, n_in, n_in_X, views_order, results, cross_sil, ari_between, anomalies, ablation,
              events_source, params, tag) -> dict:
    return {
        "version": __version__, "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "events_source": events_source, "params": params, "n_events_input": int(n_in), "n_in_X": int(n_in_X),
        "views": {name: {k: v for k, v in r.items() if k not in ("labels", "scores", "null_dist")}
                  for name, r in results.items() if r is not None},
        "views_order": views_order, "cross_silhouette_of_combinat_partition": cross_sil,
        "ari_between_views": ari_between, "anomalies": anomalies, "ablation": ablation.to_dict("records"),
        "thresholds": {"p_max": STRUCTURE_P_MAX, "ari_min": STRUCTURE_ARI_MIN, "jaccard_min": STRUCTURE_JACCARD_MIN},
        "environment": {"python": sys.version.split()[0], "sklearn": __import__("sklearn").__version__,
                        "pandas": pd.__version__, "numpy": np.__version__},
    }


def write_docs(root: Path, out: Path, S: dict, events_dates: pd.Series, tag: str) -> None:
    md = []
    if tag:
        md += ["> **DEMO — DATE SINTETICE.** Numerele nu descriu inundații reale.", ""]
    md += [
        "# CP4 — Grupări, anomalii și structura din combinarea surselor (U8, Q8.1)", "",
        f"Generat cu `python run_cp4.py` (v{S['version']}) la {S['generated_utc']}. "
        f"Evenimente: {S['events_source']}.", "",
        f"**Set de date:** {S['n_events_input']} evenimente EMS Flood din Europa (arhiva completă, nu doar "
        f"fereastra 2024 folosită la CP1–CP3) → **{S['n_in_X']} în X** după validare meteo. "
        f"Perioadă: {events_dates.min().date()} – {events_dates.max().date()}.", "",
        "## 1. Protocol", "",
        "- **Vederi:** S1 (context EMS: poziție, sezon), S2 (meteo antecedent), Combinat (S1+S2), "
        "Combinat echilibrat (fiecare bloc împărțit la √d, ca la CP3, pentru variantă egală pe sursă).",
        "- **Reducere:** PCA liniar, păstrăm atâtea componente cât să acopere ≥80% din varianță (min. 2).",
        "- **Grupare:** k-means, k ales din {2,…,6} după silhouette maxim în spațiul redus.",
        f"- **Prag de structură:** p<{STRUCTURE_P_MAX} față de un nul gaussian (200 simulări) ȘI ARI bootstrap "
        f"mediu ≥{STRUCTURE_ARI_MIN} ȘI Jaccard minim pe cluster ≥{STRUCTURE_JACCARD_MIN} (200 reeșantionări). "
        "Dacă singura partiție stabilă separă doar 1-2 evenimente de restul, marchez „doar outlieri”, nu structură.",
        "- **Anomalii:** Local Outlier Factor (LOF) în spațiul redus al vederii Combinat.",
        "- **Ablație:** scot pe rând un grup de trăsături din Combinat (ploaie, temperatură, umiditate sol, "
        "zăpadă, context) și recalculez silhouette.", "",
        "## 2. Rezultate pe vedere", "", "| Vedere | d | comp. | var.% | k | silhouette | zgomot p95 | p | "
        "ARI bootstrap μ [IC 95%] | Jaccard min | structură |", "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name in S["views_order"]:
        r = S["views"].get(name)
        if r is None:
            md.append(f"| {name} | – | – | – | – | – | – | – | – | – | fără clustering testabil |")
            continue
        ci = r["ari_ci"]
        md.append(f"| {name} | {r['d']} | {r['n_comp']} | {100*r['var_explained']:.0f} | {r['k']} | "
                   f"{_fmt(r['silhouette'])} | {_fmt(r['noise_p95'])} | {r['p']:.3f} | "
                   f"{_fmt(r['ari_mean'])} [{_fmt(ci[0])}–{_fmt(ci[1])}] | {_fmt(r['jaccard_min'])} | "
                   f"{r['structure']} |")
    md += ["", "## 3. Dovada centrală", ""]
    cross = S["cross_silhouette_of_combinat_partition"]
    comb = S["views"].get("Combinat")
    if comb is not None and cross:
        sizes_txt = "/".join(str(v) for v in comb["sizes"].values())
        cross_txt = ", ".join(f"{name} {_fmt(v)}" for name, v in cross.items())
        md.append(f"Partiția din Combinat (k={comb['k']}, dimensiuni {sizes_txt}) are silhouette {cross_txt}.")
    ab = S["ari_between_views"]
    if ab:
        md.append("ARI între partițiile fiecărei vederi: " + "; ".join(f"{k} {_fmt(v)}" for k, v in ab.items()) + ".")
    if S["anomalies"]:
        an_txt = ", ".join(f"{a['event_id']} ({a['country']})" for a in S["anomalies"])
        md.append(f"Anomalii (LOF, Combinat): {an_txt}.")
    else:
        md.append("Anomalii (LOF, Combinat): niciuna peste prag.")
    md += ["", "## 4. Ablație (Combinat)", "", "| Grup eliminat | d rămase | silhouette | Δ față de complet |",
           "|---|---|---|---|"]
    for row in S["ablation"]:
        md.append(f"| {row['grup_eliminat']} | {row['d']} | {_fmt(row['silhouette'])} | "
                   f"{_fmt(row['delta_vs_complet'], 3)} |")
    md += ["", "## Limite", "",
           "- k-means presupune clustere convexe de dimensiune similară; la n mare, dar la d/n încă modest, "
           "rezultatele rămân exploratorii.",
           "- EMS Flood nu e un eșantion aleator al inundațiilor europene (activările depind de cereri ale "
           "utilizatorilor autorizați).",
           "- Nu toate evenimentele sunt independente temporal: episoadele regionale mari (ex. inundațiile din "
           "Europa Centrală, septembrie 2024) pot produce mai multe activări apropiate ca dată și poziție.",
           "- „Structură” aici înseamnă: silhouette peste zgomotul gaussian ȘI stabilă la bootstrap — nu "
           "înseamnă cauzalitate.", "",
           "## Cum se reproduce", "", "```bash", "pip install -r requirements_cp4.txt", "python run_cp4.py",
           "```"]
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / ("CP4_clusters_and_anomalies_DEMO.md" if tag else "CP4_clusters_and_anomalies.md")).write_text(
        "\n".join(md), encoding="utf-8")


# ----------------------------------------------------------------------------------------------
# Prezentarea CP4_U8.pptx
# ----------------------------------------------------------------------------------------------
def build_pptx(path: Path, S: dict, events_dates: pd.Series, repo_url: str, tag: str) -> bool:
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

    views_order = S["views_order"]
    views = S["views"]
    n_in, n_x = S["n_events_input"], S["n_in_X"]
    comb = views.get("Combinat")
    s1 = views.get("S1")

    # ---- slide 1
    sl1 = slide()
    header(sl1, f"MEDE · CP4 · RELAȚII, STRUCTURI ȘI ANOMALII · SĂPTĂMÂNA 10{tag}",
           "Alexandru Neagu · U8 · Cauzele inundațiilor europene")
    t = tb(sl1, 0.6, 1.55, 4.25, 0.8)
    para(t.text_frame, "Întrebarea mea", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Q8.1 — Inundațiile din Europa se grupează după cauză (ploaie intensă / fluvial / topire)?",
         after=0)
    t = tb(sl1, 0.6, 2.42, 4.25, 1.6)
    para(t.text_frame, "Unitatea și sursele", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Evenimentul de inundație (1 rând = 1 activare EMS Flood din Europa) → **S1** Copernicus EMS "
         "(context: poziție, sezon) + **S2** ERA5-Land / ERA5 (precipitații, temperatură, umiditatea solului, "
         "zăpadă); pas de timp: o zi (UTC).", size=9.5, after=3)
    para(t.text_frame, "De ce ambele: EMS spune ce a fost inundat, când și unde; ERA5 spune ce a precedat evenimentul.",
         size=9.5, after=0)
    t = tb(sl1, 0.6, 4.15, 4.25, 0.9)
    para(t.text_frame, "Cui îi folosește răspunsul", 11, C_NAVY, True, first=True)
    para(t.text_frame, "Hidrologului / planificatorului de risc: ce înseamnă „clusterul 3” — de ex. evenimente cu "
         "sol saturat și topire, unde avertizarea se bazează pe zăpadă, nu pe ploaie.", size=9.5, after=0)
    box(sl1, 5.1, 1.55, 4.3, 3.0, C_BEIGE)
    t = tb(sl1, 5.3, 1.72, 3.9, 2.75)
    para(t.text_frame, "Unde am ajuns", 11, C_NAVY, True, first=True, after=5)
    para(t.text_frame, "**Etapa curentă:** grupări și anomalii în spațiul redus; ce structură apare doar din "
         "combinarea surselor", size=9.5, after=5)
    comb_struct = comb["structure"] if comb else "–"
    para(t.text_frame,
         f"**Făcut de la CP3:** X de {n_in} evenimente de intrare → **{n_x} în X** (extins din arhiva completă "
         f"EMS, nu doar fereastra 2024); k-means în spațiul PCA (≥80% varianță) pe S1, S2, combinat și combinat "
         f"echilibrat; silhouette față de un nul gaussian (200 simulări), bootstrap 200×; anomalii cu LOF; "
         f"ablație pe 5 grupuri de trăsături.", size=9.5, after=5)
    para(t.text_frame, "**Ce am schimbat față de plan:** am extins setul EMS la arhiva completă (2012–prezent, nu "
         "doar 2024) ca să am mult mai multe evenimente reale; restul protocolului (k-means, nul gaussian, "
         "bootstrap, LOF, ablație) e neschimbat față de plan.", size=9.5, after=5)
    para(t.text_frame, "**Următorul pas:** CP5 — figura centrală.", size=9.5, after=0)
    footer(sl1, "Slide 1 din 3 · Fișier Moodle: CP4_U8.pdf · Prezentare: 3 minute")

    # ---- slide 2
    sl2 = slide()
    header(sl2, f"DOVADA ETAPEI · GRUPĂRI, ANOMALII ȘI STRUCTURA DIN COMBINAREA SURSELOR{tag}",
           ("Structură stabilă doar unde arată tabelul; vezi coloana „structură”" if comb else
            "Rezultate pe vederi"), size=15, h=0.5)
    rows = [("Vedere", "d", "comp.", "k", "silhouette", "zgomot p95", "p", "ARI bootstrap μ [IC 95%]",
             "Jaccard min", "structură")]
    for name in views_order:
        r = views.get(name)
        if r is None:
            rows.append((name, "–", "–", "–", "–", "–", "–", "–", "–", "fără testare"))
            continue
        ci = r["ari_ci"]
        rows.append((name, str(r["d"]), str(r["n_comp"]), str(r["k"]), _fmt(r["silhouette"]),
                     _fmt(r["noise_p95"]), f"{r['p']:.2f}", f"{_fmt(r['ari_mean'])} [{_fmt(ci[0])}–{_fmt(ci[1])}]",
                     _fmt(r["jaccard_min"]), r["structure"]))
    colw = [1.1, 0.35, 0.45, 0.3, 0.7, 0.75, 0.4, 1.55, 0.75, 0.85]
    rh = 0.26
    gt = sl2.shapes.add_table(len(rows), len(colw), Inches(0.6), Inches(1.35), Inches(sum(colw)), Inches(rh * len(rows)))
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
            c.fill.fore_color.rgb = C_NAVY if i == 0 else (C_WHITE if i % 2 else C_BG)
            p = c.text_frame.paragraphs[0]
            r = p.add_run()
            r.text = str(val)
            r.font.size = Pt(7.5 if i == 0 else 7.2)
            r.font.bold = i == 0
            r.font.color.rgb = RGBColor(255, 255, 255) if i == 0 else C_NAVY
    t = tb(sl2, 0.6, 1.35 + rh * len(rows) + 0.12, 8.8, 1.5)
    para(t.text_frame, "Dovada centrală", 10, C_NAVY, True, first=True, after=2)
    if comb is not None:
        sizes_txt = "/".join(str(v) for v in comb["sizes"].values())
        cross = S["cross_silhouette_of_combinat_partition"]
        cross_txt = ", ".join(f"{name} {_fmt(v)}" for name, v in cross.items())
        para(t.text_frame, f"Partiția din Combinat (k={comb['k']}, dimensiuni {sizes_txt}) are silhouette "
             f"{cross_txt}.", size=8, after=2)
    ab = S["ari_between_views"]
    if ab:
        ari_txt = "; ".join(f"{k} {_fmt(v)}" for k, v in ab.items())
        para(t.text_frame, f"ARI între partiții: {ari_txt}.", size=8, after=2)
    if S["anomalies"]:
        an_txt = ", ".join(f"{a['event_id']} ({a['country']})" for a in S["anomalies"][:6])
        para(t.text_frame, f"Anomalii (LOF, Combinat): {an_txt}.", size=8, after=2)
    else:
        para(t.text_frame, "Anomalii (LOF, Combinat): niciuna peste prag.", size=8, after=2)
    para(t.text_frame, f"Repo: {repo_url}", size=8, after=0)
    t = tb(sl2, 0.6, 4.55, 8.8, 0.6)
    ablation = S["ablation"]
    base_sil, best_group, best_sil, best_delta = _best_ablation(ablation)
    if best_group is not None:
        abl_txt = (f" Ablație: silhouette crește cel mai mult fără „{best_group}” "
                   f"({_fmt(best_sil)} vs. {_fmt(base_sil)} complet).")
    else:
        abl_txt = f" Ablație: niciun grup eliminat nu crește silhouette față de modelul complet ({_fmt(base_sil)})."
    meaning = (f"**Ce înseamnă:** n={n_x} → rezultate exploratorii; structură = silhouette peste nulul gaussian "
               f"(p<{STRUCTURE_P_MAX}), ARI bootstrap ≥{STRUCTURE_ARI_MIN} și Jaccard minim ≥{STRUCTURE_JACCARD_MIN} "
               f"(praguri de lucru).{abl_txt}")
    para(t.text_frame, meaning, size=8, after=0)
    footer(sl2, "Slide 2 din 3 · Culori = clusterele fiecărei vederi; cercuri roșii = anomaliile ei · "
                "detalii: docs/CP4_clusters_and_anomalies.md")

    # ---- slide 3
    sl3 = slide()
    header(sl3, f"BLOCAJE ȘI URMĂTOARELE DOUĂ SĂPTĂMÂNI · CP5{tag}", "Blocaje și planul până la CP5")
    t = tb(sl3, 0.6, 1.55, 4.25, 3.4)
    para(t.text_frame, "Blocaje / riscuri", 11, C_NAVY, True, first=True, after=5)
    dep_window = S.get("dependent_window")
    items = []
    if dep_window:
        items.append(f"**Evenimente dependente:** {dep_window['count']} din {n_x} cad în "
                      f"{dep_window['start']} – {dep_window['end']} (același episod regional) și EMS nu e un "
                      "eșantion aleator → raportez pe țări, nu generalizez la „toate inundațiile”.")
    comb_struct = comb["structure"] if comb else "nu"
    if comb_struct != "da":
        items.append(f"**Combinat nu adaugă clustere stabile:** silhouette {_fmt(comb['silhouette']) if comb else '–'} "
                      f"({comb_struct if comb else 'fără date'}) → rezultat negativ valid; nu prezint clusterele "
                      "ca „cauze”.")
    else:
        items.append("**Combinat arată structură stabilă** — următorul pas e profilul meteo al fiecărui cluster.")
    ari_s1_s2 = S["ari_between_views"].get("S1–S2")
    if ari_s1_s2 is not None and ari_s1_s2 < 0.15 and s1 is not None and views.get("S2") is not None:
        items.append(f"**S1 și S2 aproape independente:** ARI S1–S2 = {_fmt(ari_s1_s2)} → combinarea lor diluează "
                      "clusterele fiecărei surse în loc să le întărească; de aici probabil vine „nu” la Combinat.")
    zero_feats = S.get("snow_near_constant", [])
    if zero_feats:
        items.append(f"**Zăpadă aproape constantă** ({', '.join(zero_feats)}: ≥80% zerouri) → puținele "
                      "evenimente nivale devin outlieri → tratez separat (regim nival) la CP5.")
    items.append(f"**n = {n_x}:** suficient pentru bootstrap/nul, dar clusterele rămân descriptive, nu cauzale "
                 "(activările EMS nu sunt eșantion aleator).")
    for i, it in enumerate(items[:4], start=1):
        para(t.text_frame, f"**{i}.** {it}", size=9, after=4)
    box(sl3, 5.1, 1.55, 4.3, 3.0, C_NAVY)
    t = tb(sl3, 5.3, 1.72, 3.9, 2.75)
    para(t.text_frame, "Planul pe 2 săptămâni", 11, C_OR, True, first=True, after=5)
    for it in [
        "**Săpt. 11:** profilul meteo al fiecărui cluster și al anomaliilor; compar cu procesele din Stein et al. "
        "(2020).",
        "**Săpt. 12:** figura centrală (S2 singur vs. toate sursele, cu intervale bootstrap) + README reproductibil.",
        "**La CP5 arăt:** figura centrală.",
        f"**Repo:** {repo_url}",
    ]:
        para(t.text_frame, it, color=C_LIGHT, size=9, after=5)
    footer(sl3, "Slide 3 din 3 · Întrebare pentru profesor: se acceptă „fără structură peste zgomot” ca "
                "rezultat negativ valid la acest n?")
    prs.save(path)
    return True


# ----------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------
def run(args) -> dict:
    root = Path(args.root).resolve()
    tag = " [DEMO — DATE SINTETICE]" if args.demo else ""
    out = root / "outputs" / ("cp4_demo" if args.demo else "cp4")
    out.mkdir(parents=True, exist_ok=True)
    http_get = cp2.make_fake_http() if args.demo else cp2.http_get_json
    cache = None if args.demo else root / "data" / "raw" / "openmeteo"

    log(f"== CP4 U8 · v{__version__}{tag} ==")
    if args.demo:
        events = cp2.fetch_events_ems("2024-05-14", "2024-12-30", http_get)
        src = "DEMO: EMS sintetic"
    else:
        events, src = find_events_cp4(root, args.events, args.since, args.until, http_get)
    if events is None or events.empty:
        raise SystemExit("Nu am găsit niciun eveniment. Verifică rețeaua sau rulează cu --events calea.csv.")
    events = events.drop_duplicates("event_id").reset_index(drop=True)
    n_in = len(events)
    log(f"Evenimente EMS Flood Europa: {n_in} ({src})")
    log("Descarc/reutilizez din cache meteo orar Open-Meteo pentru fiecare eveniment…")
    tab, info, example = cp2.build_table(events, http_get, cache, args.end_offset, args.max_events)
    tab, kept, dropped = cp2.finalize_matrix(tab)
    ok = tab[tab["status"] == "ok"].reset_index(drop=True)
    if len(ok) < 10:
        tab.to_csv(out / "events_cp4.csv", index=False, encoding="utf-8")
        raise SystemExit(f"Prea puține evenimente complete ({len(ok)}) pentru clustering. "
                         f"Statusuri: {tab['status'].value_counts().to_dict()}.")
    n_x = len(ok)
    log(f"X: {n_x} evenimente × {len(kept)} trăsături (din {len(tab)} de intrare)")

    Xraw = ok[["event_id", "name", "country", "d0"] + kept]
    Z, scaler = cp2.make_scaled(Xraw, kept)
    s1k = [f for f in kept if f in cp2.S1_FEATURES]
    s2k = [f for f in kept if f in cp2.S2_FEATURES]

    def view_matrix(name: str) -> np.ndarray:
        if name == "S1":
            return Z[s1k].to_numpy(dtype=float) if s1k else np.zeros((len(Z), 0))
        if name == "S2":
            return Z[s2k].to_numpy(dtype=float) if s2k else np.zeros((len(Z), 0))
        if name == "Combinat":
            return Z[kept].to_numpy(dtype=float)
        if name == "Comb. echilibrat":
            blocks = []
            if s1k:
                blocks.append(Z[s1k].to_numpy(dtype=float) / np.sqrt(len(s1k)))
            if s2k:
                blocks.append(Z[s2k].to_numpy(dtype=float) / np.sqrt(len(s2k)))
            return np.concatenate(blocks, axis=1) if blocks else np.zeros((len(Z), 0))
        raise ValueError(name)

    views_order = ["S1", "S2", "Combinat", "Comb. echilibrat"]
    results = {}
    for name in views_order:
        M = view_matrix(name)
        log(f"  analizez vederea {name} (d={M.shape[1]})…")
        results[name] = analyze_view(name, M, args.kmax, args.nsims, args.nboot, seed=args.seed)

    comb = results.get("Combinat")
    cross_sil = {}
    ari_between = {}
    if comb is not None:
        labels_comb = comb["labels"]
        for name, r in results.items():
            if r is None:
                continue
            try:
                cross_sil[name] = float(silhouette_score(r["scores"], labels_comb)) if len(set(labels_comb)) > 1 \
                    and r["scores"].shape[1] > 0 else float("nan")
            except Exception:  # noqa: BLE001
                cross_sil[name] = float("nan")
        pairs = [("S1", "S2"), ("S1", "Combinat"), ("S2", "Combinat")]
        for a, b in pairs:
            ra, rb = results.get(a), results.get(b)
            if ra is not None and rb is not None:
                ari_between[f"{a}–{b}"] = float(adjusted_rand_score(ra["labels"], rb["labels"]))

    anomalies = []
    if comb is not None:
        mask = lof_anomalies(comb["scores"], n_neighbors=min(20, max(5, n_x // 10)))
        idx = np.where(mask == -1)[0]
        for i in idx:
            anomalies.append({"event_id": str(ok.loc[i, "event_id"]), "country": str(ok.loc[i, "country"])})
    else:
        mask = None

    ablation_df = run_ablation(Z, kept, args.kmax, seed=args.seed)

    stats = cp2.describe(Xraw, kept, info["units"])
    zero_feats = [row["feature"] for row in stats.to_dict("records")
                  if row["feature"] in cp2.S2_FEATURES and row["pct_zero"] >= 80
                  and row["feature"].startswith(("snowfall", "snow_depth"))]

    dates = pd.to_datetime(ok["d0"], errors="coerce").dropna()
    dep_window = None
    if len(dates) >= 5:
        sorted_d = dates.sort_values().reset_index(drop=True)
        best_count, best_start, best_end = 0, None, None
        for i in range(len(sorted_d)):
            j = i
            while j + 1 < len(sorted_d) and (sorted_d[j + 1] - sorted_d[i]).days <= 14:
                j += 1
            if (j - i + 1) > best_count:
                best_count, best_start, best_end = j - i + 1, sorted_d[i], sorted_d[j]
        if best_count >= max(3, round(0.1 * n_x)):
            dep_window = {"count": int(best_count), "start": best_start.date().isoformat(),
                          "end": best_end.date().isoformat()}

    params = {"kmax": args.kmax, "nsims": args.nsims, "nboot": args.nboot, "seed": args.seed,
              "end_offset": args.end_offset, "since": args.since, "until": args.until, "demo": bool(args.demo)}
    S = summarize(root, n_in, n_x, views_order, results, cross_sil, ari_between, anomalies, ablation_df,
                 src, params, tag)
    S["snow_near_constant"] = zero_feats
    if dep_window:
        S["dependent_window"] = dep_window

    # fișiere
    tab.to_csv(out / "events_cp4.csv", index=False, encoding="utf-8")
    Xraw.to_csv(out / "X_features.csv", index=False, encoding="utf-8")
    pd.concat([Xraw[["event_id"]], Z], axis=1).to_csv(out / "X_scaled.csv", index=False, encoding="utf-8")
    for name, r in results.items():
        if r is None:
            continue
        labs = ok[["event_id", "country", "d0"]].copy()
        labs["cluster"] = r["labels"]
        labs.to_csv(out / f"clusters_{name.replace(' ', '_').replace('.', '')}.csv", index=False, encoding="utf-8")
    if anomalies:
        pd.DataFrame(anomalies).to_csv(out / "anomalies_lof.csv", index=False, encoding="utf-8")
    ablation_df.to_csv(out / "ablation.csv", index=False, encoding="utf-8")
    S["figures"] = make_figures(out, results, views_order, mask, ablation_df, tag)
    (out / "cp4_report.json").write_text(json.dumps(S, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    write_docs(root, out, S, dates, tag)

    pptx_path = root / "docs" / ("CP4_U8_DEMO.pptx" if args.demo else "CP4_U8.pptx")
    (root / "docs").mkdir(exist_ok=True)
    made = build_pptx(pptx_path, S, dates, args.repo_url, tag)

    log("\nGata. Fișiere create:")
    for p in sorted(out.iterdir()):
        log(f"  {p.relative_to(root)}")
    log(f"  docs/{'CP4_clusters_and_anomalies_DEMO.md' if args.demo else 'CP4_clusters_and_anomalies.md'}")
    if made:
        log(f"  {pptx_path.relative_to(root)}   <- deschide-l, verifică, apoi Fișier > Salvare ca PDF: CP4_U8.pdf")
    log(f"\nRezumat: {n_in} evenimente de intrare -> {n_x} în X. Structuri: "
        + ", ".join(f"{name}={results[name]['structure']}" for name in views_order if results.get(name)))
    return S


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="MEDE U8 · CP4")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent), help="rădăcina repo-ului")
    ap.add_argument("--events", default=None, help="CSV cu evenimente (altfel: arhiva completă EMS)")
    ap.add_argument("--since", default="2012-01-01", help="arhiva EMS: de la data (implicit: de la început)")
    ap.add_argument("--until", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"), help="arhiva EMS: până la data")
    ap.add_argument("--end-offset", type=int, default=0, choices=[0, 1])
    ap.add_argument("--max-events", type=int, default=None, help="test rapid: doar primele N evenimente")
    ap.add_argument("--kmax", type=int, default=6, help="k maxim testat în k-means")
    ap.add_argument("--nsims", type=int, default=200, help="simulări pentru nulul gaussian")
    ap.add_argument("--nboot", type=int, default=200, help="reeșantionări bootstrap")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--repo-url", default=REPO_URL_DEFAULT)
    ap.add_argument("--demo", action="store_true", help="DATE SINTETICE, fără rețea (doar verificare)")
    run(ap.parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
