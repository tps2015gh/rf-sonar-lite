# rf-sonar-lite v2.2.1 — API Reference

Base URL (ค่าเริ่มต้น): `http://127.0.0.1:8765`

- ทุก response เป็น **JSON UTF-8** (ยกเว้น `/api/export.csv` เป็น CSV และ `/` เป็น HTML)
- เปิด **CORS `*`** · `Cache-Control: no-store` · `X-Content-Type-Options: nosniff`
- ค่าเริ่มต้น bind `127.0.0.1` เท่านั้น (ถ้า `--host 0.0.0.0` เครื่องอื่นใน LAN เรียกได้)
- ทุกค่าที่คืนเป็น **ค่าที่วัดได้จริง** — ไม่มีทิศทาง ระยะทาง ตำแหน่ง กำแพง หรือคน

## สรุป Endpoints

| Method | Path | คำอธิบาย |
|---|---|---|
| `GET` | `/` | หน้าเว็บ dashboard (HTML self-contained) |
| `GET` | `/api` | รายการ endpoint + version + AI model |
| `GET` | `/api/status` | สถานะล่าสุดทั้งหมด (เพิ่ม `?refresh=1` เพื่อสแกนใหม่ทันที) |
| `GET` | `/api/health` | Health check สั้น ๆ |
| `GET` | `/api/history` | ประวัติ RSSI ย้อนหลังต่อ BSSID (สั้น ๆ สูงสุด 60 ค่า/BSSID) |
| `GET` | `/api/timeline` | Time-series รวมทุกเครือข่าย (แกนนอน=เวลา, แกนตั้ง=ความแรง %) |
| `GET` | `/api/export.csv` | ผลสแกนล่าสุดเป็น CSV (UTF-8 BOM) |
| `GET` | `/api/stream` | Server-Sent Events (`event: status`) |
| `POST` | `/api/refresh` | สั่งสแกนใหม่ทันที → คืนสถานะ JSON (alias: `POST /api/scan`) |
| `OPTIONS` | any | CORS preflight → `204` |

**เอนด์พอยต์ที่ถูกเอาออกแล้ว (ตอบ `404`):** `/api/position`, `/api/compass`, `/api/calibration`, `/api/ap-positions`

---

## GET /api/status

คืนสถานะล่าสุด + สรุป + รายการเครือข่ายทั้งหมด

Query: `?refresh=1` (หรือ `true`/`yes`) = สั่ง `refresh()` ก่อนตอบ

### โครงสร้าง

| Field | Type | ความหมาย |
|---|---|---|
| `ok` | bool | `true` เมื่อสแกนล่าสุดสำเร็จ |
| `service` | string | `"rf-sonar-lite"` |
| `version` | string | เวอร์ชัน เช่น `"2.2.1"` |
| `built_with_ai` | string | `"DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)"` |
| `mode` | string | `"wifi-signal-monitor"` |
| `source` | string | `"windows-netsh"` หรือ `"input-file: <path>"` |
| `generated_at` | ISO-8601 UTC | เวลาที่สร้าง response |
| `scan_interval_s` | number | คาบสแกน (วินาที) |
| `scan_count` | int | จำนวนสแกนที่สำเร็จสะสม (รีสตาร์ตแล้วเริ่ม 0) |
| `uptime_s` | number | เวลาที่เซิร์ฟเวอร์ทำงาน (วินาที) |
| `last_scan_at` | ISO-8601 UTC \| null | เวลาสแกนล่าสุด |
| `last_scan_age_s` | number \| null | อายุข้อมูลล่าสุด (วินาที) |
| `stale` | bool | `true` ถ้าข้อมูลค้าง (`age > max(3×interval, 12)` หรือยังไม่เคยสแกน) |
| `error` | string \| null | ข้อความ error ล่าสุด (เช่น `RuntimeError: ...`) |
| `summary` | object | ดูด้านล่าง |
| `networks` | array | ดูด้านล่าง (เรียงตามลำดับที่ netsh รายงาน — UI จะ sort เอง) |
| `new_networks` | array | เครือข่ายที่ **เพิ่งพบครั้งแรก** ในการสแกนล่าสุด (`bssid`, `ssid`, `signal_pct`) |
| `measurement` | string | คำอธิบายข้อจำกัดคงที่ |

### `summary`

| Field | ความหมาย |
|---|---|
| `network_count` | จำนวน BSSID ที่เห็น |
| `ssid_count` | จำนวน SSID ไม่ซ้ำ |
| `strongest_ssid`, `strongest_bssid` | เครือข่ายที่แรงสุด |
| `strongest_signal_pct`, `strongest_rssi_dbm_est` | ค่าแรงสุด (%) และ ~dBm |
| `avg_signal_pct`, `min_signal_pct`, `max_signal_pct` | สถิติ Signal % |
| `bands` | object เช่น `{"2.4GHz": 3, "5GHz": 2}` |

