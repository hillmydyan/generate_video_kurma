import asyncio
import io
import os
import sys
import zipfile
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, delete

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.main import app
from server.db import (
    init_db, AsyncSessionLocal, User, Division, ProviderAccount, Batch, Task, QuotaUsage
)
from server.auth import hash_password, create_token
from server.crypto import encrypt_api_key
from server.state import app_state
from server.config import app_config
from server.client import AzkaAPIError, normalize_azka_status
from server.worker import (
    stop_all_workers, recover_unfinished_tasks_on_startup
)

VALID_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 64 + b"\xff\xd9"
VALID_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
FAKE_IMAGE_BYTES = b"Not an image file at all"


async def _wait_for_batch_done(ac: AsyncClient, batch_id: str, headers: dict, timeout: float = 8.0) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout
    last_data = {}
    while asyncio.get_event_loop().time() < deadline:
        res = await ac.get(f"/api/batches/{batch_id}", headers=headers)
        assert res.status_code == 200
        last_data = res.json()
        if last_data["status"] != "berjalan":
            return last_data
        await asyncio.sleep(0.05)
    return last_data


async def _wait_for_task_done(ac: AsyncClient, task_id: str, headers: dict, timeout: float = 6.0) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        res = await ac.get("/api/tasks?limit=24", headers=headers)
        assert res.status_code == 200
        for item in res.json().get("tasks", []):
            if item["task_id"] == task_id and item["status"] in ("completed", "failed"):
                return item
        await asyncio.sleep(0.05)
    return {}


@pytest_asyncio.fixture(scope="session", autouse=True)
async def init_db_once():
    await init_db()
    app_state.load_catalog()


@pytest_asyncio.fixture(autouse=True)
async def setup_test_env():
    await stop_all_workers()

    orig_poll = app_config.get("POLL_INTERVAL_SEC", 5)
    orig_gap = app_config.get("SUBMIT_GAP_SEC", 2)
    orig_backoff = app_config.get("RETRY_BACKOFF_BASE_SEC", 1.5)
    orig_quota = app_config.get("USER_QUOTA_OUTPUTS", 35)
    app_config["POLL_INTERVAL_SEC"] = 0.02
    app_config["SUBMIT_GAP_SEC"] = 0.01
    app_config["RETRY_BACKOFF_BASE_SEC"] = 0.02
    app_config["USER_QUOTA_OUTPUTS"] = 100

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(delete(Task).where(Task.division_id == "kantor_azka_test"))
            await session.execute(delete(Batch).where(Batch.kantor_id == "kantor_azka_test"))
            await session.execute(delete(QuotaUsage).where(QuotaUsage.user_id.in_(["azka_u1", "azka_u2", "azka_admin"])))
            await session.execute(delete(ProviderAccount).where(ProviderAccount.division_id == "kantor_azka_test"))
            await session.execute(delete(User).where(User.division_id == "kantor_azka_test"))
            await session.execute(delete(Division).where(Division.id == "kantor_azka_test"))

            session.add(Division(id="kantor_azka_test", name="Kantor Azka Test", allowed_models_json="[]"))
            session.add(
                ProviderAccount(
                    id="acc_azka_test",
                    label="Key Azka Test",
                    api_key_enc=encrypt_api_key("azk_test_key_1234567890"),
                    plan="Unlimited",
                    division_id="kantor_azka_test",
                    slot="primary",
                    status="active",
                    package_active=True,
                )
            )
            for uid, uname, role in [
                ("azka_u1", "User Satu", "DIVISION_MEMBER"),
                ("azka_u2", "User Dua", "DIVISION_MEMBER"),
                ("azka_admin", "Admin Azka", "SUPER_ADMIN"),
            ]:
                p_hash, salt = hash_password("Password123!")
                session.add(
                    User(
                        id=uid,
                        name=uname,
                        password_hash=p_hash,
                        salt=salt,
                        role=role,
                        division_id="kantor_azka_test",
                        is_active=True,
                        token_version=1,
                    )
                )

    app_state.tasks.clear()
    app_state.division_queues.pop("kantor_azka_test", None)
    app_state.user_in_flight.clear()
    app_state.circuit_breakers.clear()
    app_state.breaker_consecutive_429.clear()

    yield

    await stop_all_workers()
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(delete(Task).where(Task.division_id == "kantor_azka_test"))
            await session.execute(delete(Batch).where(Batch.kantor_id == "kantor_azka_test"))
            await session.execute(delete(QuotaUsage).where(QuotaUsage.user_id.in_(["azka_u1", "azka_u2", "azka_admin"])))
            await session.execute(delete(ProviderAccount).where(ProviderAccount.division_id == "kantor_azka_test"))
            await session.execute(delete(User).where(User.division_id == "kantor_azka_test"))
            await session.execute(delete(Division).where(Division.id == "kantor_azka_test"))
    app_config["POLL_INTERVAL_SEC"] = orig_poll
    app_config["SUBMIT_GAP_SEC"] = orig_gap
    app_config["RETRY_BACKOFF_BASE_SEC"] = orig_backoff
    app_config["USER_QUOTA_OUTPUTS"] = orig_quota


