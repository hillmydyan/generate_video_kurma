# Panduan Deploy KurmaFlow Azka Edition ke VPS (Branch `azka`)

Branch `azka` dikonfigurasi dengan container, service DNS (`azka_backend`, `azka_web`), port default (`3002` / `8007`), dan database (`kurmaflow_azka`) yang terpisah dari branch `master`, sehingga aman dijalankan berdampingan di VPS yang sama.

## 1. Siapkan Database Terpisah di PostgreSQL Bersama

Jika memakai PostgreSQL bersama di container `postgres`:

```bash
docker exec -it postgres psql -U postgres -c "CREATE DATABASE kurmaflow_azka OWNER snapgen;"
```

*(Lewati jika sudah dibuat atau jika menggunakan SQLite lokal.)*

## 2. Clone Branch `azka` & Deploy

```bash
git clone -b azka --single-branch https://github.com/hillmydyan/generate_video_kurma.git kurmaflow-azka
cd kurmaflow-azka
bash deploy.sh
```

Lalu edit `.env` untuk mengisi `POSTGRES_URL` (password user `snapgen` di PostgreSQL) dan restart container:

```bash
nano .env
docker compose up -d
```

## 3. Akses & Setup Pertama

- Web lokal VPS: `http://127.0.0.1:3002`
- Cloudflare Tunnel: arahkan subdomain baru (mis. `azka.kurmagroup.com`) ke `http://kurmaflow_azka_web:80`.
- Saat pertama kali dibuka, buat akun **Super Admin pertama**, lalu masukkan API Key `azka.video` (`azk_...`) di **Admin → Akun Azka**.

## 4. Update Kode di VPS

```bash
cd kurmaflow-azka
git pull origin azka
docker compose up -d --build
```
