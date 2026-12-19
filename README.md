# rf-sonar-lite

**Wi-Fi RSSI survey + 3D radio-signal map — ไม่ใช่ SONAR/LiDAR จริง**

เครื่องมือ Python (stdlib ล้วน) สำหรับเก็บค่าความแรงสัญญาณ Wi-Fi (`netsh`) ตามจุดที่คุณเดินย้ายโน้ตบุ๊ก ประมาณตำแหน่ง Access Point จากแบบจำลอง log-distance และสร้างรายงาน **HTML 3D แบบ interactive** (ไม่ต้องต่ออินเทอร์เน็ต) — รวมถึง **โหมด Live server**: GUI 3D อัปเดตเรียลไทม์ + **JSON/SSE API** ให้โปรแกรมอื่นตรวจสอบสถานะสิ่งแวดล้อมปัจจุบันได้ และบันทึกข้อมูล 3D (observations) ให้อัตโนมัติเมื่อเดินย้ายโน้ตบุ๊ก

> ⚠️ ความจริงทางฟิสิกส์: Wi-Fi/Bluetooth บนโน้ตบุ๊กทั่วไปให้เพียง **RSSI (ความแรง)** ไม่มี echo/time-of-flight/phase จึงไม่สามารถสร้างภาพ 3D ของกำแพง/เฟอร์นิเจอร์แบบ SONAR ได้ — โปรเจกต์นี้จึงทำ **radio heatmap 3D + ประมาณตำแหน่ง AP** เท่านั้น

## ตัวอย่างหน้าจอ

**Live 3D dashboard (realtime GUI + API)** — ภาพจากข้อมูลทดสอบ `docs/demo_environment.txt` (ไม่ใช้ Wi-Fi จริง):

![Live 3D RF environment dashboard](docs/screenshot-live.png)

**Static 3D survey report** — ภาพจาก `demo/rf_map_3d.html` (ข้อมูล simulate 25 จุด / 3 AP):

![3D RF signal survey report](docs/screenshot-report.png)

---

## ตอบคำถามสั้น ๆ

### 1) ใช้โน้ตบุ๊กยิง/สแกน Wi-Fi หรือ Bluetooth เลียนแบบ SONAR สร้าง 3D ของสภาพแวดล้อมได้ไหม?
- **ไม่ได้แบบ SONAR จริง** — ไม่มีคลื่นสะท้อนกลับ (echo) หรือเวลาเดินทางให้วัด กำแพง/เฟอร์นิเจอร์ไม่สามารถ reconstruct เป็นรูปทรง 3D ได้
- **ทำได้ในระดับ "RF signal survey"**: วัด RSSI ของ Wi-Fi AP แต่ละตัวที่จุดต่าง ๆ → แผนที่ความแรง 3D และประมาณตำแหน่ง/ระยะของ AP (ต้องมี ≥ 3 จุดสำรวจ)
- Bluetooth LE ก็ให้ RSSI ของ advertisement ได้เช่นกัน แต่บนโน้ตบุ๊กที่ทดสอบ (Windows 11, Intel Wireless Bluetooth) WinRT watcher ตอบ `device is not ready` (radio ไม่พร้อมใช้) — โปรเจกต์นี้จึงเน้น Wi-Fi และรองรับข้อมูลที่ import จากแหล่งอื่นได้
- **SONAR/LiDAR จริง** ต้องใช้: อัลตราโซนิก (ลำโพง + ไมค์, chirp/echo), กล้อง depth/ToF/LiDAR (เช่น ARCore/LiDAR ในมือถือ), Wi-Fi RTT/CSI (ต้องฮาร์ดแวร์/AP รองรับ), UWB/BLE AoA — ไม่ใช่สิ่งที่โปรเจกต์นี้ทำ

