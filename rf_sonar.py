#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rf_sonar.py — Wi-Fi RSSI survey + 3D radio-signal map (NOT acoustic sonar).

This tool listens to ordinary Wi-Fi beacon/probe responses (via Windows
``netsh``), records signal strength at positions you visit, estimates where
access points probably are (log-distance model + grid search), and renders a
self-contained interactive 3D HTML map.

It cannot reconstruct walls or echo ranges like a real SONAR/LiDAR: laptop
Wi-Fi hardware and Windows expose RSSI, not raw echoes or time-of-flight.
Run ``python rf_sonar.py --help`` for commands.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import locale
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP_VERSION = "1.3.0"
DEFAULT_TX_DBM = -55.0      # approx dBm at 1 m (in this tool's percent->dBm scale)
DEFAULT_PATH_LOSS_N = 2.8   # path-loss exponent (2 = free space, 3-4 indoors)
DEFAULT_OBS = Path("captures/observations.jsonl")
DEFAULT_REPORT = Path("rf_map_3d.html")
DEFAULT_COMPASS = Path("captures/compass.json")
DEFAULT_CALIBRATION = Path("captures/calibration.json")
DEFAULT_AP_POSITIONS = Path("captures/ap_positions.json")

SSID_RE = re.compile(r"^\s*SSID\s+\d+\s*:\s*(.*)$")
BSSID_RE = re.compile(r"^\s*BSSID\s+\d+\s*:\s*([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})")
SIGNAL_RE = re.compile(r"^\s*[^:]+:\s*(\d{1,3})\s*%\s*$")
CHANNEL_RE = re.compile(r"^\s*(?:Channel|ช่อง)\s*:\s*(\d+)", re.I)
BAND_RE = re.compile(r"^\s*(?:Band|คลื่น)\s*:\s*([0-9.]+\s*GHz)", re.I)
RADIO_RE = re.compile(r"^\s*(?:Radio type|ประเภทวิทยุ)\s*:\s*(.+?)\s*$", re.I)

DEMO_APS = [
    {"ssid": "AP-Alpha", "bssid": "02:00:00:00:00:01", "x": 1.0, "y": 1.0, "channel": 6, "band": "2.4GHz", "radio": "802.11n"},
    {"ssid": "AP-Beta", "bssid": "02:00:00:00:00:02", "x": 7.5, "y": 1.5, "channel": 36, "band": "5GHz", "radio": "802.11ac"},
    {"ssid": "AP-Gamma", "bssid": "02:00:00:00:00:03", "x": 4.0, "y": 8.0, "channel": 11, "band": "2.4GHz", "radio": "802.11n"},
]


# --------------------------------------------------------------------------- utils
def percent_to_dbm(pct: float) -> float:
    """Approximate Windows signal quality (%) -> dBm (percent = 2*(dBm+100))."""
    return round(pct / 2.0 - 100.0, 1)


def dbm_to_percent(dbm: float) -> int:
    return int(round(min(100.0, max(0.0, 2.0 * (dbm + 100.0)))))


def parse_netsh_networks(text: str):
    """Parse ``netsh wlan show networks mode=bssid`` text into a list of dicts.

    Several BSSIDs may belong to one SSID. Label matching tolerates the English
    and Thai label words; numbering (SSID 1, BSSID 2, ...) does not matter.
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


# --------------------------------------------------------------------------- survey data
def append_observation(path: Path, x: float, y: float, z: float, samples, label: str = "", simulated: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "x": float(x), "y": float(y), "z": float(z),
        "label": label,
        "simulated": bool(simulated),
        "samples": samples,
    }
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def load_observations(path: Path):
    obs = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obs.append(json.loads(line))
    return obs


def simulate_walk(out_path: Path, truth_path: Path | None = None, seed: int = 7,
                  noise_db: float = 1.4, tx_dbm: float = DEFAULT_TX_DBM,
                  path_loss_n: float = DEFAULT_PATH_LOSS_N):
    """Generate a synthetic 5x5 survey grid (no real SSIDs/BSSIDs)."""
    rng = random.Random(seed)
    points = [(float(x), float(y)) for x in range(0, 9, 2) for y in range(0, 9, 2)]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    for (x, y) in points:
        samples = []
        for ap in DEMO_APS:
            d = math.hypot(x - ap["x"], y - ap["y"])
            dbm = tx_dbm - 10.0 * path_loss_n * math.log10(max(d, 1.0)) + rng.gauss(0, noise_db)
            pct = dbm_to_percent(dbm)
            if pct <= 2:
                continue
            samples.append({
                "bssid": ap["bssid"], "ssid": ap["ssid"], "signal_pct": pct,
                "rssi_dbm_est": percent_to_dbm(pct), "channel": ap["channel"],
                "band": ap["band"], "radio": ap["radio"],
            })
        append_observation(out_path, x, y, 1.0, samples, label="sim", simulated=True)
    if truth_path is not None:
        truth_path.parent.mkdir(parents=True, exist_ok=True)
        truth_path.write_text(json.dumps({
            "note": "synthetic ground truth (demo)",
            "aps": [{"ssid": a["ssid"], "bssid": a["bssid"], "x": a["x"], "y": a["y"]} for a in DEMO_APS],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return points


# --------------------------------------------------------------------------- model
def estimate_ap_positions(observations, tx_dbm: float = DEFAULT_TX_DBM,
                          path_loss_n: float = DEFAULT_PATH_LOSS_N,
                          step: float = 0.25, margin: float = 3.0):
    """Estimate each BSSID's (x, y) by grid-searching a log-distance model.

    Needs samples from at least 3 distinct positions. Returns a list of dicts
    with ``status`` = 'ok' or 'insufficient'. Positions/units are metres.
    """
    per = {}
    xs_all = [float(o["x"]) for o in observations]
    ys_all = [float(o["y"]) for o in observations]
    if not xs_all:
        return []
    for o in observations:
        for s in o.get("samples", []):
            if s.get("rssi_dbm_est") is None:
                continue
            rec = per.setdefault(s["bssid"], {"ssid": s.get("ssid", ""), "pts": []})
            rec["pts"].append((float(o["x"]), float(o["y"]), float(s["rssi_dbm_est"]),
                               s.get("signal_pct")))
    minx, maxx, miny, maxy = min(xs_all), max(xs_all), min(ys_all), max(ys_all)
    results = []
    for bssid, info in per.items():
        pts = info["pts"]
        uniq = {(round(x, 2), round(y, 2)) for x, y, _, _ in pts}
        rec = {
            "bssid": bssid, "ssid": info["ssid"], "n_samples": len(pts),
            "n_positions": len(uniq),
            "best_pct": max((p[3] for p in pts if p[3] is not None), default=None),
        }
        if len(uniq) < 3:
            rec.update({"status": "insufficient", "x": None, "y": None, "rmse_db": None,
                        "reason": "needs samples at >=3 distinct positions"})
            results.append(rec)
            continue
        gx0, gx1 = minx - margin, maxx + margin
        gy0, gy1 = miny - margin, maxy + margin
        area = (gx1 - gx0) * (gy1 - gy0)
        st = step
        if area / (st * st) > 250000:
            st = math.sqrt(area / 250000)
        best = None
        nx = int(math.ceil((gx1 - gx0) / st))
        ny = int(math.ceil((gy1 - gy0) / st))
        for ix in range(nx + 1):
            cx = gx0 + ix * st
            for iy in range(ny + 1):
                cy = gy0 + iy * st
                err = 0.0
                for (x, y, rssi, _pct) in pts:
                    d = math.hypot(cx - x, cy - y)
                    pred = tx_dbm - 10.0 * path_loss_n * math.log10(max(d, 0.5))
                    err += (pred - rssi) ** 2
                if best is None or err < best[0]:
                    best = (err, cx, cy)
        err, cx, cy = best
        rec.update({
            "status": "ok", "x": round(cx, 2), "y": round(cy, 2),
            "rmse_db": round(math.sqrt(err / len(pts)), 2),
        })
        results.append(rec)
    results.sort(key=lambda r: (r["status"] != "ok", (r["ssid"] or ""), r["bssid"]))
    return results


# --------------------------------------------------------------------------- report
CSS = """
:root{--bg:#0f1420;--panel:#182033;--panel2:#212b42;--line:#2c3954;--text:#e8edf7;--muted:#9aa8c2;
--accent:#57b6ff;--good:#48d597;--warn:#ffc46b;--bad:#ff6b7a;--est:#ff7ad9}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
 font:14.5px/1.6 "Segoe UI","Leelawadee UI","Tahoma",-apple-system,BlinkMacSystemFont,Roboto,sans-serif}
.wrap{max-width:1160px;margin:0 auto;padding:26px 20px 70px}
h1{margin:0 0 6px;font-size:25px;line-height:1.4}
h2{margin:0 0 12px;font-size:19px} h3{margin:18px 0 8px;font-size:15px}
.sub{color:var(--muted)} .small{font-size:12.5px} .muted{color:var(--muted)}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,"Cascadia Mono",monospace;font-size:12.7px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:12px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:13px 15px}
.card .label{color:var(--muted);font-size:12px;letter-spacing:.4px;text-transform:uppercase}
.card .value{font-size:20px;font-weight:650;margin-top:4px;line-height:1.35}
.card .foot{color:var(--muted);font-size:12px;margin-top:3px}
.card.good .value{color:var(--good)} .card.acc .value{color:var(--accent)} .card.warn .value{color:var(--warn)}
section.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:16px 0}
table{border-collapse:collapse;width:100%;font-size:13.3px}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px;letter-spacing:.3px;text-transform:uppercase}
td.num,th.num{text-align:right;white-space:nowrap}
.tblwrap{overflow-x:auto}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:700;white-space:nowrap}
.pill.ok{background:rgba(72,213,151,.16);color:var(--good)}
.pill.warn{background:rgba(255,196,107,.16);color:var(--warn)}
.callout{border-left:4px solid var(--accent);background:var(--panel2);border-radius:0 9px 9px 0;padding:10px 14px;margin:10px 0}
.callout.warn{border-left-color:var(--warn)} .callout.good{border-left-color:var(--good)}
code{background:var(--panel2);border-radius:5px;padding:1px 5px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.5px}
pre{background:#0b101a;border:1px solid var(--line);border-radius:9px;padding:12px 14px;overflow:auto;font-size:12.4px;line-height:1.55;color:#cfe0ff;white-space:pre-wrap}
ol,ul{margin:6px 0 6px 20px;padding:0} li{margin:4px 0}
.viewer{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:16px 0}
.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:10px}
select,button{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 11px;font-size:13px;font-family:inherit}
button{cursor:pointer} button:hover{border-color:var(--accent)}
.canvasbox{position:relative;background:#0b101a;border:1px solid var(--line);border-radius:10px;overflow:hidden}
canvas{display:block;width:100%;cursor:grab}
.legend{display:flex;flex-wrap:wrap;gap:14px;margin-top:8px;color:var(--muted);font-size:12px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle}
#apInfo{margin-top:6px;font-size:13px;color:#dce9ff;min-height:20px}
footer{color:var(--muted);font-size:12px;margin-top:22px;border-top:1px solid var(--line);padding-top:12px}
@media(max-width:700px){.cards{grid-template-columns:1fr 1fr}}
"""

JS = r"""
(function(){
  const DATA = __DATA_JSON__;
  const canvas = document.getElementById('scene');
  const ctx = canvas.getContext('2d');
  const sel = document.getElementById('apSel');
  let yaw = -0.85, elev = 0.95, zoom = 46;
  let lastW = 0, lastH = 520, raf = null, dragging = false, lx = 0, ly = 0, autoRotate = false;

  function resize(){
    const w = Math.max(480, canvas.parentElement.clientWidth || 800);
    const h = 520;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(w * dpr); canvas.height = Math.floor(h * dpr);
    canvas.style.height = h + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    lastW = w; lastH = h;
  }
  function bounds(){
    const xs = [], ys = [];
    DATA.observations.forEach(o => { xs.push(o.x); ys.push(o.y); });
    DATA.aps.forEach(a => { if (a.status === 'ok' && a.x != null) { xs.push(a.x); ys.push(a.y); } });
    if (!xs.length) return {minx:-1, maxx:9, miny:-1, maxy:9};
    return {minx: Math.min.apply(null, xs) - 1, maxx: Math.max.apply(null, xs) + 1,
            miny: Math.min.apply(null, ys) - 1, maxy: Math.max.apply(null, ys) + 1};
  }
  function project(x, y, z){
    const c = Math.cos(yaw), s = Math.sin(yaw);
    const rx = x * c - y * s, ry = x * s + y * c;
    const ce = Math.cos(elev), se = Math.sin(elev);
    return [lastW / 2 + zoom * rx, lastH / 2 + 40 - zoom * (z * ce + ry * se)];
  }
  function colorFor(pct){
    if (pct >= 75) return '#48d597';
    if (pct >= 60) return '#b8d563';
    if (pct >= 40) return '#ffc46b';
    return '#ff6b7a';
  }
  function draw(){
    if (!lastW) resize();
    ctx.clearRect(0, 0, lastW, lastH);
    const b = bounds();
    ctx.lineWidth = 1;
    for (let x = Math.ceil(b.minx); x <= Math.floor(b.maxx); x++) {
      const a = project(x, b.miny, 0), c2 = project(x, b.maxy, 0);
      ctx.strokeStyle = 'rgba(120,150,200,0.16)';
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(c2[0], c2[1]); ctx.stroke();
    }
    for (let y = Math.ceil(b.miny); y <= Math.floor(b.maxy); y++) {
      const a = project(b.minx, y, 0), c2 = project(b.maxx, y, 0);
      ctx.strokeStyle = 'rgba(120,150,200,0.16)';
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(c2[0], c2[1]); ctx.stroke();
    }
    if (DATA.observations.length > 1) {
      ctx.strokeStyle = 'rgba(87,182,255,0.55)'; ctx.lineWidth = 2;
      ctx.beginPath();
      DATA.observations.forEach((o, i) => { const p = project(o.x, o.y, 0); if (i === 0) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]); });
      ctx.stroke();
    }
    DATA.observations.forEach(o => {
      const p = project(o.x, o.y, 0);
      ctx.fillStyle = '#57b6ff';
      ctx.beginPath(); ctx.arc(p[0], p[1], 2.6, 0, Math.PI * 2); ctx.fill();
    });
    const cur = sel.value;
    const bars = [];
    DATA.observations.forEach(o => {
      const s = (o.samples || []).find(x => x.bssid === cur);
      if (s && s.signal_pct != null) bars.push({x: o.x, y: o.y, pct: s.signal_pct});
    });
    bars.sort((a, b2) => a.y - b2.y);
    bars.forEach(s => {
      const h = Math.max(0.15, (s.signal_pct / 100) * 3.0);
      const p0 = project(s.x, s.y, 0), p1 = project(s.x, s.y, h);
      ctx.strokeStyle = colorFor(s.signal_pct); ctx.lineWidth = 2.2;
      ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.stroke();
      ctx.fillStyle = colorFor(s.signal_pct);
      ctx.beginPath(); ctx.arc(p1[0], p1[1], 3.2, 0, Math.PI * 2); ctx.fill();
    });
    const ap = DATA.aps.find(a => a.bssid === cur);
    ctx.font = '12px "Segoe UI", sans-serif';
    if (ap && ap.status === 'ok') {
      const p0 = project(ap.x, ap.y, 0), p1 = project(ap.x, ap.y, 2.8);
      ctx.strokeStyle = '#ff7ad9'; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.stroke();
      ctx.fillStyle = '#ff7ad9';
      ctx.beginPath(); ctx.arc(p1[0], p1[1], 5.5, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#ffd1f4'; ctx.fillText('AP est', p1[0] + 7, p1[1] - 5);
    }
    if (DATA.truth && DATA.truth.aps) {
      DATA.truth.aps.forEach(t => {
        if (t.bssid !== cur) return;
        const p0 = project(t.x, t.y, 0), p1 = project(t.x, t.y, 2.9);
        ctx.strokeStyle = '#ffc46b'; ctx.lineWidth = 1.5; ctx.setLineDash([4, 3]);
        ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = '#ffc46b';
        ctx.beginPath(); ctx.arc(p1[0], p1[1], 4.2, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = '#ffe1a6'; ctx.fillText('true', p1[0] + 7, p1[1] - 4);
      });
    }
    const info = document.getElementById('apInfo');
    if (info) {
      if (!ap) info.textContent = '';
      else if (ap.status === 'ok') info.textContent = ap.ssid + ' (' + ap.bssid + ') — ประมาณตำแหน่ง (' + ap.x.toFixed(2) + ', ' + ap.y.toFixed(2) + ') m · RMSE ' + ap.rmse_db + ' dB · ' + ap.n_samples + ' ตัวอย่าง';
      else info.textContent = ap.ssid + ' (' + ap.bssid + ') — ข้อมูลไม่พอ (' + (ap.reason || ap.status) + ') · เก็บอย่างน้อย 3 จุดที่ต่างกัน';
    }
  }
  function tick(){
    if (autoRotate) { yaw += 0.004; draw(); raf = requestAnimationFrame(tick); }
    else raf = null;
  }
  DATA.aps.forEach(a => {
    const o = document.createElement('option');
    o.value = a.bssid;
    o.textContent = (a.ssid || '(hidden)') + ' · ' + a.bssid + (a.status === 'ok' ? ' · est' : ' · insufficient');
    sel.appendChild(o);
  });
  sel.addEventListener('change', draw);
  document.getElementById('resetView').addEventListener('click', function(){ yaw = -0.85; elev = 0.95; zoom = 46; draw(); });
  document.getElementById('autoRotate').addEventListener('change', function(e){ autoRotate = e.target.checked; if (autoRotate && !raf) raf = requestAnimationFrame(tick); else if (!autoRotate && raf) { cancelAnimationFrame(raf); raf = null; } });
  canvas.addEventListener('mousedown', function(e){ dragging = true; lx = e.clientX; ly = e.clientY; });
  window.addEventListener('mouseup', function(){ dragging = false; });
  window.addEventListener('mousemove', function(e){
    if (!dragging) return;
    const dx = e.clientX - lx, dy = e.clientY - ly; lx = e.clientX; ly = e.clientY;
    yaw += dx * 0.008; elev = Math.max(0.25, Math.min(1.35, elev + dy * 0.006)); draw();
  });
  canvas.addEventListener('wheel', function(e){ e.preventDefault(); zoom = Math.max(15, Math.min(160, zoom * (e.deltaY < 0 ? 1.1 : 0.9))); draw(); }, {passive: false});
  window.addEventListener('resize', function(){ resize(); draw(); });
  resize(); draw();
})();
"""


def build_report_html(observations, estimates, truth=None, title="RF signal map 3D (Wi-Fi RSSI survey)"):
    xs = [float(o["x"]) for o in observations]
    ys = [float(o["y"]) for o in observations]
    uniq_pos = {(round(float(o["x"]), 2), round(float(o["y"]), 2)) for o in observations}
    bssids = {s["bssid"] for o in observations for s in o.get("samples", [])}
    ok_aps = [a for a in estimates if a["status"] == "ok"]
    extent = f"{max(xs) - min(xs):.1f} × {max(ys) - min(ys):.1f} m" if xs else "—"

    data = {
        "observations": [
            {"x": o["x"], "y": o["y"], "z": o.get("z", 1.0),
             "samples": [
                 {"bssid": s["bssid"], "ssid": s.get("ssid", ""), "signal_pct": s.get("signal_pct"),
                  "rssi_dbm_est": s.get("rssi_dbm_est")}
                 for s in o.get("samples", []) if s.get("signal_pct") is not None
             ]} for o in observations
        ],
        "aps": [
            {k: a.get(k) for k in ("bssid", "ssid", "status", "x", "y", "rmse_db", "n_samples",
                                   "n_positions", "best_pct", "reason")}
            for a in estimates
        ],
        "truth": truth,
    }
    data_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")

    ap_rows = []
    for a in estimates:
        if a["status"] == "ok":
            pos = f"({a['x']:.2f}, {a['y']:.2f})"
            status = '<span class="pill ok">ประเมินแล้ว</span>'
            rmse = f"{a['rmse_db']:.2f} dB"
        else:
            pos = "—"
            status = '<span class="pill warn">ข้อมูลไม่พอ</span>'
            rmse = "—"
        best = f"{a['best_pct']}% (~{percent_to_dbm(a['best_pct'])} dBm)" if a.get("best_pct") is not None else "—"
        ap_rows.append(
            f"<tr><td><b>{esc(a.get('ssid') or '(hidden)')}</b></td><td class='mono'>{esc(a['bssid'])}</td>"
            f"<td class='num'>{a['n_samples']}</td><td class='num'>{a['n_positions']}</td>"
            f"<td class='num'>{best}</td><td class='num'>{pos}</td><td class='num'>{rmse}</td><td>{status}</td></tr>"
        )

    title_html = esc(title)
    generated = dt.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    html = f"""<!doctype html>
<html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title_html}</title>
<style>{CSS}</style></head><body><div class="wrap">
<header>
  <h1>{title_html}</h1>
  <div class="sub">RF signal survey (Wi-Fi RSSI) — ไม่ใช่ SONAR/LiDAR · สร้างเมื่อ <b>{generated}</b> · ไฟล์นี้ self-contained (ไม่อ้างอิงอินเทอร์เน็ต/ไลบรารีภายนอก)</div>
