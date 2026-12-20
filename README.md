# rf-sonar-lite v2.2.2 — Wi-Fi Signal Monitor

**ตรวจวัดและแสดงความแรงสัญญาณ Wi-Fi รอบตัวโน้ตบุ๊กแบบเรียลไทม์ — วัดจริงเท่านั้น**

เครื่องมือ Python (stdlib ล้วน ไม่ต้องติดตั้งอะไรเพิ่ม) อ่านค่าจาก Windows `netsh wlan show networks mode=bssid` แล้วแสดง **SSID / BSSID / ความแรง (%) / ประมาณ dBm / ช่อง / คลื่น / ประเภทวิทยุ** พร้อมประวัติความแรงย้อนหลัง ผ่านหน้าเว็บ 3D แท่งความแรง + API สำหรับโปรแกรมอื่น

> ✅ **เวอร์ชันสะอาด v2.2.2:** เอาฟีเจอร์ที่เป็นการประมาณ/ไม่แน่นอนออกทั้งหมด — ไม่มีคาลิเบรตระยะทาง ไม่มีจุดอ้างอิง/หมุดอุปกรณ์ ไม่มีประมาณตำแหน่ง/ทิศทาง/ระยะทาง/กำแพง/คน · เหลือเฉพาะค่าที่วัดได้จริงและใช้งานง่าย

> 🤖 สร้างและพัฒนาโดย AI model: **DeepSeek V4.1 Flash 1214** (provider `opencode-go` · model id `deepseek-v4.1-flash`) — ดูใน footer หน้าเว็บและ field `built_with_ai` ของ API

📚 **เอกสาร:** [คู่มือใช้งาน](docs/MANUAL.md) · [API Reference](docs/API.md) · [CHANGELOG](CHANGELOG.md)

## ใช้ง่าย ๆ

```powershell
cd C:\temp2\rf-sonar-lite   # หรือโฟลเดอร์ที่ clone มา
py rf_sonar.py
```

1. รันคำสั่งเดียว → เซิร์ฟเวอร์เริ่มที่ **http://127.0.0.1:8765/** และ **เปิดเบราว์เซอร์ให้อัตโนมัติ**
2. ดูการ์ดสรุป + แท่ง 3D (เรียงจากแรง→อ่อน) + ตารางเครือข่าย · ลากหมุน/ล้อเมาส์ซูม · กด `⟳ สแกนเดี๋ยวนี้` เพื่อสแกนทันที
3. ปิดเซิร์ฟเวอร์: `Ctrl+C`

**เครื่องมือในหน้าเว็บ (ใช้ง่าย):**
- `มุมมอง 3D: Isometric / Perspective` — สลับโหมดฉายภาพของกราฟแท่ง 3D ได้ (ค่าเริ่มต้น **Perspective** จะเห็นใกล้ใหญ่–ไกลเล็ก; เลือก Isometric (orthographic) เพื่อฉายขนาน) และจำค่าไว้ในเบราว์เซอร์
- `🆕 แจ้งเตือนเครือข่ายใหม่` — เมื่อมี BSSID ที่ไม่เคยเห็นมาก่อนโผล่ขึ้นมา จะมีแถบสีฟ้าบอกชื่อ + ป้าย `🆕 ใหม่` ในตาราง (จำรายการที่เคยเห็นไว้ในเบราว์เซอร์; กด `✓ รับทราบ` เพื่อปิด)
- `📈 กราฟความแรงรวมทุกเครือข่าย` — กราฟเส้นหลายสี: **แกนนอน = เวลา, แกนตั้ง = ความแรง (%)** เก็บย้อนหลัง 600 จุด (~40 นาทีที่สแกนทุก 4 วิ) + legend ค่าล่าสุด (`GET /api/timeline`)
- `⭐ เฝ้าดูเครือข่าย` — เลือกเครือข่าย + เกณฑ์แจ้งเตือน (หายไปจากสแกน หรือต่ำกว่า 30/40/50/60%) → มีแถบแจ้งเตือนด้านบน + จำค่าไว้ในเบราว์เซอร์
- `🔍 ค้นหา SSID / BSSID` และ `แสดงเฉพาะ ≥ %` — กรองตารางและกราฟ 3D
- `⬇ ดาวน์โหลด CSV` — ดึงผลสแกนล่าสุดพร้อมประวัติความแรง (เปิดใน Excel ได้)
- ป้าย **`v2.2.2`** มุมขวาบน + footer — กด F5 แล้วดูเลข version เพื่อรู้ว่าโหลดหน้าใหม่ล่าสุด

## ภาพหน้าจอ

![Wi-Fi Signal Monitor v2.2.2](docs/screenshot-live.png)

## เอกสาร

