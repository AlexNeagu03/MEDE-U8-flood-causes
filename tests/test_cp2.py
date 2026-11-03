"""Teste pentru run_cp2.py (nu cer rețea). Rulare:  python -m unittest discover -s tests -v"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_cp2 as r  # noqa: E402


def hourly(start, days, **cols):
    idx = pd.date_range(start, periods=24 * days, freq="60min")
    df = pd.DataFrame(index=idx)
    for k in r.HOURLY_VARS:
        df[k] = cols.get(k, 0.0)
    return df


class DailyTests(unittest.TestCase):
    def test_sum_mean_and_24h_rule(self):
        h = hourly("2024-06-01", 3, precipitation=1.0, temperature_2m=10.0, soil_moisture_0_to_7cm=0.3)
        h.loc["2024-06-02 05:00", "precipitation"] = np.nan          # o oră lipsă -> ziua 2 devine NaN
        d = r.to_daily(h)
        self.assertEqual(d.loc["2024-06-01", "precipitation"], 24.0)
        self.assertTrue(np.isnan(d.loc["2024-06-02", "precipitation"]))
        self.assertAlmostEqual(d.loc["2024-06-03", "temperature_2m"], 10.0)
        self.assertAlmostEqual(d.loc["2024-06-03", "soil_moisture_0_to_7cm"], 0.3)


class FeatureTests(unittest.TestCase):
    def daily(self, p=1.0):
        idx = pd.date_range("2024-05-01", "2024-06-15", freq="D")
        return pd.DataFrame({"precipitation": p, "snowfall": 0.0, "temperature_2m": 12.0,
                             "soil_moisture_0_to_7cm": 0.3, "snow_depth": 0.0}, index=idx)

    def test_windows_end_on_event_day(self):
        d = self.daily()
        d.loc["2024-06-15", "precipitation"] = 41.0
        f = r.event_features(d, pd.Timestamp("2024-06-15"), 45.0, 10.0, end_offset=0)
        self.assertAlmostEqual(f["precip_1d_mm"], 41.0)
        self.assertAlmostEqual(f["precip_3d_mm"], 43.0)
        self.assertAlmostEqual(f["precip_30d_mm"], 29 + 41.0)
        self.assertAlmostEqual(f["soil_moisture_antecedent"], 0.3)

    def test_end_offset_excludes_event_day(self):
        d = self.daily()
        d.loc["2024-06-15", "precipitation"] = 41.0
        f = r.event_features(d, pd.Timestamp("2024-06-15"), 45.0, 10.0, end_offset=1)
        self.assertAlmostEqual(f["precip_1d_mm"], 1.0)

    def test_missing_day_gives_nan_no_imputation(self):
        d = self.daily()
        d.loc["2024-06-10", "precipitation"] = np.nan
        f = r.event_features(d, pd.Timestamp("2024-06-15"), 45.0, 10.0)
        self.assertTrue(np.isnan(f["precip_7d_mm"]))
        self.assertFalse(np.isnan(f["precip_3d_mm"]))

    def test_snow_drop_proxy(self):
        d = self.daily()
        d.loc["2024-06-07", "snow_depth"] = 0.50     # zi-8
        d.loc["2024-06-14", "snow_depth"] = 0.20     # zi-1
        f = r.event_features(d, pd.Timestamp("2024-06-15"), 45.0, 10.0)
        self.assertAlmostEqual(f["snow_depth_drop_7d_m"], 0.30)
        d.loc["2024-06-14", "snow_depth"] = 0.90     # a crescut -> 0, nu negativ
        self.assertEqual(r.event_features(d, pd.Timestamp("2024-06-15"), 45.0, 10.0)["snow_depth_drop_7d_m"], 0.0)

    def test_season_encoding_bounds(self):
        f = r.event_features(self.daily(), pd.Timestamp("2024-06-15"), 45.0, 10.0)
        self.assertAlmostEqual(f["season_sin"] ** 2 + f["season_cos"] ** 2, 1.0)


class MatrixTests(unittest.TestCase):
    def table(self, n=10):
        rng = np.random.default_rng(0)
        rows = []
        for i in range(n):
            row = {f: float(rng.gamma(2, 3)) for f in r.FEATURES}
            row.update(event_id=f"E{i}", name="", country="", d0=pd.Timestamp("2024-06-01"), status="ok", detail="")
            rows.append(row)
        return pd.DataFrame(rows)

    def test_drops_feature_with_many_missing_and_rows_with_remaining_nan(self):
        t = self.table(10)
        t.loc[:6, "snowfall_30d_cm"] = np.nan        # 70% lipsă -> trăsătura se scoate
        t.loc[2, "precip_7d_mm"] = np.nan            # 1 rând incomplet -> evenimentul se scoate
        t2, kept, dropped = r.finalize_matrix(t)
        self.assertIn("snowfall_30d_cm", dropped)
        self.assertNotIn("snowfall_30d_cm", kept)
        self.assertEqual(t2.loc[2, "status"], "weather_incomplete")
        self.assertEqual((t2["status"] == "ok").sum(), 9)

    def test_scaling_is_standardized_and_constants_flagged(self):
        t = self.table(12)
        t["snow_depth_drop_7d_m"] = 0.0
        Z, sc = r.make_scaled(t, list(r.FEATURES))
        self.assertIn("snow_depth_drop_7d_m", sc["constant_features"])
        ok = [f for f in r.FEATURES if f != "snow_depth_drop_7d_m"]
        self.assertTrue(np.allclose(Z[ok].mean(), 0, atol=1e-9))
        self.assertTrue(np.allclose(Z[ok].std(ddof=0), 1, atol=1e-9))
        self.assertIn("precip_7d_mm", sc["log1p"])

    def test_pca_ratios_sum_to_one(self):
        t = self.table(15)
        Z, sc = r.make_scaled(t, list(r.FEATURES))
        p = r.pca_baseline(Z, list(r.FEATURES), sc["constant_features"])
        self.assertAlmostEqual(float(p["ratio"].sum()), 1.0, places=6)


class IoTests(unittest.TestCase):
    def test_parse_point_lonlat_order(self):
        self.assertEqual(r.parse_point("POINT (24.9786 35.2250)"), (35.225, 24.9786))
        self.assertEqual(r.parse_point({"type": "Point", "coordinates": [12.0, 45.0]}), (45.0, 12.0))
        self.assertIsNone(r.parse_point("POINT (500 10)"))

    def test_load_cp1_style_csv(self):
        with tempfile.TemporaryDirectory() as td:
            rows = []
            for code, lat, lon, sd in [("EMSR1", 44.4, 26.1, "2024-05-14"), ("EMSR2", 45.9, 10.2, "2024-06-20")]:
                for k in range(3):
                    rows.append(dict(event_id=code, start_date=sd, event_lat=lat, event_lon=lon,
                                     date=str((pd.Timestamp(sd) + pd.Timedelta(days=k)).date()), lat=0.0, lon=0.0))
            p = Path(td) / "joined_event_daily.csv"
            pd.DataFrame(rows).to_csv(p, index=False)
            ev = r.load_events_csv(p)
            self.assertEqual(len(ev), 2)
            self.assertEqual(ev.loc[0, "lat"], 44.4)                      # preferă event_lat, nu lat-ul celulei
            self.assertEqual(ev.loc[1, "d0"], pd.Timestamp("2024-06-20"))

    def test_csv_without_needed_columns_is_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.csv"
            pd.DataFrame({"a": [1]}).to_csv(p, index=False)
            self.assertIsNone(r.load_events_csv(p))

    def test_ems_fetch_filters_flood_europe_and_dates(self):
        fake = r.make_fake_http()
        ev = r.fetch_events_ems("2024-05-14", "2024-12-30", fake)
        self.assertEqual(len(ev), 26)                                     # fără Nepal și fără Wildfire
        self.assertTrue(ev["d0"].between("2024-05-14", "2024-12-30").all())

    def test_open_meteo_fallback_when_variable_is_all_null(self):
        calls = []
        base = r.make_fake_http()

        def get(url, params=None):
            calls.append((params or {}).get("models"))
            resp = base(url, params)
            if params and params["models"] == "era5_land" and "soil_moisture_0_to_7cm" in params["hourly"]:
                n = len(resp["hourly"]["time"])
                resp["hourly"]["soil_moisture_0_to_7cm"] = [None] * n
            return resp

        ev = pd.DataFrame([{"event_id": "E1", "lat": 45.0, "lon": 10.0, "d0": pd.Timestamp("2024-07-10"),
                            "name": "", "country": ""}])
        tab, info, _ = r.build_table(ev, get, None, 0, None)
        self.assertEqual(tab.loc[0, "status"], "ok")
        self.assertEqual(info["used_models"]["soil_moisture_0_to_7cm"], {"era5_seamless": 1})

    def test_http_error_becomes_status_not_crash(self):
        def boom(url, params=None):
            raise RuntimeError("HTTP 400 test")
        ev = pd.DataFrame([{"event_id": "E1", "lat": 45.0, "lon": 10.0, "d0": pd.Timestamp("2024-07-10"),
                            "name": "", "country": ""}])
        tab, info, _ = r.build_table(ev, boom, None, 0, None)
        self.assertEqual(tab.loc[0, "status"], "weather_error")
        self.assertIn("HTTP 400", tab.loc[0, "detail"])

    def test_cache_is_reused(self):
        n = {"calls": 0}
        base = r.make_fake_http()

        def get(url, params=None):
            n["calls"] += 1
            return base(url, params)

        with tempfile.TemporaryDirectory() as td:
            ev = pd.DataFrame([{"event_id": "E1", "lat": 45.0, "lon": 10.0, "d0": pd.Timestamp("2024-07-10"),
                                "name": "", "country": ""}])
            r.build_table(ev, get, Path(td), 0, None)
            first = n["calls"]
            r.build_table(ev, get, Path(td), 0, None)
            self.assertEqual(n["calls"], first)


class EndToEndTests(unittest.TestCase):
    def test_demo_run_writes_everything(self):
        with tempfile.TemporaryDirectory() as td:
            r.main(["--demo", "--root", td])
            out = Path(td) / "outputs" / "cp2_demo"
            for name in ["X_features.csv", "X_scaled.csv", "scaler.json", "feature_dictionary.csv", "feature_stats.csv",
                         "corr_spearman.csv", "alignment_report.json", "fig_distributions.png", "fig_corr_all.png",
                         "fig_corr_cross_source.png", "fig_pca.png", "fig_alignment_example.png"]:
                self.assertTrue((out / name).exists(), name)
            self.assertTrue((Path(td) / "docs" / "CP2_U8_DEMO.pptx").exists())
            X = pd.read_csv(out / "X_features.csv")
            self.assertEqual(len(X), 25)                                  # 26 de intrare, 1 cu gol de date
            self.assertEqual(X.shape[1], 4 + len(r.FEATURES))


if __name__ == "__main__":
    unittest.main()
