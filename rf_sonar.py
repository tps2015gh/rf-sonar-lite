#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rf_sonar.py — Wi-Fi Signal Monitor (measured RSSI dashboard + JSON API).

Reads nearby Wi-Fi networks from Windows ``netsh wlan show networks mode=bssid``
and shows the measured signal strength (signal %, estimated dBm), channel, band
and radio type in a live 3D bar-chart dashboard plus a small HTTP JSON/SSE API.

Only measured values (or values directly derived from the measured signal %)
are shown.  It does NOT estimate direction, distance, position, walls or people:
single-number RSSI from ``netsh`` cannot provide those reliably.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import datetime as dt
import io
import json
import locale
import math
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP_VERSION = "2.2.1"
AI_MODEL_CREDIT = "DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)"

SSID_RE = re.compile(r"^\s*SSID\s+\d+\s*:\s*(.*)$")
BSSID_RE = re.compile(r"^\s*BSSID\s+\d+\s*:\s*([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})")
SIGNAL_RE = re.compile(r"^\s*[^:]+:\s*(\d{1,3})\s*%\s*$")
CHANNEL_RE = re.compile(r"^\s*(?:Channel|ช่อง)\s*:\s*(\d+)", re.I)
BAND_RE = re.compile(r"^\s*(?:Band|คลื่น)\s*:\s*([0-9.]+\s*GHz)", re.I)
RADIO_RE = re.compile(r"^\s*(?:Radio type|ประเภทวิทยุ)\s*:\s*(.+?)\s*$", re.I)


# --------------------------------------------------------------------------- utils
def percent_to_dbm(pct: float) -> float:
    """Approximate Windows signal quality (%) -> dBm (percent = 2*(dBm+100))."""
    return round(float(pct) / 2.0 - 100.0, 1)


def dbm_to_percent(dbm: float) -> int:
    return int(round(min(100.0, max(0.0, 2.0 * (float(dbm) + 100.0)))))


def parse_netsh_networks(text: str):
    """Parse ``netsh wlan show networks mode=bssid`` text into a list of dicts.

    Several BSSIDs may belong to one SSID.  Label matching accepts English and
    Thai Windows labels; the numbering (SSID 1, BSSID 2, ...) does not matter.
    """
    entries = []
    ssid = None
    for raw in text.splitlines():
        line = raw.rstrip()
        m = SSID_RE.match(line)
        if m:
            ssid = m.group(1).strip()
            continue
        m = BSSID_RE.match(line)
        if m:
            entries.append({
                "ssid": ssid or "(hidden)",
                "bssid": m.group(1).lower(),
                "signal_pct": None,
                "rssi_dbm_est": None,
                "channel": None,
                "band": "",
                "radio": "",
            })
            continue
        if not entries:
            continue
        e = entries[-1]
        if e["signal_pct"] is None:
            ms = SIGNAL_RE.match(line)
            if ms:
                pct = max(0, min(100, int(ms.group(1))))
                e["signal_pct"] = pct
                e["rssi_dbm_est"] = percent_to_dbm(pct)
                continue
        mc = CHANNEL_RE.match(line)
        if mc:
            e["channel"] = int(mc.group(1))
            continue
        mb = BAND_RE.match(line)
        if mb:
            e["band"] = mb.group(1).replace(" ", "")
            continue
        mr = RADIO_RE.match(line)
        if mr:
            e["radio"] = mr.group(1).strip()
            continue
    for e in entries:
        if not e["band"] and e["channel"]:
            c = e["channel"]
            e["band"] = "2.4GHz" if c <= 14 else ("5GHz" if c <= 177 else "6GHz")
        if e["rssi_dbm_est"] is None and e["signal_pct"] is not None:
            e["rssi_dbm_est"] = percent_to_dbm(e["signal_pct"])
    return entries


def _oem_encoding() -> str:
    if os.name == "nt":
        try:
            return "cp%d" % ctypes.windll.kernel32.GetOEMCP()
        except Exception:  # noqa: BLE001
            pass
    return locale.getpreferredencoding(False) or "utf-8"


def _decode(data: bytes) -> str:
    for enc in (_oem_encoding(), "utf-8", "cp874"):
        try:
            return data.decode(enc)
        except Exception:  # noqa: BLE001
            continue
    return data.decode("utf-8", errors="replace")


def live_wifi_scan(timeout: int = 30):
    """Run Windows ``netsh wlan show networks mode=bssid`` and parse it."""
    if os.name != "nt":
        raise RuntimeError("live Wi-Fi scan uses Windows 'netsh'; use --input FILE on other systems")
    res = subprocess.run(
        ["netsh", "wlan", "show", "networks", "mode=bssid"],
        capture_output=True, timeout=timeout,
    )
    return parse_netsh_networks(_decode(res.stdout))


def scan_from_input(path: str):
    return parse_netsh_networks(Path(path).read_text(encoding="utf-8", errors="replace"))


def summarize_networks(networks):
    pcts = [n["signal_pct"] for n in networks if n.get("signal_pct") is not None]
    bands = {}
    for n in networks:
        b = n.get("band") or "unknown"
        bands[b] = bands.get(b, 0) + 1
    strongest = None
    if networks:
        strongest = max(networks, key=lambda n: n.get("signal_pct") if n.get("signal_pct") is not None else -1)
    return {
        "network_count": len(networks),
        "ssid_count": len({n.get("ssid") for n in networks}),
        "strongest_ssid": strongest.get("ssid") if strongest else None,
        "strongest_bssid": strongest.get("bssid") if strongest else None,
        "strongest_signal_pct": strongest.get("signal_pct") if strongest else None,
        "strongest_rssi_dbm_est": strongest.get("rssi_dbm_est") if strongest else None,
        "avg_signal_pct": round(sum(pcts) / len(pcts), 1) if pcts else None,
        "min_signal_pct": min(pcts) if pcts else None,
        "max_signal_pct": max(pcts) if pcts else None,
        "bands": bands,
    }


