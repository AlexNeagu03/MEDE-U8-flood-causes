"""Teste pentru run_cp4.py (nu cer retea decat la testul demo, care e sintetic).
Rulare:  python -m unittest tests/test_cp4.py -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_cp4 as r  # noqa: E402


class PcaKmeansTests(unittest.TestCase):
    def test_pca_reduce_reaches_variance_target(self):
        rng = np.random.default_rng(0)
        M = rng.normal(size=(40, 6))
        scores, ratio, ncomp = r.pca_reduce(M, var_target=0.8, max_comp=6)
        self.assertGreaterEqual(float(np.cumsum(ratio)[ncomp - 1]), 0.8 - 1e-9)
        self.assertEqual(scores.shape[0], 40)
        self.assertEqual(scores.shape[1], ncomp)

    def test_best_kmeans_finds_two_separated_blobs(self):
        rng = np.random.default_rng(1)
        a = rng.normal(loc=[-4, -4], scale=0.3, size=(20, 2))
        b = rng.normal(loc=[4, 4], scale=0.3, size=(20, 2))
        M = np.vstack([a, b])
        best = r.best_kmeans(M, kmax=6, seed=0)
        self.assertIsNotNone(best)
        sil, k, labels, _ = best
        self.assertEqual(k, 2)
        self.assertGreater(sil, 0.8)

    def test_structure_label_flags_outlier_only_split(self):
        labels = np.array([0] * 19 + [1])
        lab = r.structure_label(n=20, labels=labels, p=0.01, ari_mean=0.9, jacc_min=0.9)
        self.assertEqual(lab, "doar outlieri")

    def test_structure_label_nu_below_thresholds(self):
        labels = np.array([0] * 10 + [1] * 10)
        lab = r.structure_label(n=20, labels=labels, p=0.2, ari_mean=0.3, jacc_min=0.2)
        self.assertEqual(lab, "nu")

    def test_structure_label_da_above_thresholds(self):
        labels = np.array([0] * 10 + [1] * 10)
        lab = r.structure_label(n=20, labels=labels, p=0.01, ari_mean=0.8, jacc_min=0.7)
        self.assertEqual(lab, "da")


class NullBootstrapTests(unittest.TestCase):
    def test_null_test_p_value_in_bounds(self):
        rng = np.random.default_rng(2)
        a = rng.normal(loc=[-4, -4], scale=0.3, size=(15, 2))
        b = rng.normal(loc=[4, 4], scale=0.3, size=(15, 2))
        M = np.vstack([a, b])
        best = r.best_kmeans(M, kmax=4, seed=0)
        p95, p, dist = r.null_test(M, best[0], kmax=4, nsims=25, seed=0)
        self.assertEqual(len(dist), 25)
        self.assertGreaterEqual(p, 0.0)
        self.assertLessEqual(p, 1.0)

    def test_bootstrap_stability_perfect_blobs_is_stable(self):
        rng = np.random.default_rng(3)
        a = rng.normal(loc=[-4, -4], scale=0.2, size=(15, 2))
        b = rng.normal(loc=[4, 4], scale=0.2, size=(15, 2))
        M = np.vstack([a, b])
        best = r.best_kmeans(M, kmax=4, seed=0)
        ari_mean, ari_ci, jacc_min = r.bootstrap_stability(M, best[2], best[1], nboot=25, seed=0)
        self.assertGreater(ari_mean, 0.8)
        self.assertGreater(jacc_min, 0.6)


class AblationTests(unittest.TestCase):
    def test_run_ablation_includes_complete_and_groups(self):
        rng = np.random.default_rng(4)
        n = 30
        cols = {f: rng.normal(size=n) for f in r.cp2.FEATURES}
        Z = pd.DataFrame(cols)
        kept = list(r.cp2.FEATURES)
        df = r.run_ablation(Z, kept, kmax=4, seed=0)
        self.assertIn("(complet)", df["grup_eliminat"].tolist())
        for group in r.ABLATION_GROUPS:
            self.assertIn(group, df["grup_eliminat"].tolist())

    def test_best_ablation_returns_none_when_nothing_improves(self):
        records = [
            {"grup_eliminat": "(complet)", "silhouette": 0.5, "delta_vs_complet": 0.0},
            {"grup_eliminat": "ploaie", "silhouette": 0.3, "delta_vs_complet": -0.2},
        ]
        base, group, sil, delta = r._best_ablation(records)
        self.assertEqual(base, 0.5)
        self.assertIsNone(group)

    def test_best_ablation_returns_best_positive_group(self):
        records = [
            {"grup_eliminat": "(complet)", "silhouette": 0.5, "delta_vs_complet": 0.0},
            {"grup_eliminat": "ploaie", "silhouette": 0.6, "delta_vs_complet": 0.1},
            {"grup_eliminat": "zapada", "silhouette": 0.55, "delta_vs_complet": 0.05},
        ]
        base, group, sil, delta = r._best_ablation(records)
        self.assertEqual(group, "ploaie")
        self.assertAlmostEqual(sil, 0.6)


class EmsArchiveParsingTests(unittest.TestCase):
    def test_country_names_full_handles_dicts_and_strings(self):
        names = r._country_names_full([{"short_name": "Romania"}, "Italy"])
        self.assertEqual(names, ["Romania", "Italy"])

    def test_fetch_events_ems_archive_filters_flood_europe_emsr(self):
        calls = {"n": 0}

        def fake_get(url, params=None):
            calls["n"] += 1
            if calls["n"] > 1:
                # a doua pagina (url-ul "next") nu mai are rezultate -> oprire paginare
                return {"results": [], "next": None}
            results = [
                {"code": "EMSR001", "countries": [{"short_name": "Romania"}], "category": {"slug": "flood"},
                 "name": "Flood RO", "centroid": "POINT (26.1 44.4)", "activationTime": "2020-05-01T00:00:00"},
                {"code": "EMSR002", "countries": [{"short_name": "Nepal"}], "category": {"slug": "flood"},
                 "name": "Flood NP", "centroid": "POINT (85.3 27.7)", "activationTime": "2020-05-02T00:00:00"},
                {"code": "EMSN003", "countries": [{"short_name": "Italy"}], "category": {"slug": "flood"},
                 "name": "Risk IT", "centroid": "POINT (12.5 41.9)", "activationTime": "2020-05-03T00:00:00"},
                {"code": "EMSR004", "countries": [{"short_name": "Italy"}], "category": {"slug": "wildfire"},
                 "name": "Fire IT", "centroid": "POINT (12.5 41.9)", "activationTime": "2020-05-04T00:00:00"},
            ]
            return {"results": results, "next": "http://x/?limit=200&offset=200"}

        ev = r.fetch_events_ems_archive("2019-01-01", "2021-01-01", http_get=fake_get)
        self.assertEqual(list(ev["event_id"]), ["EMSR001"])
        self.assertEqual(calls["n"], 2)


class EndToEndTests(unittest.TestCase):
    def test_demo_run_writes_everything(self):
        with tempfile.TemporaryDirectory() as td:
            r.main(["--demo", "--root", td, "--nsims", "10", "--nboot", "10"])
            out = Path(td) / "outputs" / "cp4_demo"
            for name in ["events_cp4.csv", "X_features.csv", "X_scaled.csv", "cp4_report.json", "ablation.csv",
                         "fig_clusters_views.png"]:
                self.assertTrue((out / name).exists(), name)
            self.assertTrue((Path(td) / "docs" / "CP4_U8_DEMO.pptx").exists())


if __name__ == "__main__":
    unittest.main()
