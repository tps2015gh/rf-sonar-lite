# -*- coding: utf-8 -*-
"""Unit tests for rf_sonar.py v2 (measured Wi-Fi RSSI monitor). Run: py -m unittest discover -s tests -v"""
import json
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
        self.assertEqual(by_bssid["00:11:22:33:44:66"]["signal_pct"], 54)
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


class StateTests(unittest.TestCase):
    @staticmethod
    def _fake_scan():
        return rf.parse_netsh_networks(SAMPLE.read_text(encoding="utf-8"))

    def test_refresh_summary_history_trend(self):
        st = rf.EnvironmentState(self._fake_scan, interval=0.5)
        s = st.refresh()
        self.assertTrue(s["ok"])
        self.assertEqual(s["version"], rf.APP_VERSION)
        self.assertEqual(s["summary"]["network_count"], 3)
        self.assertEqual(s["summary"]["ssid_count"], 2)
        self.assertEqual(s["summary"]["strongest_signal_pct"], 82)
        self.assertEqual(s["summary"]["avg_signal_pct"], 68.7)
        self.assertEqual(s["summary"]["bands"], {"2.4GHz": 2, "5GHz": 1})
        net = [n for n in s["networks"] if n["bssid"] == "00:11:22:33:44:55"][0]
        self.assertEqual(net["history"], [82])
        self.assertIsNone(net["trend_pct"])
        s2 = st.refresh()
        self.assertEqual(s2["scan_count"], 2)
        net2 = [n for n in s2["networks"] if n["bssid"] == "00:11:22:33:44:55"][0]
        self.assertEqual(net2["history"], [82, 82])
        self.assertEqual(net2["trend_pct"], 0)
        self.assertFalse(s2["stale"])

    def test_scan_error_is_reported(self):
        def bad_scan():
            raise RuntimeError("netsh boom")
        st = rf.EnvironmentState(bad_scan, interval=0.5)
        s = st.refresh()
        self.assertFalse(s["ok"])
        self.assertIn("netsh boom", s["error"])
        self.assertEqual(s["scan_count"], 0)
        self.assertEqual(s["networks"], [])

    def test_start_stop_background_thread(self):
        st = rf.EnvironmentState(self._fake_scan, interval=0.5)
        st.start()
        self.assertTrue(st.wait_for_update(0, timeout=3) >= 1)
        self.assertGreaterEqual(st.status()["scan_count"], 1)
        st.stop()

    def test_new_network_detection_and_combined_timeline(self):
        base = rf.parse_netsh_networks(SAMPLE.read_text(encoding="utf-8"))
        current = [base[0]]

        def scan():
            return list(current)

        st = rf.EnvironmentState(scan, interval=0.5)
        s1 = st.refresh()
        self.assertEqual(len(s1["new_networks"]), 1)
        self.assertTrue(s1["networks"][0]["is_new"])
        self.assertIsNotNone(s1["networks"][0]["first_seen_at"])
        s2 = st.refresh()
        self.assertEqual(s2["new_networks"], [])
        self.assertFalse(s2["networks"][0]["is_new"])
        current.append(base[1])
        s3 = st.refresh()
        self.assertEqual([n["bssid"] for n in s3["new_networks"]], [base[1]["bssid"]])
        self.assertEqual([n["bssid"] for n in s3["networks"] if n["is_new"]], [base[1]["bssid"]])
        tl = st.timeline_dict()
        self.assertEqual(tl["points"], 3)
        self.assertEqual(len(tl["times"]), 3)
        self.assertEqual(len(tl["times_iso"]), 3)
        self.assertEqual(len(tl["series"]), 2)
        s0 = [x for x in tl["series"] if x["bssid"] == base[0]["bssid"]][0]
        s1 = [x for x in tl["series"] if x["bssid"] == base[1]["bssid"]][0]
        self.assertEqual(s0["values"], [82, 82, 82])
        self.assertEqual(s1["values"], [None, None, 54])
        self.assertEqual(s1["ssid"], base[1]["ssid"])
        self.assertEqual(tl["times"], sorted(tl["times"]))

    def test_only_measured_fields_and_no_positions(self):
        st = rf.EnvironmentState(self._fake_scan, interval=0.5)
        s = st.refresh()
        allowed = {"ssid", "bssid", "signal_pct", "rssi_dbm_est", "channel", "band", "radio",
                   "trend_pct", "history", "is_new", "first_seen_at"}
        for n in s["networks"]:
            self.assertEqual(set(n.keys()), allowed)
        self.assertNotIn("positions", s)
        self.assertNotIn("calibration", s)
        self.assertNotIn("compass", s)