### 2) ถ้าย้ายโน้ตบุ๊กไปหลายจุด จะตรวจพื้นที่ได้มากขึ้นไหม?
**ใช่** — ย้ายโน้ตบุ๊กไปหลายตำแหน่ง (เช่น ตารางเดิน 2 ม.)
- ได้ sample ครอบคลุมพื้นที่กว้างขึ้น → เห็น AP/สัญญาณในบริเวณที่กว้างขึ้น
- ประมาณตำแหน่ง AP แม่นขึ้น (ต้อง ≥ 3 จุดที่ต่างกัน; จุดเดียว/สองจุดประเมินตำแหน่งไม่ได้)
- แต่ไม่เกินรัศมีคลื่น/กำแพง attenuate; ค่าที่ได้เป็น "ตำแหน่งเชิงสัญญาณ" ความละเอียดระดับเมตร

### 3) Project นี้ทำอะไร?
- `scan` — สแกน Wi-Fi รอบตัว (SSID, BSSID, signal %, ~dBm, channel, band, radio)
- `record` — บันทึก scan ที่ตำแหน่ง `x, y` (เมตร) ที่คุณกำหนด ลง `captures/observations.jsonl`
- `simulate` — สร้างข้อมูลเดินสำรวจ 5×5 จุด (AP จำลอง 3 ตัว) ไว้เดโม/ทดสอบ (ไม่ใช้ Wi-Fi จริง)
- `report` — ประมาณตำแหน่ง AP (log-distance + grid search) และสร้าง **HTML 3D interactive** (`<canvas>`, vanilla JS, ไม่มี external link)
- `serve` — **Live server (realtime)**: เปิด HTTP server ในเครื่อง มี GUI 3D อัปเดตเองทุกไม่กี่วินาที + API (`/api/status`, `/api/health`, `/api/history`, `/api/stream`) + `--record` append ข้อมูล 3D อัตโนมัติเมื่อเดินย้ายตำแหน่ง
- `demo/rf_map_3d.html` — ตัวอย่างรายงาน (synthetic: 25 จุด, 3 AP; แสดง estimated vs ground truth)

---

## Quick start (Windows, live Wi-Fi scan)

ต้องมี Python 3.9+ และ `netsh` (มาพร้อม Windows)

```powershell
cd C:\temp2\rf-sonar-lite    # หรือโฟลเดอร์ที่ clone มา

# 1) ดู Wi-Fi รอบตัว
py rf_sonar.py scan

# 2) เก็บข้อมูลจริง: เดินไปจุดต่าง ๆ แล้ว record (x,y เป็นเมตรที่คุณกำหนด)
py rf_sonar.py record --x 0 --y 0 --label start
py rf_sonar.py record --x 2 --y 0
py rf_sonar.py record --x 2 --y 2
# ... เก็บอย่างน้อย 3 จุดที่ต่างกัน (แนะนำตาราง 2 ม. ให้ครอบคลุมพื้นที่)

# 3) สร้างรายงาน 3D (self-contained HTML)
py rf_sonar.py report captures/observations.jsonl -o rf_map_3d.html
```

> จุดที่เก็บจริงจะอยู่ใน `captures/` และถูก ignore ใน git (มี SSID/BSSID ของคุณ) — อย่า commit ข้อมูลจริง

## Live GUI + API (realtime)

เปิดเซิร์ฟเวอร์ในเครื่อง (bind `127.0.0.1` เท่านั้นโดยค่าเริ่มต้น) — หน้าเว็บ 3D อัปเดตอัตโนมัติทุก ~1.5 วิ และสแกน Wi-Fi ใหม่ทุก `--interval` วินาที:

```powershell
# รันจริง: สแกน Wi-Fi ทุก 4 วิ + append observations (3D data) ทุกครั้งที่สแกน
py rf_sonar.py serve --interval 4 --record captures\live_observations.jsonl
# แล้วเปิดเบราว์เซอร์: http://127.0.0.1:8765/

# ลองเดโมด้วยข้อมูลทดสอบ (ไม่ใช้ Wi-Fi จริง — ใช้ทำ screenshot ด้านบน)
py rf_sonar.py serve --port 8766 --interval 2 --input docs\demo_environment.txt
```

