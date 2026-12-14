import logging
from typing import Dict, Any, Optional, List, Tuple
import httpx
from server.config import AZKA_API_BASE

logger = logging.getLogger("azka.client")


class AzkaAPIError(Exception):
    def __init__(self, message: str, status_code: int = 400, raw_response: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.raw_response = raw_response


def _extract_error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            msg = (
                data.get("pesan_error")
                or data.get("message")
                or data.get("error")
                or data.get("detail")
            )
            if msg:
                return str(msg)
    except Exception:
        pass
    return resp.text[:200].strip()


def _format_error(prefix: str, resp: httpx.Response) -> str:
    detail = _extract_error_message(resp)
    code = resp.status_code
    if code == 400:
        return f"{prefix}: Isi permintaan salah ({detail or 'periksa prompt, rasio, durasi, atau foto acuan'})."
    if code == 401:
        return f"{prefix}: Kunci API azka.video salah atau tidak dikirim."
    if code == 402:
        return f"{prefix}: Paket / masa aktif kunci azka.video habis. Silakan perpanjang paket."
    if code == 403:
        return f"{prefix}: Akses ditolak — kunci dinonaktifkan atau jenis kunci salah."
    if code == 404:
        return f"{prefix}: Proses tidak ditemukan di azka.video."
    if code == 429:
        return f"{prefix}: Masih ada proses berjalan atau batas permintaan tercapai (429)."
    if code >= 500:
        return f"{prefix}: Server azka.video sedang mengalami gangguan sementara (HTTP {code})."
    return f"{prefix}: HTTP {code} - {detail}" if detail else f"{prefix}: HTTP {code}"


def _pick_first(data: Dict[str, Any], keys: Tuple[str, ...], default: Any = None) -> Any:
    for k in keys:
        if k in data and data[k] is not None:
            return data[k]
    return default


def normalize_azka_status(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalize GET /api/v1/status JSON defensively into structured fields:
    package_active, busy, state_label, success_today, failed_today, raw.
    """
    nested_stats = {}
    for k in ("hari_ini", "statistik", "stats", "today"):
        if isinstance(data.get(k), dict):
            nested_stats = data[k]
            break

    nested_pkg = data.get("paket") if isinstance(data.get("paket"), dict) else {}

    pkg_val = _pick_first(
        data,
        ("paket_aktif", "package_active", "aktif", "is_active", "active"),
        default=None,
    )
    if pkg_val is None and nested_pkg:
        pkg_val = _pick_first(nested_pkg, ("aktif", "active", "is_active"), default=None)

    raw_status = str(_pick_first(data, ("status", "state", "kondisi"), default="")).strip().lower()
    if pkg_val is None:
        if raw_status in ("habis", "expired", "inactive", "nonaktif", "disabled"):
            package_active = False
        else:
            package_active = bool(data.get("ok", True))
    else:
        package_active = bool(pkg_val)

    busy_val = _pick_first(
        data,
        ("sibuk", "busy", "sedang_sibuk", "is_busy", "proses_aktif", "active_process"),
        default=None,
    )
    if busy_val is not None:
        busy = bool(busy_val) if not isinstance(busy_val, int) else busy_val > 0
    else:
        busy = raw_status in ("sibuk", "busy", "proses", "processing", "running")

    success_today = _pick_first(
        data,
        ("sukses_hari_ini", "sukses", "success_today", "completed_today", "berhasil_hari_ini"),
        default=None,
    )
    if success_today is None:
        success_today = _pick_first(nested_stats, ("sukses", "success", "completed", "berhasil"), default=0)

    failed_today = _pick_first(
        data,
        ("gagal_hari_ini", "gagal", "failed_today", "error_today"),
        default=None,
    )
    if failed_today is None:
        failed_today = _pick_first(nested_stats, ("gagal", "failed", "error"), default=0)

    return {
        "ok": bool(data.get("ok", True)),
        "package_active": package_active,
        "busy": busy,
        "state_label": "sibuk" if busy else "siap",
        "success_today": int(success_today or 0),
        "failed_today": int(failed_today or 0),
        "raw": data,
    }


class AzkaClient:
    def __init__(self, base_url: str = AZKA_API_BASE, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _headers(self, api_key: str, json_body: bool = False) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "KurmaFlow-Azka/1.0",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    async def get_status(self, api_key: str) -> Dict[str, Any]:
        """GET /api/v1/status - Cek status paket aktif, sibuk/siap, dan statistik hari ini."""
        url = f"{self.base_url}/api/v1/status"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(url, headers=self._headers(api_key))
            if resp.status_code != 200:
                raise AzkaAPIError(
                    _format_error("Status Azka", resp),
                    status_code=resp.status_code,
                    raw_response=resp.text,
                )
            data = resp.json()
            return normalize_azka_status(data)

    async def create_image(
        self,
        prompt: str,
        ratio: str = "1:1",
        references: Optional[List[str]] = None,
        api_key: str = "",
    ) -> Dict[str, Any]:
        """POST /api/v1/image - Buat gambar (ratio: 1:1, 4:5, 9:16, 16:9; max 5 references)."""
        url = f"{self.base_url}/api/v1/image"
        payload: Dict[str, Any] = {
            "prompt": prompt,
            "ratio": ratio or "1:1",
        }
        if references:
            payload["references"] = references[:5]

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                url,
                json=payload,
                headers=self._headers(api_key, json_body=True),
            )
            if resp.status_code not in (200, 201, 202):
                raise AzkaAPIError(
                    _format_error("Buat gambar gagal", resp),
                    status_code=resp.status_code,
                    raw_response=resp.text,
                )
            return resp.json()

    async def create_video(
        self,
        prompt: str,
        mode: Optional[str] = None,
        ratio: str = "9:16",
        duration: int = 5,
        references: Optional[List[str]] = None,
        api_key: str = "",
    ) -> Dict[str, Any]:
        """POST /api/v1/video - Buat video (mode: t2v/i2v/r2v, ratio: 9:16/16:9/1:1, duration: 5/8/10/15)."""
        url = f"{self.base_url}/api/v1/video"
        payload: Dict[str, Any] = {
            "prompt": prompt,
            "ratio": ratio or "9:16",
            "duration": int(duration or 5),
        }
        if mode and mode != "auto":
            payload["mode"] = mode
        if references:
            payload["references"] = references[:7]

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                url,
                json=payload,
                headers=self._headers(api_key, json_body=True),
            )
            if resp.status_code not in (200, 201, 202):
                raise AzkaAPIError(
                    _format_error("Buat video gagal", resp),
                    status_code=resp.status_code,
                    raw_response=resp.text,
                )
            return resp.json()

    async def get_task(self, task_id: str, api_key: str) -> Dict[str, Any]:
        """GET /api/v1/tasks/{id} - Cek status proses & hasil_url."""
        url = f"{self.base_url}/api/v1/tasks/{task_id}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(url, headers=self._headers(api_key))
            if resp.status_code != 200:
                raise AzkaAPIError(
                    _format_error("Cek status tugas gagal", resp),
                    status_code=resp.status_code,
                    raw_response=resp.text,
                )
            return resp.json()

    async def download_file(
        self,
        file_url: str,
        dest_path: str,
        api_key: Optional[str] = None,
    ) -> Tuple[int, str]:
        """Download hasil_url to local disk. Returns (bytes_downloaded, content_type)."""
        headers: Dict[str, str] = {"User-Agent": "KurmaFlow-Azka/1.0"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            async with client.stream("GET", file_url, headers=headers) as resp:
                if resp.status_code in (401, 403) and api_key:
                    # Retry without Authorization in case signed URL rejects extra headers
                    async with client.stream("GET", file_url) as resp2:
                        if resp2.status_code != 200:
                            raise AzkaAPIError(
                                f"Unduh hasil gagal: HTTP {resp2.status_code}",
                                status_code=resp2.status_code,
                            )
                        ct = resp2.headers.get("content-type", "")
                        total = 0
                        with open(dest_path, "wb") as f:
                            async for chunk in resp2.aiter_bytes(chunk_size=65536):
                                f.write(chunk)
                                total += len(chunk)
                        return total, ct

                if resp.status_code != 200:
                    raise AzkaAPIError(
                        f"Unduh hasil gagal: HTTP {resp.status_code}",
                        status_code=resp.status_code,
                    )
                ct = resp.headers.get("content-type", "")
                total = 0
                with open(dest_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
                        total += len(chunk)
                return total, ct