### `networks[]`

| Field | Type | ความหมาย |
|---|---|---|
| `ssid` | string | ชื่อเครือข่าย (`"(hidden)"` ถ้าไม่ประกาศ) |
| `bssid` | string | MAC ของ AP (ตัวพิมพ์เล็ก `aa:bb:...`) |
| `signal_pct` | int \| null | ความแรง 0–100% ตามที่ Windows รายงาน |
| `rssi_dbm_est` | number \| null | ประมาณ dBm = `signal_pct / 2 − 100` |
| `channel` | int \| null | ช่องสัญญาณ |
| `band` | string | เช่น `"2.4GHz"`, `"5GHz"` (ถ้า netsh ไม่ระบุ จะประมาณจากเลขช่อง) |
| `radio` | string | เช่น `"802.11ac"` |
| `trend_pct` | int \| null | ผลต่างจากสแกนก่อนหน้า (เปอร์เซ็นต์พอยต์), `null` ถ้ามีค่าเดียว |
| `history` | int[] | ประวัติ Signal % ย้อนหลัง (สูงสุด 60 ค่า ต่อ BSSID) |
| `is_new` | bool | `true` เฉพาะการสแกนที่เพิ่งพบ BSSID นี้ครั้งแรกในเซสชันเซิร์ฟเวอร์ |
| `first_seen_at` | ISO-8601 UTC | เวลาที่เซิร์ฟเวอร์พบ BSSID นี้ครั้งแรก |

### ตัวอย่าง

```json
{
  "ok": true,
  "service": "rf-sonar-lite",
  "version": "2.2.1",
  "built_with_ai": "DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)",
  "mode": "wifi-signal-monitor",
  "source": "windows-netsh",
  "generated_at": "2026-12-20T01:30:15+00:00",
  "scan_interval_s": 4.0,
  "scan_count": 7,
  "uptime_s": 26.2,
  "last_scan_at": "2026-12-20T01:30:15+00:00",
  "last_scan_age_s": 0.3,
  "stale": false,
  "error": null,
  "summary": {
    "network_count": 1,
    "ssid_count": 1,
    "strongest_ssid": "OPPO A76",
    "strongest_bssid": "9a:10:9e:04:64:da",
    "strongest_signal_pct": 93,
    "strongest_rssi_dbm_est": -53.5,
    "avg_signal_pct": 93.0,
    "min_signal_pct": 93,
    "max_signal_pct": 93,
    "bands": {"2.4GHz": 1}
  },
  "networks": [
    {
      "ssid": "OPPO A76",
      "bssid": "9a:10:9e:04:64:da",
      "signal_pct": 93,
      "rssi_dbm_est": -53.5,
      "channel": 1,
      "band": "2.4GHz",
      "radio": "802.11ac",
      "trend_pct": 0,
      "history": [93, 93, 93],
      "is_new": false,
      "first_seen_at": "2026-12-20T01:30:15+00:00"
    }
  ],
  "new_networks": [],
  "measurement": "Measured Windows Wi-Fi RSSI (netsh): signal %, estimated dBm, channel, band, radio. No direction, distance, position, wall or people detection."
}
```

---

## GET /api/health

```json
{
  "ok": true,
  "service": "rf-sonar-lite",
  "version": "2.2.1",
  "uptime_s": 2.0,
  "scan_count": 1,
  "scan_interval_s": 4.0,
  "last_scan_at": "2026-12-20T01:30:15+00:00",
  "last_scan_age_s": 1.59,
  "stale": false,
  "error": null
}
```

## GET /api/history

ประวัติสั้นต่อ BSSID (`history_len` = 60):

```json
{
  "service": "rf-sonar-lite",
  "version": "2.2.1",
  "generated_at": "2026-12-20T01:30:15+00:00",
  "scan_interval_s": 4.0,
  "history_len": 60,
  "series": [
    {"bssid": "9a:10:9e:04:64:da", "ssid": "OPPO A76", "history": [93, 93, 93]}
  ]
}
```

## GET /api/timeline

ข้อมูลสำหรับกราฟเส้นรวมทุกเครือข่าย (แกนนอน = เวลา, แกนตั้ง = Signal %)