- **Realtime GUI:** หน้าเว็บ `${host}/` เป็น HTML self-contained (vanilla JS `<canvas>`) — หมุน 3D/ลากหมุน/ซูมได้, แท่ง 3D สูงตามความแรง, สีตามระดับสัญญาณ, เส้นสแกนเรดาร์, การ์ดสรุป, ตารางเครือข่ายพร้อม sparkline ประวัติ RSSI, ชี้ที่แท่งเพื่อดูรายละเอียด
- **แกน X/Y/Z + สเกลระยะทางชัดเจน:** ในภาพ 3D มีลูกศรพื้น **+X แดง (ซ้าย–ขวา)**, **+Y เขียว (หน้า–หลัง)**, แกน **−X/−Y** เส้นประ, วงแหวนมีป้ายระยะเชิงสัญญาณ `1.6 / 3.1 / 4.7 / 6.2 ม.`, มุมขวาล่างมี gizmo **X/Y/Z** หมุนตามมุมมอง (Z น้ำเงิน = ความสูง ใช้บันทึกเท่านั้น · ความสูงของแท่ง = ความแรง % ไม่ใช่ Z)
- **จุดเดิม → จุดใหม่:** มีแผนที่ X–Y มุมมองด้านบน (`#posmap`) แสดง **จุดเดิม** (วงแหวนสีส้ม + พิกัด), **จุดใหม่** (จุดเขียว + พิกัด), ลูกศร/ระยะที่ขยับ `Δx, Δy, กี่เมตร`, จุดสำรวจทั้งหมดสีฟ้า, เส้นกริดทุก 2 ม. พร้อมเลขระยะ, **แถบสเกลระยะทาง (ม.)** มุมขวาบน และเข็ม N — ค่าเหล่านี้อยู่ใน `/api/status` เป็น `previous_position`, `last_move`, `recorded_points`
- **เดินย้ายโน้ตบุ๊ก → คลิกแผนที่ 2D → ข้อมูล 3D เพิ่มเอง:** ในหน้าเว็บ **คลิกบนแผนที่ X–Y (`#posmap`)** ตรงตำแหน่งที่คุณอยู่ (snap 0.5 ม. เปิด/ปิดได้) — ไม่มีช่องพิมพ์ x/y/z และไม่มีปุ่มเดิน ลูกศรแล้ว ระบบจะสแกนแล้ว **append observation `(x, y, z)` ลงไฟล์ `--record` ให้อัตโนมัติ** ทุกครั้ง (z ใช้ค่าปัจจุบัน/ค่าเริ่มต้น 1.0 ม. — กำหนด z ผ่าน `POST /api/position` ได้ถ้าต้องการ); พอมี **≥ 3 จุดที่ต่างกัน** จะประมาณตำแหน่ง AP `(x, y)` ให้เองในตาราง
- **Version บนหน้าจอ:** มุมขวาบนมีป้าย **`v1.3.0`** (อ่านจาก `/api/status.version`) และ footer แสดงเวอร์ชันเดียวกัน — กด F5 แล้วดูเลข version เพื่อรู้ว่าอัปเดตหน้าเว็บล่าสุดหรือยัง; CLI: `py rf_sonar.py --version`
- **วางตำแหน่งอุปกรณ์อ้างอิงบนแผนที่ 2D (AP/hotspot):** เลือกอุปกรณ์ในหัวข้อ Calibrate → ติ๊ก **`📌 โหมดวางตำแหน่งอุปกรณ์อ้างอิง`** → **คลิกตำแหน่งอุปกรณ์บนแผนที่ 2D** → ปักหมุดสีชมพู + ลากเส้นประจากโน้ตบุ๊ก + แสดง **ระยะเรขาคณิต (ม.)** ตรงกับที่คุณวาง (เช่น 0.30 ม.) และ **บันทึกจุดคาลิเบรตอัตโนมัติ**; ตำแหน่งอุปกรณ์เก็บถาวรใน `captures/ap_positions.json` — ในตารางเครือข่าย อุปกรณ์ที่ปักหมุดแล้วจะแสดง **ระยะ (แผนที่)** ก่อน (ไม่ขึ้นกับ RSSI ที่แกว่ง) ส่วนอุปกรณ์ที่ยังไม่ปักหมุดแสดงระยะประมาณจาก RSSI
- **Calibrate ระยะทางอุปกรณ์ (มือถือ 1–2 เครื่องเปิด hotspot):** ดูหัวข้อ "Calibrate ระยะทาง" ด้านล่าง — ใส่ระยะจริงที่รู้ หรือคลิกวางตำแหน่งอุปกรณ์บนแผนที่ → ระบบ fit `Tx`/`n` และแสดงคอลัมน์ **ระยะ (ม.)** ของทุกอุปกรณ์ในตาราง
- **API สำหรับโปรแกรมอื่น** (JSON, อ่านอย่างเดียว, เปิด CORS `*`):

