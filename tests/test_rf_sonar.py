# -*- coding: utf-8 -*-
"""Unit tests for rf_sonar.py (stdlib only). Run: py -m unittest discover -s tests -v"""
import json
import math
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