# --------------------------------------------------------------------------- live state
class EnvironmentState:
    """Thread-safe live Wi-Fi measurement state (latest scan + RSSI history)."""

    def __init__(self, scan_fn, interval: float = 4.0, history_len: int = 60,
                 timeline_len: int = 600, source: str = "windows-netsh"):
        self.scan_fn = scan_fn
        self.interval = max(0.5, float(interval))
        self.history_len = max(2, int(history_len))
        self.timeline_len = max(10, int(timeline_len))
        self.source = source
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._thread = None
        self.started_at = time.time()
        self.seq = 0
        self.scan_count = 0
        self.last_scan_epoch = None
        self.last_scan_iso = None
        self.last_error = None
        self.networks = []
        self.summary = summarize_networks([])
        self._history = {}
        self.first_seen = {}
        self.timeline = []
        self.ssids = {}

    def refresh(self):
        error = None
        entries = []
        try:
            entries = list(self.scan_fn() or [])
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        with self._cond:
            now = time.time()
            if error is None:
                iso_now = dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="seconds")
                new_bssids = set()
                for e in entries:
                    b = e.get("bssid")
                    if b and b not in self.first_seen:
                        new_bssids.add(b)
                for b in new_bssids:
                    self.first_seen[b] = iso_now
                nets = []
                for e in entries:
                    bssid = e.get("bssid")
                    if not bssid:
                        continue
                    pct = e.get("signal_pct")
                    ssid = e.get("ssid") or "(hidden)"
                    self.ssids[bssid] = ssid
                    hist = self._history.setdefault(bssid, [])
                    prev = hist[-1] if hist else None
                    if pct is not None:
                        pct = int(pct)
                        hist.append(pct)
                        if len(hist) > self.history_len:
                            del hist[:-self.history_len]
                    nets.append({
                        "ssid": ssid,
                        "bssid": bssid,
                        "signal_pct": pct,
                        "rssi_dbm_est": e.get("rssi_dbm_est"),
                        "channel": e.get("channel"),
                        "band": e.get("band") or "",
                        "radio": e.get("radio") or "",
                        "trend_pct": (pct - prev) if (pct is not None and prev is not None) else None,
                        "history": list(hist),
                        "is_new": bssid in new_bssids,
                        "first_seen_at": self.first_seen.get(bssid),
                    })
                # keep only currently visible BSSIDs in history
                visible = {n["bssid"] for n in nets}
                self._history = {k: v for k, v in self._history.items() if k in visible}
                # combined time-series snapshot (all networks, timestamped)
                vals = {n["bssid"]: n["signal_pct"] for n in nets if n["signal_pct"] is not None}
                self.timeline.append({"t": round(now, 3), "iso": iso_now, "values": vals})
                if len(self.timeline) > self.timeline_len:
                    del self.timeline[:-self.timeline_len]
                self.networks = nets
                self.summary = summarize_networks(nets)
                self.scan_count += 1
                self.last_scan_epoch = now
                self.last_scan_iso = iso_now
                self.last_error = None
            else:
                self.last_error = error
            self.seq += 1
            self._cond.notify_all()
        return self.status()

    def status(self):
        with self._lock:
            now = time.time()
            age = round(now - self.last_scan_epoch, 2) if self.last_scan_epoch else None
            stale = age is None or age > max(self.interval * 3.0, 12.0)
            nets = []
            for n in self.networks:
                item = dict(n)
                item["history"] = list(n.get("history", []))
                nets.append(item)
            return {
                "ok": self.last_error is None and self.last_scan_epoch is not None,
                "service": "rf-sonar-lite",
                "version": APP_VERSION,
                "built_with_ai": AI_MODEL_CREDIT,
                "mode": "wifi-signal-monitor",
                "source": self.source,
                "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "scan_interval_s": self.interval,
                "scan_count": self.scan_count,
                "uptime_s": round(now - self.started_at, 1),
                "last_scan_at": self.last_scan_iso,
                "last_scan_age_s": age,
                "stale": bool(stale),
                "error": self.last_error,
                "summary": dict(self.summary),
                "networks": nets,
                "new_networks": [
                    {"bssid": n["bssid"], "ssid": n["ssid"], "signal_pct": n["signal_pct"]}
                    for n in self.networks if n.get("is_new")
                ],
                "measurement": ("Measured Windows Wi-Fi RSSI (netsh): signal %, estimated dBm, channel, band, radio. "
                                "No direction, distance, position, wall or people detection."),
            }

    def timeline_dict(self):
        """Combined timeline of all networks: times[] + series[].values aligned by index."""
        with self._lock:
            times = [p["t"] for p in self.timeline]
            times_iso = [p["iso"] for p in self.timeline]
            bssids = []
            seen = set()
            for p in self.timeline:
                for b in p["values"]:
                    if b not in seen:
                        seen.add(b)
                        bssids.append(b)
            series = [{
                "bssid": b,
                "ssid": self.ssids.get(b, "(hidden)"),
                "values": [p["values"].get(b) for p in self.timeline],
            } for b in bssids]
            return {
                "ok": True,
                "service": "rf-sonar-lite",
                "version": APP_VERSION,
                "built_with_ai": AI_MODEL_CREDIT,
                "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "interval_s": self.interval,
                "points": len(self.timeline),
                "times": times,
                "times_iso": times_iso,
                "series": series,
            }

    def wait_for_update(self, last_seq, timeout: float = 15.0):
        with self._cond:
            self._cond.wait_for(lambda: self.seq != last_seq or self._stop.is_set(), timeout=timeout)
            return self.seq

    def _run(self):
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self.interval)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="wifi-scan-loop", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None


# --------------------------------------------------------------------------- dashboard
CSS = """
:root{--bg:#0f1420;--panel:#182033;--panel2:#212b42;--line:#2c3954;--text:#e8edf7;--muted:#9aa8c2;
--accent:#57b6ff;--good:#48d597;--warn:#ffc46b;--bad:#ff6b7a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
 font:14.5px/1.6 "Segoe UI","Leelawadee UI","Tahoma",-apple-system,BlinkMacSystemFont,Roboto,sans-serif}
.wrap{max-width:1160px;margin:0 auto;padding:26px 20px 70px}
h1{margin:0 0 6px;font-size:25px;line-height:1.4}
h2{margin:0 0 12px;font-size:19px}
.sub{color:var(--muted)} .small{font-size:12.5px} .muted{color:var(--muted)}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,"Cascadia Mono",monospace;font-size:12.7px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:13px 15px}
.card .label{color:var(--muted);font-size:12px;letter-spacing:.4px;text-transform:uppercase}
.card .value{font-size:20px;font-weight:650;margin-top:4px;line-height:1.35}
.card .foot{color:var(--muted);font-size:12px;margin-top:3px}
.card.good .value{color:var(--good)} .card.acc .value{color:var(--accent)}
section.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:16px 0}
table{border-collapse:collapse;width:100%;font-size:13.3px}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px;letter-spacing:.3px;text-transform:uppercase}
td.num,th.num{text-align:right;white-space:nowrap}
.tblwrap{overflow-x:auto}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:700;white-space:nowrap}
.pill.live{background:rgba(72,213,151,.18);color:var(--good)}
.pill.live::before{content:'';display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--good);margin-right:6px;animation:rfpulse 1.2s infinite}
@keyframes rfpulse{0%,100%{opacity:1}50%{opacity:.25}}
.pill.stale{background:rgba(255,196,107,.16);color:var(--warn)}
.pill.err{background:rgba(255,107,122,.18);color:var(--bad)}
.pill.ver{background:rgba(87,182,255,.16);color:#8fd0ff}
.callout{border-left:4px solid var(--accent);background:var(--panel2);border-radius:0 9px 9px 0;padding:10px 14px;margin:10px 0}
.callout.warn{border-left-color:var(--warn)}
code{background:var(--panel2);border-radius:5px;padding:1px 5px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.5px}
pre{background:#0b101a;border:1px solid var(--line);border-radius:9px;padding:12px 14px;overflow:auto;font-size:12.4px;line-height:1.55;color:#cfe0ff;white-space:pre-wrap}
.viewer{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:16px 0}
details.panel summary{cursor:pointer;font-weight:650;font-size:16px;color:var(--text)}
details.panel[open] summary{margin-bottom:10px}
.hdr{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin-bottom:10px}
.hdr-status{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:10px}
select,button,input[type=search]{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 11px;font-size:13px;font-family:inherit}
input[type=search]{min-width:220px}
button{cursor:pointer} button:hover{border-color:var(--accent)} button:disabled{opacity:.55;cursor:wait}
.alertbar{border-radius:8px;padding:9px 12px;margin:0 0 10px;font-size:13.5px;font-weight:600;display:none}
.alertbar.ok{display:block;background:rgba(72,213,151,.13);color:var(--good);border:1px solid rgba(72,213,151,.35)}
.alertbar.warn{display:block;background:rgba(255,196,107,.14);color:var(--warn);border:1px solid rgba(255,196,107,.4)}
.alertbar.bad{display:block;background:rgba(255,107,122,.15);color:var(--bad);border:1px solid rgba(255,107,122,.4)}
.alertbar.info{display:block;background:rgba(87,182,255,.14);color:#9bd4ff;border:1px solid rgba(87,182,255,.42)}
#timeline{cursor:default}
.canvasbox{position:relative;background:#0b101a;border:1px solid var(--line);border-radius:10px;overflow:hidden}
canvas{display:block;width:100%;cursor:grab}
.legend{display:flex;flex-wrap:wrap;gap:14px;margin-top:8px;color:var(--muted);font-size:12px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle}
#apInfo{margin-top:8px;font-size:13px;color:#dce9ff;min-height:22px;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:7px 11px}
.spark{vertical-align:middle}
.trend.up{color:var(--good)} .trend.down{color:var(--bad)} .trend.flat{color:var(--muted)}
footer{color:var(--muted);font-size:12px;margin-top:22px;border-top:1px solid var(--line);padding-top:12px}
@media(max-width:700px){.cards{grid-template-columns:1fr 1fr}}
"""