- **[คู่มือใช้งาน (docs/MANUAL.md)](docs/MANUAL.md)** — อธิบายทุกส่วนของหน้าเว็บ, โหมด Isometric/Perspective, การแจ้งเตือนเครือข่ายใหม่/เฝ้าดู, กราฟ timeline, คำสั่ง CLI, การแก้ปัญหา และข้อจำกัด
- **[API Reference (docs/API.md)](docs/API.md)** — รายละเอียดทุก endpoint, field ทั้งหมด, ตัวอย่าง JSON และตัวอย่างเรียกจาก PowerShell / Python / curl
- **[CHANGELOG.md](CHANGELOG.md)** — ประวัติการเปลี่ยนแปลงทุกเวอร์ชัน

## สิ่งที่วัดได้จริง (และที่แสดง)

| ค่า | ที่มา |
|---|---|
| SSID / BSSID | `netsh wlan show networks mode=bssid` |
| Signal % | ค่าที่ Windows รายงาน (0–100%) |
| ~dBm | ประมาณจาก % : `dBm ≈ percent / 2 − 100` |
| Channel / Band / Radio | จาก netsh (ถ้าไม่มี Band จะประมาณจากเลขช่อง) |
| Trend / ประวัติ | ผลต่างจากสแกนก่อนหน้า + ค่า RSSI ย้อนหลังต่อ BSSID |
| สรุป | จำนวนเครือข่าย/SSID, แรงสุด, เฉลี่ย, ช่วง %, จำนวนแบนด์ |

## สิ่งที่เอาออกใน v2.2.2 (clean)

- ❌ คาลิเบรตระยะทาง (`Tx`/`n`, `calibration.json`) และระยะประมาณจาก RSSI
- ❌ จุดอ้างอิง/ปักหมุดอุปกรณ์อ้างอิงบนแผนที่ (`ap_positions.json`)
- ❌ ประมาณตำแหน่ง AP (x, y), แผนที่ 2D คลิกจุด, เข็มทิศ/ทิศอ้างอิง
- ❌ คำสั่ง `record`, `simulate`, `report` และรายงาน 3D survey เดิม

เหตุผล: ค่าเหล่านี้มาจากสมมติฐาน/แบบจำลองความแรงสัญญาณ ไม่แม่นยำในทางปฏิบัติ (ทิศทางไม่ตรง ระยะแกว่งมาก) ทำให้สับสน — **RSSI ค่าเดียวจาก netsh บอกทิศทาง ระยะทาง กำแพง หรือคนไม่ได้** · ถ้าต้องการตรวจจับคน/วัตถุ/ระยะจริงต้องใช้อุปกรณ์เช่น Wi-Fi CSI/RTT (หลาย AP), mmWave/UWB radar, LiDAR/กล้อง depth หรืออัลตราโซนิก

## Commands

```powershell
py rf_sonar.py                 # ใช้ง่ายสุด: live server + เปิดเบราว์เซอร์
py rf_sonar.py serve [--host 127.0.0.1] [--port 8765] [--interval 4] [--input FILE] [--no-browser]
py rf_sonar.py scan [--input FILE] [--json OUT]
py rf_sonar.py --version
py -m unittest discover -s tests -v
```

- `--input FILE` = ไฟล์ข้อความจาก `netsh wlan show networks mode=bssid` (ใช้ทดสอบ/ออฟไลน์ ไม่ใช้ Wi-Fi จริง)
- `--no-browser` = ไม่เปิดเบราว์เซอร์อัตโนมัติ
- `--host 0.0.0.0` = ให้เครื่องอื่นในวง LAN เรียก API ได้ (ค่าเริ่มต้น localhost เท่านั้น)

ลองเดโมด้วยข้อมูลทดสอบ (ใช้ทำ screenshot ด้านบน):

```powershell
py rf_sonar.py serve --port 8766 --interval 2 --input docs\demo_environment.txt --no-browser
```

## API (JSON / SSE)

