# SmartFarm Cloud — ESP32-CAM + Crop Website + Result Image

## ภาพรวม
- บอร์ด: AI Thinker ESP32-CAM + OV2640
- กล้องทำหน้าที่ถ่าย JPEG และส่ง bytes ไป `/api/upload` เท่านั้น
- เว็บไซต์รับ Original แบบไม่ recompress, เก็บ metadata ใน Supabase Postgres และเก็บภาพใน Supabase Storage
- ผู้ใช้กำหนด Crop boxes บนหน้าเว็บได้หลายต้นและบันทึกไว้
- Backend แยก crop แต่ละต้น สร้างภาพ Result ที่วาดกรอบและ label กลับตำแหน่งเดิม
- Worker ประมวลผลทีละภาพ มีคิวจำกัดเพื่อป้องกันงานค้างสะสม

## ข้อควรรู้ก่อนใช้งานจริง
1. กล้องพยายามส่งภาพทุก 10 วินาที แต่ระบบเก็บภาพสดไว้เพียงคู่ล่าสุด และเก็บประวัติถาวร 1 คู่ต่อชั่วโมง (Original + Result) ตามเวลา Asia/Bangkok สูงสุด 24 คู่/วัน
2. ภาพประวัติของแต่ละชั่วโมงคือภาพแรกที่ประมวลผลเสร็จในชั่วโมงนั้น ไม่ใช่การบันทึกทุกเฟรม และระบบไม่ได้ลบประวัติของวันเก่าโดยอัตโนมัติ
3. Worker ทำงานทีละภาพและจำกัดคิวไว้ หาก Server ประมวลผลไม่ทัน ระบบจะตอบ HTTP 503 ให้กล้องลองส่งภาพรอบถัดไป จึงอาจมีบางช่วงที่ภาพสดไม่ได้อัปเดตทุก 10 วินาที
4. ต้องสร้างตารางใน Supabase และ private Storage bucket ก่อนเริ่มแอป; ไม่ใช้ local disk เก็บภาพถาวร
5. อย่าใส่ secret ลง GitHub หรือส่ง `CAMERA_TOKEN` ให้ผู้อื่น
6. Firmware ใช้ `client.setInsecure()` เพื่อให้เริ่มทดสอบ HTTPS ได้ง่ายเท่านั้น ควรเปลี่ยนเป็น CA certificate validation ก่อนใช้งานจริง
7. UXGA ให้ภาพคมกว่าแต่ไฟล์ใหญ่และส่งช้ากว่า หากอัปโหลดไม่ทัน 10 วินาทีให้ลอง SVGA หรือ XGA และทดสอบความคมก่อน

## ส่วนที่ 1 — รันทดสอบบน Windows ก่อน Deploy

เปิด PowerShell แล้วเข้าโฟลเดอร์โปรเจกต์:

```powershell
cd C:\Users\YOUR_USER\SmartFarm_Cloud
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

ตั้งค่าใน `.env`:
- `CAMERA_TOKEN` เป็น secret แบบสุ่มยาว และใช้ค่าเดียวกันใน `firmware/SmartFarmCamera/secrets.h`
- `SUPABASE_URL` และ `SUPABASE_SERVICE_ROLE_KEY` จากหน้า Project Settings ของ Supabase (ใช้ key ฝั่ง server เท่านั้น ห้ามใส่ใน frontend หรือ commit)
- `SUPABASE_STORAGE_BUCKET=smartfarm-images`

สร้างตารางโดยเปิด Supabase SQL Editor แล้วรันไฟล์ `supabase/schema.sql` จากนั้นสร้าง Storage bucket ชื่อ `smartfarm-images` และตั้งเป็น **Private** ก่อนรันแอป:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

ติดตั้ง dependencies และรันเว็บไซต์:

```powershell
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

เปิด `http://127.0.0.1:8000` และตรวจ `http://127.0.0.1:8000/health`

## ส่วนที่ 2 — Deploy เว็บไซต์ขึ้น Render

1. สร้าง GitHub repository แบบ Private แล้ว push โปรเจกต์ ยกเว้น `.env` และ `firmware/SmartFarmCamera/secrets.h`
2. สร้าง Supabase project, รัน `supabase/schema.sql` ใน SQL Editor และสร้าง private Storage bucket ชื่อ `smartfarm-images`
3. สร้าง Render Web Service จาก GitHub โดยเลือก Docker (ใช้ค่าที่เตรียมใน `render.yaml`)
4. ตั้ง Environment Variables บน Render: `CAMERA_TOKEN`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET=smartfarm-images` และ `MAX_UPLOAD_MB=12`
5. Deploy แล้วเปิด URL ของ service เช่น `https://your-service.onrender.com`; ตรวจ `/health` ต้องได้ JSON ที่มี `ok: true`
6. นำ URL ไปใส่ใน `firmware/SmartFarmCamera/secrets.h` ต่อท้าย `/api/upload`

Render ไม่ต้องใช้ Persistent Disk เพราะภาพและ metadata อยู่ใน Supabase แล้ว ตั้ง `CAMERA_TOKEN` บน Render ให้ตรงกับ token ที่ firmware ใช้ ส่วน service-role key เป็นความลับฝั่ง server ห้ามใส่ใน firmware หรือ browser

## ส่วนที่ 3 — ตั้งค่า ESP32-CAM