HTML_PAGE = r"""<!doctype html>
<html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Wi-Fi Signal Monitor — LIVE (rf-sonar-lite)</title>
<style>__CSS__</style></head><body><div class="wrap">
<header class="hdr">
  <div>
    <h1>Wi-Fi Signal Monitor — LIVE</h1>
    <div class="sub">ความแรงสัญญาณ Wi-Fi รอบตัวโน้ตบุ๊ก (RSSI จาก Windows netsh) · สแกนทุก <b id="scanEvery">__SCAN_INTERVAL__</b> วินาที · <span id="meta">กำลังเชื่อมต่อ…</span></div>
  </div>
  <div class="hdr-status">
    <span id="appVersion" class="pill ver">v__APP_VERSION__</span>
    <span id="pill" class="pill warn">CONNECTING</span>
    <button id="refreshBtn" type="button">⟳ สแกนเดี๋ยวนี้</button>
  </div>
</header>

<div class="callout"><b>เวอร์ชันสะอาด v__APP_VERSION__ — วัดจริงเท่านั้น:</b> แสดง SSID/BSSID · ความแรง (%) · ประมาณ dBm (≈ %/2 − 100) · ช่อง · คลื่น · ประเภทวิทยุ และประวัติความแรงย้อนหลัง · <b>ไม่มีการประมาณทิศทาง ระยะทาง ตำแหน่ง กำแพง หรือคน</b> (RSSI ค่าเดียวจาก netsh บอกสิ่งเหล่านั้นไม่ได้ จึงเอาออกทั้งหมด)</div>

<div class="cards" id="cards"></div>

<div class="viewer">
  <div id="newAlertBar" class="alertbar"></div>
  <div id="alertBar" class="alertbar"></div>
  <div class="controls">
    <button id="resetView" type="button">↺ รีเซ็ตมุมมอง</button>
    <label class="small muted">มุมมอง 3D: <select id="projMode">
      <option value="iso" selected>Isometric (orthographic)</option>
      <option value="persp">Perspective</option>
    </select></label>
    <span class="small muted">ลากเพื่อหมุนมุมมอง · ล้อเมาส์เพื่อซูม · ชี้ที่แท่งเพื่อดูรายละเอียด · แท่งเรียงจากซ้าย→ขวาตามความแรง</span>
  </div>
  <div class="canvasbox"><canvas id="scene"></canvas></div>
  <div id="apInfo">ชี้ที่แท่งเพื่อดูรายละเอียดเครือข่าย</div>
  <div class="legend">
    <span><span class="dot" style="background:#48d597"></span>≥ 75% (แรงมาก)</span>
    <span><span class="dot" style="background:#b8d563"></span>60–74%</span>
    <span><span class="dot" style="background:#ffc46b"></span>40–59%</span>
    <span><span class="dot" style="background:#ff6b7a"></span>&lt; 40% (อ่อน)</span>
    <span class="muted">แกนตั้ง = ความแรงสัญญาณ (%) · แกนนอน = รายการอุปกรณ์ (ไม่ใช่ทิศทางหรือระยะทาง) · 🆕 = เครือข่ายใหม่ที่เพิ่งพบ</span>
  </div>
  <div class="controls" style="margin-top:10px;margin-bottom:0">
    <label class="small muted">⭐ เฝ้าดูเครือข่าย: <select id="watchNet"><option value="">— ไม่เฝ้าดู —</option></select></label>
    <label class="small muted">แจ้งเตือนเมื่อ: <select id="watchThr">
      <option value="disappear">หายไปจากสแกน</option>
      <option value="30">ต่ำกว่า 30%</option>
      <option value="40">ต่ำกว่า 40%</option>
      <option value="50">ต่ำกว่า 50%</option>
      <option value="60">ต่ำกว่า 60%</option>
    </select></label>
    <span class="small" id="watchInfo"></span>
  </div>
</div>

<section class="panel">
  <h2>📈 กราฟความแรงรวมทุกเครือข่าย <span class="small muted" style="font-weight:400">— แกนนอน = เวลา · แกนตั้ง = ความแรง (%)</span></h2>
  <div class="canvasbox"><canvas id="timeline"></canvas></div>
  <div class="legend" id="tlLegend" style="margin-top:8px"></div>
  <p class="small muted" style="margin-bottom:0">เส้นแต่ละสี = เครือข่าย (BSSID) หนึ่งเส้น · ค่าคือความแรงที่วัดได้ (%) · ช่วงที่ไม่มีเส้น = ไม่เห็นเครือข่ายนั้นในการสแกนช่วงนั้น · เก็บย้อนหลัง 600 จุด (~40 นาทีที่สแกนทุก 4 วิ) ในหน่วยความจำเซิร์ฟเวอร์ (รีสตาร์ตแล้วเริ่มนับใหม่)</p>
</section>

<section class="panel">
  <h2>เครือข่ายที่ตรวจพบ (<span id="netCount">0</span>)</h2>
  <div class="controls" style="margin-bottom:10px">
    <input id="searchBox" type="search" placeholder="🔍 ค้นหา SSID / BSSID">
    <label class="small muted">แสดงเฉพาะ ≥ <select id="minSig">
      <option value="0">ทั้งหมด</option>
      <option value="20">20%</option>
      <option value="40">40%</option>
      <option value="60">60%</option>
      <option value="75">75%</option>
    </select></label>
    <button id="csvBtn" type="button">⬇ ดาวน์โหลด CSV</button>
    <span class="small muted" id="filterInfo"></span>
  </div>
  <div class="tblwrap"><table>
    <thead><tr><th>SSID</th><th>BSSID</th><th class="num">Signal %</th><th class="num">~dBm</th><th class="num">Ch</th><th>Band</th><th>Radio</th><th>Trend</th><th>ประวัติ</th></tr></thead>
    <tbody id="netBody"><tr><td colspan="9" class="muted">กำลังโหลด…</td></tr></tbody>
  </table></div>
  <p class="small muted" style="margin-bottom:0">Trend = ผลต่าง signal % จากสแกนก่อนหน้า (▲ ดีขึ้น / ▼ ลดลง / ▬ คงที่) · ประวัติ = sparkline ค่า RSSI ย้อนหลังล่าสุด · ~dBm เป็นค่าประมาณจาก % (Windows รายงานเป็น %) · ช่วงคลื่นประมาณจากเลขช่องถ้า netsh ไม่ได้ระบุ</p>
</section>

<details class="panel">
  <summary>🔌 API สำหรับโปรแกรมอื่น (JSON / SSE) — คลิกเพื่อดู</summary>
  <p class="small muted">เรียกผ่าน HTTP ได้จากทุกภาษา/เครื่องมือ (เปิด CORS <code>*</code> · อ่านค่าที่วัดได้เท่านั้น):</p>
  <pre>GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/status         # สถานะล่าสุดทั้งหมด (networks, summary, version, age)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/status?refresh=1 # สั่งสแกนใหม่ทันทีแล้วคืน JSON
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/health         # health check สั้น ๆ (ok, version, stale, last_scan_age_s)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/history        # ประวัติ RSSI ย้อนหลังต่อ BSSID
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/timeline       # กราฟรวมทุกเครือข่าย (เวลา × ความแรง %)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/export.csv     # ผลสแกนล่าสุดเป็น CSV (มีประวัติ RSSI)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/stream         # Server-Sent Events (push ทุกครั้งที่สแกน)
POST http://<span id="apiHost">127.0.0.1:8765</span>/api/refresh        # สั่งสแกนใหม่ทันที (คืน JSON สถานะ)</pre>
</details>

<footer>rf-sonar-lite v__APP_VERSION__ · Wi-Fi signal monitor (measured RSSI only — no direction, distance, position, wall or people estimation) · self-contained, no external requests · AI model: DeepSeek V4.1 Flash 1214 (opencode-go) · <span id="footTime"></span></footer>
</div>
<script>__JS__</script></body></html>
"""

