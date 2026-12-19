# rf-sonar-lite

**Wi-Fi RSSI survey + 3D radio-signal map — ไม่ใช่ SONAR/LiDAR จริง**

เครื่องมือ Python (stdlib ล้วน) สำหรับเก็บค่าความแรงสัญญาณ Wi-Fi (`netsh`) ตามจุดที่คุณเดินย้ายโน้ตบุ๊ก ประมาณตำแหน่ง Access Point จากแบบจำลอง log-distance และสร้างรายงาน **HTML 3D แบบ interactive** (ไม่ต้องต่ออินเทอร์เน็ต)

> ⚠️ ความจริงทางฟิสิกส์: Wi-Fi/Bluetooth บนโน้ตบุ๊กทั่วไปให้เพียง **RSSI (ความแรง)** ไม่มี echo/time-of-flight/phase จึงไม่สามารถสร้างภาพ 3D ของกำแพง/เฟอร์นิเจอร์แบบ SONAR ได้ — โปรเจกต์นี้จึงทำ **radio heatmap 3D + ประมาณตำแหน่ง AP** เท่านั้น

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

## Demo / tests (ไม่ต้องใช้ Wi-Fi จริง)

```powershell
py rf_sonar.py simulate
py rf_sonar.py report captures/demo_observations.jsonl -o demo/rf_map_3d.html --truth captures/demo_truth.json
Start-Process demo\rf_map_3d.html

py -m unittest discover -s tests -v
```

ผลทดสอบบนเครื่องที่พัฒนา: **11 tests OK** · live scan เห็น hotspot Wi-Fi จริง (RSSI ~ −53.5 dBm) · demo ประมาณตำแหน่ง AP คลาดเคลื่อน 0–0.7 ม. (ข้อมูล synthetic มี noise 1.4 dB)

## Commands

```
py rf_sonar.py scan [--input FILE] [--json OUT]
py rf_sonar.py record --x X [--y Y] [--z Z] [--label NAME] [--input FILE] [--out JSONL]
py rf_sonar.py simulate [--out JSONL] [--truth JSON] [--seed 7] [--noise 1.4]
py rf_sonar.py report [OBS_JSONL] [-o HTML] [--truth JSON] [--tx-dbm -55] [--n 2.8] [--title TEXT]
```

`--input FILE` = ไฟล์ข้อความจาก `netsh wlan show networks mode=bssid` (ใช้ทดสอบ/ออฟไลน์; รองรับ label อังกฤษ/ไทย)

## How it works

1. **Scan:** เรียก `netsh wlan show networks mode=bssid` → parse SSID / BSSID / Signal % / Channel / Band / Radio type
2. **RSSI แปลงเป็น dBm ประมาณ:** `dBm ≈ percent / 2 − 100` (ระดับความแรง 0–100% ของ Windows)
3. **เดินเก็บ:** แต่ละจุด `(x, y)` เก็บทุก BSSID ที่เห็นพร้อม `signal_pct`, `rssi_dbm_est`
4. **ประมาณตำแหน่ง AP:** หา `(cx, cy)` บน grid ที่ทำให้ `Σ (Tx − 10·n·log10(d) − RSSI)²` น้อยสุด (ต้องมี ≥ 3 ตำแหน่งต่างกัน); รายงาน RMSE เป็น dB (ปรับ `--tx-dbm` / `--n` ได้)
5. **รายงาน 3D:** HTML self-contained — ลากหมุน, ล้อเมาส์ซูม, เลือก AP, ดูแท่งความแรง 3D (x,y = position, z = signal %), จุดสำรวจ, ตำแหน่ง AP ประมาณ (สีชมพู) และ ground truth (สีส้ม, เฉพาะ demo)

## ข้อจำกัด / ข้อควรระวัง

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
