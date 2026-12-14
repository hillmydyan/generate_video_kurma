import asyncio
import json
import time
import logging
from datetime import timedelta
from typing import Dict, Any, Optional, List
import httpx
from sqlalchemy import select, update

from server.config import get_setting, DATA_DIR
from server.db import AsyncSessionLocal, ProviderAccount, Task, PromptBehavior
from server.db_writer import db_writer
from server.crypto import decrypt_api_key
from server.client import AzkaClient, AzkaAPIError
from server.state import app_state
from server.quota import refund_quota
from server.credits import commit_task_credit, refund_task_credit
from server.media_security import encode_image_to_data_uri
from config.clock import now

logger = logging.getLogger("azka.worker")


def is_transient_error(exc: Exception) -> bool:
    """
    Classify whether an error is temporary (timeout, 429, 5xx) or permanent (400, 401, 402, 403, 404, 422).
    """
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, AzkaAPIError):
        if exc.status_code in (408, 429, 500, 502, 503, 504):
            return True
        if exc.status_code in (400, 401, 402, 403, 404, 422):
            return False
    msg = str(exc).lower()
    if any(k in msg for k in ("timeout", "timed out", "429", "502", "503", "504", "connection", "sementara")):
        return True
    return False


def humanize_provider_error(raw_err: str, status_code: int = 400) -> str:
    """Convert raw azka.video error into friendly Indonesian message for end users."""
    lower = (raw_err or "").lower()
    if status_code == 401 or "kunci api" in lower and "salah" in lower:
        return "API Key azka.video salah atau tidak valid. Silakan periksa di menu Admin > Akun."
    if status_code == 402 or "paket" in lower and "habis" in lower:
        return "Paket atau masa aktif API Key azka.video sudah habis. Silakan perpanjang paket terlebih dahulu."
    if status_code == 403 or "akses ditolak" in lower:
        return "Akses ditolak oleh azka.video (kunci dinonaktifkan atau jenis kunci tidak sesuai)."
    if status_code == 429 or "429" in lower or "proses berjalan" in lower:
        return "Kunci API azka.video sedang sibuk dipakai proses lain (Web Studio / antrean). Silakan coba lagi sebentar lagi."
    if "422" in lower or "policy" in lower or "unsafe" in lower or "safety" in lower or "ditolak" in lower or "blocked" in lower:
        return "Prompt atau foto ditolak oleh filter keamanan AI. Silakan ubah deskripsi prompt dan coba lagi."
    if status_code in (500, 502, 503, 504) or "maintenance" in lower:
        return "Server azka.video sedang mengalami gangguan sementara. Silakan klik Coba lagi."
    if "timeout" in lower or "batas waktu" in lower or "melebihi batas" in lower:
        return "Waktu pemrosesan melebihi batas maksimal (10 menit). Silakan klik Coba lagi."
    cleaned = (
        (raw_err or "")
        .replace("Buat video gagal:", "")
        .replace("Buat gambar gagal:", "")
        .replace("Cek status tugas gagal:", "")
        .strip()
    )
    return cleaned or "Gagal memproses permintaan di server azka.video. Silakan coba lagi."


def _ext_from_content_type(content_type: str, media_type: str) -> str:
    ct = (content_type or "").lower()
    if media_type == "video":
        return ".mp4"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    if "webp" in ct:
        return ".webp"
    return ".png"


