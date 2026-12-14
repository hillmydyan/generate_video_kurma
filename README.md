# KurmaFlow · Azka Video Edition

Aplikasi web multi-user & multi-divisi untuk generate video & gambar menggunakan API **azka.video** (`https://azka.video`), dibangun dengan arsitektur FastAPI + SQLAlchemy (PostgreSQL / SQLite fallback) + React + TypeScript + Tailwind CSS.

## Fitur Utama

- **Studio**:
  - **Azka Video** (`POST /api/v1/video`): mode `t2v` (teks saja), `i2v` (1 foto awal), `r2v` (1–7 foto acuan), atau otomatis dari jumlah foto; rasio `9:16`, `16:9`, `1:1`; durasi `5`, `8`, `10`, `15` detik.
  - **Azka Image** (`POST /api/v1/image`): rasio `1:1`, `4:5`, `9:16`, `16:9`; hingga `5` foto acuan (base64).
- **Pabrik (Batch Foto + Multi Prompt)**:
  - Unggah 1 foto (`i2v`), 1–7 foto acuan (`r2v`), atau tanpa foto (`t2v`), dengan 1–10 prompt sekaligus, retry per tugas, cancel batch, dan unduh semua hasil sebagai `.zip`.
- **Single-Flight Worker per Kunci**:
  - Mematuhi aturan `azka.video` (**1 kunci = 1 proses aktif sekaligus**), polling `GET /api/v1/tasks/{id}` setiap 5 detik, auto-retry saat `429` (berbagi dengan Web Studio), dan langsung mengunduh `hasil_url` ke penyimpanan lokal sebelum masa simpan 24 jam berakhir.
- **Admin & Monitoring**:
  - Kelola API Key `azka.video` per divisi (`GET /api/v1/status` untuk cek Paket Aktif, Siap/Sibuk, Sukses/Gagal hari ini), kelola user/role, pembatasan model divisi, dan halaman Monitoring + ekspor CSV.

## Menjalankan Secara Lokal

### 1. Backend
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn server.main:app --host 127.0.0.1 --port 8005 --reload
```

### 2. Frontend
```bash
npm install
npm run dev
```

Akses `http://localhost:3001` — saat pertama kali dibuka, form pendaftaran **Super Admin pertama** akan muncul otomatis. Setelah masuk, tambahkan API Key `azka.video` (`azk_...`) di **Admin → Akun Azka**.

## Deployment Docker (VPS)

```bash
chmod +x deploy.sh
./deploy.sh
```
