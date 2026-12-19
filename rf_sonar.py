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
from pathlib import Path

DEFAULT_TX_DBM = -55.0      # approx dBm at 1 m (in this tool's percent->dBm scale)
DEFAULT_PATH_LOSS_N = 2.8   # path-loss exponent (2 = free space, 3-4 indoors)
DEFAULT_OBS = Path("captures/observations.jsonl")
DEFAULT_REPORT = Path("rf_map_3d.html")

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