</header>

<div class="callout warn"><b>อ่านก่อน:</b> Wi-Fi scan บนโน้ตบุ๊กให้ค่า <b>RSSI/ความแรงสัญญาณ</b> เท่านั้น ไม่มีเวลาเดินทางของคลื่น/เสียงสะท้อน จึงไม่สามารถสร้างภาพ 3D ของกำแพง/เฟอร์นิเจอร์แบบ SONAR จริงได้ — แผนที่นี้แสดง <b>ความแรงสัญญาณ 3D (x, y ระยะเดิน + ความสูงแท่ง = % สัญญาณ)</b> และตำแหน่ง AP ที่ <b>ประมาณ</b> จากแบบจำลอง log-distance · ยิ่งเดินเก็บหลายจุดจะยิ่งแม่นยำ</div>

<div class="cards">
  <div class="card acc"><div class="label">จุดสำรวจ (observations)</div><div class="value">{len(observations)}</div><div class="foot">ตำแหน่งไม่ซ้ำ {len(uniq_pos)} จุด · ขอบเขต {extent}</div></div>
  <div class="card"><div class="label">BSSID ที่พบ</div><div class="value">{len(bssids)}</div><div class="foot">ประเมินตำแหน่งได้ {len(ok_aps)} / {len(estimates)}</div></div>
  <div class="card good"><div class="label">โมเดลที่ใช้</div><div class="value" style="font-size:15px">Log-distance + grid search</div><div class="foot">RSSI(%) ≈ 2×(dBm+100) · ประมาณ dBm = %/2 − 100</div></div>
  <div class="card"><div class="label">หน่วยและสี</div><div class="value" style="font-size:15px">เมตร (m)</div><div class="foot">แท่งสี: เขียว ≥75% · เหลือง 60–74% · ส้ม 40–59% · แดง &lt;40%</div></div>
</div>

<div class="viewer">
  <div class="controls">
    <label for="apSel"><b>เลือก AP/BSSID:</b></label>
    <select id="apSel"></select>
    <button id="resetView" type="button">↺ รีเซ็ตมุมมอง</button>
    <label class="small"><input type="checkbox" id="autoRotate"> หมุนอัตโนมัติ</label>
    <span class="small muted">ลากเพื่อหมุน · ล้อเมาส์เพื่อซูม</span>
  </div>
  <div class="canvasbox"><canvas id="scene"></canvas></div>
  <div id="apInfo"></div>
  <div class="legend">
    <span><span class="dot" style="background:#57b6ff"></span>จุดที่เดินสำรวจ (พื้น)</span>
    <span><span class="dot" style="background:#48d597"></span>ความแรงสัญญาณ (แท่งสูง = แรง)</span>
    <span><span class="dot" style="background:#ff7ad9"></span>AP ตำแหน่งประมาณ (est)</span>
    <span><span class="dot" style="background:#ffc46b"></span>ตำแหน่งจริง (เฉพาะข้อมูล simulate)</span>
  </div>
</div>

<section class="panel">
  <h2>ตาราง AP / ผลประมาณตำแหน่ง</h2>
  <div class="tblwrap"><table>
    <thead><tr><th>SSID</th><th>BSSID</th><th class="num">ตัวอย่าง</th><th class="num">จุดไม่ซ้ำ</th><th class="num">แรงสุด</th><th class="num">ตำแหน่งประมาณ (x, y) m</th><th class="num">RMSE</th><th>สถานะ</th></tr></thead>
    <tbody>{''.join(ap_rows) or '<tr><td colspan="8" class="muted">— ยังไม่มีข้อมูล</td></tr>'}</tbody>
  </table></div>
  <p class="small muted">ตำแหน่ง AP ประมาณจากค่าความแรงที่จุดสำรวจ (ต้องมีอย่างน้อย 3 จุดที่ต่างกัน) ด้วยแบบจำลอง path loss: RSSI(d) = Tx − 10·n·log10(d) · ค่า Tx/ค่า n เป็นการตั้งสมมติฐาน (ดู <code>--tx-dbm</code>, <code>--n</code>) — ค่าที่ได้เป็น "ตำแหน่งเชิงสัญญาณ" ไม่ใช่พิกัดจริงของกำแพง และความละเอียดระดับเมตร</p>
</section>

<section class="panel">
  <h2>วิธีเก็บข้อมูล (ย้ายโน้ตบุ๊กเพื่อเก็บจุดเพิ่ม)</h2>
  <pre>python rf_sonar.py scan                         # ดู Wi-Fi รอบตัว (Windows netsh)
python rf_sonar.py record --x 0 --y 0          # ยืนที่จุด (0,0) เมตร แล้วเก็บ 1 ตัวอย่าง
python rf_sonar.py record --x 2 --y 0          # เดินไปจุดถัดไป เก็บอีกตัวอย่าง ...
python rf_sonar.py report captures/observations.jsonl -o rf_map_3d.html
python rf_sonar.py simulate                    # สร้างข้อมูลตัวอย่าง + demo (ไม่ใช้ Wi-Fi จริง)
python rf_sonar.py report captures/demo_observations.jsonl -o demo/rf_map_3d.html --truth captures/demo_truth.json</pre>
  <ul>
    <li><b>ยิ่งย้ายโน้ตบุ๊กไปหลายจุด (เช่น ตาราง 2 ม.) ยิ่งประมาณตำแหน่ง AP ได้ดีขึ้น</b> — จุดเดียว/สองจุดประเมินตำแหน่งไม่ได้ (ต้อง ≥ 3 จุดต่างกัน) และการเดินครอบคลุมพื้นที่กว้างขึ้นทำให้เห็น AP/ขอบเขตสัญญาณได้มากขึ้น แต่ไม่เกินรัศมีคลื่น Wi-Fi และผนัง attenuate สัญญาณ</li>
    <li>หน่วย x, y เป็นเมตรตามที่คุณกำหนดเอง (สมมติฐานว่าพื้นราบ) · ความสูง z ของจุดสำรวจไม่ถูกใช้ในการประมาณ 2D</li>
    <li>ข้อมูลที่เก็บจริงอยู่ที่ <code>captures/observations.jsonl</code> (ถูก ignore ใน git) — ระวังข้อมูล SSID/BSSID ส่วนตัวก่อนแชร์ไฟล์</li>
  </ul>
</section>

<section class="panel">
  <h2>ข้อจำกัดทางฟิสิกส์ (ทำไมไม่ใช่ SONAR จริง)</h2>
  <ul>
    <li><b>Wi-Fi/BT RSSI</b> เป็นเพียงตัวเลขความแรงที่การ์ดรายงาน ไม่มี phase/echo/time-of-flight ให้โน้ตบุ๊ก সাধারণ · ไม่สามารถแยกว่าสัญญาณลดเพราะระยะทางหรือกำแพงได้</li>
    <li><b>Bluetooth LE</b> บนโน้ตบุ๊กนี้ทดสอบแล้วยังไม่พร้อม (WinRT watcher: device not ready) — project นี้จึงเน้น Wi-Fi และรองรับข้อมูลที่ import จากแหล่งอื่นได้</li>
    <li><b>SONAR/LiDAR จริง</b> ต้องใช้อัลตราโซนิก (ลำโพง + ไมค์) หรือเซนเซอร์ depth/ToF/LiDAR (เช่นในมือถือ ARCore) หรือ Wi-Fi RTT/CSI (ต้องฮาร์ดแวร์/AP รองรับ) — ไม่ใช่สิ่งที่โปรแกรมนี้ทำ</li>
    <li>Project นี้เป็นแบบ <b>passive survey</b> (ฟัง beacon ที่มีอยู่) ไม่ได้ส่งคลื่นรบกวน/ดักจับข้อมูลผู้อื่น — ใช้ในพื้นที่ของคุณเอง</li>
  </ul>
</section>