| Method & path | คำอธิบาย |
|---|---|
| `GET /api/status` | สถานะล่าสุดทั้งหมด: `version`, `ok`, `generated_at`, `scan_interval_s`, `scan_count`, `last_scan_at`, `last_scan_age_s`, `stale`, `error`, `summary`, `networks` (ssid, bssid, signal_pct, rssi_dbm_est, channel, band, radio, trend_pct, history, distance_m, distance_source, map_distance_m), `positions`, `position`, `previous_position`, `last_move` (dx, dy, dz, distance_m), `recorded_points`, `compass`, `calibration`, `ap_positions`, `recorded_observations` |
| `GET /api/status?refresh=1` | สั่งสแกนใหม่ทันทีแล้วคืน JSON สถานะ |
| `GET /api/health` | health check สั้น ๆ (`ok`, `version`, `last_scan_age_s`, `stale`, `error`) |
| `GET /api/history` | ประวัติ RSSI ย้อนหลังต่อ BSSID (`series[].history`) |
| `GET /api/compass` | ดูทิศอ้างอิงที่บันทึกไว้ (`north_offset_deg`, `calibrated`, `calibrated_at`) |
| `POST /api/compass` | บันทึกทิศอ้างอิงถาวร `{"north_offset_deg":90}` (0=เหนือ, 90=ตะวันออก) → เขียนลง `captures/compass.json` |
| `GET /api/calibration` | ดูจุดคาลิเบรต + โมเดล `Tx/n` รวม (`model`) + รายอุปกรณ์ (`models`) + ระยะประมาณใน networks |
| `POST /api/calibration` | บันทึกจุดคาลิเบรต `{"distance_m":1.0,"bssid":"..","note":"hotspot 1m"}` (ถ้าไม่ระบุ bssid ใช้ตัวที่แรงสุด) → refit + คืนสถานะ |
| `DELETE /api/calibration` | ล้างจุดคาลิเบรตทั้งหมด → คืนสถานะ |
| `GET /api/ap-positions` | ตำแหน่งอุปกรณ์อ้างอิงที่ปักหมุดบนแผนที่ 2D (`devices[]`) |
| `POST /api/ap-positions` | ปักหมุดอุปกรณ์ `{"bssid":"...","x":0.3,"y":0.0}` → บันทึก + คาลิเบรตระยะเรขาคณิตจากตำแหน่งโน้ตบุ๊กอัตโนมัติ + คืนสถานะ |
| `GET /api/stream` | Server-Sent Events (`event: status` + JSON ทุกครั้งที่สแกน, heartbeat ทุก ~10 วิ) |
| `POST /api/refresh` | สั่งสแกนใหม่ทันที (คืน JSON สถานะ) |
| `POST /api/position` | ตั้งตำแหน่งโน้ตบุ๊ก `{"x":2,"y":0,"z":1}` → สแกน + append observation + คืนสถานะ (UI ใช้การคลิกแผนที่ 2D แทน) |