JS = r"""
(function(){
  const POLL_MS = 1500;
  const canvas = document.getElementById('scene');
  const ctx = canvas.getContext('2d');
  const infoEl = document.getElementById('apInfo');
  const pill = document.getElementById('pill');
  const meta = document.getElementById('meta');
  const cardsEl = document.getElementById('cards');
  const tbody = document.getElementById('netBody');
  const netCount = document.getElementById('netCount');
  const scanEvery = document.getElementById('scanEvery');
  const refreshBtn = document.getElementById('refreshBtn');
  const resetBtn = document.getElementById('resetView');
  const projMode = document.getElementById('projMode');
  const footTime = document.getElementById('footTime');
  const appVerEl = document.getElementById('appVersion');
  const apiHost = document.getElementById('apiHost');
  const searchBox = document.getElementById('searchBox');
  const minSig = document.getElementById('minSig');
  const csvBtn = document.getElementById('csvBtn');
  const filterInfo = document.getElementById('filterInfo');
  const watchNet = document.getElementById('watchNet');
  const watchThr = document.getElementById('watchThr');
  const watchInfo = document.getElementById('watchInfo');
  const alertBar = document.getElementById('alertBar');
  const newAlertBar = document.getElementById('newAlertBar');
  const tlCanvas = document.getElementById('timeline');
  const tlCtx = tlCanvas ? tlCanvas.getContext('2d') : null;
  const tlLegend = document.getElementById('tlLegend');
  apiHost.textContent = location.host || '127.0.0.1:8765';

  let W = 0, H = 520, zoomFit = 50, zoomScale = 1;
  let yaw = 0.55, elev = 0.95;
  let dragging = false, lx = 0, ly = 0;
  const state = { data: null, error: null, tops: [], hover: null, fetching: false, filter: { q: '', minSig: 0 }, watch: null, known: null, newAlerts: [], tl: null };
  try {
    const saved = window.localStorage.getItem('rf_shot_watch');
    if (saved) state.watch = JSON.parse(saved);
    const knownRaw = window.localStorage.getItem('rf_known_bssids_v1');
    if (knownRaw) state.known = JSON.parse(knownRaw);
    const savedProj = window.localStorage.getItem('rf_proj_mode');
    if (savedProj && projMode) projMode.value = savedProj;
  } catch (e) {}

  function resize(){
    const w = Math.max(460, canvas.parentElement.clientWidth || 800);
    const h = 520;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.height = h + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    W = w; H = h;
    zoomFit = Math.max(24, Math.min(60, W / 12.5));
  }
  function colorFor(pct){
    if (pct >= 75) return '#48d597';
    if (pct >= 60) return '#b8d563';
    if (pct >= 40) return '#ffc46b';
    return '#ff6b7a';
  }
  function fmtAge(sec){
    if (sec == null) return '—';
    if (sec < 2) return 'เมื่อสักครู่';
    if (sec < 90) return Math.round(sec) + ' วิ ที่แล้ว';
    return Math.round(sec / 60) + ' นาที ที่แล้ว';
  }
  function fmtUp(sec){
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return h + ' ชม. ' + m + ' นาที';
    if (m) return m + ' นาที ' + s + ' วิ';
    return s + ' วิ';
  }
  function sortedNets(d){
    return ((d && d.networks) || []).slice().sort(function(a, b){
      const pa = (a.signal_pct == null) ? -1 : a.signal_pct;
      const pb = (b.signal_pct == null) ? -1 : b.signal_pct;
      if (pb !== pa) return pb - pa;
      return String(a.bssid).localeCompare(String(b.bssid));
    });
  }

  function filterNets(d){
    const q = String(state.filter.q || '').trim().toLowerCase();
    const minS = state.filter.minSig || 0;
    return sortedNets(d).filter(function(n){
      if ((n.signal_pct == null ? 0 : n.signal_pct) < minS) return false;
      if (!q) return true;
      return String(n.ssid || '').toLowerCase().indexOf(q) >= 0 || String(n.bssid || '').toLowerCase().indexOf(q) >= 0;
    });
  }

  function draw(){
    if (!W) resize();
    ctx.clearRect(0, 0, W, H);
    const d = state.data;
    const nets = filterNets(d);
    const zm = zoomFit * zoomScale;
    const cx0 = W / 2, cy0 = H / 2 + 128;
    const usePersp = !!(projMode && projMode.value === 'persp');
    const camDist = 15.5;
    function project(x, y, z){
      const c = Math.cos(yaw), s = Math.sin(yaw);
      const rx = x * c - y * s, ry = x * s + y * c;
      const ce = Math.cos(elev), se = Math.sin(elev);
      const ox = rx, oy = (z * ce + ry * se);
      if (!usePersp) return [cx0 + zm * ox, cy0 - zm * oy];
      // perspective: points closer to the camera appear bigger, far ones smaller
      const depth = Math.max(2.0, camDist + (ry * ce - z * se));
      const k = camDist / depth;
      return [cx0 + zm * ox * k, cy0 - zm * oy * k];
    }
    const n = Math.max(nets.length, 1);
    const halfSpan = 4.7;
    const xs = [];
    for (let i = 0; i < nets.length; i++){
      xs.push(nets.length === 1 ? 0 : (-halfSpan + (2 * halfSpan) * i / (nets.length - 1)));
    }
    // floor plane grid (chart floor — not a physical map) — clear lines
    const floorCorners = [project(-5.2, -1.4, 0), project(5.2, -1.4, 0),
                          project(5.2, 1.4, 0), project(-5.2, 1.4, 0)];
    ctx.beginPath();
    ctx.moveTo(floorCorners[0][0], floorCorners[0][1]);
    for (let i = 1; i < floorCorners.length; i++) ctx.lineTo(floorCorners[i][0], floorCorners[i][1]);
    ctx.closePath();
    ctx.fillStyle = 'rgba(60,90,140,0.16)'; ctx.fill();
    ctx.strokeStyle = 'rgba(150,185,235,0.55)'; ctx.lineWidth = 1.5; ctx.stroke();
    for (let gx = -5; gx <= 5; gx += 1){
      const a = project(gx, -1.4, 0), b = project(gx, 1.4, 0);
      ctx.strokeStyle = (gx === 0) ? 'rgba(175,205,250,0.65)' : 'rgba(150,185,235,0.36)';
      ctx.lineWidth = (gx === 0) ? 1.6 : 1.2;
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
    }
    for (let gy = -1; gy <= 1; gy += 1){
      const a = project(-5, gy, 0), b = project(5, gy, 0);
      ctx.strokeStyle = (gy === 0) ? 'rgba(175,205,250,0.50)' : 'rgba(150,185,235,0.36)';
      ctx.lineWidth = (gy === 0) ? 1.4 : 1.2;
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
    }
    // horizontal reference lines for 25 / 50 / 75 / 100 %
    const maxH = 3.6;
    ctx.font = '10.5px "Segoe UI", Tahoma, sans-serif';
    for (let k = 1; k <= 4; k++){
      const z = maxH * k / 4;
      const a = project(-5.2, 0, z), b = project(5.2, 0, z);
      ctx.strokeStyle = 'rgba(160,195,245,0.30)';
      ctx.setLineDash([4, 4]); ctx.lineWidth = 1.1;
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(190,210,240,0.95)';
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText((k * 25) + '%', b[0] + 6, b[1]);
    }
    // bars sorted left->right by signal strength
    state.tops = [];
    const order = nets.map(function(net, i){ return { net: net, x: xs[i] }; });
    const drawn = order.map(function(it){
      const base = project(it.x, 0, 0);
      return { it: it, base: base };
    }).sort(function(a, b){ return a.base[1] - b.base[1]; });
    drawn.forEach(function(item){
      const net = item.it.net, base = item.base;
      const pct = (net.signal_pct == null) ? 0 : net.signal_pct;
      const h = Math.max(0.08, (pct / 100) * maxH);
      const top = project(item.it.x, 0, h);
      const col = colorFor(pct);
      const hovered = state.hover === net.bssid;
      // base shadow
      ctx.beginPath(); ctx.ellipse(base[0], base[1], hovered ? 20 : 16, hovered ? 8 : 6, 0, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(87,182,255,0.10)'; ctx.fill();
      // bar
      const grad = ctx.createLinearGradient(base[0], base[1], top[0], top[1]);
      grad.addColorStop(0, 'rgba(120,150,200,0.14)');
      grad.addColorStop(0.35, col + '66');
      grad.addColorStop(1, col);
      ctx.strokeStyle = grad; ctx.lineWidth = hovered ? 24 : 18; ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(base[0], base[1]); ctx.lineTo(top[0], top[1]); ctx.stroke();
      if (hovered){
        ctx.strokeStyle = 'rgba(255,255,255,0.85)'; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(base[0], base[1]); ctx.lineTo(top[0], top[1]); ctx.stroke();
      }
      // top dot
      ctx.beginPath(); ctx.arc(top[0], top[1], hovered ? 8 : 6, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
      // label
      ctx.font = 'bold 12.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'bottom'; ctx.fillStyle = '#e8edf7';
      const label = (net.ssid || '(hidden)') + '  ' + (net.signal_pct == null ? '?' : pct) + '%';
      ctx.fillText(label, top[0], top[1] - 10);
      state.tops.push({ bssid: net.bssid, x: top[0], y: top[1] });
    });
    if (!nets.length){
      ctx.font = '14px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillStyle = '#9aa8c2';
      ctx.fillText(d && d.error ? ('สแกนไม่สำเร็จ: ' + d.error) : 'ยังไม่พบเครือข่าย Wi-Fi', W / 2, H / 2 - 20);
    }
    // axis captions
    ctx.font = '12px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
    ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic'; ctx.fillStyle = 'rgba(154,168,194,0.95)';
    ctx.fillText('แกนตั้ง = ความแรงสัญญาณ (%) · แท่งเรียงซ้าย→ขวาตามความแรง · ไม่ใช่ทิศทางหรือระยะทาง', 14, H - 14);
  }

  function mkCard(label, value, foot, cls){
    const el = document.createElement('div');
    el.className = 'card' + (cls ? ' ' + cls : '');
    const l = document.createElement('div'); l.className = 'label'; l.textContent = label;
    const v = document.createElement('div'); v.className = 'value'; v.textContent = value;
    const f = document.createElement('div'); f.className = 'foot'; f.textContent = foot || '';
    el.appendChild(l); el.appendChild(v); el.appendChild(f);
    return el;
  }
  function sparkline(hist){
    const ns = 'http://www.w3.org/2000/svg';
    const vals = (hist || []).slice(-24);
    if (vals.length < 2) return document.createTextNode('—');
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('width', '66'); svg.setAttribute('height', '18'); svg.setAttribute('class', 'spark');
    const mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals);
    const span = Math.max(1, mx - mn);
    const pts = vals.map(function(v, i){
      const x = 2 + i * 62 / (vals.length - 1);
      const y = 16 - (v - mn) / span * 13;
      return x.toFixed(1) + ',' + y.toFixed(1);
    }).join(' ');
    const pl = document.createElementNS(ns, 'polyline');
    pl.setAttribute('points', pts); pl.setAttribute('fill', 'none');
    pl.setAttribute('stroke', colorFor(vals[vals.length - 1]));
    pl.setAttribute('stroke-width', '1.6'); pl.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(pl);
    return svg;
  }

  function renderCards(d){
    const s = d.summary || {};
    cardsEl.textContent = '';
    const bands = s.bands || {};
    const bandTxt = Object.keys(bands).length ? Object.keys(bands).map(function(k){ return k + ' ×' + bands[k]; }).join(' · ') : '—';
    cardsEl.appendChild(mkCard('เครือข่ายที่เห็น', String(s.network_count == null ? 0 : s.network_count),
      'SSID ไม่ซ้ำ ' + (s.ssid_count == null ? 0 : s.ssid_count) + ' · BSSID', 'acc'));
    cardsEl.appendChild(mkCard('แรงสุด', (s.strongest_signal_pct == null ? '—' : s.strongest_signal_pct + '%'),
      (s.strongest_ssid || '—') + ' (~' + (s.strongest_rssi_dbm_est == null ? '?' : s.strongest_rssi_dbm_est) + ' dBm)', 'good'));
    cardsEl.appendChild(mkCard('เฉลี่ย', (s.avg_signal_pct == null ? '—' : s.avg_signal_pct + '%'),
      s.min_signal_pct == null ? 'ยังไม่มีข้อมูล' : ('ช่วง ' + s.min_signal_pct + '–' + s.max_signal_pct + '%')));
    cardsEl.appendChild(mkCard('แบนด์/คลื่น', bandTxt, 'จาก netsh'));
    cardsEl.appendChild(mkCard('สแกนสะสม', String(d.scan_count || 0),
      'ทุก ' + d.scan_interval_s + ' วิ · อัป ' + fmtUp(d.uptime_s)));
    cardsEl.appendChild(mkCard('แหล่งข้อมูล', (d.source === 'windows-netsh' ? 'netsh (สด)' : 'ไฟล์ทดสอบ'), d.source || '', ''));
  }

  function renderTable(d){
    const allNets = sortedNets(d);
    const nets = filterNets(d);
    netCount.textContent = String(nets.length);
    if (filterInfo) filterInfo.textContent = (nets.length === allNets.length)
      ? ('ทั้งหมด ' + allNets.length + ' เครือข่าย')
      : ('แสดง ' + nets.length + ' / ' + allNets.length + ' เครือข่าย (ตามตัวกรอง)');
    tbody.textContent = '';
    if (!nets.length){
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 9; td.className = 'muted';
      if (d.error) td.textContent = 'สแกนไม่สำเร็จ: ' + d.error;
      else if (allNets.length) td.textContent = 'ไม่พบเครือข่ายตามตัวกรอง — ล้างช่องค้นหาหรือลดเกณฑ์ขั้นต่ำ';
      else td.textContent = 'ยังไม่พบเครือข่าย Wi-Fi (netsh ไม่พบสัญญาณ หรือกำลังสแกน)';
      tr.appendChild(td); tbody.appendChild(tr);
      return;
    }
    nets.forEach(function(n){
      const tr = document.createElement('tr');
      const ssid = document.createElement('td');
      const b = document.createElement('b'); b.textContent = n.ssid || '(hidden)'; ssid.appendChild(b);
      if (state.newAlerts.some(function(a){ return a.bssid === n.bssid; })){
        const badge = document.createElement('span');
        badge.textContent = ' 🆕 ใหม่';
        badge.style.cssText = 'color:#8fd0ff;font-size:11px;font-weight:700;margin-left:4px';
        ssid.appendChild(badge);
      }
      const bssid = document.createElement('td'); bssid.className = 'mono'; bssid.textContent = n.bssid;
      const sig = document.createElement('td'); sig.className = 'num'; sig.textContent = n.signal_pct == null ? '—' : n.signal_pct + '%';
      const dbm = document.createElement('td'); dbm.className = 'num'; dbm.textContent = n.rssi_dbm_est == null ? '—' : String(n.rssi_dbm_est);
      const ch = document.createElement('td'); ch.className = 'num'; ch.textContent = n.channel == null ? '—' : String(n.channel);
      const band = document.createElement('td'); band.textContent = n.band || '—';
      const radio = document.createElement('td'); radio.textContent = n.radio || '—';
      const trend = document.createElement('td');
      const trSpan = document.createElement('span');
      if (n.trend_pct == null){ trSpan.className = 'trend flat'; trSpan.textContent = '—'; }
      else if (n.trend_pct > 1){ trSpan.className = 'trend up'; trSpan.textContent = '▲ +' + n.trend_pct + '%'; }
      else if (n.trend_pct < -1){ trSpan.className = 'trend down'; trSpan.textContent = '▼ ' + n.trend_pct + '%'; }
      else { trSpan.className = 'trend flat'; trSpan.textContent = '▬ ' + n.trend_pct + '%'; }
      trend.appendChild(trSpan);
      const hist = document.createElement('td');
      hist.appendChild(sparkline(n.history));
      [ssid, bssid, sig, dbm, ch, band, radio, trend, hist].forEach(function(td){ tr.appendChild(td); });
      tbody.appendChild(tr);
    });
  }

  function saveWatch(){
    try {
      if (state.watch && state.watch.bssid) window.localStorage.setItem('rf_shot_watch', JSON.stringify(state.watch));
      else window.localStorage.removeItem('rf_shot_watch');
    } catch (e) {}
  }

  function renderWatch(d){
    const nets = sortedNets(d);
    if (watchNet){
      const prev = (state.watch && state.watch.bssid) ? state.watch.bssid : '';
      watchNet.textContent = '';
      const o0 = document.createElement('option');
      o0.value = ''; o0.textContent = '— ไม่เฝ้าดู —'; watchNet.appendChild(o0);
      nets.forEach(function(n){
        const o = document.createElement('option');
        o.value = n.bssid; o.textContent = (n.ssid || '(hidden)') + ' · ' + n.bssid;
        watchNet.appendChild(o);
      });
      if (prev && !nets.some(function(n){ return n.bssid === prev; })){
        const o = document.createElement('option');
        o.value = prev; o.textContent = '(ไม่เห็นในสแกนนี้) ' + prev; watchNet.appendChild(o);
      }
      watchNet.value = prev;
    }
    if (watchThr && state.watch && state.watch.threshold != null) watchThr.value = String(state.watch.threshold);
    if (!alertBar) return;
    if (!state.watch || !state.watch.bssid){
      alertBar.className = 'alertbar'; alertBar.style.display = 'none'; alertBar.textContent = '';
      if (watchInfo) watchInfo.textContent = '';
      return;
    }
    const wb = state.watch.bssid;
    const wn = nets.find(function(n){ return n.bssid === wb; });
    const thr = state.watch.threshold;
    const title = (wn ? wn.ssid : '') || wb;
    if (d.error){
      alertBar.className = 'alertbar bad'; alertBar.textContent = '⚠ สแกนล้มเหลว: ' + d.error;
    } else if (d.stale && !wn){
      alertBar.className = 'alertbar bad'; alertBar.textContent = '⚠ ข้อมูลค้าง/ไม่พบเครือข่ายที่เฝ้าดู: ' + wb;
    } else if (!wn){
      alertBar.className = 'alertbar bad'; alertBar.textContent = '⚠ ไม่พบเครือข่ายที่เฝ้าดูในการสแกนล่าสุด: ' + wb;
    } else if (thr !== 'disappear' && wn.signal_pct != null && wn.signal_pct < Number(thr)){
      alertBar.className = 'alertbar warn';
      alertBar.textContent = '⚠ สัญญาณต่ำกว่าเกณฑ์: ' + title + ' = ' + wn.signal_pct + '% (< ' + thr + '%)';
    } else {
      alertBar.className = 'alertbar ok';
      alertBar.textContent = '✓ เฝ้าดูอยู่: ' + title + ' = ' + (wn.signal_pct == null ? '?' : wn.signal_pct + '%') + ' (เกณฑ์: ' + (thr === 'disappear' ? 'แจ้งเมื่อหายไป' : 'ต่ำกว่า ' + thr + '%') + ')';
    }
    alertBar.style.display = 'block';
    if (watchInfo) watchInfo.textContent = wn ? ('สถานะ: ' + (wn.signal_pct == null ? '—' : wn.signal_pct + '%')) : 'ไม่พบในสแกนนี้';
  }

  function downloadCSV(){
    const d = state.data;
    if (!d) return;
    const rows = [['generated_at', 'ssid', 'bssid', 'signal_pct', 'rssi_dbm_est', 'channel', 'band', 'radio', 'trend_pct', 'history']];
    sortedNets(d).forEach(function(n){
      rows.push([d.generated_at || '', n.ssid || '', n.bssid || '',
        n.signal_pct == null ? '' : n.signal_pct, n.rssi_dbm_est == null ? '' : n.rssi_dbm_est,
        n.channel == null ? '' : n.channel, n.band || '', n.radio || '',
        n.trend_pct == null ? '' : n.trend_pct, (n.history || []).join(' ')]);
    });
    const csvText = '\uFEFF' + rows.map(function(r){
      return r.map(function(v){
        const s = String(v);
        return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
      }).join(',');
    }).join('\n') + '\n';
    const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'rf_wifi_scan.csv';
    document.body.appendChild(a); a.click();
    window.setTimeout(function(){ URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }

  function checkNewNetworks(d){
    const nets = (d && d.networks) || [];
    if (!state.known){
      state.known = {};
      nets.forEach(function(n){ if (n.bssid) state.known[n.bssid] = 1; });
      try { window.localStorage.setItem('rf_known_bssids_v1', JSON.stringify(state.known)); } catch (e) {}
      return;
    }
    let changed = false;
    nets.forEach(function(n){
      if (n.bssid && !state.known[n.bssid]){
        state.known[n.bssid] = 1;
        changed = true;
        if (!state.newAlerts.some(function(a){ return a.bssid === n.bssid; })){
          state.newAlerts.push({ bssid: n.bssid, ssid: n.ssid || '(hidden)', pct: n.signal_pct });
        }
      }
    });
    if (changed){
      try { window.localStorage.setItem('rf_known_bssids_v1', JSON.stringify(state.known)); } catch (e) {}
    }
  }

  function renderNewAlerts(){
    if (!newAlertBar) return;
    if (!state.newAlerts.length){
      newAlertBar.className = 'alertbar'; newAlertBar.style.display = 'none'; newAlertBar.textContent = '';
      document.title = 'Wi-Fi Signal Monitor — LIVE (rf-sonar-lite)';
      return;
    }
    newAlertBar.className = 'alertbar info';
    newAlertBar.style.display = 'block';
    newAlertBar.textContent = '';
    const span = document.createElement('span');
    span.textContent = '🆕 พบเครือข่ายใหม่ ' + state.newAlerts.length + ' รายการ: ' + state.newAlerts.map(function(a){
      return a.ssid + ' (' + a.bssid + ')' + (a.pct == null ? '' : ' ' + a.pct + '%');
    }).join(' · ');
    newAlertBar.appendChild(span);
    const btn = document.createElement('button');
    btn.type = 'button'; btn.textContent = '✓ รับทราบ';
    btn.style.cssText = 'margin-left:10px;padding:3px 9px;font-size:12px';
    btn.addEventListener('click', function(){
      state.newAlerts = [];
      renderNewAlerts();
      if (state.data) renderTable(state.data);
    });
    newAlertBar.appendChild(btn);
    document.title = '(ใหม่ ' + state.newAlerts.length + ') Wi-Fi Signal Monitor — LIVE';
  }

  const TL_COLORS = ['#57b6ff', '#48d597', '#ffc46b', '#ff7ad9', '#b18cff', '#ff6b7a', '#7fe3ff', '#d4e157', '#ff9f43', '#66d9c2'];

  async function fetchTimeline(){
    try {
      const r = await fetch('/api/timeline', { cache: 'no-store' });
      if (!r.ok) return;
      state.tl = await r.json();
      drawTimeline();
    } catch (e) {}
  }

  function drawTimeline(){
    if (!tlCanvas || !tlCtx) return;
    const w = Math.max(460, tlCanvas.parentElement.clientWidth || 800);
    const h = 300;
    const dpr = window.devicePixelRatio || 1;
    if (tlCanvas.width !== Math.floor(w * dpr) || tlCanvas.height !== Math.floor(h * dpr)){
      tlCanvas.width = Math.floor(w * dpr);
      tlCanvas.height = Math.floor(h * dpr);
      tlCanvas.style.height = h + 'px';
    }
    const c2 = tlCtx;
    c2.setTransform(dpr, 0, 0, dpr, 0, 0);
    c2.clearRect(0, 0, w, h);
    const L = 48, R = 16, T = 14, B = 30;
    const pw = w - L - R, ph = h - T - B;
    c2.font = '11px "Segoe UI", Tahoma, sans-serif';
    for (let p = 0; p <= 100; p += 25){
      const y = T + ph - (p / 100) * ph;
      c2.strokeStyle = (p === 0) ? 'rgba(150,185,235,0.5)' : 'rgba(150,185,235,0.2)';
      c2.lineWidth = (p === 0) ? 1.4 : 1;
      c2.beginPath(); c2.moveTo(L, y); c2.lineTo(L + pw, y); c2.stroke();
      c2.fillStyle = 'rgba(190,210,240,0.92)';
      c2.textAlign = 'right'; c2.textBaseline = 'middle';
      c2.fillText(p + '%', L - 8, y);
    }
    const tl = state.tl;
    if (!tl || !tl.times || !tl.times.length){
      c2.fillStyle = '#9aa8c2'; c2.textAlign = 'center'; c2.textBaseline = 'middle';
      c2.font = '13px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      c2.fillText('กำลังรอข้อมูลกราฟ… (จะเริ่มวาดหลังสแกน)', L + pw / 2, T + ph / 2);
      if (tlLegend) tlLegend.textContent = '';
      return;
    }
    const t0 = tl.times[0], t1 = tl.times[tl.times.length - 1];
    const span = Math.max(1, t1 - t0);
    function tx(t){
      return tl.times.length === 1 ? L + pw / 2 : L + ((t - t0) / span) * pw;
    }
    const nTicks = Math.min(4, tl.times.length);
    c2.fillStyle = 'rgba(190,210,240,0.92)';
    c2.font = '11px "Segoe UI", Tahoma, sans-serif';
    c2.textAlign = 'center'; c2.textBaseline = 'top';
    for (let k = 0; k < nTicks; k++){
      const idx = nTicks === 1 ? 0 : Math.round(k * (tl.times.length - 1) / (nTicks - 1));
      const px = tl.times.length === 1 ? tx(tl.times[0]) : tx(tl.times[idx]);
      c2.strokeStyle = 'rgba(150,185,235,0.16)'; c2.lineWidth = 1;
      c2.beginPath(); c2.moveTo(px, T); c2.lineTo(px, T + ph); c2.stroke();
      const label = new Date(tl.times[idx] * 1000).toLocaleTimeString('th-TH', { hour12: false });
      c2.fillText(label, Math.min(Math.max(px, L + 30), L + pw - 30), T + ph + 8);
    }
    const series = tl.series || [];
    series.forEach(function(s, si){
      const col = TL_COLORS[si % TL_COLORS.length];
      c2.strokeStyle = col; c2.lineWidth = 2; c2.lineJoin = 'round'; c2.lineCap = 'round';
      let i = 0;
      while (i < s.values.length){
        while (i < s.values.length && s.values[i] == null) i++;
        if (i >= s.values.length) break;
        c2.beginPath();
        let started = false;
        while (i < s.values.length && s.values[i] != null){
          const v = Math.max(0, Math.min(100, s.values[i]));
          const x = tx(tl.times[i]), y = T + ph - (v / 100) * ph;
          if (!started){ c2.moveTo(x, y); started = true; } else c2.lineTo(x, y);
          i++;
        }
        c2.stroke();
      }
      for (let j = 0; j < s.values.length; j++){
        if (s.values[j] == null) continue;
        const isLast = (j === s.values.length - 1) || (s.values[j + 1] == null);
        if (s.values.length <= 2 || isLast){
          const v = Math.max(0, Math.min(100, s.values[j]));
          const x = tx(tl.times[j]), y = T + ph - (v / 100) * ph;
          c2.fillStyle = col;
          c2.beginPath(); c2.arc(x, y, 3, 0, Math.PI * 2); c2.fill();
        }
      }
    });
    if (tlLegend){
      tlLegend.textContent = '';
      series.forEach(function(s, si){
        const col = TL_COLORS[si % TL_COLORS.length];
        const vals = s.values.filter(function(v){ return v != null; });
        const lastV = vals.length ? vals[vals.length - 1] : null;
        const sp = document.createElement('span');
        const dot = document.createElement('span');
        dot.className = 'dot'; dot.style.background = col;
        sp.appendChild(dot);
        sp.appendChild(document.createTextNode((s.ssid || '(hidden)') + ' (' + s.bssid + ') · ' + (lastV == null ? '—' : lastV + '%')));
        tlLegend.appendChild(sp);
      });
    }
  }

  function updateHoverInfo(){
    const d = state.data;
    if (!state.hover || !d){
      infoEl.textContent = 'ชี้ที่แท่งเพื่อดูรายละเอียดเครือข่าย';
      return;
    }
    const n = (d.networks || []).find(function(x){ return x.bssid === state.hover; });
    if (!n){ infoEl.textContent = ''; return; }
    let txt = n.ssid + ' (' + n.bssid + ') · ' + n.signal_pct + '% (~' + n.rssi_dbm_est + ' dBm)';
    if (n.trend_pct != null) txt += ' · เปลี่ยน ' + (n.trend_pct > 0 ? '+' : '') + n.trend_pct + '%';
    txt += ' · ช่อง ' + (n.channel == null ? '?' : n.channel) + ' ' + (n.band || '') + ' ' + (n.radio || '');
    infoEl.textContent = txt;
  }

  function render(d){
    state.data = d;
    scanEvery.textContent = d.scan_interval_s;
    if (d.error){
      pill.className = 'pill err'; pill.textContent = 'ERROR';
    } else if (d.stale){
      pill.className = 'pill stale'; pill.textContent = 'STALE';
    } else {
      pill.className = 'pill live'; pill.textContent = 'LIVE';
    }
    const when = d.last_scan_at ? new Date(d.last_scan_at).toLocaleTimeString('th-TH') : '—';
    meta.textContent = 'สแกนครั้งที่ ' + d.scan_count + ' · ล่าสุด ' + when + ' (' + fmtAge(d.last_scan_age_s) + ')' + (d.error ? ' · error: ' + d.error : '');
    footTime.textContent = 'อัปเดตหน้าจอ ' + new Date().toLocaleTimeString('th-TH');
    if (appVerEl){
      appVerEl.textContent = 'v' + (d.version || '?');
      appVerEl.title = 'rf-sonar-lite version ' + (d.version || '?') + ' · กด F5 เพื่อโหลดหน้าเว็บเวอร์ชันล่าสุด';
    }
    checkNewNetworks(d);
    renderNewAlerts();
    renderCards(d);
    renderTable(d);
    renderWatch(d);
    draw();
    updateHoverInfo();
  }

  async function poll(){
    if (state.fetching) return;
    state.fetching = true;
    try {
      const r = await fetch('/api/status', { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const d = await r.json();
      state.error = null;
      render(d);
      fetchTimeline();
    } catch (err) {
      state.error = String((err && err.message) || err);
      pill.className = 'pill err'; pill.textContent = 'OFFLINE';
      meta.textContent = 'เชื่อมต่อเซิร์ฟเวอร์ไม่ได้: ' + state.error;
    } finally {
      state.fetching = false;
    }
  }
  async function forceRefresh(){
    refreshBtn.disabled = true;
    const old = refreshBtn.textContent;
    refreshBtn.textContent = 'กำลังสแกน…';
    try {
      const r = await fetch('/api/refresh', { method: 'POST' });
      if (r.ok){ render(await r.json()); fetchTimeline(); }
    } catch (err) {
      state.error = String((err && err.message) || err);
    } finally {
      refreshBtn.disabled = false; refreshBtn.textContent = old;
    }
  }

  refreshBtn.addEventListener('click', forceRefresh);
  if (searchBox) searchBox.addEventListener('input', function(){
    state.filter.q = searchBox.value;
    if (state.data){ renderTable(state.data); draw(); }
  });
  if (minSig) minSig.addEventListener('change', function(){
    state.filter.minSig = parseFloat(minSig.value) || 0;
    if (state.data){ renderTable(state.data); draw(); }
  });
  if (csvBtn) csvBtn.addEventListener('click', downloadCSV);
  if (watchNet) watchNet.addEventListener('change', function(){
    const v = watchNet.value;
    if (!v) state.watch = null;
    else state.watch = { bssid: v, threshold: (state.watch && state.watch.threshold) || (watchThr ? watchThr.value : 'disappear') };
    saveWatch();
    if (state.data) renderWatch(state.data);
  });
  if (watchThr) watchThr.addEventListener('change', function(){
    if (state.watch){
      state.watch.threshold = watchThr.value;
    } else if (watchNet && watchNet.value){
      state.watch = { bssid: watchNet.value, threshold: watchThr.value };
    }
    saveWatch();
    if (state.data) renderWatch(state.data);
  });
  resetBtn.addEventListener('click', function(){ yaw = 0.55; elev = 0.95; zoomScale = 1; draw(); });
  if (projMode) projMode.addEventListener('change', function(){
    try { window.localStorage.setItem('rf_proj_mode', projMode.value); } catch (e) {}
    draw();
  });
  canvas.addEventListener('mousedown', function(e){ dragging = true; lx = e.clientX; ly = e.clientY; canvas.style.cursor = 'grabbing'; });
  window.addEventListener('mouseup', function(){ dragging = false; canvas.style.cursor = 'grab'; });
  window.addEventListener('mousemove', function(e){
    if (dragging){
      yaw += (e.clientX - lx) * 0.008;
      elev = Math.max(0.25, Math.min(1.35, elev + (e.clientY - ly) * 0.006));
      lx = e.clientX; ly = e.clientY;
      draw();
      return;
    }
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !W) return;
    const mx = (e.clientX - rect.left) * (W / rect.width);
    const my = (e.clientY - rect.top) * (H / rect.height);
    let best = null, bd = 34 * 34;
    (state.tops || []).forEach(function(t){
      const dx = mx - t.x, dy = my - t.y, d = dx * dx + dy * dy;
      if (d < bd){ bd = d; best = t.bssid; }
    });
    if (best !== state.hover){ state.hover = best; updateHoverInfo(); draw(); }
    if (!dragging) canvas.style.cursor = best ? 'pointer' : 'grab';
  });
  canvas.addEventListener('wheel', function(e){
    e.preventDefault();
    zoomScale = Math.max(0.5, Math.min(3.0, zoomScale * (e.deltaY < 0 ? 1.1 : 0.9)));
    draw();
  }, { passive: false });
  canvas.addEventListener('mouseleave', function(){ state.hover = null; updateHoverInfo(); draw(); });
  window.addEventListener('resize', function(){ resize(); draw(); if (state.tl) drawTimeline(); });

  resize();
  poll();
  window.setInterval(poll, POLL_MS);
})();
"""