<footer>rf-sonar-lite · Wi-Fi RSSI survey + 3D signal map (not acoustic sonar) · built with Python stdlib only · {generated}</footer>
</div><script>{JS.replace("__DATA_JSON__", data_json)}</script></body></html>
"""
    return html


def esc(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def write_report(obs_path: Path, out_path: Path, truth_path: Path | None = None,
                 tx_dbm: float = DEFAULT_TX_DBM, path_loss_n: float = DEFAULT_PATH_LOSS_N,
                 title: str = "RF signal map 3D (Wi-Fi RSSI survey)"):
    observations = load_observations(obs_path)
    if not observations:
        raise ValueError(f"no observations in {obs_path}")
    estimates = estimate_ap_positions(observations, tx_dbm=tx_dbm, path_loss_n=path_loss_n)
    truth = None
    if truth_path and truth_path.exists():
        truth = json.loads(truth_path.read_text(encoding="utf-8"))
    html = build_report_html(observations, estimates, truth=truth, title=title)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path, estimates


# --------------------------------------------------------------------------- live state + HTTP API
def summarize_networks(networks):
    """Small summary block for dashboards / API consumers."""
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


def default_compass():
    return {
        "north_offset_deg": 0.0,
        "calibrated": False,
        "calibrated_at": None,
        "note": ("manual reference only — no compass/magnetometer sensor on this laptop. "
                 "Value = bearing of map +X axis in degrees clockwise from North (0=N, 90=E), "
                 "saved once and reused on every start."),
    }


def load_compass(path) -> dict:
    """Load a previously saved compass reference, or return defaults."""
    data = default_compass()
    if path is not None:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("north_offset_deg") is not None:
                v = float(raw["north_offset_deg"])
                if math.isfinite(v):
                    data["north_offset_deg"] = round(v % 360.0, 2)
                    data["calibrated"] = bool(raw.get("calibrated", True))
                    data["calibrated_at"] = raw.get("calibrated_at")
        except Exception:  # noqa: BLE001 - missing/broken file -> defaults
            pass
    return data


def default_calibration_model():
    return {"tx_dbm": None, "n": None, "rmse_db": None, "calibrated": False,
            "fitted": False, "method": None, "n_points": 0, "unique_distances": 0}


def fit_path_loss(points, base_n: float = DEFAULT_PATH_LOSS_N):
    """Fit RSSI(d) = Tx - 10*n*log10(d) from calibration points.

    Each point needs ``distance_m`` (>0) and ``rssi_dbm_est``. With >=2 distinct
    distances and a decreasing RSSI trend both Tx and n are fitted; otherwise
    n is fixed to ``base_n`` and only Tx is solved. Returns a model dict.
    """
    pts = []
    for p in points or []:
        try:
            d = float(p.get("distance_m"))
            r = float(p.get("rssi_dbm_est"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(d) and math.isfinite(r) and d > 0:
            pts.append((d, r))
    if not pts:
        return default_calibration_model()
    xs = [math.log10(d) for d, _ in pts]
    ys = [r for _, r in pts]
    npts = len(pts)
    uniq = len({round(d, 2) for d, _ in pts})
    mean_x = sum(xs) / npts
    mean_y = sum(ys) / npts
    denom = sum((x - mean_x) ** 2 for x in xs)
    fitted = False
    n_fit = float(base_n)
    if uniq >= 2 and denom > 1e-9:
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom
        n_est = -slope / 10.0 if slope < 0 else 0.0
        # Only accept a physical-ish indoor path-loss exponent; very small RSSI
        # differences at short range (near-field / quantised %) would otherwise
        # produce absurd n and wildly unstable distance estimates.
        if 1.6 <= n_est <= 5.0:
            n_fit = n_est
            fitted = True
    tx = sum(y + 10.0 * n_fit * x for x, y in zip(xs, ys)) / npts
    errs = [(tx - 10.0 * n_fit * x) - y for x, y in zip(xs, ys)]
    rmse = math.sqrt(sum(e * e for e in errs) / npts)
    if fitted:
        method = f"fitted Tx & n from {npts} points ({uniq} distances)"
    elif uniq >= 2:
        method = f"fixed n={base_n:g} (fitted n outside 1.6–5.0 or RSSI did not drop with distance)"
    else:
        method = f"single distance — Tx solved with fixed n={base_n:g} (add >=2 distances for full fit)"
    return {
        "tx_dbm": round(tx, 2),
        "n": round(n_fit, 3),
        "rmse_db": round(rmse, 2),
        "calibrated": True,
        "fitted": fitted,
        "method": method,
        "n_points": npts,
        "unique_distances": uniq,
    }


def build_calibration_models(points, base_n: float = DEFAULT_PATH_LOSS_N):
    """Per-BSSID path-loss models (supports calibrating with 1, 2, ... reference phones)."""
    by = {}
    for p in points or []:
        b = str(p.get("bssid", "")).lower()
        if b:
            by.setdefault(b, []).append(p)
    models = {}
    for b, pts in by.items():
        m = fit_path_loss(pts, base_n=base_n)
        if m.get("calibrated"):
            models[b] = m
    return models


def load_calibration(path):
    """Load saved calibration points (and refit the model), or return defaults."""
    pts = []
    if path is not None:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            raw_pts = raw.get("points") if isinstance(raw, dict) else raw
            if isinstance(raw_pts, list):
                for p in raw_pts:
                    if not isinstance(p, dict):
                        continue
                    try:
                        d = float(p.get("distance_m"))
                        r = float(p.get("rssi_dbm_est"))
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(d) and math.isfinite(r) and d > 0:
                        pts.append({
                            "bssid": str(p.get("bssid", "")), "ssid": str(p.get("ssid", "")),
                            "distance_m": round(d, 3), "signal_pct": p.get("signal_pct"),
                            "rssi_dbm_est": round(r, 2), "note": str(p.get("note", ""))[:80],
                            "ts": p.get("ts"),
                        })
        except Exception:  # noqa: BLE001 - missing/broken file -> empty calibration
            pts = []
    return {"points": pts, "model": fit_path_loss(pts),
            "models": build_calibration_models(pts)}


def load_ap_positions(path):
    """Load manually placed device/AP positions on the 2D map (bssid -> {x, y})."""
    out = {}
    if path is not None:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            items = raw.get("devices") if isinstance(raw, dict) and "devices" in raw else raw
            if isinstance(items, dict):
                items = [dict(v, bssid=v.get("bssid", k)) for k, v in items.items() if isinstance(v, dict)]
            if isinstance(items, list):
                for p in items:
                    if not isinstance(p, dict):
                        continue
                    try:
                        x = float(p.get("x"))
                        y = float(p.get("y"))
                    except (TypeError, ValueError):
                        continue
                    if not (math.isfinite(x) and math.isfinite(y)):
                        continue
                    b = str(p.get("bssid", "")).lower()
                    if not b:
                        continue
                    out[b] = {"bssid": b, "ssid": str(p.get("ssid", "")), "x": round(x, 2),
                              "y": round(y, 2), "ts": p.get("ts")}
        except Exception:  # noqa: BLE001
            out = {}
    return out


class EnvironmentState:
    """Thread-safe live Wi-Fi environment state (latest scan, history, 3D data)."""

    def __init__(self, scan_fn, interval: float = 4.0, obs_path: Path | None = None,
                 record_path: Path | None = None, tx_dbm: float = DEFAULT_TX_DBM,
                 path_loss_n: float = DEFAULT_PATH_LOSS_N, history_len: int = 60,
                 compass_path: Path | None = None, calibration_path: Path | None = None,
                 ap_positions_path: Path | None = None):
        self.scan_fn = scan_fn
        self.interval = max(0.5, float(interval))
        self.obs_path = obs_path
        self.record_path = record_path
        self.tx_dbm = tx_dbm
        self.path_loss_n = path_loss_n
        self.history_len = max(2, int(history_len))
        self.compass_path = Path(compass_path) if compass_path is not None else None
        self.compass = load_compass(self.compass_path)
        self.calibration_path = Path(calibration_path) if calibration_path is not None else None
        cal = load_calibration(self.calibration_path)
        self.cal_points = cal["points"]
        self.cal_model = cal["model"]
        self.cal_models = cal["models"]
        self.ap_positions_path = Path(ap_positions_path) if ap_positions_path is not None else None
        self.ap_positions = load_ap_positions(self.ap_positions_path)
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
        self.positions = {}
        self.obs_count = 0
        self.record_count = 0
        self.position = {"x": 0.0, "y": 0.0, "z": 1.0, "label": ""}
        self.previous_position = None
        self.obs_points = []
        self._obs_sig = None
        self._est_sig = None

    # ---- positions / recording
    def update_position(self, x=None, y=None, z=None, label=None):
        with self._lock:
            try:
                xv = float(self.position["x"] if x is None else x)
                yv = float(self.position["y"] if y is None else y)
                zv = float(self.position["z"] if z is None else z)
            except (TypeError, ValueError):
                raise ValueError("x, y, z must be numbers (metres)")
            if not all(math.isfinite(v) for v in (xv, yv, zv)):
                raise ValueError("x, y, z must be finite numbers")
            new_pos = {"x": round(xv, 3), "y": round(yv, 3), "z": round(zv, 3),
                       "label": self.position.get("label", "")}
            if label is not None:
                new_pos["label"] = str(label)[:80]
            if any(abs(new_pos[k] - float(self.position.get(k, 0))) > 1e-9 for k in ("x", "y", "z")):
                self.previous_position = dict(self.position)
            self.position = new_pos
            return dict(self.position)

    def set_compass(self, north_offset_deg):
        """Save a manual compass reference once; it is persisted and reused on restart."""
        try:
            v = float(north_offset_deg)
        except (TypeError, ValueError):
            raise ValueError("north_offset_deg must be a number in degrees")
        if not math.isfinite(v):
            raise ValueError("north_offset_deg must be a finite number")
        c = {
            "north_offset_deg": round(v % 360.0, 2),
            "calibrated": True,
            "calibrated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "note": default_compass()["note"],
        }
        with self._lock:
            self.compass = c
            if self.compass_path is not None:
                self.compass_path.parent.mkdir(parents=True, exist_ok=True)
                self.compass_path.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(c)

    # ---- manually placed reference devices on the 2D map
    def _save_ap_positions_locked(self):
        if self.ap_positions_path is None:
            return
        self.ap_positions_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"devices": list(self.ap_positions.values())}
        self.ap_positions_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def set_ap_position(self, bssid=None, ssid=None, x=None, y=None):
        """Place a device (e.g., reference phone hotspot) on the 2D map.

        The geometric distance from the current laptop position to the placed
        device is automatically recorded as a calibration point (using the
        device's latest RSSI), so the distance shown matches where it was set.
        """
        try:
            xv = float(x)
            yv = float(y)
        except (TypeError, ValueError):
            raise ValueError("x, y must be numbers in metres")
        if not (math.isfinite(xv) and math.isfinite(yv)):
            raise ValueError("x, y must be finite numbers")
        with self._lock:
            net = None
            if bssid:
                for n in self.networks:
                    if n["bssid"].lower() == str(bssid).lower():
                        net = n
                        break
            elif ssid:
                for n in self.networks:
                    if n.get("ssid") == ssid:
                        net = n
                        break
            b = str(bssid or (net or {}).get("bssid") or "").lower()
            if not b:
                raise ValueError("provide bssid of the device to place")
            name = str(ssid or (net or {}).get("ssid") or self.ap_positions.get(b, {}).get("ssid") or "(device)")
            rec = {"bssid": b, "ssid": name, "x": round(xv, 2), "y": round(yv, 2),
                   "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            self.ap_positions[b] = rec
            self._save_ap_positions_locked()
            dist = math.hypot(rec["x"] - self.position["x"], rec["y"] - self.position["y"])
            cal_point = None
            if net is not None and net.get("rssi_dbm_est") is not None and dist > 0.01:
                cal_point = {
                    "bssid": b, "ssid": name, "distance_m": round(dist, 3),
                    "signal_pct": net.get("signal_pct"),
                    "rssi_dbm_est": round(float(net["rssi_dbm_est"]), 2),
                    "note": f"placed on 2D map from ({self.position['x']}, {self.position['y']})",
                    "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                }
                self.cal_points.append(cal_point)
                if len(self.cal_points) > 200:
                    self.cal_points = self.cal_points[-200:]
                self._refit_calibration_locked()
                self._save_calibration_locked()
            return {"device": dict(rec), "distance_m": round(dist, 3),
                    "calibrated": cal_point is not None}

    # ---- distance calibration (phone hotspot reference)
    def calibration_dict(self):
        with self._lock:
            return {
                "points": [dict(p) for p in self.cal_points],
                "model": dict(self.cal_model),
                "models": {k: dict(v) for k, v in self.cal_models.items()},
                "calibration_path": str(self.calibration_path) if self.calibration_path is not None else None,
            }

    def _refit_calibration_locked(self):
        self.cal_model = fit_path_loss(self.cal_points, base_n=self.path_loss_n)
        self.cal_models = build_calibration_models(self.cal_points, base_n=self.path_loss_n)

    def _save_calibration_locked(self):
        if self.calibration_path is None:
            return
        self.calibration_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"points": self.cal_points, "model": self.cal_model, "models": self.cal_models}
        self.calibration_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def distance_model_for(self, bssid=None):
        """Per-device model if that BSSID was calibrated, else the global model."""
        b = str(bssid or "").lower()
        if b and b in self.cal_models and self.cal_models[b].get("calibrated"):
            return self.cal_models[b], "device"
        if self.cal_model.get("calibrated"):
            return self.cal_model, "global"
        return None, None

    def estimate_distance_m(self, rssi_dbm_est, bssid=None):
        m, _src = self.distance_model_for(bssid)
        if not m or m.get("tx_dbm") is None or not m.get("n"):
            return None
        try:
            rssi = float(rssi_dbm_est)
            d = 10.0 ** ((float(m["tx_dbm"]) - rssi) / (10.0 * float(m["n"])))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(d):
            return None
        return round(max(0.05, min(500.0, d)), 2)

    def add_calibration_point(self, distance_m=None, bssid=None, ssid=None, note=""):
        """Record a known real distance to a currently visible device and refit Tx/n."""
        try:
            dist = float(distance_m)
        except (TypeError, ValueError):
            raise ValueError("distance_m must be a number in metres")
        if not math.isfinite(dist) or dist <= 0:
            raise ValueError("distance_m must be > 0 (metres)")
        with self._lock:
            net = None
            if bssid:
                for n in self.networks:
                    if n["bssid"].lower() == str(bssid).lower():
                        net = n
                        break
            elif ssid:
                for n in self.networks:
                    if n.get("ssid") == ssid:
                        net = n
                        break
            elif self.networks:
                net = max(self.networks, key=lambda n: n.get("signal_pct") if n.get("signal_pct") is not None else -1)
            if net is None:
                raise ValueError("device not found in latest scan (wait for a scan, or check bssid/ssid)")
            if net.get("rssi_dbm_est") is None:
                raise ValueError("no RSSI reading for that device yet")
            point = {
                "bssid": net["bssid"],
                "ssid": net.get("ssid", ""),
                "distance_m": round(dist, 3),
                "signal_pct": net.get("signal_pct"),
                "rssi_dbm_est": round(float(net["rssi_dbm_est"]), 2),
                "note": str(note or "")[:80],
                "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            }
            self.cal_points.append(point)
            if len(self.cal_points) > 200:
                self.cal_points = self.cal_points[-200:]
            self._refit_calibration_locked()
            self._save_calibration_locked()
            return self.calibration_dict()

    def clear_calibration(self):
        with self._lock:
            self.cal_points = []
            self._refit_calibration_locked()
            self._save_calibration_locked()
            return self.calibration_dict()

    def _load_positions_locked(self, now):
        if self.obs_path is None:
            return
        try:
            st = self.obs_path.stat()
        except OSError:
            self._obs_sig = None
            self._est_sig = None
            self.positions = {}
            self.obs_points = []
            return
        sig_file = (st.st_mtime_ns, st.st_size)
        if sig_file == self._obs_sig:
            return
        self._obs_sig = sig_file
        try:
            obs = load_observations(self.obs_path)
            self.obs_count = len(obs)
            pts = []
            seen_pts = set()
            for o in obs:
                key = (round(float(o.get("x", 0.0)), 3), round(float(o.get("y", 0.0)), 3),
                       round(float(o.get("z", 1.0)), 3))
                if key not in seen_pts:
                    seen_pts.add(key)
                    pts.append({"x": key[0], "y": key[1], "z": key[2]})
            self.obs_points = pts[-200:]
            pos_sig = frozenset((round(float(o.get("x", 0)), 2), round(float(o.get("y", 0)), 2)) for o in obs)
            if pos_sig != self._est_sig:
                estimates = estimate_ap_positions(obs, tx_dbm=self.tx_dbm, path_loss_n=self.path_loss_n)
                self.positions = {
                    a["bssid"]: {k: a.get(k) for k in (
                        "bssid", "ssid", "status", "x", "y", "rmse_db", "n_samples",
                        "n_positions", "best_pct", "reason")}
                    for a in estimates
                }
                self._est_sig = pos_sig
        except Exception:  # noqa: BLE001 - keep last good estimates
            pass

    # ---- scanning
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
                nets = []
                for e in entries:
                    bssid = e.get("bssid")
                    if not bssid:
                        continue
                    pct = e.get("signal_pct")
                    hist = self._history.setdefault(bssid, [])
                    prev = hist[-1] if hist else None
                    if pct is not None:
                        pct = int(pct)
                        hist.append(pct)
                        if len(hist) > self.history_len:
                            del hist[:-self.history_len]
                    nets.append({
                        "ssid": e.get("ssid") or "(hidden)",
                        "bssid": bssid,
                        "signal_pct": pct,
                        "rssi_dbm_est": e.get("rssi_dbm_est"),
                        "channel": e.get("channel"),
                        "band": e.get("band") or "",
                        "radio": e.get("radio") or "",
                        "trend_pct": (pct - prev) if (pct is not None and prev is not None) else None,
                        "history": list(hist),
                    })
                self.networks = nets
                self.summary = summarize_networks(nets)
                self.scan_count += 1
                self.last_scan_epoch = now
                self.last_scan_iso = dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="seconds")
                self.last_error = None
                if self.record_path is not None and entries:
                    pos = self.position
                    try:
                        append_observation(self.record_path, pos["x"], pos["y"], pos["z"], entries,
                                           label=pos.get("label", ""), simulated=False)
                        self.record_count += 1
                    except Exception as exc:  # noqa: BLE001
                        self.last_error = f"record failed: {exc}"
                self._load_positions_locked(now)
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
                dist = self.estimate_distance_m(n.get("rssi_dbm_est"), n.get("bssid"))
                item["distance_m"] = dist
                if dist is None:
                    item["distance_source"] = None
                else:
                    _m, src = self.distance_model_for(n.get("bssid"))
                    item["distance_source"] = src
                ap = self.ap_positions.get(str(n.get("bssid", "")).lower())
                if ap is not None:
                    item["map_distance_m"] = round(math.hypot(
                        float(ap["x"]) - self.position["x"],
                        float(ap["y"]) - self.position["y"]), 3)
                else:
                    item["map_distance_m"] = None
                nets.append(item)
            prev_pos = dict(self.previous_position) if self.previous_position else None
            last_move = None
            if prev_pos is not None:
                dx = round(self.position["x"] - prev_pos["x"], 3)
                dy = round(self.position["y"] - prev_pos["y"], 3)
                dz = round(self.position["z"] - prev_pos["z"], 3)
                last_move = {"from": prev_pos, "to": dict(self.position), "dx": dx, "dy": dy, "dz": dz,
                             "distance_m": round(math.hypot(dx, dy), 3)}
            return {
                "ok": self.last_error is None and self.last_scan_epoch is not None,
                "service": "rf-sonar-live",
                "version": APP_VERSION,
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
                "positions": dict(self.positions),
                "observation_points": self.obs_count,
                "recording": self.record_path is not None,
                "record_path": str(self.record_path) if self.record_path is not None else None,
                "recorded_observations": self.record_count,
                "position": dict(self.position),
                "previous_position": prev_pos,
                "last_move": last_move,
                "recorded_points": list(self.obs_points),
                "compass": dict(self.compass),
                "compass_path": str(self.compass_path) if self.compass_path is not None else None,
                "calibration": self.calibration_dict(),
                "ap_positions": {k: dict(v) for k, v in self.ap_positions.items()},
                "note": ("Wi-Fi RSSI survey (not SONAR/LiDAR): signal %/dBm are estimates; "
                         "AP positions need >=3 survey points and assume a log-distance model."),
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
        self._thread = threading.Thread(target=self._run, name="rf-scan-loop", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None


# --------------------------------------------------------------------------- live dashboard (HTML/JS)
LIVE_CSS = r"""
.hdr{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin-bottom:10px}
.hdr-status{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.hdr h1 .live{display:inline-block;padding:1px 10px;border-radius:999px;background:rgba(72,213,151,.16);color:var(--good);font-size:.62em;vertical-align:middle;letter-spacing:.8px}
.pill.live{background:rgba(72,213,151,.18);color:var(--good)}
.pill.live::before{content:'';display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--good);margin-right:6px;animation:rfpulse 1.2s infinite}
@keyframes rfpulse{0%,100%{opacity:1}50%{opacity:.25}}
.pill.stale{background:rgba(255,196,107,.16);color:var(--warn)}
.pill.err{background:rgba(255,107,122,.18);color:var(--bad)}
.cards.live-cards{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
.apinfo{margin-top:8px;font-size:13px;color:#dce9ff;min-height:22px;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:7px 11px}
.spark{vertical-align:middle}
.trend.up{color:var(--good)} .trend.down{color:var(--bad)} .trend.flat{color:var(--muted)}
.posrow{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin:4px 0 10px}
.posrow label{display:flex;flex-direction:column;font-size:12px;color:var(--muted);gap:3px}
.posrow input{width:88px;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 9px;font:inherit}
.posinfo{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:12.5px;color:#dce9ff}
.axishint{display:flex;flex-wrap:wrap;gap:6px 16px;margin:2px 0 10px;font-size:12.5px;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 11px;line-height:1.5}
.ax.x{color:#ff858f;font-weight:650} .ax.y{color:#6fe0aa;font-weight:650} .ax.z{color:#7fc7ff;font-weight:650}
#posmap{cursor:crosshair}
button:disabled{opacity:.55;cursor:wait}
"""

LIVE_HTML = r"""<!doctype html>
<html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RF Environment LIVE — 3D status (Wi-Fi RSSI)</title>
<style>__CSS__</style></head><body><div class="wrap">
<header class="hdr">
  <div>
    <h1>RF Environment — LIVE 3D status</h1>
    <div class="sub">สถานะคลื่น Wi-Fi รอบตัวโน้ตบุ๊กแบบเรียลไทม์ · สแกนทุก <b id="scanEvery">__SCAN_INTERVAL__</b> วินาที · <span id="meta">กำลังเชื่อมต่อ…</span> · 🧭 โน้ตบุ๊กไม่มีเข็มทิศ: มุมมอง 3D เป็นแอนิเมชัน (ปิด/เปิดการหมุนได้ที่ช่องด้านล่าง)</div>
  </div>
  <div class="hdr-status">
    <span id="appVersion" class="pill" style="background:rgba(87,182,255,.16);color:#8fd0ff">v__APP_VERSION__</span>
    <span id="pill" class="pill warn">CONNECTING</span>
    <button id="refreshBtn" type="button">⟳ สแกนเดี๋ยวนี้</button>
  </div>
</header>

<div class="callout warn"><b>อ่านก่อน:</b> นี่คือการสำรวจ <b>Wi-Fi RSSI</b> (ความแรงสัญญาณที่การ์ดรายงาน) ไม่ใช่ SONAR/LiDAR — ไม่มี echo/time-of-flight จึงไม่เห็นกำแพง/เฟอร์นิเจอร์เป็น 3D · ภาพ 3D แสดงความแรงและทิศเชิงสัญญาณของ AP รอบตัว (พร้อมประวัติ RSSI ที่สะสมไว้) · ย้ายโน้ตบุ๊กแล้วกำหนดตำแหน่ง (x, y) ด้านล่าง ระบบจะ append ข้อมูล 3D ลงไฟล์ observations ให้อัตโนมัติ</div>

<div class="cards live-cards" id="cards"></div>

<div class="viewer">
  <div class="controls">
    <button id="resetView" type="button">↺ รีเซ็ตมุมมอง</button>
    <label class="small"><input type="checkbox" id="autoRotate"> หมุนอัตโนมัติ</label>
    <label class="small"><input type="checkbox" id="sweepChk"> เส้นสแกนเรดาร์</label>
    <span class="small muted">ลากเพื่อหมุน · ล้อเมาส์เพื่อซูม · ชี้ที่แท่งเพื่อดูรายละเอียด · 🧭 ไม่มีเซนเซอร์เข็มทิศ: การหมุนเป็นแอนิเมชันเท่านั้น</span>
  </div>
  <div class="canvasbox"><canvas id="scene"></canvas></div>
  <div id="apInfo" class="apinfo">ชี้ที่แท่งสัญญาณเพื่อดูรายละเอียด</div>
  <div class="legend">
    <span><span class="dot" style="background:#48d597"></span>≥ 75% (แรงมาก)</span>
    <span><span class="dot" style="background:#b8d563"></span>60–74%</span>
    <span><span class="dot" style="background:#ffc46b"></span>40–59%</span>
    <span><span class="dot" style="background:#ff6b7a"></span>&lt; 40% (อ่อน)</span>
    <span><span class="dot" style="background:#ffc46b"></span>N ทิศเหนืออ้างอิง (ตั้งครั้งเดียว จำถาวร)</span>
    <span class="muted">แท่งสูง = แรง · อยู่ใกล้วงใน = แรงกว่า (ระยะเชิงสัญญาณ)</span>
  </div>
</div>

<section class="panel">
  <h2>📍 พื้นที่ 2D — คลิกตรงบริเวณที่คุณอยู่ตอนนี้ (X–Y เมตร) เพื่อ calibrate ตำแหน่ง</h2>
  <div class="axishint" style="align-items:center">
    <span>👆 <b>คลิกบนแผนที่</b> ตรงบริเวณที่คุณยืน/นั่งอยู่ → ระบบบันทึก <b>x, y</b> (z = 1.0 ม. คงที่) + สแกน Wi-Fi + append observation (3D data) ให้ทันที — <b>ไม่ต้องพิมพ์ x/y และไม่ต้องใช้เข็มทิศ</b></span>
    <label class="small" style="display:inline-flex;flex-direction:row;align-items:center;gap:5px;color:var(--text)">snap <select id="posSnap" style="background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:7px;padding:4px 7px;font:inherit"><option value="0.1" selected>0.1 ม.</option><option value="0.25">0.25 ม.</option><option value="0.5">0.5 ม.</option><option value="1">1 ม.</option></select></label>
    <label class="small" style="display:inline-flex;flex-direction:row;align-items:center;gap:5px;color:#ffb3ec"><input type="checkbox" id="placeApMode"> 📌 โหมดวางตำแหน่งอุปกรณ์อ้างอิง (AP/hotspot ที่เลือกในหัวข้อ Calibrate)</label>
    <span class="small muted" id="posHover">ชี้เมาส์บนแผนที่เพื่อดูพิกัด</span>
  </div>
  <div class="canvasbox"><canvas id="posmap"></canvas></div>
  <div class="posinfo" id="posInfo" style="margin-top:10px">—</div>
  <div class="legend" style="margin-top:8px">
    <span><span class="dot" style="background:#48d597"></span>จุดใหม่ (ตำแหน่งปัจจุบันที่คลิก)</span>
    <span><span class="dot" style="background:#ffc46b"></span>จุดเดิม (ตำแหน่งก่อนหน้า)</span>
    <span><span class="dot" style="background:#57b6ff"></span>จุดที่เคยบันทึกทั้งหมด (observations)</span>
    <span><span class="dot" style="background:#ff7ad9"></span>อุปกรณ์อ้างอิงที่วางบนแผนที่ (AP/hotspot) + ระยะจากโน้ตบุ๊ก</span>
    <span><span class="dot" style="background:#ff6b7a"></span>แกน X</span>
    <span><span class="dot" style="background:#48d597"></span>แกน Y</span>
    <span class="muted">มุมมองจากด้านบน: +X ชี้ขวา · +Y ชี้ขึ้น · เส้นกริดทุก 2 ม. · แถบสเกลมุมขวาบน = ระยะทาง (ม.) · N = ทิศอ้างอิง (ไม่บังคับ)</span>
  </div>
  <p class="small muted" style="margin-bottom:0">วิธีใช้: เลื่อนเมาส์ดูพิกัด → <b>คลิก</b> ตำแหน่งของคุณ (snap 0.5 ม. ช่วยให้คลิกง่าย) → ระบบสแกน Wi-Fi และบันทึกจุดนั้นเป็น observation ใหม่ · จุดสีส้ม = ตำแหน่งเดิม, จุดสีเขียว = ตำแหน่งใหม่, เส้นประ = ระยะที่ขยับ (Δx, Δy) · <b>วางตำแหน่งอุปกรณ์อ้างอิง (AP/hotspot):</b> เลือกอุปกรณ์ในหัวข้อ Calibrate ด้านล่าง → ติ๊ก <b>📌 โหมดวางตำแหน่งอุปกรณ์อ้างอิง</b> → คลิกบนแผนที่ตรงที่ตั้งอุปกรณ์จริง ระบบจะปักหมุดสีชมพู + แสดง <b>ระยะจากโน้ตบุ๊ก (ม.)</b> + บันทึกจุดคาลิเบรตให้อัตโนมัติ · เมื่อมี ≥ 3 จุดต่างกัน ระบบจะประมาณตำแหน่ง AP (x, y) ให้เอง · ไฟล์ observations อาจมี SSID/BSSID แนะนำเก็บเป็นส่วนตัว (ignored ใน git) · <b>เข็มทิศไม่จำเป็น</b> — ใช้เป็น label ทิศ N และหมุนมุมมองเท่านั้น</p>
</section>

<section class="panel">
  <h2>📏 Calibrate ระยะทางอุปกรณ์ (ใช้มือถือ 1–2 เครื่องเปิด hotspot เป็นตัวอ้างอิง)</h2>
  <div class="axishint">
    <span>วิธี: เปิด hotspot มือถือ (1 เครื่องก็ได้ — <b>2 เครื่องยิ่งดี</b> ไว้เทียบ/คาลิเบรตแยกแต่ละเครื่อง) → วางห่างจากโน้ตบุ๊กตามระยะที่รู้ เช่น 1, 2, 3 ม. → เลือกอุปกรณ์ + ใส่ระยะจริง → กด <b>บันทึกจุดคาลิเบรต</b> → ระบบ fit <b>Tx (dBm @1ม.)</b> และ <b>n</b> ให้ แล้วแสดง <b>ระยะประมาณ (ม.)</b> ของทุกอุปกรณ์ในตารางด้านล่าง</span>
  </div>
  <div class="posrow">
    <label>อุปกรณ์อ้างอิง (ต้องเห็นในสแกนล่าสุด)<select id="calNet" style="min-width:250px;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 9px;font:inherit"></select></label>
    <label>ระยะจริงจากโน้ตบุ๊ก (เมตร)<input id="calDist" type="number" step="0.1" min="0.1" value="1"></label>
    <label>หมายเหตุ<input id="calNote" type="text" maxlength="60" placeholder="เช่น hotspot A 1 ม." style="width:170px"></label>
    <button id="calAdd" type="button">📏 บันทึกจุดคาลิเบรต</button>
    <button id="calClear" type="button">🗑 ล้างค่าคาลิเบรต</button>
  </div>
  <div class="posinfo" id="calInfo">—</div>
  <p class="small muted" style="margin:8px 0 0">💡 <b>คอลัมน์ระยะ (ม.) ในตารางเครือข่าย:</b> ถ้าอุปกรณ์ถูกปักหมุดบนแผนที่ 2D (สีชมพู) จะแสดง <b>ระยะจากแผนที่ (แผนที่)</b> = ระยะเรขาคณิตจากตำแหน่งโน้ตบุ๊ก → ตำแหน่งอุปกรณ์ที่คุณคลิกวาง (ตรงกับที่ตั้งไว้ เช่น 0.30 ม.) · ถ้ายังไม่ปักหมุดจะแสดงระยะประมาณจาก RSSI ล่าสุดกับโมเดล (จะเปลี่ยนตาม RSSI) · อยากได้ระยะตรงตามตำแหน่งจริง: ติ๊ก <b>📌 โหมดวางตำแหน่งอุปกรณ์อ้างอิง</b> ที่แผนที่ 2D ด้านบน เลือกอุปกรณ์ แล้วคลิกตำแหน่งอุปกรณ์ — ระบบใช้ระยะเรขาคณิตเป็นค่าคาลิเบรตอัตโนมัติ</p>
  <div class="tblwrap" style="margin-top:10px"><table>
    <thead><tr><th>#</th><th>SSID</th><th>BSSID</th><th class="num">ระยะจริง (ม.)</th><th class="num">Signal %</th><th class="num">~dBm</th><th>เมื่อ</th><th>หมายเหตุ</th></tr></thead>
    <tbody id="calBody"><tr><td colspan="8" class="muted">ยังไม่มีจุดคาลิเบรต</td></tr></tbody>
  </table></div>
  <p class="small muted" style="margin-bottom:0">โมเดล: <code>RSSI(d) = Tx − 10·n·log10(d)</code> → ระยะประมาณ <code>d = 10^((Tx − RSSI)/(10n))</code> · อย่างน้อย <b>2 ระยะต่างกัน</b> (เช่น 1 ม. และ 2 ม.) จะ fit ทั้ง Tx และ n ให้อัตโนมัติ; ถ้ามีระยะเดียวจะใช้ n คงที่ 2.8 แล้วแก้ Tx · <b>แต่ละอุปกรณ์ (BSSID) มีโมเดลของตัวเอง</b> (เหมาะกับมือถือ 2 เครื่อง hotspot คนละตัว) — อุปกรณ์ที่ยังไม่เคยคาลิเบรตใช้โมเดลรวม · บันทึกถาวรใน <code>captures/calibration.json</code> · ค่า RSSI แกว่ง/ถูกบังได้ ∴ ระยะเป็นค่าประมาณ ไม่ใช่ระยะวัดจริง</p>
</section>

<section class="panel">
  <h2>🧭 เข็มทิศอ้างอิง (ไม่บังคับ — ใช้เป็น label/ทิศเมื่อไม่พบเซนเซอร์)</h2>
  <div class="posrow">
    <label>แกน +X ของแผนที่ชี้ไปทาง (องศาเทียบเหนือ · 0=เหนือ, 90=ตะวันออก)<input id="northOffset" type="number" step="5" min="0" max="359" value="0" style="width:120px"></label>
    <button id="saveCompass" type="button">💾 บันทึกทิศอ้างอิง (จำถาวร)</button>
  </div>
  <div class="posinfo" id="compassInfo">—</div>
  <p class="small muted" style="margin-bottom:0"><b>ใช้เมื่อไม่มีเซนเซอร์เข็มทิศในระบบ</b> (โน้ตบุ๊กนี้ตรวจแล้วไม่พบ Magnetometer/Compass): โหมดนี้ให้คุณตั้งทิศอ้างอิงเทียบครั้งเดียว ระบบบันทึกลง <code>captures/compass.json</code> จำไปตลอด (รีสตาร์ตแล้วยังใช้ค่าเดิม) เพื่อวาด label <b>N</b> และเป็นทิศอ้างอิงของแผนที่ · <b>ไม่จำเป็นต้องตั้งก็ได้</b> — กำหนดตำแหน่งได้ด้วยการคลิกแผนที่ 2D ด้านบนโดยตรง · มุมมอง 3D/2D ยังหมุน/ลากได้อิสระ</p>
</section>

<section class="panel">
  <h2>เครือข่ายที่ตรวจพบตอนนี้ (<span id="netCount">0</span>)</h2>
  <div class="tblwrap"><table>
    <thead><tr><th>SSID</th><th>BSSID</th><th class="num">Signal %</th><th class="num">~dBm</th><th class="num">Ch</th><th>Band</th><th>Radio</th><th>Trend</th><th>ประวัติ</th><th class="num">ระยะประมาณ (ม.)</th><th>ตำแหน่งประมาณ (x, y) m</th></tr></thead>
    <tbody id="netBody"><tr><td colspan="11" class="muted">กำลังโหลด…</td></tr></tbody>
  </table></div>
  <p class="small muted" style="margin-bottom:0">Trend = ผลต่าง signal % จากสแกนก่อนหน้า (▲ ดีขึ้น / ▼ ลดลง / ▬ คงที่) · ประวัติ = sparkline ค่า RSSI ย้อนหลังล่าสุด · <b>ระยะประมาณ (ม.)</b> คำนวณจาก RSSI ล่าสุดกับโมเดลคาลิเบรตด้านบน (ถ้าอุปกรณ์นั้นมีโมเดลรายเครื่องจะใช้ก่อน ไม่งั้นใช้โมเดลรวม) · ตำแหน่งประมาณจะแสดงเมื่อมีข้อมูล observations ≥ 3 จุดที่ต่างกัน</p>
</section>

<section class="panel">
  <h2>API ให้โปรแกรมอื่นตรวจสอบสถานะปัจจุบัน</h2>
  <p class="small muted">เรียกผ่าน HTTP ได้จากทุกภาษา/เครื่องมือ (JSON · อ่านอย่างเดียว; เปิด CORS <code>*</code>) — เหมาะกับสคริปต์/แดชบอร์ด/MQTT bridge:</p>
  <pre>GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/status         # สถานะล่าสุดทั้งหมด (networks, summary, positions, age)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/status?refresh=1 # สั่งสแกนใหม่ทันทีแล้วคืน JSON
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/health         # health check สั้น ๆ (ok, last_scan_age_s, stale)
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/history        # ประวัติ RSSI ย้อนหลังต่อ BSSID
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/compass        # ดูทิศอ้างอิงที่บันทึกไว้
POST http://<span id="apiHost">127.0.0.1:8765</span>/api/compass        # {"north_offset_deg":90} บันทึกทิศอ้างอิงถาวร
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/calibration    # ดูจุดคาลิเบรต + โมเดล Tx/n + ระยะประมาณ
POST http://<span id="apiHost">127.0.0.1:8765</span>/api/calibration    # {"bssid":"..","distance_m":1.0} บันทึกจุดคาลิเบรต
DEL  http://<span id="apiHost">127.0.0.1:8765</span>/api/calibration    # ล้างจุดคาลิเบรตทั้งหมด
GET  http://<span id="apiHost">127.0.0.1:8765</span>/api/stream         # Server-Sent Events (push ทุกครั้งที่สแกน)
POST http://<span id="apiHost">127.0.0.1:8765</span>/api/refresh        # สั่งสแกนใหม่ทันที (คืน JSON สถานะ)
POST http://<span id="apiHost">127.0.0.1:8765</span>/api/position       # {"x":2,"y":0,"z":1} ตั้งตำแหน่ง+สแกน+บันทึก</pre>
</section>

<footer>rf-sonar-lite v__APP_VERSION__ · live RF environment dashboard (Wi-Fi RSSI survey — not acoustic sonar/LiDAR) · self-contained, no external requests · <span id="footTime"></span></footer>
</div>
<script>__JS__</script></body></html>
"""

LIVE_JS = r"""
(function(){
  const POLL_MS = 1500;
  const KMAX = 6.2;
  const canvas = document.getElementById('scene');
  const ctx = canvas.getContext('2d');
  const infoEl = document.getElementById('apInfo');
  const pill = document.getElementById('pill');
  const meta = document.getElementById('meta');
  const cardsEl = document.getElementById('cards');
  const tbody = document.getElementById('netBody');
  const netCount = document.getElementById('netCount');
  const scanEvery = document.getElementById('scanEvery');
  const autoRotateEl = document.getElementById('autoRotate');
  const sweepEl = document.getElementById('sweepChk');
  const apiHost = document.getElementById('apiHost');
  const posInfo = document.getElementById('posInfo');
  const posMap = document.getElementById('posmap');
  const posMapCtx = posMap ? posMap.getContext('2d') : null;
  const posHover = document.getElementById('posHover');
  const posSnap = document.getElementById('posSnap');
  const placeApMode = document.getElementById('placeApMode');
  const refreshBtn = document.getElementById('refreshBtn');
  const resetBtn = document.getElementById('resetView');
  const footTime = document.getElementById('footTime');
  const northOffset = document.getElementById('northOffset');
  const saveCompassBtn = document.getElementById('saveCompass');
  const compassInfo = document.getElementById('compassInfo');
  const appVerEl = document.getElementById('appVersion');
  const calNet = document.getElementById('calNet');
  const calDist = document.getElementById('calDist');
  const calNote = document.getElementById('calNote');
  const calAdd = document.getElementById('calAdd');
  const calClear = document.getElementById('calClear');
  const calInfo = document.getElementById('calInfo');
  const calBody = document.getElementById('calBody');
  apiHost.textContent = location.host || '127.0.0.1:8765';

  let W = 0, H = 520, zoomFit = 50, zoomScale = 1;
  let yaw = 0.6, elev = 0.92;
  let dragging = false, lx = 0, ly = 0;
  const state = { data: null, error: null, nodes: {}, hover: null, tops: [], sweep: 0, fetching: false, compassInit: false, compass: null, lastOk: 0, posPreview: null, posMapGeom: null, posBusy: false };

  function resize(){
    const w = Math.max(460, canvas.parentElement.clientWidth || 800);
    const h = 520;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.height = h + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    W = w; H = h;
    zoomFit = Math.max(26, Math.min(62, W / (2 * KMAX * 1.12)));
  }

  function hashAngle(bssid){
    let h = 2166136261;
    for (let i = 0; i < bssid.length; i++){ h ^= bssid.charCodeAt(i); h = Math.imul(h, 16777619); }
    return ((h >>> 0) % 3600) / 3600 * Math.PI * 2;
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

  function syncNodes(d){
    const nets = (d && d.networks) ? d.networks : [];
    const seen = {};
    nets.forEach(function(n){
      const pct = (n.signal_pct == null) ? 0 : n.signal_pct;
      const ang = hashAngle(n.bssid || '');
      const r = 1.25 + (100 - pct) / 100 * (KMAX - 1.25);
      const tx = Math.cos(ang) * r, ty = Math.sin(ang) * r, th = Math.max(0.2, pct / 100 * 3.4);
      seen[n.bssid] = true;
      let nd = state.nodes[n.bssid];
      if (!nd) { nd = { x: tx, y: ty, h: th, pct: pct }; state.nodes[n.bssid] = nd; }
      nd.tx = tx; nd.ty = ty; nd.th = th; nd.tp = pct; nd.net = n;
    });
    Object.keys(state.nodes).forEach(function(k){ if (!seen[k]) delete state.nodes[k]; });
  }

  function draw(){
    if (!W) resize();
    ctx.clearRect(0, 0, W, H);
    if (autoRotateEl.checked && !dragging) yaw += 0.0032;
    const zm = zoomFit * zoomScale;
    function project(x, y, z){
      const c = Math.cos(yaw), s = Math.sin(yaw);
      const rx = x * c - y * s, ry = x * s + y * c;
      const ce = Math.cos(elev), se = Math.sin(elev);
      return [W / 2 + zm * rx, H / 2 + 60 - zm * (z * ce + ry * se), ry];
    }
    // ground rings + spokes
    for (let k = 1; k <= 4; k++){
      const r = KMAX * k / 4;
      ctx.beginPath();
      for (let i = 0; i <= 72; i++){
        const a = i / 72 * Math.PI * 2;
        const p = project(Math.cos(a) * r, Math.sin(a) * r, 0);
        if (i === 0) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]);
      }
      ctx.strokeStyle = (k === 4) ? 'rgba(120,150,200,0.34)' : 'rgba(120,150,200,0.15)';
      ctx.lineWidth = (k === 4) ? 1.4 : 1;
      ctx.stroke();
    }
    for (let i = 0; i < 12; i++){
      const a = i / 12 * Math.PI * 2;
      const p0 = project(Math.cos(a) * 0.3, Math.sin(a) * 0.3, 0);
      const p1 = project(Math.cos(a) * KMAX, Math.sin(a) * KMAX, 0);
      ctx.strokeStyle = 'rgba(120,150,200,0.10)';
      ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.stroke();
    }
    // ring radius labels (signal-model metres)
    ctx.font = '10.5px "Segoe UI", Tahoma, sans-serif';
    ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
    ctx.fillStyle = 'rgba(154,168,194,0.88)';
    for (let k = 1; k <= 4; k++){
      const rr = KMAX * k / 4;
      const lp = project(Math.cos(0.34) * rr, Math.sin(0.34) * rr, 0);
      ctx.fillText(rr.toFixed(1) + ' ม.', lp[0] + 4, lp[1] - 3);
    }
    // radar sweep line
    if (sweepEl.checked){
      state.sweep += 0.022;
      const a = state.sweep;
      const p0 = project(0, 0, 0.04);
      const p1 = project(Math.cos(a) * KMAX, Math.sin(a) * KMAX, 0.04);
      const grad = ctx.createLinearGradient(p0[0], p0[1], p1[0], p1[1]);
      grad.addColorStop(0, 'rgba(87,182,255,0.0)');
      grad.addColorStop(1, 'rgba(87,182,255,0.8)');
      ctx.strokeStyle = grad; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.stroke();
    }
    // center marker (laptop)
    const c0 = project(0, 0, 0), c1 = project(0, 0, 0.45);
    ctx.strokeStyle = 'rgba(87,182,255,0.75)'; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(c0[0], c0[1]); ctx.lineTo(c1[0], c1[1]); ctx.stroke();
    ctx.fillStyle = '#57b6ff'; ctx.beginPath(); ctx.arc(c1[0], c1[1], 4, 0, Math.PI * 2); ctx.fill();
    ctx.font = '11.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
    ctx.textAlign = 'left'; ctx.fillStyle = 'rgba(180,205,240,0.85)';
    ctx.fillText('โน้ตบุ๊ก (ศูนย์กลาง)', c1[0] + 8, c1[1] + 4);

    // manual north reference (saved once in captures/compass.json)
    const noff = (((state.compass && state.compass.north_offset_deg) || 0)) * Math.PI / 180;
    const na = -noff;
    const n0 = project(0, 0, 0.05);
    const n1 = project(Math.cos(na) * 2.6, Math.sin(na) * 2.6, 0.05);
    ctx.strokeStyle = 'rgba(255,196,107,0.85)'; ctx.lineWidth = 2; ctx.setLineDash([6, 5]);
    ctx.beginPath(); ctx.moveTo(n0[0], n0[1]); ctx.lineTo(n1[0], n1[1]); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#ffc46b';
    ctx.beginPath(); ctx.arc(n1[0], n1[1], 4.5, 0, Math.PI * 2); ctx.fill();
    ctx.font = 'bold 13px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
    ctx.textAlign = 'left'; ctx.fillStyle = '#ffd88f';
    ctx.fillText('N ทิศเหนือ (อ้างอิง)', n1[0] + 8, n1[1] - 4);

    // ground axes for position input: +X red, +Y green
    function groundAxis(ux, uy, color, label, len, neg, dash){
      const a = project(0, 0, 0.02);
      const b = project(ux * len, uy * len, 0.02);
      ctx.strokeStyle = color; ctx.lineWidth = neg ? 1.5 : 2.6;
      if (dash) ctx.setLineDash(dash);
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      ctx.setLineDash([]);
      if (!neg){
        const ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.moveTo(b[0], b[1]);
        ctx.lineTo(b[0] - 10 * Math.cos(ang - 0.42), b[1] - 10 * Math.sin(ang - 0.42));
        ctx.lineTo(b[0] - 10 * Math.cos(ang + 0.42), b[1] - 10 * Math.sin(ang + 0.42));
        ctx.closePath(); ctx.fill();
      }
      ctx.font = (neg ? '11px ' : 'bold 12.5px ') + '"Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      ctx.textAlign = 'left'; ctx.fillStyle = color;
      ctx.fillText(label, neg ? (b[0] - 16) : (b[0] + 7), neg ? (b[1] + 15) : (b[1] - 6));
    }
    groundAxis(1, 0, '#ff6b7a', '+X (แดง) เมตร', 4.8, false, null);
    groundAxis(-1, 0, 'rgba(255,107,122,0.6)', '−X', 2.2, true, [4, 4]);
    groundAxis(0, 1, '#48d597', '+Y (เขียว) เมตร', 4.8, false, null);
    groundAxis(0, -1, 'rgba(72,213,151,0.6)', '−Y', 2.2, true, [4, 4]);

    // bars (smoothly animated)
    const list = [];
    Object.keys(state.nodes).forEach(function(k){
      const nd = state.nodes[k];
      nd.x += (nd.tx - nd.x) * 0.16; nd.y += (nd.ty - nd.y) * 0.16;
      nd.h += (nd.th - nd.h) * 0.16; nd.pct += (nd.tp - nd.pct) * 0.16;
      const base = project(nd.x, nd.y, 0);
      list.push({ nd: nd, base: base });
    });
    list.sort(function(a, b){ return a.base[1] - b.base[1]; });
    state.tops = [];
    list.forEach(function(item){
      const nd = item.nd, base = item.base;
      const top = project(nd.x, nd.y, nd.h);
      const col = colorFor(nd.pct);
      const hovered = state.hover === nd.net.bssid;
      // ground glow
      ctx.beginPath(); ctx.ellipse(base[0], base[1], hovered ? 12 : 8, hovered ? 5 : 3.5, 0, 0, Math.PI * 2);
      ctx.fillStyle = col + (hovered ? '55' : '2e'); ctx.fill();
      // bar
      const grad = ctx.createLinearGradient(base[0], base[1], top[0], top[1]);
      grad.addColorStop(0, 'rgba(120,150,200,0.12)');
      grad.addColorStop(0.35, col + '66');
      grad.addColorStop(1, col);
      ctx.strokeStyle = grad; ctx.lineWidth = hovered ? 12 : 9; ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(base[0], base[1]); ctx.lineTo(top[0], top[1]); ctx.stroke();
      if (hovered){
        ctx.strokeStyle = 'rgba(255,255,255,0.85)'; ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.moveTo(base[0], base[1]); ctx.lineTo(top[0], top[1]); ctx.stroke();
      }
      // glow dot
      ctx.beginPath(); ctx.arc(top[0], top[1], hovered ? 12 : 10, 0, Math.PI * 2); ctx.fillStyle = col + '26'; ctx.fill();
      ctx.beginPath(); ctx.arc(top[0], top[1], hovered ? 6.5 : 5.2, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
      // label
      ctx.font = 'bold 12.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      ctx.textAlign = 'left'; ctx.fillStyle = '#e8edf7';
      ctx.fillText((nd.net.ssid || '(hidden)') + '  ' + Math.round(nd.pct) + '%', top[0] + 11, top[1] - 5);
      state.tops.push({ bssid: nd.net.bssid, x: top[0], y: top[1] });
    });

    // orientation gizmo (bottom-right): X red, Y green, Z blue
    const gx = W - 64, gy = H - 66, gl = 34;
    const cY = Math.cos(yaw), sY = Math.sin(yaw), cE = Math.cos(elev), sE = Math.sin(elev);
    function gArrow(vx, vy, vz, color, label){
      const rx = vx * cY - vy * sY, ry = vx * sY + vy * cY;
      const dx = rx * gl, dy = -(vz * cE + ry * sE) * gl;
      const ex = gx + dx, ey = gy + dy;
      ctx.strokeStyle = color; ctx.lineWidth = 2.2; ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(gx, gy); ctx.lineTo(ex, ey); ctx.stroke();
      ctx.fillStyle = color; ctx.beginPath(); ctx.arc(ex, ey, 2.8, 0, Math.PI * 2); ctx.fill();
      ctx.font = 'bold 12px "Segoe UI", Tahoma, sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText(label, gx + dx * 1.34, gy + dy * 1.34);
      ctx.textBaseline = 'alphabetic';
    }
    ctx.beginPath(); ctx.arc(gx, gy, gl + 22, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(11,16,26,0.72)'; ctx.fill();
    ctx.strokeStyle = 'rgba(120,150,200,0.3)'; ctx.lineWidth = 1; ctx.stroke();
    gArrow(0, 1, 0, '#48d597', 'Y');
    gArrow(1, 0, 0, '#ff6b7a', 'X');
    gArrow(0, 0, 1, '#57b6ff', 'Z');

    ctx.font = '11.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
    ctx.textAlign = 'left';
    ctx.fillStyle = 'rgba(154,168,194,0.92)';
    ctx.fillText('พื้น: +X แดง (ซ้าย–ขวา) · +Y เขียว (หน้า–หลัง) · วงแหวน = ระยะเชิงสัญญาณ (ม.) ~1.6/3.1/4.7/6.2 · มุมขวาล่าง = แกน X/Y/Z', 14, H - 26);
    ctx.fillText('แนวตั้งของแท่ง = ความแรง (%) ไม่ใช่ Z · วงใน = แรงกว่า · วงนอก = อ่อน · Z = ความสูง (บันทึกในไฟล์เท่านั้น)', 14, H - 11);
  }

  function loop(){ draw(); window.requestAnimationFrame(loop); }

  function mkCard(label, value, foot, cls, small){
    const el = document.createElement('div');
    el.className = 'card' + (cls ? ' ' + cls : '');
    const l = document.createElement('div'); l.className = 'label'; l.textContent = label;
    const v = document.createElement('div'); v.className = 'value'; v.textContent = value;
    if (small) v.style.fontSize = '15px';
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
    pl.setAttribute('points', pts);
    pl.setAttribute('fill', 'none');
    pl.setAttribute('stroke', colorFor(vals[vals.length - 1]));
    pl.setAttribute('stroke-width', '1.6');
    pl.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(pl);
    return svg;
  }

  function renderCards(d){
    const s = d.summary || {};
    cardsEl.textContent = '';
    const bands = s.bands || {};
    const bandTxt = Object.keys(bands).length ? Object.keys(bands).map(function(k){ return k + ' ×' + bands[k]; }).join(' · ') : '—';
    const recTxt = d.recording ? ('เปิดบันทึก (' + d.recorded_observations + ' ครั้ง)') : 'ยังไม่เปิด --record';
    cardsEl.appendChild(mkCard('เครือข่ายที่เห็น', String(s.network_count == null ? 0 : s.network_count),
      'SSID ไม่ซ้ำ ' + (s.ssid_count == null ? 0 : s.ssid_count) + ' · BSSID', 'acc'));
    cardsEl.appendChild(mkCard('แรงสุด', (s.strongest_signal_pct == null ? '—' : s.strongest_signal_pct + '%'),
      (s.strongest_ssid || '—') + ' (~' + (s.strongest_rssi_dbm_est == null ? '?' : s.strongest_rssi_dbm_est) + ' dBm)', 'good'));
    cardsEl.appendChild(mkCard('เฉลี่ย', (s.avg_signal_pct == null ? '—' : s.avg_signal_pct + '%'),
      s.min_signal_pct == null ? 'ยังไม่มีข้อมูล' : ('ช่วง ' + s.min_signal_pct + '–' + s.max_signal_pct + '%')));
    cardsEl.appendChild(mkCard('แบนด์/คลื่น', bandTxt, 'จาก netsh', '', true));
    cardsEl.appendChild(mkCard('สแกนสะสม', String(d.scan_count || 0),
      'ทุก ' + d.scan_interval_s + ' วิ · อัป ' + fmtUp(d.uptime_s)));
    cardsEl.appendChild(mkCard('บันทึก 3D data', String(d.recorded_observations || 0), recTxt, '', true));
  }

  function renderTable(d){
    const nets = d.networks || [];
    netCount.textContent = String(nets.length);
    tbody.textContent = '';
    if (!nets.length){
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 11; td.className = 'muted';
      td.textContent = d.error ? ('สแกนไม่สำเร็จ: ' + d.error) : 'ยังไม่พบเครือข่าย Wi-Fi (netsh ไม่พบสัญญาณ หรือกำลังสแกน)';
      tr.appendChild(td); tbody.appendChild(tr);
      return;
    }
    nets.forEach(function(n){
      const tr = document.createElement('tr');
      const ssid = document.createElement('td');
      const b = document.createElement('b'); b.textContent = n.ssid || '(hidden)'; ssid.appendChild(b);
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
      const dist = document.createElement('td');
      dist.className = 'num';
      if (n.map_distance_m != null){
        dist.textContent = n.map_distance_m.toFixed(2) + ' ม. (แผนที่)';
        dist.title = 'ระยะเรขาคณิตจากตำแหน่งโน้ตบุ๊ก → อุปกรณ์ที่ปักหมุดบนแผนที่ 2D'
          + (n.distance_m != null ? ' · ค่าประมาณจาก RSSI ล่าสุด = ' + n.distance_m.toFixed(2) + ' ม.' : '');
      } else if (n.distance_m != null){
        dist.textContent = n.distance_m.toFixed(2) + ' ม.';
        if (n.distance_source === 'device') dist.title = 'ใช้โมเดลที่คาลิเบรตเฉพาะอุปกรณ์นี้ (จาก RSSI ล่าสุด)';
        else if (n.distance_source === 'global') dist.title = 'ใช้โมเดลรวม (ยังไม่ได้คาลิเบรตอุปกรณ์นี้โดยตรง)';
      } else {
        dist.className = 'num muted'; dist.textContent = '—';
      }
      const pos = document.createElement('td');
      const p = d.positions && d.positions[n.bssid];
      if (p && p.status === 'ok') pos.textContent = '(' + p.x + ', ' + p.y + ') m · RMSE ' + p.rmse_db + ' dB';
      else { pos.className = 'muted'; pos.textContent = p && p.reason ? ('พอข้อมูลไหม: ' + p.reason) : '—'; }
      [ssid, bssid, sig, dbm, ch, band, radio, trend, hist, dist, pos].forEach(function(td){ tr.appendChild(td); });
      tbody.appendChild(tr);
    });
  }

  function drawPosMap(d){
    if (!posMap || !posMapCtx) return;
    const c2 = posMapCtx;
    const w = Math.max(460, posMap.parentElement.clientWidth || 700);
    const h = 285;
    const dpr = window.devicePixelRatio || 1;
    const pw = Math.floor(w * dpr), ph = Math.floor(h * dpr);
    if (posMap.width !== pw || posMap.height !== ph){
      posMap.width = pw; posMap.height = ph;
      posMap.style.height = h + 'px';
    }
    c2.setTransform(dpr, 0, 0, dpr, 0, 0);
    c2.clearRect(0, 0, w, h);
    const cur = d.position || { x: 0, y: 0, z: 1 };
    const prev = d.previous_position || null;
    const pts = (d.recorded_points || []).slice();
    const all = pts.concat([{ x: cur.x, y: cur.y }]);
    if (prev) all.push({ x: prev.x, y: prev.y });
    let minx = -4, maxx = 4, miny = -4, maxy = 4;
    if (all.length){
      minx = Math.min.apply(null, all.map(function(p){ return p.x; }));
      maxx = Math.max.apply(null, all.map(function(p){ return p.x; }));
      miny = Math.min.apply(null, all.map(function(p){ return p.y; }));
      maxy = Math.max.apply(null, all.map(function(p){ return p.y; }));
    }
    const pad = 1.8;
    const cx = (minx + maxx) / 2, cy = (miny + maxy) / 2;
    const spanX = Math.max(8, maxx - minx + pad * 2), spanY = Math.max(6, maxy - miny + pad * 2);
    const scale = Math.min((w - 110) / spanX, (h - 56) / spanY);
    const ox = w / 2, oy = h / 2 + 4;
    function sx(x){ return ox + (x - cx) * scale; }
    function sy(y){ return oy - (y - cy) * scale; }  // top-down map: +Y is up
    state.posMapGeom = { cx: cx, cy: cy, ox: ox, oy: oy, scale: scale, w: w, h: h };
    const x0 = Math.ceil((cx - (w / 2 - 55) / scale) / 2) * 2;
    const x1 = Math.floor((cx + (w / 2 - 55) / scale) / 2) * 2;
    const y0 = Math.ceil((cy - (h / 2 - 28) / scale) / 2) * 2;
    const y1 = Math.floor((cy + (h / 2 - 28) / scale) / 2) * 2;
    c2.lineWidth = 1;
    c2.font = '10.5px "Segoe UI", Tahoma, sans-serif';
    for (let gx = x0; gx <= x1; gx += 2){
      const px = sx(gx);
      const isAxis = (gx === 0);
      c2.strokeStyle = isAxis ? 'rgba(255,107,122,0.85)' : 'rgba(120,150,200,0.14)';
      c2.lineWidth = isAxis ? 2.2 : 1;
      c2.beginPath(); c2.moveTo(px, 12); c2.lineTo(px, h - 12); c2.stroke();
      c2.fillStyle = isAxis ? '#ff9aa2' : 'rgba(154,168,194,0.85)';
      c2.textAlign = 'center'; c2.textBaseline = 'bottom';
      c2.fillText(gx + 'm', px, h - 6);
    }
    for (let gy = y0; gy <= y1; gy += 2){
      const py = sy(gy);
      const isAxis = (gy === 0);
      c2.strokeStyle = isAxis ? 'rgba(72,213,151,0.8)' : 'rgba(120,150,200,0.14)';
      c2.lineWidth = isAxis ? 2.2 : 1;
      c2.beginPath(); c2.moveTo(14, py); c2.lineTo(w - 14, py); c2.stroke();
      c2.fillStyle = isAxis ? '#8be9bf' : 'rgba(154,168,194,0.85)';
      c2.textAlign = 'left'; c2.textBaseline = 'middle';
      c2.fillText(gy + 'm', 6, py);
    }
    c2.font = 'bold 12px "Segoe UI", Tahoma, sans-serif';
    c2.textBaseline = 'middle';
    c2.textAlign = 'right'; c2.fillStyle = '#ff6b7a';
    c2.fillText('+X (แดง) →', w - 16, Math.max(18, Math.min(h - 34, sy(0) - 12)));
    c2.textAlign = 'left'; c2.fillStyle = '#48d597';
    c2.fillText('+Y (เขียว) ↑', Math.max(44, Math.min(w - 140, sx(0) + 10)), 17);
    // graphic scale bar (top-right) in real survey metres
    const nice = [1, 2, 5, 10, 20, 50, 100];
    let barM = nice[0];
    for (let i = 0; i < nice.length; i++){
      barM = nice[i];
      if (nice[i] * scale >= 74) break;
    }
    const barPx = Math.min(Math.max(barM * scale, 30), 160);
    const barX1 = w - 22, barX0 = barX1 - barPx, barY = 27;
    c2.fillStyle = 'rgba(11,16,26,0.8)';
    c2.fillRect(barX0 - 12, 6, barPx + 24, 34);
    c2.strokeStyle = 'rgba(154,168,194,0.35)'; c2.lineWidth = 1;
    c2.strokeRect(barX0 - 12, 6, barPx + 24, 34);
    c2.strokeStyle = '#e8edf7'; c2.lineWidth = 2;
    c2.beginPath(); c2.moveTo(barX0, barY); c2.lineTo(barX0 + barPx, barY); c2.stroke();
    c2.beginPath();
    c2.moveTo(barX0, barY - 5); c2.lineTo(barX0, barY + 5);
    c2.moveTo(barX0 + barPx, barY - 5); c2.lineTo(barX0 + barPx, barY + 5);
    c2.stroke();
    c2.font = 'bold 11px "Segoe UI", Tahoma, sans-serif'; c2.textAlign = 'center'; c2.textBaseline = 'bottom';
    c2.fillStyle = '#e8edf7';
    c2.fillText(barM + ' ม.', barX0 + barPx / 2, barY - 4);
    // compass north arrow (top-left corner of map)
    const offRad = (((d.compass && d.compass.north_offset_deg) || 0)) * Math.PI / 180;
    const bx = 40, by = 40, bl = 21;
    c2.beginPath(); c2.arc(bx, by, 27, 0, Math.PI * 2);
    c2.fillStyle = 'rgba(11,16,26,0.78)'; c2.fill();
    c2.strokeStyle = 'rgba(120,150,200,0.35)'; c2.lineWidth = 1; c2.stroke();
    const ndx = Math.cos(-offRad) * bl, ndy = Math.sin(offRad) * bl;
    c2.strokeStyle = '#ffc46b'; c2.lineWidth = 2.2;
    c2.beginPath(); c2.moveTo(bx, by); c2.lineTo(bx + ndx, by + ndy); c2.stroke();
    c2.fillStyle = '#ffc46b'; c2.beginPath(); c2.arc(bx + ndx, by + ndy, 3.2, 0, Math.PI * 2); c2.fill();
    c2.font = 'bold 11px "Segoe UI", Tahoma, sans-serif'; c2.textAlign = 'center'; c2.textBaseline = 'middle';
    c2.fillStyle = '#ffd88f'; c2.fillText('N', bx + Math.cos(-offRad) * (bl + 10), by + Math.sin(offRad) * (bl + 10));
    // recorded survey points
    c2.fillStyle = 'rgba(87,182,255,0.85)';
    pts.forEach(function(p){
      c2.beginPath(); c2.arc(sx(p.x), sy(p.y), 3.1, 0, Math.PI * 2); c2.fill();
    });
    // manually placed reference devices (AP / phone hotspot)
    const aps = d.ap_positions || {};
    Object.keys(aps).forEach(function(b){
      const ap = aps[b];
      const ax = sx(ap.x), ay = sy(ap.y);
      const cx0 = sx(cur.x), cy0 = sy(cur.y);
      const gdist = Math.hypot(ap.x - cur.x, ap.y - cur.y);
      c2.strokeStyle = 'rgba(255,122,217,0.8)'; c2.lineWidth = 1.8; c2.setLineDash([6, 4]);
      c2.beginPath(); c2.moveTo(ax, ay); c2.lineTo(cx0, cy0); c2.stroke(); c2.setLineDash([]);
      c2.save(); c2.translate(ax, ay); c2.rotate(Math.PI / 4);
      c2.fillStyle = 'rgba(255,122,217,0.25)'; c2.fillRect(-9, -9, 18, 18);
      c2.fillStyle = '#ff7ad9'; c2.fillRect(-5.5, -5.5, 11, 11);
      c2.strokeStyle = '#2a0f24'; c2.lineWidth = 1.5; c2.strokeRect(-5.5, -5.5, 11, 11);
      c2.restore();
      c2.font = 'bold 12px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      c2.textAlign = 'left'; c2.textBaseline = 'bottom'; c2.fillStyle = '#ffc2ef';
      c2.fillText('📱 ' + (ap.ssid || '(device)') + ' • ' + gdist.toFixed(2) + ' ม.', ax + 12, ay - 8);
      if (gdist > 0.05){
        const mx = (ax + cx0) / 2, my = (ay + cy0) / 2;
        c2.font = '10.5px "Segoe UI", Tahoma, sans-serif'; c2.textAlign = 'center'; c2.textBaseline = 'middle';
        c2.fillStyle = '#ffd1f4';
        c2.fillText(gdist.toFixed(2) + ' ม.', mx, my - 8);
      }
    });
    if (prev){
      const x1 = sx(prev.x), y1 = sy(prev.y), x2 = sx(cur.x), y2 = sy(cur.y);
      c2.strokeStyle = 'rgba(232,237,247,0.55)'; c2.lineWidth = 1.6; c2.setLineDash([5, 4]);
      c2.beginPath(); c2.moveTo(x1, y1); c2.lineTo(x2, y2); c2.stroke();
      c2.setLineDash([]);
      c2.beginPath(); c2.arc(x1, y1, 6.5, 0, Math.PI * 2);
      c2.fillStyle = '#182033'; c2.fill();
      c2.strokeStyle = '#ffc46b'; c2.lineWidth = 2.6; c2.stroke();
      c2.font = 'bold 12px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      c2.textAlign = 'left'; c2.textBaseline = 'top'; c2.fillStyle = '#ffd88f';
      c2.fillText('จุดเดิม (' + prev.x + ', ' + prev.y + ', z=' + prev.z + ')', x1 + 10, y1 + 8);
    }
    const cxp = sx(cur.x), cyp = sy(cur.y);
    c2.beginPath(); c2.arc(cxp, cyp, 9, 0, Math.PI * 2); c2.fillStyle = 'rgba(72,213,151,0.25)'; c2.fill();
    c2.beginPath(); c2.arc(cxp, cyp, 5, 0, Math.PI * 2); c2.fillStyle = '#48d597'; c2.fill();
    c2.strokeStyle = '#0b101a'; c2.lineWidth = 1.5; c2.stroke();
    c2.font = 'bold 12.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
    c2.textAlign = 'left'; c2.textBaseline = 'bottom'; c2.fillStyle = '#9ff0cb';
    c2.fillText('จุดใหม่ (' + cur.x + ', ' + cur.y + ', z=' + cur.z + ')', cxp + 11, cyp - 8);
    // hover preview crosshair (where a click would put the new position)
    if (state.posPreview){
      const hx = sx(state.posPreview.x), hy = sy(state.posPreview.y);
      c2.strokeStyle = 'rgba(232,237,247,0.92)'; c2.lineWidth = 1.4; c2.setLineDash([4, 3]);
      c2.beginPath(); c2.arc(hx, hy, 8, 0, Math.PI * 2); c2.stroke(); c2.setLineDash([]);
      c2.beginPath();
      c2.moveTo(hx - 13, hy); c2.lineTo(hx + 13, hy);
      c2.moveTo(hx, hy - 13); c2.lineTo(hx, hy + 13);
      c2.stroke();
      c2.font = 'bold 11.5px "Segoe UI", "Leelawadee UI", Tahoma, sans-serif';
      c2.textAlign = 'left'; c2.textBaseline = 'top'; c2.fillStyle = '#e8edf7';
      const pvPrefix = (placeApMode && placeApMode.checked) ? 'วางอุปกรณ์ที่นี่: ' : 'คลิกที่นี่: ';
      c2.fillText(pvPrefix + '(' + state.posPreview.x + ', ' + state.posPreview.y + ') ม.', hx + 13, hy + 5);
    }
    if (prev && d.last_move){
      const mxp = (sx(prev.x) + cxp) / 2, myp = (sy(prev.y) + cyp) / 2;
      c2.font = '11px "Segoe UI", Tahoma, sans-serif'; c2.textAlign = 'center'; c2.textBaseline = 'top';
      c2.fillStyle = '#e8edf7';
      c2.fillText('ขยับ ' + d.last_move.distance_m + ' ม. (Δx ' + (d.last_move.dx >= 0 ? '+' : '') + d.last_move.dx + ', Δy ' + (d.last_move.dy >= 0 ? '+' : '') + d.last_move.dy + ')', mxp, myp + 6);
    }
  }

  function renderPos(d){
    const p = d.position || { x: 0, y: 0, z: 0 };
    const prev = d.previous_position || null;
    const mv = d.last_move || null;
    const off = (d.compass && typeof d.compass.north_offset_deg === 'number') ? d.compass.north_offset_deg : 0;
    const rec = d.recording
      ? ('เปิดบันทึกอัตโนมัติ → ' + d.record_path + ' (' + d.recorded_observations + ' observations)')
      : 'ยังไม่เปิดบันทึก (เริ่มเซิร์ฟเวอร์ด้วย --record captures/live_observations.jsonl)';
    let txt = 'จุดใหม่ (ปัจจุบัน) (' + p.x + ', ' + p.y + ', ' + p.z + ') m';
    if (prev) txt += '  ←  จุดเดิม (' + prev.x + ', ' + prev.y + ', ' + prev.z + ') m';
    if (mv) txt += ' · ขยับ ' + mv.distance_m + ' ม. (Δx ' + (mv.dx >= 0 ? '+' : '') + mv.dx + ', Δy ' + (mv.dy >= 0 ? '+' : '') + mv.dy + ')';
    if (!prev) txt += ' · ยังไม่มีจุดเดิม (จะแสดงหลังย้ายตำแหน่งครั้งแรก)';
    txt += ' · +X = bearing ' + off + '° เทียบเหนือ · ' + rec;
    posInfo.textContent = txt;
  }

  function renderCompass(d){
    const c = d.compass || { north_offset_deg: 0, calibrated: false };
    state.compass = c;
    if (!state.compassInit){
      northOffset.value = c.north_offset_deg;
      state.compassInit = true;
    }
    if (c.calibrated){
      const when = c.calibrated_at ? new Date(c.calibrated_at).toLocaleString('th-TH') : '—';
      compassInfo.textContent = 'บันทึกไว้แล้ว: แกน +X ชี้ ' + c.north_offset_deg + '° เทียบเหนือ (0=เหนือ, 90=ตะวันออก) · เมื่อ ' + when + ' · จำถาวรใน ' + (d.compass_path || 'captures/compass.json') + ' (รีสตาร์ตแล้วไม่ต้องตั้งใหม่)';
    } else {
      compassInfo.textContent = 'ยังไม่เคยบันทึก — ใช้ค่าเริ่มต้น 0° (เหนือ = แกน +X) · ตั้งค่าแล้วกดบันทึก ระบบจะจำถาวร';
    }
  }

  function renderCalibration(d){
    const cal = d.calibration || { points: [], model: {}, models: {} };
    const model = cal.model || {};
    const nets = d.networks || [];
    if (calNet){
      const prevSel = calNet.value;
      calNet.textContent = '';
      if (!nets.length){
        const o = document.createElement('option');
        o.value = ''; o.textContent = '(ยังไม่พบอุปกรณ์ — รอสแกน)';
        calNet.appendChild(o);
      } else {
        nets.forEach(function(n){
          const o = document.createElement('option');
          o.value = n.bssid;
          o.textContent = (n.ssid || '(hidden)') + ' · ' + n.bssid + ' · ' + (n.signal_pct == null ? '?' : n.signal_pct) + '%';
          calNet.appendChild(o);
        });
        if (prevSel && nets.some(function(n){ return n.bssid === prevSel; })) calNet.value = prevSel;
        else {
          let best = nets[0];
          nets.forEach(function(n){ if ((n.signal_pct || 0) > (best.signal_pct || 0)) best = n; });
          calNet.value = best.bssid;
        }
      }
    }
    if (calInfo){
      if (model.calibrated){
        let txt = 'โมเดลรวม: Tx = ' + model.tx_dbm + ' dBm @1ม. · n = ' + model.n + ' · RMSE ' + model.rmse_db + ' dB · ' + model.n_points + ' จุด (' + model.method + ')';
        const models = cal.models || {};
        const keys = Object.keys(models);
        if (keys.length){
          txt += ' · โมเดลรายอุปกรณ์: ' + keys.map(function(b){
            const m = models[b];
            const n0 = nets.find(function(x){ return x.bssid.toLowerCase() === b; });
            return (n0 ? n0.ssid : b) + ' (Tx ' + m.tx_dbm + ', n ' + m.n + ', ' + m.n_points + ' จุด)';
          }).join(' · ');
        }
        calInfo.textContent = txt;
      } else {
        calInfo.textContent = 'ยังไม่มีข้อมูลคาลิเบรต — ใช้มือถือ hotspot วางที่ระยะ 1 ม. / 2 ม. / 3 ม. ทีละระยะ แล้วกดบันทึก · ยังไม่แสดงระยะประมาณของอุปกรณ์';
      }
    }
    if (calBody){
      const pts = cal.points || [];
      calBody.textContent = '';
      if (!pts.length){
        const tr = document.createElement('tr'); const td = document.createElement('td');
        td.colSpan = 8; td.className = 'muted'; td.textContent = 'ยังไม่มีจุดคาลิเบรต';
        tr.appendChild(td); calBody.appendChild(tr);
      } else {
        pts.forEach(function(p, i){
          const tr = document.createElement('tr');
          const cells = [String(i + 1), p.ssid || '(hidden)', p.bssid, String(p.distance_m) + ' ม.',
                         p.signal_pct == null ? '—' : p.signal_pct + '%',
                         p.rssi_dbm_est == null ? '—' : String(p.rssi_dbm_est),
                         p.ts ? new Date(p.ts).toLocaleString('th-TH') : '—', p.note || ''];
          cells.forEach(function(v, idx){
            const td = document.createElement('td');
            if (idx === 2) td.className = 'mono';
            if (idx === 3 || idx === 4 || idx === 5) td.className = 'num';
            td.textContent = v; tr.appendChild(td);
          });
          calBody.appendChild(tr);
        });
      }
    }
  }

  function updateHoverInfo(){
    const d = state.data;
    if (!state.hover || !d){
      infoEl.textContent = 'ชี้ที่แท่งสัญญาณเพื่อดูรายละเอียด · แท่งสูง/สั้น = ความแรง · วงใน = แรงกว่า';
      return;
    }
    const n = (d.networks || []).find(function(x){ return x.bssid === state.hover; });
    if (!n){ infoEl.textContent = ''; return; }
    const p = d.positions && d.positions[n.bssid];
    let txt = n.ssid + ' (' + n.bssid + ') · ' + n.signal_pct + '% (~' + n.rssi_dbm_est + ' dBm)';
    if (n.trend_pct != null) txt += ' · เปลี่ยน ' + (n.trend_pct > 0 ? '+' : '') + n.trend_pct + '%';
    txt += ' · ช่อง ' + (n.channel == null ? '?' : n.channel) + ' ' + n.band + ' ' + n.radio;
    if (n.map_distance_m != null) txt += ' · ระยะจากแผนที่ ' + n.map_distance_m.toFixed(2) + ' ม.';
    else if (n.distance_m != null) txt += ' · ระยะประมาณ ' + n.distance_m.toFixed(2) + ' ม.';
    if (p && p.status === 'ok') txt += ' · ตำแหน่งประมาณ (' + p.x + ', ' + p.y + ') m · RMSE ' + p.rmse_db + ' dB';
    infoEl.textContent = txt;
  }

  function render(d){
    state.data = d;
    state.lastOk = Date.now();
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
      appVerEl.title = 'rf-sonar-lite version ' + (d.version || '?') + ' · รีเฟรชหน้าเว็บ (F5) เพื่อโหลดเวอร์ชันล่าสุด';
    }
    syncNodes(d);
    renderCards(d);
    renderTable(d);
    renderPos(d);
    renderCompass(d);
    renderCalibration(d);
    drawPosMap(d);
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
      if (r.ok) render(await r.json());
    } catch (err) {
      state.error = String((err && err.message) || err);
    } finally {
      refreshBtn.disabled = false; refreshBtn.textContent = old;
    }
  }

  async function postPositionXY(x, y, z){
    if (!isFinite(x) || !isFinite(y) || !isFinite(z)) return;
    try {
      const r = await fetch('/api/position', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ x: x, y: y, z: z })
      });
      if (r.ok) render(await r.json());
    } catch (err) {
      state.error = String((err && err.message) || err);
    }
  }

  function posMapToWorld(e){
    const g = state.posMapGeom;
    if (!g || !posMap) return null;
    const rect = posMap.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const mx = (e.clientX - rect.left) * (g.w / rect.width);
    const my = (e.clientY - rect.top) * (g.h / rect.height);
    let x = g.cx + (mx - g.ox) / g.scale;
    let y = g.cy - (my - g.oy) / g.scale;
    const step = (posSnap && parseFloat(posSnap.value)) || 0.1;
    x = Math.round(x / step) * step;
    y = Math.round(y / step) * step;
    return { x: Math.round(x * 100) / 100, y: Math.round(y * 100) / 100 };
  }

  let posHoverRaf = null;
  function posHoverRedraw(){
    if (posHoverRaf) return;
    posHoverRaf = window.requestAnimationFrame(function(){
      posHoverRaf = null;
      if (state.data) drawPosMap(state.data);
    });
  }

  async function saveCompass(){
    const v = parseFloat(northOffset.value);
    if (!isFinite(v)){ compassInfo.textContent = 'กรุณาใส่องศาเป็นตัวเลข (0–359)'; return; }
    saveCompassBtn.disabled = true;
    try {
      const r = await fetch('/api/compass', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ north_offset_deg: v })
      });
      if (r.ok){
        const res = await r.json();
        if (state.data){
          state.data.compass = res.compass;
          if (res.compass_path) state.data.compass_path = res.compass_path;
          renderCompass(state.data);
        }
      } else {
        compassInfo.textContent = 'บันทึกไม่สำเร็จ (HTTP ' + r.status + ')';
      }
    } catch (err) {
      compassInfo.textContent = 'บันทึกไม่สำเร็จ: ' + String((err && err.message) || err);
    } finally {
      saveCompassBtn.disabled = false;
    }
  }

  async function addCalPoint(){
    const dist = parseFloat(calDist.value);
    if (!isFinite(dist) || dist <= 0){ calInfo.textContent = 'กรุณาใส่ระยะจริง (เมตร) มากกว่า 0'; return; }
    const bssid = calNet && calNet.value ? calNet.value : null;
    calAdd.disabled = true;
    try {
      const r = await fetch('/api/calibration', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bssid: bssid, distance_m: dist, note: calNote ? calNote.value : '' })
      });
      if (r.ok){
        render(await r.json());
        if (calNote) calNote.value = '';
      } else {
        const e = await r.json().catch(function(){ return {}; });
        calInfo.textContent = 'บันทึกไม่สำเร็จ: ' + (e.error || ('HTTP ' + r.status));
      }
    } catch (err) {
      calInfo.textContent = 'บันทึกไม่สำเร็จ: ' + String((err && err.message) || err);
    } finally {
      calAdd.disabled = false;
    }
  }

  async function clearCalibration(){
    calClear.disabled = true;
    try {
      const r = await fetch('/api/calibration', { method: 'DELETE' });
      if (r.ok) render(await r.json());
    } catch (err) {
      calInfo.textContent = 'ล้างไม่สำเร็จ: ' + String((err && err.message) || err);
    } finally {
      calClear.disabled = false;
    }
  }

  refreshBtn.addEventListener('click', forceRefresh);
  saveCompassBtn.addEventListener('click', saveCompass);
  if (calAdd) calAdd.addEventListener('click', addCalPoint);
  if (calClear) calClear.addEventListener('click', clearCalibration);
  if (posMap){
    posMap.addEventListener('mousemove', function(e){
      if (!state.data) return;
      const w = posMapToWorld(e);
      if (!w) return;
      state.posPreview = w;
      if (posHover) posHover.textContent = (placeApMode && placeApMode.checked)
        ? ('โหมดวางอุปกรณ์: (' + w.x + ', ' + w.y + ') ม. · คลิกเพื่อปักหมุดอุปกรณ์ + คาลิเบรตระยะอัตโนมัติ')
        : ('ตำแหน่งที่ชี้: (' + w.x + ', ' + w.y + ') ม. · คลิกเพื่อกำหนดตำแหน่งโน้ตบุ๊ก + บันทึก');
      posHoverRedraw();
    });
    posMap.addEventListener('mouseleave', function(){
      state.posPreview = null;
      if (posHover) posHover.textContent = 'ชี้เมาส์บนแผนที่เพื่อดูพิกัด';
      if (state.data) drawPosMap(state.data);
    });
    posMap.addEventListener('click', function(e){
      if (!state.data || state.posBusy) return;
      const w = posMapToWorld(e);
      if (!w) return;
      const zUse = (state.data.position && state.data.position.z != null) ? state.data.position.z : 1.0;
      if (placeApMode && placeApMode.checked){
        const bssid = calNet && calNet.value ? calNet.value : null;
        if (!bssid){ if (posHover) posHover.textContent = 'ยังไม่พบอุปกรณ์ให้เลือก — รอสแกนก่อน'; return; }
        state.posBusy = true;
        if (posHover) posHover.textContent = 'กำลังวางตำแหน่งอุปกรณ์ (' + w.x + ', ' + w.y + ') ม. …';
        fetch('/api/ap-positions', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ bssid: bssid, x: w.x, y: w.y })
        }).then(function(r){ return r.ok ? r.json() : null; }).then(function(res){
          state.posBusy = false;
          state.posPreview = null;
          if (res){
            render(res);
            const ap = (res.ap_positions || {})[bssid.toLowerCase()];
            if (ap && posHover){
              const gd = Math.hypot(ap.x - res.position.x, ap.y - res.position.y);
              posHover.textContent = 'ปักหมุดอุปกรณ์แล้วที่ (' + ap.x + ', ' + ap.y + ') ม. · ระยะจากโน้ตบุ๊ก ' + gd.toFixed(2) + ' ม. · บันทึกคาลิเบรตอัตโนมัติ';
            }
          } else if (posHover) posHover.textContent = 'วางตำแหน่งอุปกรณ์ไม่สำเร็จ';
        }).catch(function(err){
          state.posBusy = false;
          if (posHover) posHover.textContent = 'วางตำแหน่งอุปกรณ์ไม่สำเร็จ: ' + String((err && err.message) || err);
        });
        return;
      }
      state.posBusy = true;
      if (posHover) posHover.textContent = 'กำลังบันทึกตำแหน่ง (' + w.x + ', ' + w.y + ') ม. …';
      postPositionXY(w.x, w.y, zUse).then(function(){
        state.posBusy = false;
        state.posPreview = null;
        if (posHover) posHover.textContent = 'บันทึกแล้ว (' + w.x + ', ' + w.y + ') ม. · คลิกที่ใหม่ได้เลย';
      });
    });
    if (posSnap) posSnap.addEventListener('change', function(){
      state.posPreview = null;
      if (state.data) drawPosMap(state.data);
    });
    if (placeApMode) placeApMode.addEventListener('change', function(){
      state.posPreview = null;
      if (posHover) posHover.textContent = placeApMode.checked
        ? 'โหมดวางอุปกรณ์เปิดอยู่: คลิกบนแผนที่เพื่อปักหมุดอุปกรณ์อ้างอิงที่เลือก (AP/hotspot) + คาลิเบรตระยะอัตโนมัติ'
        : 'ชี้เมาส์บนแผนที่เพื่อดูพิกัด';
      if (state.data) drawPosMap(state.data);
    });
  }
  resetBtn.addEventListener('click', function(){ yaw = 0.6; elev = 0.92; zoomScale = 1; });
  autoRotateEl.addEventListener('change', function(){});
  canvas.addEventListener('mousedown', function(e){ dragging = true; lx = e.clientX; ly = e.clientY; canvas.style.cursor = 'grabbing'; });
  window.addEventListener('mouseup', function(){ dragging = false; canvas.style.cursor = 'grab'; });
  window.addEventListener('mousemove', function(e){
    if (dragging){
      yaw += (e.clientX - lx) * 0.008;
      elev = Math.max(0.25, Math.min(1.35, elev + (e.clientY - ly) * 0.006));
      lx = e.clientX; ly = e.clientY;
      return;
    }
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !W) return;
    const mx = (e.clientX - rect.left) * (W / rect.width);
    const my = (e.clientY - rect.top) * (H / rect.height);
    let best = null, bd = 32 * 32;
    (state.tops || []).forEach(function(t){
      const dx = mx - t.x, dy = my - t.y, d = dx * dx + dy * dy;
      if (d < bd){ bd = d; best = t.bssid; }
    });
    if (best !== state.hover){ state.hover = best; updateHoverInfo(); }
    if (!dragging) canvas.style.cursor = best ? 'pointer' : 'grab';
  });
  canvas.addEventListener('wheel', function(e){
    e.preventDefault();
    zoomScale = Math.max(0.5, Math.min(3.0, zoomScale * (e.deltaY < 0 ? 1.1 : 0.9)));
  }, { passive: false });
  canvas.addEventListener('mouseleave', function(){ state.hover = null; updateHoverInfo(); });
  window.addEventListener('resize', function(){ resize(); if (state.data) drawPosMap(state.data); });

  resize();
  poll();
  window.setInterval(poll, POLL_MS);
  loop();
})();
"""


def build_live_html(interval_s: float) -> str:
    """Self-contained live dashboard page (polls /api/status)."""
    js = LIVE_JS.replace("__SCAN_INTERVAL__", str(interval_s)).replace("__APP_VERSION__", APP_VERSION)
    return (LIVE_HTML
            .replace("__CSS__", CSS + LIVE_CSS)
            .replace("__JS__", js)
            .replace("__SCAN_INTERVAL__", str(interval_s))
            .replace("__APP_VERSION__", APP_VERSION))


# --------------------------------------------------------------------------- HTTP server
class LiveHandler(BaseHTTPRequestHandler):
    server_version = "RFSonarLive/1.1"

    def log_message(self, fmt, *args):  # keep console clean
        pass

    @property
    def env(self) -> EnvironmentState:
        return self.server.env  # type: ignore[attr-defined]

    def _send(self, code, body, ctype, extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 1_000_000))
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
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
                "service": "rf-sonar-live",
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
                "service": "rf-sonar-live",
                "generated_at": st["generated_at"],
                "scan_interval_s": st["scan_interval_s"],
                "history_len": self.env.history_len,
                "series": [{"bssid": n["bssid"], "ssid": n["ssid"], "history": n["history"]}
                           for n in st["networks"]],
            })
        elif path == "/api/compass":
            self._json(200, {
                "ok": True,
                "compass": dict(self.env.compass),
                "compass_path": str(self.env.compass_path) if self.env.compass_path is not None else None,
            })
        elif path == "/api/calibration":
            cal = self.env.calibration_dict()
            self._json(200, {"ok": True, **cal})
        elif path == "/api/ap-positions":
            with self.env._lock:
                devs = [dict(v) for v in self.env.ap_positions.values()]
            self._json(200, {"ok": True, "devices": devs,
                             "ap_positions": {k: dict(v) for k, v in self.env.ap_positions.items()}})
        elif path == "/api/stream":
            self._stream()
        elif path == "/api":
            self._json(200, {
                "service": "rf-sonar-live",
                "endpoints": {
                    "GET /api/status": "current environment status JSON (+ ?refresh=1 to scan now)",
                    "GET /api/health": "short health check",
                    "GET /api/history": "RSSI history per BSSID",
                    "GET /api/compass": "saved manual compass reference (persisted north offset)",
                    "POST /api/compass": "save manual north offset {north_offset_deg} (persists to compass.json)",
                    "GET /api/calibration": "distance calibration points + fitted Tx/n + per-device models",
                    "POST /api/calibration": "record known distance {distance_m, bssid?/ssid?, note?} and refit",
                    "DELETE /api/calibration": "clear calibration points and model",
                    "GET /api/ap-positions": "manually placed reference devices on the 2D map",
                    "POST /api/ap-positions": "place device {bssid, x, y} on 2D map; auto-calibrates distance from current laptop position",
                    "GET /api/stream": "Server-Sent Events stream (event: status)",
                    "POST /api/refresh": "force an immediate scan",
                    "POST /api/position": "set laptop position {x,y,z} (metres), scan and record observation",
                },
            })
        else:
            self._json(404, {"error": "not found", "path": parsed.path})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        if path == "/api/refresh" or path == "/api/scan":
            self._json(200, self.env.refresh())
            return
        if path == "/api/compass":
            body = self._read_json()
            raw_val = body.get("north_offset_deg")
            if raw_val is None and qs.get("north_offset_deg"):
                raw_val = qs["north_offset_deg"][0]
            if raw_val is None:
                self._json(400, {"error": "provide north_offset_deg (degrees clockwise from North, 0-360)"})
                return
            try:
                c = self.env.set_compass(raw_val)
            except (TypeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {
                "ok": True,
                "compass": c,
                "compass_path": str(self.env.compass_path) if self.env.compass_path is not None else None,
            })
            return
        if path == "/api/calibration":
            body = self._read_json()
            raw_dist = body.get("distance_m", body.get("distance"))
            if raw_dist is None and qs.get("distance_m"):
                raw_dist = qs["distance_m"][0]
            if raw_dist is None:
                self._json(400, {"error": "provide distance_m in metres (JSON body or ?distance_m=)"})
                return
            bssid = body.get("bssid") or (qs.get("bssid") or [None])[0]
            ssid = body.get("ssid") or (qs.get("ssid") or [None])[0]
            note = body.get("note") or (qs.get("note") or [""])[0]
            try:
                self.env.add_calibration_point(distance_m=raw_dist, bssid=bssid, ssid=ssid, note=note)
            except (TypeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, self.env.status())
            return
        if path == "/api/ap-positions":
            body = self._read_json()
            bssid = body.get("bssid") or (qs.get("bssid") or [None])[0]
            ssid = body.get("ssid") or (qs.get("ssid") or [None])[0]
            x = body.get("x", (qs.get("x") or [None])[0])
            y = body.get("y", (qs.get("y") or [None])[0])
            try:
                self.env.set_ap_position(bssid=bssid, ssid=ssid, x=x, y=y)
            except (TypeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, self.env.status())
            return
        if path == "/api/position":
            body = self._read_json()
            vals = {}
            for k in ("x", "y", "z", "label"):
                if k in body and body[k] is not None:
                    vals[k] = body[k]
                elif k in qs and qs[k]:
                    vals[k] = qs[k][0]
            if "x" not in vals and "y" not in vals:
                self._json(400, {"error": "provide x and y in metres (JSON body or query string)"})
                return
            try:
                self.env.update_position(**vals)
            except (TypeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, self.env.refresh())
            return
        self._json(404, {"error": "not found", "path": parsed.path})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/api/calibration":
            self.env.clear_calibration()
            self._json(200, self.env.status())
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


def cmd_serve(args):
    interval = max(0.5, float(args.interval))
    record_path = Path(args.record) if args.record else None
    obs_arg = args.obs or args.record
    obs_path = Path(obs_arg) if obs_arg else None
    compass_path = Path(args.compass) if getattr(args, "compass", None) else None
    calibration_path = Path(args.calibration) if getattr(args, "calibration", None) else None
    ap_positions_path = Path(args.ap_positions) if getattr(args, "ap_positions", None) else None
    if args.input:
        in_path = Path(args.input)

        def scan_fn():
            return scan_from_input(in_path)

        source = f"saved netsh text (re-read each scan): {in_path}"
    else:
        scan_fn = live_wifi_scan
        source = "live Windows 'netsh wlan show networks mode=bssid'"
    env = EnvironmentState(scan_fn, interval=interval, obs_path=obs_path, record_path=record_path,
                           tx_dbm=args.tx_dbm, path_loss_n=args.n, compass_path=compass_path,
                           calibration_path=calibration_path, ap_positions_path=ap_positions_path)
    srv = make_server(env, args.host, args.port)
    host, port = srv.server_address[0], srv.server_address[1]
    shown_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    env.start()
    print(f"rf-sonar-lite live server: http://{shown_host}:{port}/")
    print(f"  source       : {source}")
    print(f"  scan interval: {interval:g} s")
    print(f"  dashboard    : http://{shown_host}:{port}/  (realtime 3D GUI, auto refresh)")
    print(f"  API          : /api/status  /api/health  /api/history  /api/compass  /api/calibration  /api/stream (SSE)")
    print("  actions      : POST /api/refresh  ·  POST /api/position {\"x\":2,\"y\":0,\"z\":1}  ·  POST /api/compass {\"north_offset_deg\":90}  ·  POST /api/calibration {\"distance_m\":1.0}")
    if compass_path is not None:
        c = env.compass
        state_txt = f"saved: +X = {c['north_offset_deg']} deg from North" if c.get("calibrated") else "not calibrated yet (default 0 deg)"
        print(f"  compass ref  : {compass_path} ({state_txt}; persisted across restarts)")
    if calibration_path is not None:
        cm = env.cal_model
        cal_txt = (f"{len(env.cal_points)} points, global Tx={cm['tx_dbm']} dBm n={cm['n']}, {len(env.cal_models)} device model(s)"
                   if cm.get("calibrated") else "not calibrated yet")
        print(f"  calibration  : {calibration_path} ({cal_txt}; persisted across restarts)")
    if record_path is not None:
        print(f"  recording    : every scan -> {record_path} (current position x={env.position['x']}, y={env.position['y']}, z={env.position['z']})")
    if obs_path is not None:
        print(f"  estimations  : AP positions from {obs_path}")
    print("Press Ctrl+C to stop.", flush=True)
    try:
        srv.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nstopping live server ...")
    finally:
        env.stop()
        srv.server_close()
    return 0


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
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "networks": entries,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON written: {out}")
    return 0


def cmd_record(args):
    samples = scan_from_input(args.input) if args.input else live_wifi_scan()
    if not samples:
        print("No samples captured — nothing recorded.", file=sys.stderr)
        return 2
    out = Path(args.out)
    rec = append_observation(out, args.x, args.y, args.z, samples, label=args.label)
    print(f"Recorded ({rec['x']:.2f}, {rec['y']:.2f}, {rec['z']:.2f}) m · {len(samples)} sample(s) -> {out}")
    return 0


def cmd_simulate(args):
    out = Path(args.out)
    truth = Path(args.truth)
    pts = simulate_walk(out, truth_path=truth, seed=args.seed, noise_db=args.noise,
                        tx_dbm=args.tx_dbm, path_loss_n=args.n)
    print(f"Simulated {len(pts)} positions -> {out} (truth: {truth})")
    return 0


def cmd_report(args):
    try:
        out, estimates = write_report(
            Path(args.obs), Path(args.output),
            truth_path=Path(args.truth) if args.truth else None,
            tx_dbm=args.tx_dbm, path_loss_n=args.n, title=args.title,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    ok = sum(1 for a in estimates if a["status"] == "ok")
    print(f"Report: {out}")
    print(f"APs: {len(estimates)} detected, {ok} localized")
    for a in estimates:
        if a["status"] == "ok":
            print(f"  {a.get('ssid') or '(hidden)'} {a['bssid']} -> ({a['x']}, {a['y']}) m  rmse={a['rmse_db']} dB  n={a['n_samples']}")
        else:
            print(f"  {a.get('ssid') or '(hidden)'} {a['bssid']} -> insufficient ({a['reason']})")
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="rf_sonar.py",
        description="Wi-Fi RSSI survey + 3D radio-signal map (NOT acoustic sonar).",
    )
    p.add_argument("--version", action="version", version=f"rf-sonar-lite {APP_VERSION}")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="scan nearby Wi-Fi (Windows netsh) and show SSID/BSSID/signal")
    s.add_argument("--input", help="parse a saved 'netsh wlan show networks mode=bssid' text file instead of live scan")
    s.add_argument("--json", help="write the scan result JSON here")
    s.set_defaults(func=cmd_scan)

    r = sub.add_parser("record", help="record one Wi-Fi scan at position (x, y) in metres")
    r.add_argument("--x", type=float, required=True, help="x position in metres")
    r.add_argument("--y", type=float, default=0.0, help="y position in metres")
    r.add_argument("--z", type=float, default=1.0, help="z height in metres (stored, not used in 2D fit)")
    r.add_argument("--label", default="", help="optional label for this point")
    r.add_argument("--input", help="use this saved netsh text instead of live scan (offline/test)")
    r.add_argument("--out", default=str(DEFAULT_OBS), help="JSONL observations file")
    r.set_defaults(func=cmd_record)

    m = sub.add_parser("simulate", help="generate a synthetic 5x5 survey walk (demo/testing, no real Wi-Fi)")
    m.add_argument("--out", default="captures/demo_observations.jsonl")
    m.add_argument("--truth", default="captures/demo_truth.json")
    m.add_argument("--seed", type=int, default=7)
    m.add_argument("--noise", type=float, default=1.4, help="RSSI noise std-dev in dB")
    m.add_argument("--tx-dbm", type=float, default=DEFAULT_TX_DBM)
    m.add_argument("--n", type=float, default=DEFAULT_PATH_LOSS_N)
    m.set_defaults(func=cmd_simulate)

    g = sub.add_parser("report", help="build the self-contained 3D HTML report from observations JSONL")
    g.add_argument("obs", nargs="?", default=str(DEFAULT_OBS), help="observations JSONL file")
    g.add_argument("-o", "--output", default=str(DEFAULT_REPORT), help="output HTML file")
    g.add_argument("--truth", help="optional ground-truth JSON (simulated demo only)")
    g.add_argument("--tx-dbm", type=float, default=DEFAULT_TX_DBM)
    g.add_argument("--n", type=float, default=DEFAULT_PATH_LOSS_N)
    g.add_argument("--title", default="RF signal map 3D (Wi-Fi RSSI survey)")
    g.set_defaults(func=cmd_report)

    v = sub.add_parser("serve", help="live HTTP server: realtime 3D GUI dashboard + JSON/SSE API for other programs")
    v.add_argument("--host", default="127.0.0.1", help="bind address (default localhost only)")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--interval", type=float, default=4.0, help="seconds between Wi-Fi scans (min 0.5)")
    v.add_argument("--input", help="re-read a saved netsh text file each scan (demo/offline/testing; no real Wi-Fi)")
    v.add_argument("--obs", help="observations JSONL for AP position estimates (defaults to --record if given)")
    v.add_argument("--record", help="append an observation (3D data) for every scan to this JSONL")
    v.add_argument("--compass", default=str(DEFAULT_COMPASS),
                   help="file to persist the manual compass reference (default captures/compass.json; '' to disable)")
    v.add_argument("--calibration", default=str(DEFAULT_CALIBRATION),
                   help="file to persist distance-calibration points/models (default captures/calibration.json; '' to disable)")
    v.add_argument("--ap-positions", default=str(DEFAULT_AP_POSITIONS),
                   help="file to persist reference devices placed on the 2D map (default captures/ap_positions.json)")
    v.add_argument("--tx-dbm", type=float, default=DEFAULT_TX_DBM)
    v.add_argument("--n", type=float, default=DEFAULT_PATH_LOSS_N)
    v.set_defaults(func=cmd_serve)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