ตัวอย่างเรียกจากโปรแกรมอื่น:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/status | ConvertTo-Json -Depth 6
Invoke-RestMethod http://127.0.0.1:8765/api/position -Method Post -ContentType 'application/json' -Body '{"x":2,"y":0,"z":1}'
```

```python
import urllib.request, json
status = json.load(urllib.request.urlopen("http://127.0.0.1:8765/api/status"))
print(status["summary"]["network_count"], status["networks"][0]["ssid"], status["networks"][0]["signal_pct"])
```

ตัวอย่าง JSON (`GET /api/status`):

```json
{
  "ok": true,
  "service": "rf-sonar-live",
  "scan_interval_s": 4.0,
  "scan_count": 7,
  "last_scan_age_s": 1.2,
  "stale": false,
  "summary": {"network_count": 5, "ssid_count": 4, "strongest_ssid": "HomeNet-2.4G",
              "strongest_signal_pct": 88, "strongest_rssi_dbm_est": -56.0, "avg_signal_pct": 53.0,
              "bands": {"2.4GHz": 3, "5GHz": 2}},
  "networks": [{"ssid": "HomeNet-2.4G", "bssid": "00:1a:2b:3c:4d:01", "signal_pct": 88,
                "rssi_dbm_est": -56.0, "channel": 6, "band": "2.4GHz", "radio": "802.11n",
                "trend_pct": 0, "history": [88, 88, 88]}],
  "positions": {"00:1a:2b:3c:4d:01": {"status": "ok", "x": 1.0, "y": 1.0, "rmse_db": 1.2, "n_samples": 9}},
  "position": {"x": 2.0, "y": 0.0, "z": 1.0, "label": ""},
  "previous_position": {"x": 0.0, "y": 0.0, "z": 1.0, "label": ""},
  "last_move": {"dx": 2.0, "dy": 0.0, "dz": 0.0, "distance_m": 2.0},
  "recorded_points": [{"x": 0.0, "y": 0.0, "z": 1.0}, {"x": 2.0, "y": 0.0, "z": 1.0}],
  "compass": {"north_offset_deg": 0.0, "calibrated": true, "calibrated_at": "2026-12-19T20:01:06+00:00"},
  "calibration": {"points": [{"bssid": "00:1a:2b:3c:4d:01", "ssid": "HomeNet-2.4G", "distance_m": 2.0,
                              "signal_pct": 88, "rssi_dbm_est": -56.0, "note": "hotspot 2m"}],
                  "model": {"tx_dbm": -46.3, "n": 2.8, "rmse_db": 0.0, "calibrated": true,
                            "fitted": false, "n_points": 1}},
  "recording": true,
  "record_path": "captures\\live_observations.jsonl",
  "recorded_observations": 12
}
```

> ค่า `stale: true` หรือ `age > 3×interval` = ข้อมูลค้าง/การสแกนมีปัญหา · ถ้าต้องการให้เครื่องอื่นในวง LAN เรียก API ได้ให้เพิ่ม `--host 0.0.0.0` (ระวัง SSID/BSSID รั่วในวง; ค่าเริ่มต้นเป็น localhost เท่านั้น)

### Calibrate ระยะทางอุปกรณ์ — ใช้มือถือ 1–2 เครื่องเปิด hotspot เป็นตัวอ้างอิง

โน้ตบุ๊กวัดได้แค่ RSSI (%) → แปลงเป็น dBm ประมาณ แล้วใช้โมเดล path-loss `RSSI(d) = Tx − 10·n·log10(d)` เพื่อประมาณ **ระยะห่างจากโน้ตบุ๊กถึงอุปกรณ์แต่ละตัว**:

1. เปิด **hotspot มือถือ** 1 เครื่อง (หรือ **2 เครื่องยิ่งดี** — ไว้เทียบ/คาลิเบรตแยกแต่ละเครื่อง เพราะ Tx ของ hotspot แต่ละรุ่นต่างกัน) ให้โน้ตบุ๊กมองเห็นใน netsh (เชื่อมต่อหรือไม่เชื่อมก็ได้)
2. วางมือถือห่างจากโน้ตบุ๊กตามระยะที่วัดได้จริง เช่น **1 ม.** → ในหน้าเว็บหัวข้อ `📏 Calibrate ระยะทางอุปกรณ์` เลือกอุปกรณ์ + ใส่ระยะจริง → กด `📏 บันทึกจุดคาลิเบรต` (หรือ `POST /api/calibration`)
3. ทำซ้ำที่ **2 ม. / 3 ม.** (อย่างน้อย 2 ระยะที่ต่างกัน) → ระบบ fit **Tx (dBm ที่ 1 ม.)** และ **n** (path-loss exponent) ให้อัตโนมัติ + แสดง RMSE; ถ้ามีระยะเดียวจะใช้ `n = 2.8` คงที่แล้วแก้ Tx · ถ้า fit แล้วได้ n นอกช่วง **1.6–5.0** (เช่น ระยะ 0.3 ม. กับ 1 ม. แต่ RSSI ต่างกันแค่ 2 dB จาก near-field/quantisation) ระบบจะไม่เชื่อ slope นั้นและถอยไปใช้ `n = 2.8` แทน เพื่อไม่ให้ระยะพุ่งผิดปกติ
   - **ทางลัด:** ติ๊ก `📌 โหมดวางตำแหน่งอุปกรณ์อ้างอิง` ที่แผนที่ 2D → เลือกอุปกรณ์ → คลิกตำแหน่งอุปกรณ์ → ระบบคำนวณ **ระยะเรขาคณิตจากโน้ตบุ๊กถึงอุปกรณ์ที่ปักหมุด** แล้วบันทึกเป็นจุดคาลิเบรตให้อัตโนมัติ (ตรงกับตำแหน่งที่ตั้ง ไม่ขึ้นกับ RSSI แกว่ง)
4. ดูคอลัมน์ **ระยะ (ม.)** ในตารางเครือข่าย: ถ้าอุปกรณ์ถูกปักหมุดบนแผนที่ (`map_distance_m`) จะแสดง **ระยะ (แผนที่)** = ระยะเรขาคณิตจากตำแหน่งโน้ตบุ๊กปัจจุบันถึงหมุด (เช่น 0.30 ม.) — ตรงกับที่คุณตั้งไว้; ถ้ายังไม่ปักหมุดจะแสดง `distance_m` จาก RSSI (`distance_source: "device"` ใช้โมเดลรายเครื่องก่อน, `"global"` ใช้โมเดลรวม) ตามสูตร `d = 10^((Tx − RSSI)/(10n))`
5. ทุกอย่างบันทึกถาวรใน `captures/calibration.json` (เปลี่ยน path ด้วย `--calibration`) — รีสตาร์ตแล้วโหลดกลับมาใช้ต่อ

> ⚠️ ระยะที่ได้เป็น **ค่าประมาณ** — RSSI แกว่งตามคนเดิน/ประตูปิด/ผนัง/ทิศทางเสา และ hotspot มือถืออาจมี Tx ต่างจาก AP อื่น · ใช้ในพื้นที่ของคุณเอง · อย่างน้อยควรคาลิเบรตด้วยมือถือ 1 เครื่องที่ระยะ 1, 2, 3 ม. ในห้องที่จะใช้จริง

### เข็มทิศอ้างอิง — ตั้งเทียบครั้งเดียว จำถาวร

โน้ตบุ๊กเครื่องนี้ **ไม่มีเซนเซอร์เข็มทิศ/แมกนีโตมิเตอร์** (ตรวจแล้ว: `Magnetometer`, `OrientationSensor`, `Accelerometer`, `Gyroscope`, `Inclinometer` = ไม่มีในระบบ) จึงอ่านทิศเหนือจริงอัตโนมัติไม่ได้ — แต่มีโหมด **ทิศอ้างอิงแบบตั้งเองครั้งเดียว**:

- ในหน้าเว็บช่อง **"แกน +X ของแผนที่ชี้ไปทาง (องศาเทียบเหนือ)"** (0=เหนือ, 90=ตะวันออก) → กด `💾 บันทึกทิศอ้างอิง (จำถาวร)` หรือเรียก `POST /api/compass`
- ระบบบันทึกลง `captures/compass.json` (เปลี่ยน path ได้ด้วย `--compass`) แล้ว **จำตลอดไป** — รีสตาร์ตเซิร์ฟเวอร์/เปิดใหม่ก็โหลดค่าเดิมกลับมาและวาดเส้น **N** สีส้มบนภาพ 3D โดยไม่ต้องตั้งซ้ำ
- ไม่ใช่การอ่านเข็มทิศจริง: มุมมอง 3D ยังลากหมุน/ซูมได้อิสระ; การหมุนอัตโนมัติ/เส้นเรดาร์เป็นแอนิเมชัน (ค่าเริ่มต้นปิดแล้ว เปิดได้ที่ checkbox)
- ตัวอย่าง: `Invoke-RestMethod http://127.0.0.1:8765/api/compass -Method Post -ContentType 'application/json' -Body '{"north_offset_deg":90}'`