def build_live_html(interval_s: float) -> str:
    js = JS.replace("__APP_VERSION__", APP_VERSION)
    return (HTML_PAGE
            .replace("__CSS__", CSS)
            .replace("__JS__", js)
            .replace("__SCAN_INTERVAL__", str(interval_s))
            .replace("__APP_VERSION__", APP_VERSION))


# --------------------------------------------------------------------------- HTTP API
class LiveHandler(BaseHTTPRequestHandler):
    server_version = "RFSonarLite/" + APP_VERSION

    def log_message(self, fmt, *args):  # keep console clean
        pass

    @property
    def env(self) -> EnvironmentState:
        return self.server.env  # type: ignore[attr-defined]

    def _send(self, code, body, ctype):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        if path in ("/", "/index.html", "/live"):
            self._send(200, build_live_html(self.env.interval), "text/html; charset=utf-8")
        elif path == "/api/status":
            if (qs.get("refresh") or ["0"])[0].lower() in ("1", "true", "yes"):
                self.env.refresh()
            self._json(200, self.env.status())
        elif path == "/api/health":
            st = self.env.status()
            self._json(200, {
                "ok": bool(st["ok"]),
                "service": "rf-sonar-lite",
                "version": APP_VERSION,
                "uptime_s": st["uptime_s"],
                "scan_count": st["scan_count"],
                "scan_interval_s": st["scan_interval_s"],
                "last_scan_at": st["last_scan_at"],
                "last_scan_age_s": st["last_scan_age_s"],
                "stale": st["stale"],
                "error": st["error"],
            })
        elif path == "/api/history":
            st = self.env.status()
            self._json(200, {
                "service": "rf-sonar-lite",
                "version": APP_VERSION,
                "generated_at": st["generated_at"],
                "scan_interval_s": st["scan_interval_s"],
                "history_len": self.env.history_len,
                "series": [{"bssid": n["bssid"], "ssid": n["ssid"], "history": n["history"]}
                           for n in st["networks"]],
            })
        elif path == "/api/timeline":
            self._json(200, self.env.timeline_dict())
        elif path == "/api/export.csv":
            st = self.env.status()
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(["generated_at", "ssid", "bssid", "signal_pct", "rssi_dbm_est",
                        "channel", "band", "radio", "trend_pct", "history"])
            for n in st["networks"]:
                w.writerow([st["generated_at"], n.get("ssid"), n.get("bssid"), n.get("signal_pct"),
                            n.get("rssi_dbm_est"), n.get("channel"), n.get("band"), n.get("radio"),
                            n.get("trend_pct"), " ".join(str(v) for v in n.get("history", []))])
            self._send(200, "\ufeff" + buf.getvalue(), "text/csv; charset=utf-8")
        elif path == "/api/stream":
            self._stream()
        elif path == "/api":
            self._json(200, {
                "service": "rf-sonar-lite",
                "version": APP_VERSION,
                "built_with_ai": AI_MODEL_CREDIT,
                "endpoints": {
                    "GET /api/status": "current measured status JSON (+ ?refresh=1 to scan now)",
                    "GET /api/health": "short health check",
                    "GET /api/history": "per-BSSID short RSSI history",
                    "GET /api/timeline": "combined time-series of all networks (time vs signal %)",
                    "GET /api/export.csv": "latest scan as CSV (with RSSI history)",
                    "GET /api/stream": "Server-Sent Events stream (event: status)",
                    "POST /api/refresh": "force an immediate scan",
                },
            })
        else:
            self._json(404, {"error": "not found", "path": parsed.path})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/api/refresh", "/api/scan"):
            self._json(200, self.env.refresh())
            return
        self._json(404, {"error": "not found", "path": parsed.path})

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.close_connection = True
        last = -1
        try:
            while not self.env._stop.is_set():
                seq = self.env.wait_for_update(last, timeout=10.0)
                if seq == last:
                    self.wfile.write(b": heartbeat\n\n")
                else:
                    payload = json.dumps(self.env.status(), ensure_ascii=False)
                    self.wfile.write(("event: status\ndata: " + payload + "\n\n").encode("utf-8"))
                    last = seq
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            return


class LiveServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(env: EnvironmentState, host: str = "127.0.0.1", port: int = 8765) -> LiveServer:
    srv = LiveServer((host, int(port)), LiveHandler)
    srv.env = env  # type: ignore[attr-defined]
    return srv


# --------------------------------------------------------------------------- CLI
def _print_scan(entries):
    if not entries:
        print("No Wi-Fi networks found (or netsh output could not be parsed).")
        return
    print(f"{'SSID':28} {'BSSID':17} {'SIG%':>4} {'~dBm':>6} {'CH':>3} {'BAND':7} RADIO")
    for e in entries:
        pct = e.get("signal_pct")
        dbm = e.get("rssi_dbm_est")
        print(f"{(e.get('ssid') or '')[:28]:28} {e['bssid']:17} "
              f"{(str(pct) if pct is not None else '?'):>4} {(str(dbm) if dbm is not None else '?'):>6} "
              f"{(str(e.get('channel')) if e.get('channel') else '?'):>3} {e.get('band',''):7} {e.get('radio','')}")


def cmd_scan(args):
    entries = scan_from_input(args.input) if args.input else live_wifi_scan()
    _print_scan(entries)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "version": APP_VERSION,
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "networks": entries,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON written: {out}")
    return 0


def cmd_serve(args):
    interval = max(0.5, float(args.interval))
    if args.input:
        in_path = Path(args.input)

        def scan_fn():
            return scan_from_input(in_path)

        source = f"input-file: {in_path}"
    else:
        scan_fn = live_wifi_scan
        source = "windows-netsh"
    env = EnvironmentState(scan_fn, interval=interval, source=source)
    srv = make_server(env, args.host, args.port)
    host, port = srv.server_address[0], srv.server_address[1]
    shown_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    env.start()
    url = f"http://{shown_host}:{port}/"
    print(f"rf-sonar-lite v{APP_VERSION} — Wi-Fi signal monitor (measured RSSI only)")
    print(f"  dashboard    : {url}")
    print(f"  source       : {source}")
    print(f"  scan interval: {interval:g} s")
    print("  API          : /api/status  /api/health  /api/history  /api/stream (SSE)  ·  POST /api/refresh")
    if getattr(args, "open_browser", False):
        print("  opening browser ...")
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print("Press Ctrl+C to stop.", flush=True)
    try:
        srv.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nstopping live server ...")
    finally:
        env.stop()
        srv.server_close()
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="rf_sonar.py",
        description="Wi-Fi signal monitor: measured RSSI dashboard + JSON API (no direction/distance estimation).",
    )
    p.add_argument("--version", action="version", version=f"rf-sonar-lite {APP_VERSION}")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="scan nearby Wi-Fi (Windows netsh) and print measured SSID/BSSID/signal/channel/band/radio")
    s.add_argument("--input", help="parse a saved 'netsh wlan show networks mode=bssid' text file instead of live scan")
    s.add_argument("--json", help="write the scan result JSON here")
    s.set_defaults(func=cmd_scan)

    v = sub.add_parser("serve", help="live HTTP server: realtime dashboard + JSON/SSE API (measured RSSI only)")
    v.add_argument("--host", default="127.0.0.1", help="bind address (default localhost only)")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--interval", type=float, default=4.0, help="seconds between Wi-Fi scans (min 0.5)")
    v.add_argument("--input", help="re-read a saved netsh text file each scan (demo/offline/testing; no real Wi-Fi)")
    v.add_argument("--no-browser", dest="open_browser", action="store_false",
                   help="do not open the dashboard in the default browser automatically")
    v.set_defaults(func=cmd_serve, open_browser=True)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        if argv is None and len(sys.argv) == 1:
            args = parser.parse_args(["serve"])  # easy mode: just run `py rf_sonar.py`
        else:
            parser.print_help()
            return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