เปิด `firmware/SmartFarmCamera/secrets.h.example` แล้วคัดลอกเป็น `secrets.h` ในโฟลเดอร์เดียวกัน จากนั้นตั้งค่า:
- `WIFI_SSID`
- `WIFI_PASSWORD`
- `SERVER_URL` ให้เป็น URL Deploy + `/api/upload` หรือ `http://<IP-LAN-ของ-PC>:8000/api/upload` เมื่อต่อกล้องกับ server ที่รันในเครื่องเดียวกันบน Wi-Fi เดียวกัน
- `CAMERA_TOKEN` ให้ตรงกับ Environment Variable บน Server

ไฟล์ `secrets.h` ถูก ignore โดย Git อย่าเพิ่มเข้า repository; ใช้ token แบบสุ่มยาวและอย่าใช้ค่าตัวอย่าง

เลือก Board: **AI Thinker ESP32-CAM** และเลือก Partition/PSRAM ตามการตั้งค่าบอร์ด จากนั้น Upload

เปิด Serial Monitor ที่ 115200 baud ควรเห็น `Upload accepted` และ HTTP 200/201 หลังส่งภาพสำเร็จ

Firmware เลือก UXGA เมื่อพบ PSRAM และใช้ SVGA เมื่อไม่มี PSRAM โดยตั้งช่วงห่าง 10 วินาทีหลังการส่งภาพสำเร็จ หากเครือข่ายใช้เวลาส่งนานกว่า 10 วินาที รอบจริงจะยาวกว่า 10 วินาที (ไม่สามารถรับประกัน 10 วินาทีเป๊ะได้)

## ส่วนที่ 4 — กำหนด Crop และดู Result

1. เปิดหน้าเว็บไซต์หลัง Deploy
2. Dashboard จะแสดง Result ล่าสุดเป็นหลัก ส่วนภาพต้นฉบับเปิดดูได้ด้วยปุ่ม “ดูภาพ Original”
3. ในส่วนกำหนด Crop ให้ลากเมาส์บนภาพ Original เพื่อสร้างกรอบรอบต้น Green Oak แต่ละต้น
4. เปลี่ยนชื่อ Plant ได้ในรายการกรอบ
5. กด “บันทึกตำแหน่ง”
6. ภาพใหม่ที่เข้ามาหลังจากนั้นจะถูก crop ตามกรอบที่บันทึก และเข้าคิววิเคราะห์อัตโนมัติ
7. Result จะแสดงกรอบและ label ที่วาดกลับบนตำแหน่งเดิมของ Original
8. ประวัติแสดง snapshot รายชั่วโมง โดยแต่ละรายการเปิดดูได้ทั้ง Result และ Original

## API หลัก
- `GET /health` — health check
- `POST /api/upload` — raw JPEG body, headers `X-Camera-Token` และ `X-Capture-Time`
- `GET/PUT /api/regions` — อ่าน/บันทึก crop regions
- `GET /api/live` — metadata ของภาพสดล่าสุด
- `GET /api/live/result` — Result สดล่าสุด (หน้า Dashboard ใช้เป็นภาพหลัก)
- `GET /api/live/original` — Original สดล่าสุด
- `GET /api/frames` — ประวัติ snapshot รายชั่วโมง
- `GET /api/frames/{id}` — รายละเอียดผลวิเคราะห์
- `GET /api/images/{id}/original` — Original
- `GET /api/images/{id}/result` — Result
- `POST /api/analyze/{id}` — ส่งภาพ live ที่ยังไม่ถูกเก็บเป็น archive กลับเข้าคิว (snapshot archive เป็น read-only)

## ข้อจำกัดของโมเดลใน ZIP นี้
โมเดล Edge Impulse ที่ให้มาก่อนหน้าเป็น Arduino inference library (C++) ไม่ใช่ Python server model ที่โหลดใช้กับ FastAPI ได้ทันที และมีเงื่อนไข License ของ Edge Impulse จึงไม่ได้คัดลอก SDK เข้า ZIP นี้

ตอนนี้ระบบใช้ green-pixel screening + HSV heuristic ชั่วคราว ผลจะติดคำว่า `(heuristic)` เสมอ ไม่ใช่ผลจากโมเดล AI ที่ฝึกไว้ ต้อง export โมเดล server-compatible (ONNX/TFLite) และยืนยัน preprocessing/label order ก่อนจึงจะต่อโมเดลจริงได้

## การสำรองและเก็บรักษาข้อมูล
สำรองข้อมูลจาก Supabase เป็นระยะ: metadata อยู่ใน Postgres และภาพอยู่ใน bucket `smartfarm-images` (`live/` ถูกเขียนทับเมื่อมีภาพใหม่ ส่วน `archive/` เก็บภาพรายชั่วโมง) การเปลี่ยนระบบนี้ไม่ migrate ข้อมูลจาก SQLite เดิมให้อัตโนมัติ; หากมีข้อมูลเดิมต้อง export/import แยกก่อน

## การตั้งค่า Deploy ที่แนะนำ
- เริ่มต้นด้วย Web Service และ worker เพียง 1 instance; คิวประมวลผลยังอยู่ใน memory ของ process แม้ฐานข้อมูลและภาพจะอยู่บน Supabase
- สำรอง Supabase Postgres และ Storage เป็นระยะ เพราะ archive สะสมต่อเนื่อง (ประมาณ 24 คู่/วัน)
- ระบบลบแถว live เก่าที่ไม่ใช่ภาพล่าสุดออก แต่ไม่ลบ snapshot archive ของวันก่อนหน้า