## Demo / tests (ไม่ต้องใช้ Wi-Fi จริง)

```powershell
py rf_sonar.py simulate
py rf_sonar.py report captures/demo_observations.jsonl -o demo/rf_map_3d.html --truth captures/demo_truth.json
Start-Process demo\rf_map_3d.html

py -m unittest discover -s tests -v
```

ผลทดสอบบนเครื่องที่พัฒนา: **16 tests OK** · live server ทำงานจริงกับ Wi-Fi รอบตัว (เห็น hotspot OPPO A76 ~96–98% / −52 dBm, สแกนทุก 4 วิ, `/api/status` + `/api/stream` + `/api/position` + `/api/compass` + `/api/calibration` + `/api/ap-positions` ผ่าน, append observations เพิ่มทุกครั้งที่คลิก/ย้ายตำแหน่ง, ค่าทิศอ้างอิง/calibration/ตำแหน่งอุปกรณ์บนแผนที่จำข้ามการรีสตาร์ต) · demo ประมาณตำแหน่ง AP คลาดเคลื่อน 0–0.7 ม. (ข้อมูล synthetic มี noise 1.4 dB)

## Commands

```
py rf_sonar.py --version
py rf_sonar.py scan [--input FILE] [--json OUT]
py rf_sonar.py record --x X [--y Y] [--z Z] [--label NAME] [--input FILE] [--out JSONL]
py rf_sonar.py simulate [--out JSONL] [--truth JSON] [--seed 7] [--noise 1.4]
py rf_sonar.py report [OBS_JSONL] [-o HTML] [--truth JSON] [--tx-dbm -55] [--n 2.8] [--title TEXT]
py rf_sonar.py serve [--host 127.0.0.1] [--port 8765] [--interval 4] [--input FILE] [--obs JSONL] [--record JSONL] [--compass FILE] [--calibration FILE]
```