| Field | ความหมาย |
|---|---|
| `ok`, `service`, `version`, `built_with_ai`, `generated_at` | metadata |
| `interval_s` | คาบสแกน |
| `points` | จำนวนจุดเวลา (สูงสุด 600 จุด = `timeline_len`) |
| `times` | number[] epoch วินาที (ความยาว = `points`) |
| `times_iso` | string[] ISO-8601 UTC (ความยาว = `points`) |
| `series[]` | หนึ่งรายการต่อ BSSID ที่เคยปรากฏใน timeline: `bssid`, `ssid`, `values[]` (ความยาว = `points`) |
| `series[].values[i]` | int (0–100) หรือ **`null`** ถ้าไม่เห็นเครือข่ายนั้นในการสแกนครั้งที่ `i` |

- ค่า `null` หมายถึง "ไม่เห็นในการสแกนนั้น" ไม่ใช่ 0 — UI จะเว้นช่องว่างไม่ลากเส้นเชื่อม
- ข้อมูลอยู่ในหน่วยความจำเซิร์ฟเวอร์; รีสตาร์ตแล้วเริ่มนับใหม่
- 600 จุด ที่ interval 4 วิ = ~40 นาที

```json
{
  "ok": true,
  "service": "rf-sonar-lite",
  "version": "2.2.1",
  "built_with_ai": "DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)",
  "generated_at": "2026-12-20T01:30:15+00:00",
  "interval_s": 4.0,
  "points": 3,
  "times": [1766194215.0, 1766194219.0, 1766194223.0],
  "times_iso": ["2026-12-20T01:30:15+00:00", "2026-12-20T01:30:19+00:00", "2026-12-20T01:30:23+00:00"],
  "series": [
    {"bssid": "9a:10:9e:04:64:da", "ssid": "OPPO A76", "values": [93, 93, 93]},
    {"bssid": "66:77:88:99:aa:06", "ssid": "NewPhone-Hotspot", "values": [null, null, 69]}
  ]
}
```

## GET /api/export.csv

- `Content-Type: text/csv; charset=utf-8` (upfront UTF-8 BOM `\ufeff` เพื่อ Excel อ่านภาษาไทยได้)
- คอลัมน์: `generated_at, ssid, bssid, signal_pct, rssi_dbm_est, channel, band, radio, trend_pct, history`
- `history` = ค่า Signal % คั่นด้วยช่องว่าง (เรียงเก่า→ใหม่)
- เป็นผลสแกนล่าสุด **ทุกเครือข่าย**

## GET /api/stream (SSE)

- `Content-Type: text/event-stream; charset=utf-8`
- ทุกครั้งที่ `seq` เปลี่ยน (สแกน/refresh/error) ส่ง:

```
event: status
data: { ...same schema as GET /api/status... }

```

- ถ้าไม่มี update ภายใน 10 วินาที ส่ง heartbeat: `: heartbeat\n\n`
- connection ปิดเมื่อ client ตัดหรือเซิร์ฟเวอร์หยุด; client ควรต่อใหม่ (EventSource ทำอัตโนมัติ)

## POST /api/refresh

สั่งสแกนทันทีแล้วคืน JSON schema เดียวกับ `/api/status` (alias: `POST /api/scan`)

## ตัวอย่างการเรียก

```powershell
# PowerShell
Invoke-RestMethod http://127.0.0.1:8765/api/status | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8765/api/status?refresh=1" | ConvertTo-Json -Depth 6
Invoke-RestMethod http://127.0.0.1:8765/api/timeline | ConvertTo-Json -Depth 6
Invoke-RestMethod http://127.0.0.1:8765/api/export.csv -OutFile wifi.csv
Invoke-RestMethod http://127.0.0.1:8765/api/refresh -Method Post
```

```python
import json, urllib.request

s = json.load(urllib.request.urlopen("http://127.0.0.1:8765/api/status", timeout=8))
print(s["version"], s["summary"]["strongest_ssid"], s["summary"]["strongest_signal_pct"])

t = json.load(urllib.request.urlopen("http://127.0.0.1:8765/api/timeline", timeout=8))
print("points:", t["points"], "series:", [x["ssid"] for x in t["series"]])
```

```bash
curl -s http://127.0.0.1:8765/api/status | jq .
curl -N http://127.0.0.1:8765/api/stream            # SSE (Ctrl+C เพื่อหยุด)
curl -s -X POST http://127.0.0.1:8765/api/refresh | jq .
```

## Error

- `404` — `{"error": "not found", "path": "/..."}` (รวมถึง endpoint รุ่นเก่าที่ถูกถอดออก)
- กรณีสแกนล้มเหลว HTTP ยังเป็น `200` แต่ใน `status` จะมี `ok: false`, `error: "..."`

## Version & Credits

- `version`: อ่านจาก `APP_VERSION` ใน `rf_sonar.py` (ปัจจุบัน `2.2.1`)
- `built_with_ai`: `DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)`
- License: Business Source License 1.1 — ดู [../LICENSE](../LICENSE)