class DivisionWorker:
    def __init__(self, division_id: str):
        self.division_id = division_id
        self.client = AzkaClient()
        self.running = False
        self._task: Optional[asyncio.Task] = None
        self.inflight_per_account: Dict[str, int] = {}
        self.active_polls: Dict[str, asyncio.Task] = {}

    def start(self):
        if not self.running:
            self.running = True
            self._task = asyncio.create_task(self._run_loop())
            logger.info(f"Azka worker for division {self.division_id} started")

    async def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
        for p in list(self.active_polls.values()):
            p.cancel()
        self.active_polls.clear()

    def cancel_active_task(self, task_id: str):
        poll_task = self.active_polls.pop(task_id, None)
        if poll_task and not poll_task.done():
            poll_task.cancel()

    async def get_available_account(self) -> Optional[Dict[str, Any]]:
        """
        Get primary account if healthy & free (strictly 1 inflight per key per azka.video rules),
        else secondary if available.
        """
        max_per_key = min(1, int(get_setting("MAX_INFLIGHT_PER_ACCOUNT", 1)))
        if not AsyncSessionLocal:
            return None

        async with AsyncSessionLocal() as session:
            stmt = (
                select(ProviderAccount)
                .where(ProviderAccount.division_id == self.division_id)
                .order_by(ProviderAccount.slot.asc())
            )
            res = await session.execute(stmt)
            accounts = res.scalars().all()

        if not accounts:
            return None

        current_time = now()
        for acc in accounts:
            if acc.status in ("disabled", "expired"):
                continue

            breaker_until = app_state.circuit_breakers.get(acc.id)
            if breaker_until and current_time < breaker_until:
                continue

            active_count = self.inflight_per_account.get(acc.id, 0)
            if active_count < max_per_key:
                return {
                    "id": acc.id,
                    "slot": acc.slot,
                    "label": acc.label,
                    "api_key": decrypt_api_key(acc.api_key_enc),
                    "status": acc.status,
                }

        return None

    def trigger_circuit_breaker(self, account_id: str):
        """Short backoff on 429 (6s up to ACCOUNT_BREAKER_MAX_SEC=30s) because azka.video shares 1 slot with Web Studio."""
        max_sec = int(get_setting("ACCOUNT_BREAKER_MAX_SEC", 30))
        consec = app_state.breaker_consecutive_429.get(account_id, 0) + 1
        app_state.breaker_consecutive_429[account_id] = consec
        backoff_sec = min(6 * consec, max_sec)
        until = now() + timedelta(seconds=backoff_sec)
        app_state.circuit_breakers[account_id] = until
        logger.warning(f"Account {account_id} got 429 (busy/rate limit). Cooldown {backoff_sec}s until {until}")

    async def _mark_account_status(self, account_id: str, new_status: str, package_active: Optional[bool] = None):
        if not AsyncSessionLocal or not account_id or account_id == "default":
            return
        try:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    vals: Dict[str, Any] = {"status": new_status}
                    if package_active is not None:
                        vals["package_active"] = package_active
                    await session.execute(
                        update(ProviderAccount)
                        .where(ProviderAccount.id == account_id)
                        .values(**vals)
                    )
        except Exception as ex:
            logger.warning(f"Failed updating account {account_id} status to {new_status}: {ex}")

    async def _run_loop(self):
        while self.running:
            try:
                account = await self.get_available_account()
                if not account:
                    await asyncio.sleep(0.3)
                    continue

                task_id = await self._dequeue_next_task()
                if not task_id:
                    await asyncio.sleep(0.25)
                    continue

                account_id = account["id"]
                api_key = account["api_key"]
                self.inflight_per_account[account_id] = self.inflight_per_account.get(account_id, 0) + 1

                bg = asyncio.create_task(self._process_task(task_id, account_id, api_key, resume_only=False))
                self.active_polls[task_id] = bg

                submit_gap = get_setting("SUBMIT_GAP_SEC", 2)
                if submit_gap > 0:
                    await asyncio.sleep(submit_gap)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in worker loop ({self.division_id}): {e}", exc_info=True)
                await asyncio.sleep(1.0)

    async def _dequeue_next_task(self) -> Optional[str]:
        """Fair round-robin scheduling across users in this division."""
        async with app_state.lock:
            q = app_state.division_queues.get(self.division_id, [])
            if not q:
                return None

            valid_q: List[str] = []
            for tid in q:
                t = app_state.tasks.get(tid)
                if t and t.get("status") in ("cancelled", "dibatalkan"):
                    continue
                valid_q.append(tid)
            app_state.division_queues[self.division_id] = valid_q
            if not valid_q:
                return None

            user_tasks: Dict[str, List[str]] = {}
            user_order: List[str] = []
            for tid in valid_q:
                t = app_state.tasks.get(tid)
                uid = t["user_id"] if t else "unknown"
                if uid not in user_tasks:
                    user_tasks[uid] = []
                    user_order.append(uid)
                user_tasks[uid].append(tid)

            if not user_order:
                return None

            last_user = app_state.last_user_per_division.get(self.division_id)
            if len(user_order) == 1:
                chosen_user = user_order[0]
            else:
                if last_user in user_order:
                    idx = user_order.index(last_user)
                    rotated = user_order[idx + 1:] + user_order[:idx + 1]
                else:
                    rotated = user_order
                min_inflight = min(app_state.user_in_flight.get(u, 0) for u in rotated)
                candidates = [u for u in rotated if app_state.user_in_flight.get(u, 0) == min_inflight]
                chosen_user = candidates[0] if candidates else rotated[0]

            chosen_task_id = user_tasks[chosen_user][0]
            valid_q.remove(chosen_task_id)
            app_state.last_user_per_division[self.division_id] = chosen_user
            app_state.user_in_flight[chosen_user] = app_state.user_in_flight.get(chosen_user, 0) + 1
            return chosen_task_id

    async def _load_task_dict(self, task_id: str) -> Optional[Dict[str, Any]]:
        t = app_state.tasks.get(task_id)
        if t:
            return t
        if AsyncSessionLocal:
            try:
                async with AsyncSessionLocal() as session:
                    task_obj = await session.get(Task, task_id)
                    if task_obj:
                        refs = []
                        if task_obj.references_json:
                            try:
                                refs = json.loads(task_obj.references_json)
                            except Exception:
                                refs = []
                        if not refs and task_obj.image_path:
                            refs = [task_obj.image_path]
                        t = {
                            "task_id": task_obj.task_id,
                            "user_id": task_obj.user_id,
                            "division_id": task_obj.division_id,
                            "batch_id": task_obj.batch_id,
                            "urutan": task_obj.urutan,
                            "status": task_obj.status,
                            "prompt": task_obj.prompt,
                            "image_path": task_obj.image_path,
                            "references": refs,
                            "azka_mode": task_obj.azka_mode,
                            "model_key": task_obj.model_key,
                            "media_type": task_obj.media_type,
                            "options": json.loads(task_obj.options_json) if task_obj.options_json else {},
                            "credit_cost": task_obj.credit_cost,
                            "kr_biaya": task_obj.kr_biaya or task_obj.credit_cost,
                            "provider_job_id": task_obj.provider_job_id,
                            "provider_pct": task_obj.provider_pct,
                            "est_seconds": task_obj.est_seconds,
                            "task_retries": task_obj.task_retries or 0,
                        }
                        app_state.tasks[task_id] = t
                        return t
            except Exception as ex:
                logger.warning(f"Could not load task {task_id} from DB: {ex}")
        return None

    def _prepare_references(self, t: Dict[str, Any], max_refs: int) -> List[str]:
        raw_refs: List[str] = []
        if t.get("references"):
            raw_refs = list(t["references"])
        elif t.get("image_path"):
            raw_refs = [t["image_path"]]

        encoded: List[str] = []
        for ref in raw_refs[:max_refs]:
            if not ref:
                continue
            ref_str = str(ref).strip()
            if ref_str.startswith(("https://", "http://", "data:image/")):
                encoded.append(ref_str)
            else:
                rel = ref_str.lstrip("/")
                local_img = DATA_DIR / rel
                if not local_img.exists():
                    raise AzkaAPIError("Foto referensi tidak ditemukan di server.", status_code=400)
                try:
                    encoded.append(encode_image_to_data_uri(local_img))
                except ValueError as ve:
                    raise AzkaAPIError(str(ve), status_code=400)
        return encoded

    async def _process_task(
        self,
        task_id: str,
        account_id: str,
        api_key: str,
        resume_only: bool = False,
    ):
        t = await self._load_task_dict(task_id)
        if not t:
            self._release_account(account_id)
            self.active_polls.pop(task_id, None)
            return

        if t.get("status") in ("cancelled", "dibatalkan"):
            self._release_account(account_id)
            self.active_polls.pop(task_id, None)
            async with app_state.lock:
                uid = t["user_id"]
                app_state.user_in_flight[uid] = max(0, app_state.user_in_flight.get(uid, 1) - 1)
            return

        user_id = t["user_id"]
        model_key = t["model_key"]
        media_type = t.get("media_type", "video")
        est_seconds = max(15, int(t.get("est_seconds") or (20 if media_type == "image" else 45)))
        start_time = time.time()
        timeout_sec = get_setting("TASK_TIMEOUT_SEC", 600)
        max_network_retries = 3
        max_429_retries = 10
        backoff_base = get_setting("RETRY_BACKOFF_BASE_SEC", 1.5)

        try:
            azka_job_id = t.get("provider_job_id")

            # STEP 1: Submit to azka.video if not resuming an already-submitted task
            if not (resume_only and azka_job_id):
                await app_state.update_task_status(
                    task_id,
                    "generating",
                    account_id=account_id,
                    started_at=now().isoformat(),
                    provider_pct=max(5, t.get("provider_pct", 5)),
                )

                opts = t.get("options", {})
                prompt_text = t["prompt"].strip()

                if media_type == "image":
                    ratio = opts.get("aspect") or "1:1"
                    if ratio not in ("1:1", "4:5", "9:16", "16:9"):
                        ratio = "1:1"
                    refs = self._prepare_references(t, max_refs=5)
                else:
                    ratio = opts.get("aspect") or "9:16"
                    if ratio not in ("9:16", "16:9", "1:1"):
                        ratio = "9:16"
                    duration = int(opts.get("duration") or 5)
                    if duration not in (5, 8, 10, 15):
                        duration = 5
                    refs = self._prepare_references(t, max_refs=7)
                    requested_mode = (t.get("azka_mode") or opts.get("mode") or "auto").lower()
                    if requested_mode not in ("auto", "t2v", "i2v", "r2v"):
                        requested_mode = "auto"

                    if requested_mode == "auto":
                        if len(refs) == 0:
                            resolved_mode = "t2v"
                        elif len(refs) == 1:
                            resolved_mode = "i2v"
                        else:
                            resolved_mode = "r2v"
                    else:
                        resolved_mode = requested_mode

                    if resolved_mode == "t2v":
                        refs = []
                    elif resolved_mode == "i2v":
                        if not refs:
                            raise AzkaAPIError("Mode i2v membutuhkan 1 foto acuan.", status_code=400)
                        refs = refs[:1]
                    elif resolved_mode == "r2v":
                        if not refs:
                            raise AzkaAPIError("Mode r2v membutuhkan 1 hingga 7 foto acuan.", status_code=400)
                        refs = refs[:7]

                attempt = 0
                busy_429_count = 0
                resp = None
                while True:
                    attempt += 1
                    try:
                        await app_state.update_task_status(
                            task_id,
                            "generating",
                            task_retries=attempt - 1,
                            percobaan=attempt,
                        )
                        if media_type == "image":
                            resp = await self.client.create_image(
                                prompt=prompt_text,
                                ratio=ratio,
                                references=refs or None,
                                api_key=api_key,
                            )
                        else:
                            resp = await self.client.create_video(
                                prompt=prompt_text,
                                mode=resolved_mode,
                                ratio=ratio,
                                duration=duration,
                                references=refs or None,
                                api_key=api_key,
                            )
                        app_state.breaker_consecutive_429[account_id] = 0
                        app_state.circuit_breakers.pop(account_id, None)
                        break
                    except AzkaAPIError as sub_err:
                        if sub_err.status_code in (401, 402):
                            await self._mark_account_status(account_id, "expired", package_active=False)
                            raise sub_err
                        if sub_err.status_code == 403:
                            await self._mark_account_status(account_id, "disabled")
                            raise sub_err
                        if sub_err.status_code == 429:
                            self.trigger_circuit_breaker(account_id)
                            busy_429_count += 1
                            if busy_429_count <= max_429_retries:
                                wait_s = min(6 + busy_429_count * 2, 15)
                                logger.warning(
                                    f"Azka 429 on task {task_id} ({busy_429_count}/{max_429_retries}), waiting {wait_s}s..."
                                )
                                await asyncio.sleep(wait_s)
                                continue
                            raise sub_err
                        if is_transient_error(sub_err) and attempt <= max_network_retries:
                            wait_s = backoff_base * (2 ** (attempt - 1))
                            await asyncio.sleep(wait_s)
                            continue
                        raise sub_err
                    except Exception as sub_err:
                        if is_transient_error(sub_err) and attempt <= max_network_retries:
                            wait_s = backoff_base * (2 ** (attempt - 1))
                            await asyncio.sleep(wait_s)
                            continue
                        raise sub_err

                azka_job_id = resp.get("id")
                if not azka_job_id:
                    raise AzkaAPIError("Respons server azka.video tidak menyertakan ID proses.", status_code=500)

                await app_state.update_task_status(
                    task_id,
                    "generating",
                    provider_job_id=azka_job_id,
                    provider_pct=12,
                )
            else:
                logger.info(f"Resuming polling for Azka task {task_id} (provider_job_id={azka_job_id})")

            # STEP 2: Poll GET /api/v1/tasks/{id} every 4-5s until status == "selesai" or "gagal"
            poll_interval = float(get_setting("POLL_INTERVAL_SEC", 5))
            completed_data = None
            poll_failures = 0

            while True:
                if time.time() - start_time > timeout_sec:
                    raise AzkaAPIError(
                        f"Waktu pemrosesan melebihi batas maksimal ({int(timeout_sec // 60)} menit).",
                        status_code=408,
                    )

                await asyncio.sleep(poll_interval)

                cur_task = app_state.tasks.get(task_id)
                if cur_task and cur_task.get("status") in ("cancelled", "dibatalkan"):
                    return

                try:
                    task_info = await self.client.get_task(azka_job_id, api_key)
                    poll_failures = 0
                except Exception as poll_err:
                    if is_transient_error(poll_err) and poll_failures < max_network_retries:
                        poll_failures += 1
                        wait_s = backoff_base * (2 ** (poll_failures - 1))
                        logger.warning(
                            f"Transient poll error on task {task_id} ({poll_failures}/{max_network_retries}): {poll_err}"
                        )
                        await asyncio.sleep(wait_s)
                        continue
                    raise poll_err

                azka_status = str(task_info.get("status") or "").strip().lower()
                if azka_status == "selesai":
                    completed_data = task_info
                    break
                elif azka_status == "gagal":
                    err_msg = task_info.get("pesan_error") or "Pembuatan gagal di server azka.video."
                    raise AzkaAPIError(err_msg, status_code=422)
                else:
                    elapsed = time.time() - start_time
                    pct = min(92, max(12, int((elapsed / est_seconds) * 80) + 12))
                    await app_state.update_task_status(task_id, "generating", provider_pct=pct)

            # STEP 3: Download hasil_url to local storage immediately (24h retention on Azka)
            await app_state.update_task_status(task_id, "downloading", provider_pct=98)
            download_url = completed_data.get("hasil_url") or ""
            if not download_url:
                raise AzkaAPIError("Hasil selesai dari azka.video tidak menyertakan hasil_url.", status_code=500)

            user_media_dir = DATA_DIR / (f"videos/{user_id}" if media_type == "video" else f"images/{user_id}")
            user_media_dir.mkdir(parents=True, exist_ok=True)
            temp_ext = ".mp4" if media_type == "video" else ".png"
            dest_filename = f"{task_id}{temp_ext}"
            dest_path = user_media_dir / dest_filename

            dl_attempt = 0
            content_type = ""
            while True:
                dl_attempt += 1
                try:
                    _, content_type = await self.client.download_file(download_url, str(dest_path), api_key=api_key)
                    break
                except Exception as dl_err:
                    if dl_attempt <= max_network_retries:
                        await asyncio.sleep(backoff_base * dl_attempt)
                        continue
                    raise dl_err

            # Rename image extension if server returned jpeg or webp
            if media_type == "image":
                real_ext = _ext_from_content_type(content_type, media_type)
                if real_ext != temp_ext:
                    final_filename = f"{task_id}{real_ext}"
                    final_path = user_media_dir / final_filename
                    dest_path.rename(final_path)
                    dest_filename = final_filename

            gen_sec = float(completed_data.get("durasi_detik") or round(time.time() - start_time, 1))
            result_url = f"/{'videos' if media_type == 'video' else 'images'}/{user_id}/{dest_filename}"

            await app_state.update_task_status(
                task_id,
                "completed",
                result_url=result_url,
                credit_used=t.get("kr_biaya") or t.get("credit_cost", 0),
                provider_pct=100,
                finished_at=now().isoformat(),
                gen_sec=gen_sec,
            )
            await commit_task_credit(task_id)

            try:
                if AsyncSessionLocal:
                    async def _record_behavior(session):
                        pb = PromptBehavior(
                            user_id=user_id,
                            division_id=self.division_id,
                            model_key=model_key,
                            prompt_len=len(t["prompt"]),
                            has_image=bool(t.get("image_path") or t.get("references")),
                            result="completed",
                            gen_sec=gen_sec,
                            account_id=account_id,
                            created_at=now(),
                        )
                        session.add(pb)
                    db_writer.enqueue(_record_behavior)
            except Exception as ex:
                logger.warning(f"Failed to enqueue behavior log for {task_id}: {ex}")

        except asyncio.CancelledError:
            logger.info(f"Task {task_id} execution cancelled")
        except AzkaAPIError as e:
            logger.error(f"Task {task_id} Azka API error: {e}")
            friendly = humanize_provider_error(str(e), e.status_code)
            await self._handle_task_failure(task_id, friendly)
        except Exception as e:
            logger.error(f"Task {task_id} execution error: {e}", exc_info=True)
            friendly = humanize_provider_error(str(e), 500)
            await self._handle_task_failure(task_id, friendly)
        finally:
            self._release_account(account_id)
            self.active_polls.pop(task_id, None)
            async with app_state.lock:
                app_state.user_in_flight[user_id] = max(0, app_state.user_in_flight.get(user_id, 1) - 1)

    async def _handle_task_failure(self, task_id: str, error_message: str):
        cur = app_state.tasks.get(task_id)
        if cur and cur.get("status") in ("cancelled", "dibatalkan"):
            return
        await app_state.update_task_status(
            task_id,
            "failed",
            error=error_message,
            finished_at=now().isoformat(),
        )
        await refund_task_credit(task_id, alasan=f"Gagal render: {error_message}")
        await refund_quota(task_id)

    def _release_account(self, account_id: str):
        self.inflight_per_account[account_id] = max(0, self.inflight_per_account.get(account_id, 1) - 1)