`--input FILE` = ไฟล์ข้อความจาก `netsh wlan show networks mode=bssid` (ใช้ทดสอบ/ออฟไลน์; รองรับ label อังกฤษ/ไทย)

## How it works

1. **Scan:** เรียก `netsh wlan show networks mode=bssid` → parse SSID / BSSID / Signal % / Channel / Band / Radio type
2. **RSSI แปลงเป็น dBm ประมาณ:** `dBm ≈ percent / 2 − 100` (ระดับความแรง 0–100% ของ Windows)
3. **เดินเก็บ:** แต่ละจุด `(x, y)` เก็บทุก BSSID ที่เห็นพร้อม `signal_pct`, `rssi_dbm_est`
4. **ประมาณตำแหน่ง AP:** หา `(cx, cy)` บน grid ที่ทำให้ `Σ (Tx − 10·n·log10(d) − RSSI)²` น้อยสุด (ต้องมี ≥ 3 ตำแหน่งต่างกัน); รายงาน RMSE เป็น dB (ปรับ `--tx-dbm` / `--n` ได้)
5. **รายงาน 3D:** HTML self-contained — ลากหมุน, ล้อเมาส์ซูม, เลือก AP, ดูแท่งความแรง 3D (x,y = position, z = signal %), จุดสำรวจ, ตำแหน่ง AP ประมาณ (สีชมพู) และ ground truth (สีส้ม, เฉพาะ demo)
6. **Live server (`serve`):** thread สแกน Wi-Fi ตาม `--interval` → เก็บ state + history ต่อ BSSID → หน้าเว็บ poll `/api/status` ทุก 1.5 วิ (วาด 3D ด้วย canvas ใหม่ทุกเฟรมพร้อม animation) → `--record` เขียน JSONL observation ทุกครั้งที่สแกน (ตำแหน่งจาก **การคลิกแผนที่ 2D** หรือ `POST /api/position`) → เมื่อจำนวนจุดไม่ซ้ำ ≥ 3 จะคำนวณตำแหน่ง AP ใหม่ให้อัตโนมัติ
7. **Calibrate ระยะทาง (`/api/calibration`):** เก็บจุด `(distance_m, rssi_dbm_est)` → fit `Tx` และ `n` ด้วย linear regression บน `log10(d)` (แยกโมเดลราย BSSID + โมเดลรวม) → คำนวณ `distance_m` ของทุกอุปกรณ์จาก RSSI ล่าสุดแล้วแสดงในตาราง/API