def _auth_headers(user_id: str = "azka_u1") -> dict:
    tok = create_token(user_id, purpose="session", token_version=1)
    return {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_1_studio_image_and_video_base64_references():
    """
    Studio:
    - Upload 2 photos -> Azka Image uses POST /api/v1/image with data:image/...;base64 references
    - Azka Video R2V uses POST /api/v1/video with mode='r2v', ratio='9:16', duration=10
    - Polls GET /api/v1/tasks/{id} until status='selesai' and downloads hasil_url locally
    """
    image_calls = []
    video_calls = []

    async def mock_create_image(self, prompt, ratio="1:1", references=None, api_key=""):
        image_calls.append({"prompt": prompt, "ratio": ratio, "references": references})
        return {"ok": True, "id": "azka_img_01", "jenis": "gambar", "status": "proses"}

    async def mock_create_video(self, prompt, mode=None, ratio="9:16", duration=5, references=None, api_key=""):
        video_calls.append({"prompt": prompt, "mode": mode, "ratio": ratio, "duration": duration, "references": references})
        return {"ok": True, "id": "azka_vid_01", "jenis": "video", "mode": mode, "status": "proses"}

    async def mock_get_task(self, task_id, api_key):
        return {
            "ok": True,
            "id": task_id,
            "status": "selesai",
            "durasi_detik": 18.5,
            "hasil_url": f"https://azka.video/api/v1/media/{task_id}?exp=999&sig=abc",
        }

    async def mock_download(self, file_url, dest_path, api_key=None):
        is_img = "img" in file_url
        with open(dest_path, "wb") as f:
            f.write(VALID_PNG_BYTES if is_img else b"\x00\x00\x00\x18ftypmp42" + b"V" * 64)
        return (len(VALID_PNG_BYTES) if is_img else 72), ("image/png" if is_img else "video/mp4")

    with patch("server.client.AzkaClient.create_image", new=mock_create_image), \
         patch("server.client.AzkaClient.create_video", new=mock_create_video), \
         patch("server.client.AzkaClient.get_task", new=mock_get_task), \
         patch("server.client.AzkaClient.download_file", new=mock_download):

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            headers = _auth_headers("azka_u1")

            # Upload 2 valid photos (JPEG + PNG)
            r_up1 = await ac.post("/api/upload", headers=headers, files={"file": ("a.jpg", VALID_JPEG_BYTES, "image/jpeg")})
            r_up2 = await ac.post("/api/upload", headers=headers, files={"file": ("b.png", VALID_PNG_BYTES, "image/png")})
            assert r_up1.status_code == 200
            assert r_up2.status_code == 200
            p1, p2 = r_up1.json()["path"], r_up2.json()["path"]

            # Reject fake image
            r_bad = await ac.post("/api/upload", headers=headers, files={"file": ("bad.jpg", FAKE_IMAGE_BYTES, "image/jpeg")})
            assert r_bad.status_code == 400

            # 1. Generate Azka Image with 2 references & ratio 4:5
            r_img = await ac.post(
                "/api/users/azka_u1/generate",
                headers=headers,
                json={
                    "model_key": "azka_image",
                    "media_type": "image",
                    "options": {"aspect": "4:5"},
                    "entries": [{"prompt": "Foto produk kopi susu estetik di meja kayu", "count": 1, "references": [p1, p2]}],
                },
            )
            assert r_img.status_code == 200, r_img.text
            img_task_id = r_img.json()["tasks"][0]["task_id"]
            done_img = await _wait_for_task_done(ac, img_task_id, headers)
            assert done_img["status"] == "completed"
            assert done_img["result_url"].startswith("/images/azka_u1/")
            assert len(image_calls) == 1
            assert image_calls[0]["ratio"] == "4:5"
            assert len(image_calls[0]["references"]) == 2
            assert image_calls[0]["references"][0].startswith("data:image/jpeg;base64,")
            assert image_calls[0]["references"][1].startswith("data:image/png;base64,")

            # 2. Generate Azka Video R2V with 2 references & duration 10
            r_vid = await ac.post(
                "/api/users/azka_u1/generate",
                headers=headers,
                json={
                    "model_key": "azka_video",
                    "media_type": "video",
                    "options": {"aspect": "9:16", "duration": 10, "mode": "auto"},
                    "entries": [{"prompt": "Video sinematik produk kopi diputar pelan", "count": 1, "references": [p1, p2]}],
                },
            )
            assert r_vid.status_code == 200, r_vid.text
            vid_task_id = r_vid.json()["tasks"][0]["task_id"]
            done_vid = await _wait_for_task_done(ac, vid_task_id, headers)
            assert done_vid["status"] == "completed"
            assert done_vid["result_url"].startswith("/videos/azka_u1/")
            assert len(video_calls) == 1
            assert video_calls[0]["mode"] == "r2v"
            assert video_calls[0]["duration"] == 10
            assert len(video_calls[0]["references"]) == 2

            # Media security check using fresh unauthenticated client
            async with AsyncClient(transport=transport, base_url="http://test") as uac:
                assert (await uac.get(done_vid["result_url"])).status_code == 401
                assert (await uac.get(done_vid["result_url"], headers=_auth_headers("azka_u2"))).status_code == 403
                assert (await uac.get(done_vid["result_url"], headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_2_pabrik_batch_partial_failure_retry_and_zip():
    """
    Pabrik Batch:
    - 1 foto + 3 prompt (mode i2v, durasi 8s)
    - Prompt #2 fails with status='gagal', quota refunded
    - Retry task #2 only -> all 3 complete -> ZIP download contains 3 videos
    """
    fail_second = True
    submitted_prompts = []

    async def mock_create_video(self, prompt, mode=None, ratio="9:16", duration=5, references=None, api_key=""):
        submitted_prompts.append((prompt, mode, duration))
        if "GAGAL_UJI" in prompt and fail_second:
            raise AzkaAPIError("Prompt ditolak filter keamanan", status_code=400)
        return {"ok": True, "id": f"azka_b_{len(submitted_prompts)}", "status": "proses"}

    async def mock_get_task(self, task_id, api_key):
        return {
            "ok": True,
            "id": task_id,
            "status": "selesai",
            "durasi_detik": 22.0,
            "hasil_url": f"https://azka.video/api/v1/media/{task_id}?exp=999&sig=ok",
        }

    async def mock_download(self, file_url, dest_path, api_key=None):
        with open(dest_path, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42" + b"B" * 64)
        return 72, "video/mp4"

    with patch("server.client.AzkaClient.create_video", new=mock_create_video), \
         patch("server.client.AzkaClient.get_task", new=mock_get_task), \
         patch("server.client.AzkaClient.download_file", new=mock_download):

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            headers = _auth_headers("azka_u1")
            res = await ac.post(
                "/api/batches",
                headers=headers,
                data={
                    "prompts[]": [
                        "Model tersenyum ramah ke kamera",
                        "Adegan GAGAL_UJI sementara",
                        "Close up produk dengan cahaya lembut",
                    ],
                    "rasio": "9:16",
                    "durasi": "8",
                    "mode": "i2v",
                    "nama": "Batch Azka Uji",
                },
                files=[("foto", ("model.jpg", VALID_JPEG_BYTES, "image/jpeg"))],
            )
            assert res.status_code == 200, res.text
            batch_id = res.json()["id"]

            mid_batch = await _wait_for_batch_done(ac, batch_id, headers)
            assert mid_batch["status"] == "sebagian_gagal"
            assert mid_batch["selesai_count"] == 2
            assert mid_batch["gagal_count"] == 1

            # Retry ONLY failed task
            fail_second = False
            failed_task = next(t for t in mid_batch["tasks"] if t["status"] == "gagal")
            submitted_prompts.clear()
            r_retry = await ac.post(f"/api/batch-tasks/{failed_task['id']}/retry", headers=headers)
            assert r_retry.status_code == 200

            final_batch = await _wait_for_batch_done(ac, batch_id, headers)
            assert final_batch["status"] == "selesai"
            assert final_batch["selesai_count"] == 3
            assert len(submitted_prompts) == 1
            assert submitted_prompts[0][1] == "i2v"
            assert submitted_prompts[0][2] == 8

            zip_res = await ac.get(f"/api/batches/{batch_id}/zip", headers=headers)
            assert zip_res.status_code == 200
            with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
                assert len(zf.namelist()) == 3


@pytest.mark.asyncio
async def test_3_single_flight_429_recovery_and_restart():
    """
    - Verify 1 key = 1 active process at a time (never >1 concurrent on azka.video)
    - Verify 429 retry recovers cleanly
    - Verify startup recovery resumes polling via GET /api/v1/tasks/{id} without double-submitting
    """
    in_flight_now = 0
    max_concurrent = 0
    submit_count = 0
    allow_finish = asyncio.Event()

    async def mock_create_video(self, prompt, mode=None, ratio="9:16", duration=5, references=None, api_key=""):
        nonlocal in_flight_now, max_concurrent, submit_count
        submit_count += 1
        if submit_count == 1:
            # First attempt hits 429 (Web Studio busy) then succeeds on retry
            raise AzkaAPIError("Masih ada proses berjalan (429)", status_code=429)
        in_flight_now += 1
        max_concurrent = max(max_concurrent, in_flight_now)
        return {"ok": True, "id": f"azka_sf_{submit_count}", "status": "proses"}

    async def mock_get_task(self, task_id, api_key):
        nonlocal in_flight_now
        if not allow_finish.is_set():
            return {"ok": True, "id": task_id, "status": "proses"}
        in_flight_now = max(0, in_flight_now - 1)
        return {
            "ok": True,
            "id": task_id,
            "status": "selesai",
            "durasi_detik": 15.0,
            "hasil_url": f"https://azka.video/api/v1/media/{task_id}?exp=999&sig=ok",
        }

    async def mock_download(self, file_url, dest_path, api_key=None):
        with open(dest_path, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42" + b"S" * 64)
        return 72, "video/mp4"

    with patch("server.client.AzkaClient.create_video", new=mock_create_video), \
         patch("server.client.AzkaClient.get_task", new=mock_get_task), \
         patch("server.client.AzkaClient.download_file", new=mock_download):

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            headers = _auth_headers("azka_u1")
            res = await ac.post(
                "/api/batches",
                headers=headers,
                data={
                    "prompts[]": ["Prompt Satu T2V", "Prompt Dua T2V"],
                    "rasio": "9:16",
                    "durasi": "5",
                    "mode": "t2v",
                },
            )
            assert res.status_code == 200, res.text
            batch_id = res.json()["id"]

            # Wait briefly for 429 retry + first submit to reach polling state
            await asyncio.sleep(0.2)

            # Simulate restart
            await stop_all_workers()
            app_state.tasks.clear()
            app_state.division_queues.clear()
            app_state.user_in_flight.clear()
            app_state.circuit_breakers.clear()

            allow_finish.set()
            await recover_unfinished_tasks_on_startup()

            final_batch = await _wait_for_batch_done(ac, batch_id, headers)
            assert final_batch["status"] == "selesai"
            assert final_batch["selesai_count"] == 2
            assert max_concurrent == 1
            # 1 initial 429 + 2 actual successful submits = 3 calls total (no double submit on restart)
            assert submit_count == 3


@pytest.mark.asyncio
async def test_4_admin_status_and_normalize():
    """Verify GET /api/v1/status normalization and /api/admin/accounts/{id}/test."""
    norm = normalize_azka_status({
        "ok": True,
        "paket_aktif": True,
        "sibuk": False,
        "sukses_hari_ini": 14,
        "gagal_hari_ini": 1,
    })
    assert norm["package_active"] is True
    assert norm["busy"] is False
    assert norm["state_label"] == "siap"
    assert norm["success_today"] == 14
    assert norm["failed_today"] == 1

    async def mock_get_status(self, api_key):
        return {
            "ok": True,
            "package_active": True,
            "busy": True,
            "state_label": "sibuk",
            "success_today": 9,
            "failed_today": 2,
            "raw": {},
        }

    with patch("server.client.AzkaClient.get_status", new=mock_get_status):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            admin_headers = _auth_headers("azka_admin")
            r_test = await ac.post("/api/admin/accounts/acc_azka_test/test", headers=admin_headers)
            assert r_test.status_code == 200
            body = r_test.json()
            assert body["valid"] is True
            assert body["is_busy"] is True
            assert body["success_today"] == 9
            assert body["failed_today"] == 2


@pytest.mark.asyncio
async def test_5_package_expired_402_and_size_limit():
    """Verify 402 marks Azka account expired and >3.5 MB image upload is rejected."""
    async def mock_create_image(self, prompt, ratio="1:1", references=None, api_key=""):
        raise AzkaAPIError("Paket / masa aktif kunci azka.video habis.", status_code=402)

    with patch("server.client.AzkaClient.create_image", new=mock_create_image):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            headers = _auth_headers("azka_u1")

            # Oversized upload (> 3.5 MB) rejected
            oversized = VALID_JPEG_BYTES + (b"\x00" * (4 * 1024 * 1024))
            r_big = await ac.post("/api/upload", headers=headers, files={"file": ("big.jpg", oversized, "image/jpeg")})
            assert r_big.status_code == 400

            # 402 marks account expired
            r_img = await ac.post(
                "/api/users/azka_u1/generate",
                headers=headers,
                json={
                    "model_key": "azka_image",
                    "media_type": "image",
                    "options": {"aspect": "1:1"},
                    "entries": [{"prompt": "Kopi susu di meja kayu", "count": 1}],
                },
            )
            assert r_img.status_code == 200
            tid = r_img.json()["tasks"][0]["task_id"]
            done = await _wait_for_task_done(ac, tid, headers)
            assert done["status"] == "failed"
            assert "habis" in (done["error"] or "").lower()

            async with AsyncSessionLocal() as session:
                acc = await session.get(ProviderAccount, "acc_azka_test")
                assert acc.status == "expired"
                assert acc.package_active is False



@pytest.mark.asyncio
async def test_6_video_expired_key_402():
    """Verify 402 marks account expired and >3.5MB upload is rejected."""
    async def mock_create_video_402(self, prompt, mode=None, ratio="9:16", duration=5, references=None, api_key=""):
        raise AzkaAPIError("Buat video gagal: Paket / masa aktif kunci azka.video habis.", status_code=402)

    with patch("server.client.AzkaClient.create_video", new=mock_create_video_402):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            headers = _auth_headers("azka_u1")

            # > 3.5 MB upload rejected cleanly
            oversized = b"\xff\xd8\xff\xe0" + (b"\x00" * (4 * 1024 * 1024))
            r_big = await ac.post("/api/upload", headers=headers, files={"file": ("big.jpg", oversized, "image/jpeg")})
            assert r_big.status_code == 400

            r_vid = await ac.post(
                "/api/users/azka_u1/generate",
                headers=headers,
                json={
                    "model_key": "azka_video",
                    "media_type": "video",
                    "options": {"aspect": "9:16", "duration": 5, "mode": "t2v"},
                    "entries": [{"prompt": "Video uji paket habis", "count": 1}],
                },
            )
            assert r_vid.status_code == 200
            tid = r_vid.json()["tasks"][0]["task_id"]
            done = await _wait_for_task_done(ac, tid, headers)
            assert done["status"] == "failed"
            assert "habis" in (done.get("error") or "").lower()

            async with AsyncSessionLocal() as session:
                acc = await session.get(ProviderAccount, "acc_azka_test")
                assert acc.status == "expired"
                assert acc.package_active is False