division_workers: Dict[str, DivisionWorker] = {}


def get_or_create_worker(division_id: str) -> DivisionWorker:
    if division_id not in division_workers:
        worker = DivisionWorker(division_id)
        worker.start()
        division_workers[division_id] = worker
    return division_workers[division_id]


async def stop_all_workers():
    for w in list(division_workers.values()):
        await w.stop()
    division_workers.clear()


async def recover_unfinished_tasks_on_startup():
    """
    On backend startup/restart:
    1. Tasks in 'generating'/'downloading'/'memproses' WITH provider_job_id -> resume polling directly
    2. Tasks in 'queued'/'antre' (or 'generating' without provider_job_id) -> re-enqueue to division queue
    """
    if not AsyncSessionLocal:
        return

    async with AsyncSessionLocal() as session:
        stmt = (
            select(Task)
            .where(Task.status.in_(["queued", "antre", "generating", "downloading", "memproses"]))
            .order_by(Task.created_at.asc(), Task.urutan.asc())
        )
        unfinished = (await session.execute(stmt)).scalars().all()

    if not unfinished:
        return

    logger.info(f"Recovering {len(unfinished)} unfinished Azka tasks from database...")

    for t_obj in unfinished:
        refs = []
        if t_obj.references_json:
            try:
                refs = json.loads(t_obj.references_json)
            except Exception:
                refs = []
        if not refs and t_obj.image_path:
            refs = [t_obj.image_path]

        t_dict = {
            "task_id": t_obj.task_id,
            "user_id": t_obj.user_id,
            "division_id": t_obj.division_id,
            "batch_id": t_obj.batch_id,
            "urutan": t_obj.urutan,
            "status": t_obj.status,
            "prompt": t_obj.prompt,
            "image_path": t_obj.image_path,
            "references": refs,
            "azka_mode": t_obj.azka_mode,
            "model_key": t_obj.model_key,
            "media_type": t_obj.media_type,
            "options": json.loads(t_obj.options_json) if t_obj.options_json else {},
            "credit_cost": t_obj.credit_cost,
            "kr_biaya": t_obj.kr_biaya or t_obj.credit_cost,
            "provider_job_id": t_obj.provider_job_id,
            "provider_pct": t_obj.provider_pct,
            "est_seconds": t_obj.est_seconds,
            "task_retries": t_obj.task_retries or 0,
        }
        app_state.tasks[t_obj.task_id] = t_dict
        worker = get_or_create_worker(t_obj.division_id)

        if t_obj.status in ("generating", "downloading", "memproses") and t_obj.provider_job_id:
            account = await worker.get_available_account()
            account_id = account["id"] if account else (t_obj.account_id or "default")
            api_key = account["api_key"] if account else ""
            if not api_key and t_obj.account_id:
                async with AsyncSessionLocal() as s2:
                    acc_row = await s2.get(ProviderAccount, t_obj.account_id)
                    if acc_row:
                        api_key = decrypt_api_key(acc_row.api_key_enc)
            worker.inflight_per_account[account_id] = worker.inflight_per_account.get(account_id, 0) + 1
            app_state.user_in_flight[t_obj.user_id] = app_state.user_in_flight.get(t_obj.user_id, 0) + 1
            bg = asyncio.create_task(
                worker._process_task(t_obj.task_id, account_id, api_key, resume_only=True)
            )
            worker.active_polls[t_obj.task_id] = bg
        else:
            if t_obj.status != "queued":
                await app_state.update_task_status(t_obj.task_id, "queued")
            async with app_state.lock:
                q = app_state.division_queues.setdefault(t_obj.division_id, [])
                if t_obj.task_id not in q:
                    q.append(t_obj.task_id)
