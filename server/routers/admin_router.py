import json
import logging
from datetime import timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func, update, and_

from server.db import AsyncSessionLocal, User, Division, ProviderAccount, Task
from server.auth import (
    hash_password, get_current_reset_code, rotate_reset_code
)
from server.crypto import encrypt_api_key, decrypt_api_key, mask_api_key
from server.dependencies import get_current_user, require_admin, require_super_admin
from server.state import app_state
from server.client import AzkaClient, AzkaAPIError
from config.clock import now

logger = logging.getLogger("azka.admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/overview")
async def get_overview(admin: dict = Depends(require_admin)):
    async with AsyncSessionLocal() as session:
        accounts = (await session.execute(select(ProviderAccount))).scalars().all()
        total_accounts = len(accounts)
        active_accounts = sum(1 for a in accounts if a.status == "active" and a.package_active)
        total_success_today = sum(a.success_today or 0 for a in accounts)
        total_failed_today = sum(a.failed_today or 0 for a in accounts)

        div_count = (await session.execute(select(func.count(Division.id)))).scalar() or 0
        user_count = (await session.execute(select(func.count(User.id)))).scalar() or 0

        inflight = (await session.execute(
            select(func.count(Task.task_id)).where(Task.status.in_(["queued", "generating", "downloading"]))
        )).scalar() or 0

        since_24h = now() - timedelta(hours=24)
        health_list = []
        for m in app_state.models:
            if not m.get("enabled", True):
                continue
            key = m["key"]
            est = app_state.get_effective_est_seconds(key)
            succ_24 = (await session.execute(
                select(func.count(Task.task_id)).where(
                    and_(Task.model_key == key, Task.status == "completed", Task.created_at >= since_24h)
                )
            )).scalar() or 0
            fail_24 = (await session.execute(
                select(func.count(Task.task_id)).where(
                    and_(Task.model_key == key, Task.status == "failed", Task.created_at >= since_24h)
                )
            )).scalar() or 0
            total_24 = succ_24 + fail_24
            rate = round((succ_24 / total_24) * 100, 1) if total_24 > 0 else 100.0
            health_list.append({
                "model_key": key,
                "label": m["label"],
                "type": m["type"],
                "median_sec": est,
                "success_rate": rate,
                "outputs_24h": succ_24,
                "status": "healthy" if rate >= 70 else "degraded",
            })

        return {
            "total_credits": 0,
            "active_accounts": active_accounts,
            "total_accounts": total_accounts,
            "success_today": total_success_today,
            "failed_today": total_failed_today,
            "divisions_count": div_count,
            "users_count": user_count,
            "concurrency": inflight,
            "health_metric": health_list,
        }


@router.get("/credits")
async def get_credits(refresh: int = Query(0), user: dict = Depends(get_current_user)):
    """
    Fetch cached or live azka.video account status via GET /api/v1/status.
    Kept at /api/admin/credits for seamless frontend compatibility.
    """
    client = AzkaClient()
    results = []
    updated_any = False
    current_time = now()

    async with AsyncSessionLocal() as session:
        accounts = (await session.execute(select(ProviderAccount))).scalars().all()
        for acc in accounts:
            is_stale = (
                acc.credits_checked_at is None
                or (current_time - acc.credits_checked_at).total_seconds() > 20
            )
            if (refresh == 1 or is_stale) and acc.status != "disabled":
                try:
                    decrypted_key = decrypt_api_key(acc.api_key_enc)
                    info = await client.get_status(decrypted_key)
                    acc.package_active = bool(info.get("package_active", True))
                    acc.is_busy = bool(info.get("busy", False))
                    acc.success_today = int(info.get("success_today", 0))
                    acc.failed_today = int(info.get("failed_today", 0))
                    acc.credits_checked_at = current_time
                    acc.status = "active" if acc.package_active else "expired"
                    updated_any = True
                except AzkaAPIError as ae:
                    if ae.status_code in (401, 402):
                        acc.status = "expired"
                        acc.package_active = False
                        updated_any = True
                    elif ae.status_code == 403:
                        acc.status = "disabled"
                        updated_any = True
                    logger.warning(f"Azka status check error for {acc.label}: {ae}")
                except Exception as e:
                    logger.error(f"Failed to refresh Azka status for {acc.label}: {e}")

            results.append({
                "id": acc.id,
                "label": acc.label,
                "division_id": acc.division_id,
                "slot": acc.slot,
                "status": acc.status,
                "plan": acc.plan,
                "package_active": acc.package_active,
                "is_busy": acc.is_busy,
                "success_today": acc.success_today,
                "failed_today": acc.failed_today,
                "credits": acc.credits_cached,
                "checked_at": acc.credits_checked_at.isoformat() if acc.credits_checked_at else None,
            })
        if updated_any:
            await session.commit()

    return {"accounts": results}