## ข้อจำกัด / ข้อควรระวัง

- **ตรวจคน/กำแพง/เฟอร์นิเจอร์ไม่ได้:** Wi-Fi RSSI เป็นค่าความแรงรวมของสัญญาณ ไม่มีความละเอียดเชิงพื้นที่/ทิศทาง — บอกไม่ได้ว่ามีใครนั่ง/ยืนตรงไหน หรือกำแพงอยู่ตรงไหน · คนเดินบัง/ประตูเปิดปิด/วัตถุบังทำให้สัญญาณลดหรือแกว่งได้ (ดูได้จาก trend/sparkline) แต่เป็นเพียง "มีการเปลี่ยนแปลงของสัญญาณ" ไม่ใช่การตรวจจับตัวคน · ถ้าต้องการตรวจจับคน/วัตถุ/ระยะจริงต้องใช้อุปกรณ์เช่น mmWave/UWB radar, LiDAR/กล้อง depth (เช่น ARCore), อัลตราโซนิก หรือ Wi-Fi CSI/RTT กับหลาย AP ที่รองรับ
- ไม่ใช่ SONAR/LiDAR — ไม่มี 3D geometry ของกำแพง/วัตถุ; แผนที่คือ **ฟังก์ชันความแรงสัญญาณ** ไม่ใช่ระยะจริง
- RSSI แปรปรวนตามคนเดิน/ประตู/ทิศทางเสา; ค่า `Tx`, `n` เป็นสมมติฐาน (Indoor มัก n ≈ 2.5–4; Tx ขึ้นกับ AP) → calibrate ได้
- Bluetooth LE ยังไม่ทำงานใน WinRT บนเครื่องทดสอบ (radio not ready) — ไม่มีการส่งสัญญาณรบกวน/จับแพ็กเก็ตข้อมูล; เป็น passive listen จาก OS scan เท่านั้น
- ใช้ในพื้นที่ของคุณเอง; อย่าใช้ deauth/jamming/ดักข้อมูลผู้อื่น
- ความปลอดภัยข้อมูล: ไฟล์ observations/report จาก Wi-Fi จริงมี SSID/BSSID — เก็บเป็นส่วนตัว (`.gitignore` กัน `captures/` และ `rf_map_3d.html` แล้ว)

## License (สรุป — ฉบับเต็มดู [LICENSE](LICENSE))

**Business Source License 1.1 (source-available)** — ไม่ใช่ open source จนถึง Change Date

| การใช้งาน | ค่าใช้จ่าย |
|---|---|
| ใช้ส่วนตัว / งานอดิเรก / เรียนการสอน / วิจัย / ทดสอบ / ประเมินผล / องค์กรไม่แสวงหากำไร | **ฟรี** ไม่ต้องติดต่อ |
| ใช้งานเชิงพาณิชย์ทุกแบบ (ในธุรกิจ, ในสินค้า/บริการให้บุคคลที่สาม, ขายต่อ, งานให้คำปรึกษา) | **ต้องซื้อ commercial license — คุยเงื่อนไขกันได้** (ขอบเขต, ค่าธรรมเนียม, จำนวนผู้ใช้, พื้นที่, support) |
| ทำ **Competing Product** (สินค้า/บริการ Wi-Fi/BT/RF signal mapping, RSSI localization, radio 3D mapping ที่ทดแทนกันได้) | **ต้องซื้อ commercial license เสมอ** ไม่ว่าใช้ส่วนตัวหรือเชิงพาณิชย์ และไม่ว่าผู้ใช้จะน้อยแค่ไหน |

- ติดต่อเจรจา commercial license: เปิด issue ที่ https://github.com/tps2015gh/rf-sonar-lite หรือติดต่อ `tps2015gh` บน GitHub
- **Change Date: 2030-12-20** — หลังจากนั้นโค้ดเวอร์ชันนี้จะเปลี่ยนเป็น **MIT License** อัตโนมัติ (ตามข้อกำหนด BUSL-1.1)
- ก่อน Change Date ต้องแนบข้อความ license นี้ไปกับสำเนา/งานดัดแปลงทุกชุด
