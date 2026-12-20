# Changelog — rf-sonar-lite

รูปแบบ: [Keep a Changelog](https://keepachangelog.com/) · เวอร์ชันตาม SemVer

## v2.2.2 — 2026-12-20

### Changed
- เปลี่ยนค่าเริ่มต้นมุมมอง 3D เป็น **Perspective** (โหมด Isometric orthographic ยังเลือกได้ที่ช่อง `มุมมอง 3D`; ค่าเลือกยังจำใน `localStorage` key `rf_proj_mode`)
- อัปเดต README / คู่มือ / เอกสาร API / ภาพหน้าจอตามค่าเริ่มต้นใหม่

## v2.2.1 — 2026-12-20

### Added / Docs
- เพิ่มคู่มือและเอกสาร: [docs/MANUAL.md](docs/MANUAL.md) (คู่มือใช้งาน), [docs/API.md](docs/API.md) (API reference), `CHANGELOG.md`
- ระบุ AI model ที่สร้าง/พัฒนา: **DeepSeek V4.1 Flash 1214** (`opencode-go` · `deepseek-v4.1-flash`)
  - แสดงใน footer ของหน้าเว็บ (`AI model: DeepSeek V4.1 Flash 1214 (opencode-go)`)
  - field `built_with_ai` ใน `/api/status`, `/api/timeline`, `/api`

## v2.2.0 — 2026-12-20

### Added
- **สลับมุมมอง 3D ได้: Isometric (orthographic) / Perspective** ที่แถบควบคุมเหนือกราฟ
  - Isometric = ฉายขนาน (ค่าเริ่มต้น) · Perspective = ใกล้ใหญ่–ไกลเล็ก (`camDist = 15.5`)
  - จำค่าไว้ใน `localStorage` (`rf_proj_mode`); ลากหมุน/ซูม/ชี้แท่งใช้ได้ทั้งสองโหมด

## v2.1.0 — 2026-12-20

### Added
- **แจ้งเตือนเครือข่ายใหม่:** ตรวจ BSSID ที่ไม่เคยเห็น (เก็บ baseline ใน `localStorage` key `rf_known_bssids_v1`)
  - แถบสีฟ้า `🆕 พบเครือข่ายใหม่ ...` + ปุ่ม `✓ รับทราบ`
  - ป้าย `🆕 ใหม่` ในตาราง + เปลี่ยนชื่อแท็บ `(ใหม่ N) …`
  - API: `networks[].is_new`, `first_seen_at`, `new_networks` ใน `/api/status`
- **กราฟเส้นรวมทุกเครือข่าย (Timeline):** แกนนอน = เวลา, แกนตั้ง = ความแรง (%) 0–100%
  - เส้นสีละ BSSID + legend ค่าล่าสุด, ขาดช่วงถ้าไม่เห็นเครือข่ายนั้น
  - เก็บย้อนหลัง 600 จุด (~40 นาที ที่ interval 4 วิ) ในหน่วยความจำเซิร์ฟเวอร์
  - API ใหม่: `GET /api/timeline` (`times`, `times_iso`, `series[].values` โดย `null` = ไม่เห็น)

## v2.0.1 — 2026-12-20

### Changed
- เส้นกริดพื้น (floor grid) และเส้นอ้างอิง 25/50/75/100% ในกราฟ 3D ชัดขึ้น + เพิ่มกรอบพื้น

## v2.0.0 — 2026-12-20 — clean rewrite

### Added
- รีไรต์ใหม่ทั้งหมดเป็น **Wi-Fi Signal Monitor (measured RSSI only)**
- `py rf_sonar.py` คำสั่งเดียว: เปิด live server + เปิดเบราว์เซอร์อัตโนมัติ
- หน้าเว็บ: การ์ดสรุป, แท่ง 3D เรียงตามความแรง, ตารางพร้อม trend + sparkline, ค้นหา/กรองขั้นต่ำ, ปุ่ม `⬇ ดาวน์โหลด CSV`
- `⭐ เฝ้าดูเครือข่าย` + เกณฑ์แจ้งเตือน (หายไป / ต่ำกว่า 30–60%), จำใน `localStorage` (`rf_shot_watch`)
- API: `/api/status`, `/api/health`, `/api/history`, `/api/export.csv`, `/api/stream` (SSE), `POST /api/refresh`
- แสดงเวอร์ชันในหน้าเว็บ (`vX.Y.Z`) และ `py rf_sonar.py --version`

### Removed (ไม่แม่นยำ/สับสน — ใช้แบบจำลองจาก RSSI)
- คาลิเบรตระยะทาง (`Tx`/`n`, `calibration.json`, `/api/calibration`)
- จุดอ้างอิง/ปักหมุดอุปกรณ์อ้างอิงบนแผนที่ (`ap_positions.json`, `/api/ap-positions`)
- ประมาณตำแหน่ง AP (x, y), แผนที่ 2D คลิกจุด, `/api/position`
- เข็มทิศ/ทิศอ้างอิง (`compass.json`, `/api/compass`)
- คำสั่ง `record` / `simulate` / `report`, รายงาน 3D survey (`demo/rf_map_3d.html`, `docs/screenshot-report.png`)
- ทุกเอนด์พอยต์เก่าตอบ `404`

## ประวัติก่อน v2.0.0 (สรุป)

- **v1.0.0** — Wi-Fi RSSI survey + static 3D report + estimate AP positions (log-distance model)
- **v1.1.0** — live HTTP server + realtime dashboard + JSON/SSE API + auto-append observations while walking
- **v1.2.0** — manual compass reference (persisted), click-only 2D map positioning, distance calibration (phone hotspot)
- **v1.3.0** — pin reference devices on 2D map, auto geometric distance calibration, robust `n` range 1.6–5.0
- **v2.0.0** — ลบฟีเจอร์ประมาณ/อ้างอิงทั้งหมดที่เหลือข้างต้น เพื่อให้เหลือเฉพาะค่าที่วัดได้จริง

## Credits

- สร้างและพัฒนาโดย AI model: **DeepSeek V4.1 Flash 1214** (`opencode-go` / `deepseek-v4.1-flash`)
- License: Business Source License 1.1 — [LICENSE](LICENSE)