class DivisionCreateRequest(BaseModel):
    id: str = Field(..., min_length=2)
    name: str = Field(..., min_length=2)


class DivisionModelsUpdateRequest(BaseModel):
    allowed_models: List[str]
    default_video_model: Optional[str] = None
    default_image_model: Optional[str] = None


@router.get("/divisions")
async def list_divisions(admin: dict = Depends(require_admin)):
    async with AsyncSessionLocal() as session:
        divs = (await session.execute(select(Division))).scalars().all()
        result = []
        for d in divs:
            allowed = []
            try:
                allowed = json.loads(d.allowed_models_json) if d.allowed_models_json else []
            except Exception:
                pass
            result.append({
                "id": d.id,
                "name": d.name,
                "allowed_models": allowed,
                "default_video_model": d.default_video_model,
                "default_image_model": d.default_image_model,
                "quota_outputs": d.quota_outputs,
                "quota_window_days": d.quota_window_days,
            })
        return {"divisions": result}


@router.post("/divisions")
async def create_division(req: DivisionCreateRequest, super_admin: dict = Depends(require_super_admin)):
    async with AsyncSessionLocal() as session:
        existing = await session.get(Division, req.id.strip().lower())
        if existing:
            raise HTTPException(status_code=400, detail="ID Divisi sudah digunakan.")
        div = Division(
            id=req.id.strip().lower(),
            name=req.name.strip(),
            allowed_models_json="[]",
        )
        session.add(div)
        await session.commit()
    return {"success": True, "division": {"id": div.id, "name": div.name}}


@router.put("/divisions/{division_id}/models")
async def update_division_models(
    division_id: str,
    req: DivisionModelsUpdateRequest,
    super_admin: dict = Depends(require_super_admin),
):
    async with AsyncSessionLocal() as session:
        div = await session.get(Division, division_id)
        if not div:
            raise HTTPException(status_code=404, detail="Divisi tidak ditemukan.")

        div.allowed_models_json = json.dumps(req.allowed_models)
        if "default_video_model" in req.model_fields_set:
            div.default_video_model = req.default_video_model or None
        if "default_image_model" in req.model_fields_set:
            div.default_image_model = req.default_image_model or None

        await session.commit()

    return {"success": True}


@router.get("/models")
async def list_admin_models(admin: dict = Depends(require_admin)):
    app_state.load_catalog()
    return {
        "models": app_state.models,
        "last_synced_at": now().isoformat(),
        "last_sync_source": "azka.video",
    }


@router.post("/models/sync")
async def sync_admin_models(super_admin: dict = Depends(require_super_admin)):
    app_state.load_catalog()
    return {
        "success": True,
        "synced_at": now().isoformat(),
        "source": "azka.video",
        "changes": [],
        "models": app_state.models,
    }


class AccountCreateRequest(BaseModel):
    id: str = Field(..., min_length=2)
    label: str = Field(..., min_length=2)
    api_key: str = Field(..., min_length=10)
    division_id: str
    slot: str = "primary"


@router.get("/accounts")
async def list_accounts(admin: dict = Depends(require_admin)):
    async with AsyncSessionLocal() as session:
        accounts = (await session.execute(select(ProviderAccount))).scalars().all()
        return {
            "accounts": [
                {
                    "id": a.id,
                    "label": a.label,
                    "key_masked": mask_api_key(decrypt_api_key(a.api_key_enc)),
                    "plan": a.plan,
                    "division_id": a.division_id,
                    "slot": a.slot,
                    "status": a.status,
                    "package_active": a.package_active,
                    "is_busy": a.is_busy,
                    "success_today": a.success_today,
                    "failed_today": a.failed_today,
                    "credits": a.credits_cached,
                    "outputs_today": a.outputs_today,
                    "outputs_total": a.outputs_total,
                    "checked_at": a.credits_checked_at.isoformat() if a.credits_checked_at else None,
                }
                for a in accounts
            ]
        }


