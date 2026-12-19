# -*- coding: utf-8 -*-
"""Unit tests for rf_sonar.py (stdlib only). Run: py -m unittest discover -s tests -v"""
import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import rf_sonar as rf  # noqa: E402

SAMPLE = Path(__file__).resolve().parent / "sample_netsh.txt"


class ParserTests(unittest.TestCase):
    def test_percent_dbm_roundtrip(self):
        self.assertEqual(rf.percent_to_dbm(0), -100.0)
        self.assertEqual(rf.percent_to_dbm(100), -50.0)
        self.assertEqual(rf.percent_to_dbm(93), -53.5)
        self.assertEqual(rf.dbm_to_percent(-50), 100)
        self.assertEqual(rf.dbm_to_percent(-100), 0)
        self.assertEqual(rf.dbm_to_percent(-20), 100)   # clamped
        self.assertEqual(rf.dbm_to_percent(-130), 0)    # clamped

    def test_parse_english_sample_all_bssids(self):
        entries = rf.parse_netsh_networks(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(len(entries), 3)
        by_bssid = {e["bssid"]: e for e in entries}
        e1 = by_bssid["00:11:22:33:44:55"]
        self.assertEqual(e1["ssid"], "TestLab-2G")
        self.assertEqual(e1["signal_pct"], 82)
        self.assertEqual(e1["rssi_dbm_est"], -59.0)
        self.assertEqual(e1["channel"], 6)
        self.assertEqual(e1["band"], "2.4GHz")
        self.assertEqual(e1["radio"], "802.11ac")
        e2 = by_bssid["00:11:22:33:44:66"]
        self.assertEqual(e2["signal_pct"], 54)
        self.assertEqual(e2["channel"], 11)
        e3 = by_bssid["aa:bb:cc:dd:ee:01"]
        self.assertEqual(e3["ssid"], "Lab-Five-G")
        self.assertEqual(e3["band"], "5GHz")
        self.assertEqual(e3["channel"], 36)

    def test_parse_thai_labels_and_hidden_ssid(self):
        text = (
            "SSID 1 : \n"
            "    BSSID 1                 : 02:aa:bb:cc:dd:ee\n"
            "         สัญญาณ : 66%\n"
            "         ช่อง : 9\n"
            "         คลื่น : 2.4 GHz\n"
        )
        entries = rf.parse_netsh_networks(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["ssid"], "(hidden)")
        self.assertEqual(entries[0]["signal_pct"], 66)
        self.assertEqual(entries[0]["channel"], 9)
        self.assertEqual(entries[0]["band"], "2.4GHz")

    def test_parse_empty(self):
        self.assertEqual(rf.parse_netsh_networks(""), [])
        self.assertEqual(rf.parse_netsh_networks("nothing useful here\n"), [])


class ModelTests(unittest.TestCase):
    def test_simulate_and_estimate_accuracy(self):
        with tempfile.TemporaryDirectory() as tmp:
            obs_path = Path(tmp) / "obs.jsonl"
            truth_path = Path(tmp) / "truth.json"
            pts = rf.simulate_walk(obs_path, truth_path)
            self.assertEqual(len(pts), 25)
            obs = rf.load_observations(obs_path)
            self.assertEqual(len(obs), 25)
            self.assertTrue(all(o["simulated"] for o in obs))
            truth = {a["bssid"]: a for a in json.loads(truth_path.read_text(encoding="utf-8"))["aps"]}
            estimates = rf.estimate_ap_positions(obs)
            self.assertEqual(len(estimates), 3)
            for est in estimates:
                self.assertEqual(est["status"], "ok", est)
                t = truth[est["bssid"]]
                err = math.hypot(est["x"] - t["x"], est["y"] - t["y"])
                self.assertLess(err, 1.5, f"{est['ssid']} error {err} m")
                self.assertLess(est["rmse_db"], 3.0)

    def test_insufficient_positions(self):
        obs = [
            {"x": 0.0, "y": 0.0, "samples": [{"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "One", "signal_pct": 80, "rssi_dbm_est": -60.0}]},
            {"x": 0.0, "y": 0.0, "samples": [{"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "One", "signal_pct": 82, "rssi_dbm_est": -59.0}]},
            {"x": 2.0, "y": 0.0, "samples": [{"bssid": "aa:bb:cc:dd:ee:ff", "ssid": "One", "signal_pct": 70, "rssi_dbm_est": -65.0}]},
        ]
        est = rf.estimate_ap_positions(obs)
        self.assertEqual(len(est), 1)
        self.assertEqual(est[0]["status"], "insufficient")
        self.assertIsNone(est[0]["x"])
        self.assertEqual(est[0]["n_positions"], 2)

    def test_estimate_empty(self):
        self.assertEqual(rf.estimate_ap_positions([]), [])


class ReportTests(unittest.TestCase):
    def test_report_self_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            obs_path = Path(tmp) / "obs.jsonl"
            truth_path = Path(tmp) / "truth.json"
            out_path = Path(tmp) / "map.html"
            rf.simulate_walk(obs_path, truth_path)
            out, estimates = rf.write_report(obs_path, out_path, truth_path=truth_path)
            self.assertTrue(out.exists())
            self.assertEqual(len(estimates), 3)
            html = out.read_text(encoding="utf-8")
            self.assertIn("<canvas", html)
            self.assertIn("AP-Alpha", html)
            self.assertIn("const DATA =", html)
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertIn("ไม่ใช่ SONAR", html)

    def test_cli_scan_input_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "scan.json"
            rc = rf.main(["scan", "--input", str(SAMPLE), "--json", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(len(data["networks"]), 3)

    def test_cli_record_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            obs = Path(tmp) / "obs.jsonl"
            html = Path(tmp) / "r.html"
            self.assertEqual(rf.main(["record", "--x", "0", "--y", "0", "--input", str(SAMPLE), "--out", str(obs)]), 0)
            self.assertEqual(rf.main(["record", "--x", "2", "--y", "0", "--input", str(SAMPLE), "--out", str(obs)]), 0)
            self.assertEqual(rf.main(["record", "--x", "2", "--y", "2", "--input", str(SAMPLE), "--out", str(obs)]), 0)
            loaded = rf.load_observations(obs)
            self.assertEqual(len(loaded), 3)
            self.assertEqual(len(loaded[0]["samples"]), 3)
            self.assertEqual(rf.main(["report", str(obs), "-o", str(html)]), 0)
            self.assertTrue(html.exists())
            self.assertIn("<canvas", html.read_text(encoding="utf-8"))

    def test_cli_report_missing_file_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = rf.main(["report", str(Path(tmp) / "nope.jsonl"), "-o", str(Path(tmp) / "x.html")])
            self.assertEqual(rc, 2)


class LiveTests(unittest.TestCase):
    @staticmethod
    def _fake_scan():
        return rf.parse_netsh_networks(SAMPLE.read_text(encoding="utf-8"))

    def test_state_refresh_and_record_appends(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "live_obs.jsonl"
            st = rf.EnvironmentState(self._fake_scan, interval=0.5, obs_path=rec, record_path=rec)
            s = st.refresh()
            self.assertTrue(s["ok"])
            self.assertEqual(s["summary"]["network_count"], 3)
            self.assertEqual(s["summary"]["ssid_count"], 2)
            self.assertEqual(s["summary"]["strongest_signal_pct"], 82)
            self.assertEqual(s["recorded_observations"], 1)
            self.assertEqual(len(rf.load_observations(rec)), 1)

            st.update_position(2, 0, 1)
            s = st.refresh()
            self.assertEqual(s["recorded_observations"], 2)
            self.assertEqual(s["previous_position"]["x"], 0.0)
            self.assertEqual(s["previous_position"]["y"], 0.0)
            self.assertEqual(s["last_move"]["dx"], 2.0)
            self.assertEqual(s["last_move"]["dy"], 0.0)
            self.assertEqual(s["last_move"]["distance_m"], 2.0)
            self.assertEqual(len(s["recorded_points"]), 2)
            lines = rf.load_observations(rec)
            self.assertEqual(len(lines), 2)
            self.assertEqual((lines[1]["x"], lines[1]["y"], lines[1]["z"]), (2.0, 0.0, 1.0))
            net = [n for n in s["networks"] if n["bssid"] == "00:11:22:33:44:55"][0]
            self.assertEqual(net["history"], [82, 82])
            self.assertEqual(net["trend_pct"], 0)

            # moving to a third position triggers position estimation
            st.update_position(0, 4, 1)
            s = st.refresh()
            self.assertGreaterEqual(len(s["positions"]), 1)
            self.assertTrue(any(p["status"] == "ok" for p in s["positions"].values()))

            self.assertEqual(st.update_position(y=3)["x"], 0.0)
            self.assertEqual(st.update_position(y=3)["y"], 3.0)
            with self.assertRaises(ValueError):
                st.update_position(x="abc")

    def test_compass_persists_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "compass.json"
            st = rf.EnvironmentState(self._fake_scan, interval=0.5, compass_path=cp)
            self.assertFalse(st.status()["compass"]["calibrated"])
            self.assertEqual(st.status()["compass"]["north_offset_deg"], 0.0)
            c = st.set_compass(90)
            self.assertEqual(c["north_offset_deg"], 90.0)
            self.assertTrue(c["calibrated"])
            self.assertTrue(cp.exists())
            # brand-new instance (server restart) loads the saved reference once and forever
            st2 = rf.EnvironmentState(self._fake_scan, interval=0.5, compass_path=cp)
            s2 = st2.status()
            self.assertTrue(s2["compass"]["calibrated"])
            self.assertEqual(s2["compass"]["north_offset_deg"], 90.0)
            self.assertIsNotNone(s2["compass"]["calibrated_at"])
            self.assertEqual(st2.set_compass(450)["north_offset_deg"], 90.0)
            self.assertEqual(st2.set_compass(-30)["north_offset_deg"], 330.0)
            with self.assertRaises(ValueError):
                st2.set_compass("north")

    def test_fit_path_loss_and_calibration_persists(self):
        # synthetic RSSI from Tx=-50 dBm, n=3.0 at 1, 2, 4 m
        tx, n = -50.0, 3.0
        pts = [{"distance_m": d, "rssi_dbm_est": tx - 10.0 * n * math.log10(d)}
               for d in (1.0, 2.0, 4.0)]
        model = rf.fit_path_loss(pts)
        self.assertTrue(model["calibrated"])
        self.assertTrue(model["fitted"])
        self.assertAlmostEqual(model["tx_dbm"], tx, places=1)
        self.assertAlmostEqual(model["n"], n, places=2)
        self.assertLess(model["rmse_db"], 0.05)
        # near-field inconsistent points (only 2 dB drop from 0.3 -> 1.0 m) must not fit n<1.6
        odd = [{"distance_m": 0.3, "rssi_dbm_est": -53.0},
               {"distance_m": 1.0, "rssi_dbm_est": -55.0}]
        m2 = rf.fit_path_loss(odd)
        self.assertFalse(m2["fitted"])
        self.assertEqual(m2["n"], rf.DEFAULT_PATH_LOSS_N)
        self.assertIn("fixed n=2.8", m2["method"])

        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "calibration.json"
            st = rf.EnvironmentState(self._fake_scan, interval=0.5, calibration_path=cp)
            self.assertFalse(st.status()["calibration"]["model"]["calibrated"])
            st.refresh()
            cal = st.add_calibration_point(distance_m=2.0, bssid="00:11:22:33:44:55", note="phone 2m")
            self.assertEqual(len(cal["points"]), 1)
            self.assertTrue(cal["model"]["calibrated"])
            self.assertIn("00:11:22:33:44:55", cal["models"])
            self.assertTrue(cp.exists())
            s = st.status()
            net = [x for x in s["networks"] if x["bssid"] == "00:11:22:33:44:55"][0]
            self.assertAlmostEqual(net["distance_m"], 2.0, delta=0.05)
            self.assertEqual(net["distance_source"], "device")
            # restart: calibration loaded from disk
            st2 = rf.EnvironmentState(self._fake_scan, interval=0.5, calibration_path=cp)
            s2 = st2.status()
            self.assertTrue(s2["calibration"]["model"]["calibrated"])
            self.assertEqual(len(s2["calibration"]["points"]), 1)
            net2 = [x for x in s2["networks"] if x["bssid"] == "00:11:22:33:44:55"]
            # (networks empty before refresh, but calibration persisted)
            self.assertEqual(net2, [])
            st2.refresh()
            net2 = [x for x in st2.status()["networks"] if x["bssid"] == "00:11:22:33:44:55"][0]
            self.assertAlmostEqual(net2["distance_m"], 2.0, delta=0.05)
            with self.assertRaises(ValueError):
                st2.add_calibration_point(distance_m=-1)
            with self.assertRaises(ValueError):
                st2.add_calibration_point(distance_m=1, bssid="ff:ff:ff:ff:ff:ff")
            st2.clear_calibration()
            self.assertFalse(st2.status()["calibration"]["model"]["calibrated"])

    def test_place_reference_device_on_map_auto_calibrates(self):
        with tempfile.TemporaryDirectory() as tmp:
            cal = Path(tmp) / "calibration.json"
            ap = Path(tmp) / "ap_positions.json"
            st = rf.EnvironmentState(self._fake_scan, interval=0.5, calibration_path=cal, ap_positions_path=ap)
            st.refresh()
            st.update_position(1.0, 0.0, 1.0)
            res = st.set_ap_position(bssid="00:11:22:33:44:55", x=1.3, y=0.0)
            self.assertAlmostEqual(res["distance_m"], 0.3, places=2)
            self.assertTrue(res["calibrated"])
            self.assertTrue(ap.exists())
            s = st.status()
            net = [n for n in s["networks"] if n["bssid"] == "00:11:22:33:44:55"][0]
            self.assertAlmostEqual(net["distance_m"], 0.3, delta=0.02)
            self.assertEqual(net["distance_source"], "device")
            self.assertAlmostEqual(net["map_distance_m"], 0.3, places=2)
            self.assertEqual(s["calibration"]["points"][-1]["distance_m"], 0.3)
            self.assertIn("00:11:22:33:44:55", s["ap_positions"])
            # persists across restart
            st2 = rf.EnvironmentState(self._fake_scan, interval=0.5, calibration_path=cal, ap_positions_path=ap)
            self.assertIn("00:11:22:33:44:55", st2.status()["ap_positions"])
            self.assertTrue(st2.status()["calibration"]["model"]["calibrated"])
            with self.assertRaises(ValueError):
                st2.set_ap_position(bssid="00:11:22:33:44:55", x="bad", y=0)

    def test_http_api_and_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "obs.jsonl"
            cp = Path(tmp) / "compass.json"
            cp2 = Path(tmp) / "calibration.json"
            st = rf.EnvironmentState(self._fake_scan, interval=0.5, obs_path=rec, record_path=rec,
                                     compass_path=cp, calibration_path=cp2)
            srv = rf.make_server(st, "127.0.0.1", 0)
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            st.start()
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                with urllib.request.urlopen(base + "/api/status", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    data = json.loads(r.read().decode("utf-8"))
                for key in ("ok", "summary", "networks", "positions", "position",
                            "previous_position", "last_move", "recorded_points",
                            "recorded_observations", "scan_interval_s", "ap_positions",
                            "calibration"):
                    self.assertIn(key, data)
                self.assertGreaterEqual(data["scan_count"], 1)
                self.assertEqual(len(data["networks"]), 3)

                with urllib.request.urlopen(base + "/api/health", timeout=5) as r:
                    health = json.loads(r.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["service"], "rf-sonar-live")

                with urllib.request.urlopen(base + "/api/history", timeout=5) as r:
                    hist = json.loads(r.read().decode("utf-8"))
                self.assertEqual(len(hist["series"]), 3)

                with urllib.request.urlopen(base + "/", timeout=5) as r:
                    html = r.read().decode("utf-8")
                self.assertIn("<canvas", html)
                self.assertIn("id=\"posmap\"", html)
                self.assertIn("id=\"posSnap\"", html)
                self.assertIn("id=\"calNet\"", html)
                self.assertIn("id=\"placeApMode\"", html)
                self.assertIn("id=\"appVersion\"", html)
                self.assertIn("/api/calibration", html)
                self.assertIn("/api/ap-positions", html)
                self.assertIn("/api/status", html)
                self.assertIn("/api/compass", html)
                self.assertIn("/api/stream", html)
                self.assertNotIn("https://", html)

                with urllib.request.urlopen(base + "/api/calibration", timeout=5) as r:
                    cal0 = json.loads(r.read().decode("utf-8"))
                self.assertFalse(cal0["model"]["calibrated"])
                req = urllib.request.Request(
                    base + "/api/calibration",
                    data=json.dumps({"bssid": "00:11:22:33:44:55", "distance_m": 2.0,
                                     "note": "test"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    cal_d = json.loads(r.read().decode("utf-8"))
                self.assertTrue(cal_d["calibration"]["model"]["calibrated"])
                self.assertEqual(cal_d["calibration"]["model"]["n"], 2.8)
                net55 = [n for n in cal_d["networks"] if n["bssid"] == "00:11:22:33:44:55"][0]
                self.assertAlmostEqual(net55["distance_m"], 2.0, delta=0.1)
                self.assertEqual(net55["distance_source"], "device")
                self.assertTrue(cp2.exists())
                req = urllib.request.Request(base + "/api/calibration", method="DELETE")
                with urllib.request.urlopen(req, timeout=5) as r:
                    cal_clr = json.loads(r.read().decode("utf-8"))
                self.assertFalse(cal_clr["calibration"]["model"]["calibrated"])
                self.assertEqual(cal_clr["calibration"]["points"], [])

                with urllib.request.urlopen(base + "/api/compass", timeout=5) as r:
                    comp = json.loads(r.read().decode("utf-8"))
                self.assertFalse(comp["compass"]["calibrated"])
                req = urllib.request.Request(
                    base + "/api/compass",
                    data=json.dumps({"north_offset_deg": 135}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    comp = json.loads(r.read().decode("utf-8"))
                self.assertEqual(comp["compass"]["north_offset_deg"], 135.0)
                self.assertTrue(comp["compass"]["calibrated"])
                self.assertTrue(cp.exists())
                with urllib.request.urlopen(base + "/api/status", timeout=5) as r:
                    data2 = json.loads(r.read().decode("utf-8"))
                self.assertEqual(data2["compass"]["north_offset_deg"], 135.0)

                req = urllib.request.Request(
                    base + "/api/position",
                    data=json.dumps({"x": 3, "y": 1, "z": 1.2}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    d = json.loads(r.read().decode("utf-8"))
                self.assertEqual(d["position"]["x"], 3.0)
                self.assertEqual(d["previous_position"]["x"], 0.0)
                self.assertIsNotNone(d["last_move"])
                self.assertGreaterEqual(d["recorded_observations"], 2)

                req = urllib.request.Request(
                    base + "/api/ap-positions",
                    data=json.dumps({"bssid": "00:11:22:33:44:55", "x": 3.3, "y": 1.0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    ap_d = json.loads(r.read().decode("utf-8"))
                self.assertIn("00:11:22:33:44:55", ap_d["ap_positions"])
                self.assertAlmostEqual(ap_d["ap_positions"]["00:11:22:33:44:55"]["x"], 3.3)
                self.assertTrue(ap_d["calibration"]["model"]["calibrated"])
                self.assertAlmostEqual(ap_d["calibration"]["points"][-1]["distance_m"], 0.3, places=2)
                req = urllib.request.Request(base + "/api/refresh", data=b"", method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    d = json.loads(r.read().decode("utf-8"))
                self.assertGreaterEqual(d["scan_count"], 2)

                req = urllib.request.Request(
                    base + "/api/position",
                    data=json.dumps({"x": "abc", "y": 0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)

                req = urllib.request.Request(base + "/api/stream",
                                             headers={"Accept": "text/event-stream"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
                    event_line = r.readline().decode("utf-8").strip()
                    data_line = r.readline().decode("utf-8").strip()
                self.assertEqual(event_line, "event: status")
                self.assertTrue(data_line.startswith("data: {"))
                self.assertIn("networks", json.loads(data_line[len("data: "):]))
            finally:
                st.stop()
                srv.shutdown()
                srv.server_close()
                th.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