| Method & path | คำอธิบาย |
|---|---|
| `GET /api/status` | สถานะล่าสุดทั้งหมด: `version`, `built_with_ai`, `ok`, `source`, `generated_at`, `scan_interval_s`, `scan_count`, `uptime_s`, `last_scan_at`, `last_scan_age_s`, `stale`, `error`, `summary`, `networks` (ssid, bssid, signal_pct, rssi_dbm_est, channel, band, radio, trend_pct, history, is_new, first_seen_at), `new_networks` (เครือข่ายที่เพิ่งพบครั้งแรก) |
| `GET /api/status?refresh=1` | สั่งสแกนใหม่ทันทีแล้วคืน JSON |
| `GET /api/health` | health check สั้น ๆ (`ok`, `version`, `last_scan_age_s`, `stale`, `error`) |
| `GET /api/history` | ประวัติ RSSI ย้อนหลังต่อ BSSID |
| `GET /api/timeline` | ข้อมูลกราฟรวมทุกเครือข่าย: `times[]`, `times_iso[]`, `series[]` (`bssid`, `ssid`, `values[]` โดย `null` = ไม่เห็นในการสแกนนั้น) สูงสุด 600 จุด |
| `GET /api/export.csv` | ผลสแกนล่าสุดเป็น CSV (มีประวัติ RSSI) |
| `GET /api/stream` | Server-Sent Events (`event: status` + JSON ทุกครั้งที่สแกน, heartbeat ทุก ~10 วิ) |
| `POST /api/refresh` | สั่งสแกนใหม่ทันที (คืน JSON สถานะ) |

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/status | ConvertTo-Json -Depth 6
Invoke-RestMethod http://127.0.0.1:8765/api/export.csv -OutFile wifi.csv
```

```python
import urllib.request, json
s = json.load(urllib.request.urlopen("http://127.0.0.1:8765/api/status"))
print(s["version"], s["summary"]["strongest_ssid"], s["summary"]["strongest_signal_pct"])
```

ตัวอย่าง `GET /api/status`:

```json
{
  "ok": true,
  "service": "rf-sonar-lite",
  "version": "2.2.2",
  "built_with_ai": "DeepSeek V4.1 Flash 1214 (opencode-go / deepseek-v4.1-flash)",
  "mode": "wifi-signal-monitor",
  "source": "windows-netsh",
  "scan_interval_s": 4.0,
  "scan_count": 12,
  "last_scan_age_s": 1.2,
  "stale": false,
  "error": null,
  "summary": {"network_count": 5, "ssid_count": 4, "strongest_ssid": "HomeNet-2.4G",
              "strongest_signal_pct": 88, "strongest_rssi_dbm_est": -56.0, "avg_signal_pct": 53.0,
              "min_signal_pct": 27, "max_signal_pct": 88, "bands": {"2.4GHz": 3, "5GHz": 2}},
  "networks": [{"ssid": "HomeNet-2.4G", "bssid": "00:1a:2b:3c:4d:01", "signal_pct": 88,
                "rssi_dbm_est": -56.0, "channel": 6, "band": "2.4GHz", "radio": "802.11n",
                "trend_pct": 0, "history": [88, 88, 88], "is_new": false,
                "first_seen_at": "2026-12-20T02:00:01+00:00"}],
  "new_networks": []
}
```

## ทดสอบ

```powershell
py -m unittest discover -s tests -v
```

ผลทดสอบบนเครื่องที่พัฒนา: **11 tests OK** · live server ทำงานจริงกับ Wi-Fi รอบตัว (เห็น hotspot OPPO A76 ~93–98% / −52 dBm, สแกนทุก 4 วิ, `/api/status` + `/api/health` + `/api/history` + `/api/timeline` + `/api/export.csv` + `/api/stream` ผ่าน; ตรวจการแจ้งเครือข่ายใหม่และกราฟ timeline จากเดโมแล้ว) · เอนด์พอยต์เก่าที่ถูกเอาออกทั้งหมดตอบ 404

## AI Model Credit

- สร้างและพัฒนาโดย AI model: **DeepSeek V4.1 Flash 1214**
- Provider: `opencode-go` · Model ID: `deepseek-v4.1-flash`
- แสดงใน footer หน้าเว็บ และ field `built_with_ai` ของ `/api/status`, `/api/timeline`, `/api`

## License (สรุป — ฉบับเต็มดู [LICENSE](LICENSE))

**Business Source License 1.1 (source-available)** — ไม่ใช่ open source จนถึง Change Date

| การใช้งาน | ค่าใช้จ่าย |
|---|---|
| ใช้ส่วนตัว / งานอดิเรก / เรียนการสอน / วิจัย / ทดสอบ / ประเมินผล / องค์กรไม่แสวงหากำไร | **ฟรี** ไม่ต้องติดต่อ |
| ใช้งานเชิงพาณิชย์ทุกแบบ (ในธุรกิจ, ในสินค้า/บริการให้บุคคลที่สาม, ขายต่อ, งานให้คำปรึกษา) | **ต้องซื้อ commercial license — คุยเงื่อนไขกันได้** |
| ทำ **Competing Product** (สินค้า/บริการ Wi-Fi/BT/RF signal mapping/localization/radio 3D mapping ที่ทดแทนกันได้) | **ต้องซื้อ commercial license เสมอ** |

- ติดต่อเจรจา commercial license: เปิด issue ที่ https://github.com/tps2015gh/rf-sonar-lite หรือติดต่อ `tps2015gh` บน GitHub
- **Change Date: 2030-12-20** — หลังจากนั้นโค้ดเวอร์ชันนี้จะเปลี่ยนเป็น **MIT License** อัตโนมัติ (ตามข้อกำหนด BUSL-1.1)
- ก่อน Change Date ต้องแนบข้อความ license นี้ไปกับสำเนา/งานดัดแปลงทุกชุด