@router.post("/accounts")
async def create_account(req: AccountCreateRequest, super_admin: dict = Depends(require_super_admin)):
    acc_id = req.id.strip().lower()
    enc_key = encrypt_api_key(req.api_key.strip())
    async with AsyncSessionLocal() as session:
        existing = await session.get(ProviderAccount, acc_id)
        if existing:
            raise HTTPException(status_code=400, detail="ID Akun sudah digunakan.")
        acc = ProviderAccount(
            id=acc_id,
            label=req.label.strip(),
            api_key_enc=enc_key,
            plan="Unlimited",
            division_id=req.division_id,
            slot=req.slot,
            status="active",
            package_active=True,
        )
        session.add(acc)
        await session.commit()
    return {"success": True}


class AccountUpdateRequest(BaseModel):
    label: Optional[str] = None
    api_key: Optional[str] = None
    division_id: Optional[str] = None
    slot: Optional[str] = None
    status: Optional[str] = None


@router.patch("/accounts/{account_id}")
async def update_account(
    account_id: str,
    req: AccountUpdateRequest,
    super_admin: dict = Depends(require_super_admin),
):
    async with AsyncSessionLocal() as session:
        acc = await session.get(ProviderAccount, account_id)
        if not acc:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")

        if req.label is not None:
            acc.label = req.label.strip()
        if req.api_key is not None and req.api_key.strip():
            acc.api_key_enc = encrypt_api_key(req.api_key.strip())
            acc.status = "active"
            acc.package_active = True
        if req.division_id is not None:
            acc.division_id = req.division_id
        if req.slot is not None:
            acc.slot = req.slot
        if req.status is not None:
            acc.status = req.status

        await session.commit()
    return {"success": True, "account_id": account_id}


@router.delete("/accounts/{account_id}")
async def delete_account(
    account_id: str,
    super_admin: dict = Depends(require_super_admin),
):
    async with AsyncSessionLocal() as session:
        acc = await session.get(ProviderAccount, account_id)
        if not acc:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        await session.delete(acc)
        await session.commit()
    return {"success": True}


@router.post("/accounts/{account_id}/test")
async def test_account_key(
    account_id: str,
    super_admin: dict = Depends(require_super_admin),
):
    """Uji validitas & status key langsung ke GET /api/v1/status azka.video."""
    async with AsyncSessionLocal() as session:
        acc = await session.get(ProviderAccount, account_id)
        if not acc:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")

        raw_key = decrypt_api_key(acc.api_key_enc)
        client = AzkaClient()
        try:
            info = await client.get_status(raw_key)
            pkg_active = bool(info.get("package_active", True))
            is_busy = bool(info.get("busy", False))
            succ = int(info.get("success_today", 0))
            fail = int(info.get("failed_today", 0))

            acc.package_active = pkg_active
            acc.is_busy = is_busy
            acc.success_today = succ
            acc.failed_today = fail
            acc.credits_checked_at = now()
            acc.status = "active" if pkg_active else "expired"
            await session.commit()

            state_txt = "Sibuk" if is_busy else "Siap"
            pkg_txt = "Paket Aktif" if pkg_active else "Paket Habis"
            return {
                "valid": pkg_active,
                "package_active": pkg_active,
                "is_busy": is_busy,
                "success_today": succ,
                "failed_today": fail,
                "status": acc.status,
                "message": f"{pkg_txt} · {state_txt} · Sukses hari ini: {succ}, Gagal: {fail}",
            }
        except AzkaAPIError as ae:
            if ae.status_code in (401, 402):
                acc.status = "expired"
                acc.package_active = False
            elif ae.status_code == 403:
                acc.status = "disabled"
            await session.commit()
            raise HTTPException(status_code=400, detail=str(ae))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Gagal menghubungi server azka.video: {e}")


@router.post("/accounts/{account_id}/primary")
async def make_primary(
    account_id: str,
    super_admin: dict = Depends(require_super_admin),
):
    async with AsyncSessionLocal() as session:
        acc = await session.get(ProviderAccount, account_id)
        if not acc:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        stmt = (
            update(ProviderAccount)
            .where(and_(ProviderAccount.division_id == acc.division_id, ProviderAccount.slot == "primary"))
            .values(slot="secondary")
        )
        await session.execute(stmt)
        acc.slot = "primary"
        await session.commit()
    return {"success": True}


@router.get("/reset-code")
async def get_reset_code(super_admin: dict = Depends(require_super_admin)):
    return {"code": get_current_reset_code()}