class HttpTests(unittest.TestCase):
    @staticmethod
    def _fake_scan():
        return rf.parse_netsh_networks(SAMPLE.read_text(encoding="utf-8"))

    def test_http_api_dashboard_and_clean_removals(self):
        st = rf.EnvironmentState(self._fake_scan, interval=0.5)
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
            for key in ("ok", "version", "built_with_ai", "mode", "source", "summary", "networks",
                        "scan_interval_s", "last_scan_age_s", "stale", "measurement",
                        "new_networks"):
                self.assertIn(key, data)
            self.assertEqual(data["version"], "2.2.1")
            self.assertIn("DeepSeek V4.1 Flash 1214", data["built_with_ai"])
            self.assertGreaterEqual(data["scan_count"], 1)
            self.assertEqual(len(data["networks"]), 3)
            self.assertEqual(len(data["new_networks"]), 3)

            with urllib.request.urlopen(base + "/api/health", timeout=5) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertTrue(health["ok"])
            self.assertEqual(health["service"], "rf-sonar-lite")
            self.assertEqual(health["version"], "2.2.1")

            with urllib.request.urlopen(base + "/api/history", timeout=5) as r:
                hist = json.loads(r.read().decode("utf-8"))
            self.assertEqual(len(hist["series"]), 3)
            self.assertTrue(all(s["history"] for s in hist["series"]))

            with urllib.request.urlopen(base + "/api/timeline", timeout=5) as r:
                tl = json.loads(r.read().decode("utf-8"))
            self.assertEqual(tl["version"], "2.2.1")
            self.assertGreaterEqual(tl["points"], 1)
            self.assertEqual(len(tl["times"]), tl["points"])
            self.assertEqual(len(tl["times_iso"]), tl["points"])
            self.assertEqual(len(tl["series"]), 3)
            self.assertTrue(all(len(s["values"]) == tl["points"] for s in tl["series"]))

            with urllib.request.urlopen(base + "/api/export.csv", timeout=5) as r:
                self.assertIn("text/csv", r.headers.get("Content-Type", ""))
                csv_text = r.read().decode("utf-8-sig")
            lines = [ln for ln in csv_text.splitlines() if ln.strip()]
            self.assertEqual(len(lines), 4)
            self.assertIn("bssid", lines[0])
            self.assertIn("00:11:22:33:44:55", csv_text)

            with urllib.request.urlopen(base + "/", timeout=5) as r:
                html = r.read().decode("utf-8")
            for needle in ("<canvas", "id=\"appVersion\"", "id=\"searchBox\"", "id=\"minSig\"",
                           "id=\"csvBtn\"", "id=\"watchNet\"", "id=\"watchThr\"",
                           "id=\"timeline\"", "id=\"tlLegend\"", "id=\"newAlertBar\"",
                           "id=\"projMode\"", "Isometric", "Perspective",
                           "/api/export.csv", "/api/timeline", "v2.2.1",
                           "DeepSeek V4.1 Flash 1214", "opencode-go",
                           "no direction, distance, position, wall or people estimation"):
                self.assertIn(needle, html)
            for removed in ("posmap", "calNet", "posSnap", "placeApMode", "/api/calibration",
                            "/api/compass", "/api/ap-positions", "/api/position"):
                self.assertNotIn(removed, html)

            # removed endpoints really return 404
            for path in ("/api/calibration", "/api/compass", "/api/ap-positions", "/api/position"):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(base + path, timeout=5)
                self.assertEqual(ctx.exception.code, 404)
            req = urllib.request.Request(base + "/api/position", data=b"{}",
                                         headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)

            req = urllib.request.Request(base + "/api/refresh", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=5) as r:
                d = json.loads(r.read().decode("utf-8"))
            self.assertGreaterEqual(d["scan_count"], 2)

            req = urllib.request.Request(base + "/api/stream", headers={"Accept": "text/event-stream"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
                event_line = r.readline().decode("utf-8").strip()
                data_line = r.readline().decode("utf-8").strip()
            self.assertEqual(event_line, "event: status")
            self.assertTrue(data_line.startswith("data: {"))
            payload = json.loads(data_line[len("data: "):])
            self.assertIn("networks", payload)
            self.assertEqual(payload["version"], "2.2.1")
        finally:
            st.stop()
            srv.shutdown()
            srv.server_close()
            th.join(timeout=3)

    def test_cli_scan_input_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "scan.json"
            rc = rf.main(["scan", "--input", str(SAMPLE), "--json", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], "2.2.1")
            self.assertEqual(len(data["networks"]), 3)


if __name__ == "__main__":
    unittest.main()