@router.post("/reset-code/rotate")
async def rotate_code(super_admin: dict = Depends(require_super_admin)):
    return {"code": rotate_reset_code()}


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3)
    name: str = Field(..., min_length=1)
    password: str = Field(..., min_length=6)
    role: str = "DIVISION_MEMBER"
    division_id: str


@router.get("/users")
async def list_users(admin: dict = Depends(require_admin)):
    async with AsyncSessionLocal() as session:
        stmt = select(User)
        if admin["role"] == "DIVISION_ADMIN":
            stmt = stmt.where(User.division_id == admin["division_id"])
        users = (await session.execute(stmt)).scalars().all()
        return {
            "users": [
                {
                    "id": u.id,
                    "name": u.name,
                    "role": u.role,
                    "division_id": u.division_id,
                    "is_active": u.is_active,
                    "created_at": u.created_at.isoformat() if u.created_at else None,
                }
                for u in users
            ]
        }


@router.post("/users")
async def create_user(req: UserCreateRequest, admin: dict = Depends(require_admin)):
    if admin["role"] == "DIVISION_ADMIN" and req.role == "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Tidak memiliki izin membuat SUPER_ADMIN.")
    if admin["role"] == "DIVISION_ADMIN" and req.division_id != admin["division_id"]:
        raise HTTPException(status_code=403, detail="Hanya dapat menambahkan user ke divisi sendiri.")

    uid = req.username.strip().lower()
    async with AsyncSessionLocal() as session:
        existing = await session.get(User, uid)
        if existing:
            raise HTTPException(status_code=400, detail="Username sudah digunakan.")
        p_hash, salt = hash_password(req.password)
        u = User(
            id=uid,
            name=req.name.strip(),
            password_hash=p_hash,
            salt=salt,
            role=req.role,
            division_id=req.division_id,
            is_active=True,
            token_version=1,
        )
        session.add(u)
        await session.commit()

    return {"success": True, "user_id": uid}


class UserUpdateRequest(BaseModel):
    name: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None
    division_id: Optional[str] = None
    is_active: Optional[bool] = None


@router.patch("/users/{user_id}")
async def update_user(
    user_id: str,
    req: UserUpdateRequest,
    admin: dict = Depends(require_admin),
):
    uid = user_id.strip().lower()
    async with AsyncSessionLocal() as session:
        u = await session.get(User, uid)
        if not u:
            raise HTTPException(status_code=404, detail="User tidak ditemukan.")

        if admin["role"] == "DIVISION_ADMIN":
            if u.division_id != admin["division_id"] or u.role == "SUPER_ADMIN":
                raise HTTPException(status_code=403, detail="Tidak memiliki izin mengubah user ini.")
            if req.role == "SUPER_ADMIN":
                raise HTTPException(status_code=403, detail="Tidak memiliki izin menetapkan role SUPER_ADMIN.")
            if req.division_id and req.division_id != admin["division_id"]:
                raise HTTPException(status_code=403, detail="Tidak dapat memindahkan user ke divisi lain.")

        if req.name is not None and req.name.strip():
            u.name = req.name.strip()
        if req.role is not None:
            u.role = req.role
        if req.division_id is not None:
            u.division_id = req.division_id
        if req.is_active is not None:
            u.is_active = req.is_active
        if req.password is not None and req.password.strip():
            if len(req.password.strip()) < 6:
                raise HTTPException(status_code=400, detail="Password minimal 6 karakter.")
            p_hash, salt = hash_password(req.password.strip())
            u.password_hash = p_hash
            u.salt = salt
            u.token_version = (u.token_version or 1) + 1

        await session.commit()

    return {"success": True, "user_id": uid}


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: str,
    admin: dict = Depends(require_admin),
):
    uid = user_id.strip().lower()
    if uid == admin["id"]:
        raise HTTPException(status_code=400, detail="Tidak dapat menghapus akun Anda sendiri yang sedang aktif.")

    async with AsyncSessionLocal() as session:
        u = await session.get(User, uid)
        if not u:
            raise HTTPException(status_code=404, detail="User tidak ditemukan.")

        if admin["role"] == "DIVISION_ADMIN":
            if u.division_id != admin["division_id"] or u.role == "SUPER_ADMIN":
                raise HTTPException(status_code=403, detail="Tidak memiliki izin menghapus user ini.")

        await session.delete(u)
        await session.commit()

    return {"success": True, "user_id": uid}
