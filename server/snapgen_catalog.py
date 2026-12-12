import base64
import gzip
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from config.clock import now
from server.config import load_models_catalog, save_models_catalog
from server.state import app_state

logger = logging.getLogger("snapgen.catalog_sync")

SNAPGEN_DOCS_DUMP_URL = "https://docs.snapgen.ai/__nuxt_content/docs/sql_dump.txt"

_sync_status: Dict[str, Any] = {
    "last_synced_at": None,
    "last_sync_source": "config/models.json",
    "last_sync_error": None,
    "last_changes": [],
}


def get_sync_status() -> Dict[str, Any]:
    return dict(_sync_status)


def _extract_minimark_text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        if len(node) >= 3 and isinstance(node[0], str):
            tag = node[0]
            if tag == "style":
                return ""
            children = "".join(_extract_minimark_text(c) for c in node[2:])
            if tag in ("p", "h1", "h2", "h3", "h4", "li", "tr", "pre"):
                return children + "\n"
            if tag in ("td", "th"):
                return children + " | "
            if tag == "code":
                return f"`{children}`"
            return children
        return "".join(_extract_minimark_text(c) for c in node)
    return ""


def parse_snapgen_docs_dump(raw_b64_gz: str) -> Dict[str, str]:
    """Decode SnapGen Nuxt Content sql_dump.txt into {doc_id: plain_text}."""
    compressed = base64.b64decode(raw_b64_gz.strip())
    decoded = gzip.decompress(compressed).decode("utf-8", errors="replace")
    stmts = json.loads(decoded)
    decoder = json.JSONDecoder()
    docs: Dict[str, str] = {}

    for stmt in stmts:
        if not isinstance(stmt, str) or "VALUES (" not in stmt:
            continue
        m = re.search(r"VALUES \('([^']+)'", stmt)
        if not m:
            continue
        doc_id = m.group(1)
        idx = stmt.find('{"type":"minimark"')
        if idx == -1:
            continue
        raw_js = stmt[idx:].replace("''", "'")
        try:
            obj, _ = decoder.raw_decode(raw_js)
        except Exception:
            continue
        docs[doc_id] = _extract_minimark_text(obj.get("value", []))
    return docs


def parse_veo_endpoint_doc(txt: str) -> Dict[str, Any]:
    """Parse available models, deprecated models, and Omni pricing from video-generation.md."""
    available: List[Tuple[str, str]] = []
    deprecated: List[str] = []
    omni_prices: Dict[int, int] = {}

    lines = txt.splitlines()
    in_available = False
    for line in lines:
        stripped = line.strip()
        if "Available models:" in stripped:
            in_available = True
            continue
        if in_available:
            m = re.match(r"^`([a-z0-9._-]+)`\s*-\s*(.+)$", stripped)
            if m:
                available.append((m.group(1), m.group(2).strip()))
                continue
            if "Any other model" in stripped:
                in_available = False
                for dm in re.findall(r"`([a-z0-9._-]+)`", stripped):
                    if dm not in ("400", "error_code", "MODEL_NOT_SUPPORTED_BY_GOOGLE"):
                        deprecated.append(dm)
                continue
            if stripped and not stripped.startswith("`"):
                in_available = False

    # Parse Omni 1.2 Flash pricing table rows:
    # Duration | 3s | 4s | ... | 8s | ...
    # Credits | 9 | 12 | ... | 24 | ...
    dur_row: List[str] = []
    cred_row: List[str] = []
    for line in lines:
        if line.startswith("Duration |") and "8s" in line:
            dur_row = [c.strip() for c in line.split("|")]
        elif dur_row and line.startswith("Credits |"):
            cred_row = [c.strip() for c in line.split("|")]
            break

    if dur_row and cred_row:
        for d_cell, c_cell in zip(dur_row[1:], cred_row[1:]):
            dm = re.match(r"^(\d+)s$", d_cell)
            cm = re.match(r"^(\d+)$", c_cell)
            if dm and cm:
                omni_prices[int(dm.group(1))] = int(cm.group(1))

    return {
        "available": available,
        "deprecated": deprecated,
        "omni_prices": omni_prices,
    }


def apply_veo_doc_updates(catalog: List[Dict[str, Any]], parsed: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Merge live SnapGen Veo/Omni docs info into the local catalog."""
    changes: List[str] = []
    available_ids = {mid: desc for mid, desc in parsed.get("available", [])}
    deprecated_ids = set(parsed.get("deprecated", []))
    # veo-3.1-fast-free is the free variant of deprecated veo-3.1-fast
    if "veo-3.1-fast" in deprecated_ids:
        deprecated_ids.add("veo-3.1-fast-free")
    omni_prices = parsed.get("omni_prices", {})

    updated = [dict(m) for m in catalog]
    known_provider_ids = {m.get("provider_model_id") for m in updated if m.get("provider_model_id")}

    for m in updated:
        pid = m.get("provider_model_id")
        if not pid:
            continue

        # 1. Disable explicitly deprecated models
        if pid in deprecated_ids and pid not in available_ids:
            if m.get("enabled", True):
                m["enabled"] = False
                changes.append(f"Nonaktifkan model deprecated: {m.get('label')} ({pid})")

        # 2. Ensure active veo-3.1-lite / omni-1.2-flash stay enabled & synced
        if pid == "veo-3.1-lite" and "veo-3.1-lite" in available_ids:
            if not m.get("enabled", False):
                m["enabled"] = True
                changes.append(f"Aktifkan model: {m.get('label')} ({pid})")
            m["endpoint"] = "/uapi/v1/video-gen/veo"
            m["body"] = "multipart"
            params = dict(m.get("provider_params") or {})
            params.setdefault("resolution", "720p")
            params.setdefault("mode_image", "frame")
            m["provider_params"] = params

        if pid == "omni-1.2-flash" and "omni-1.2-flash" in available_ids:
            if not m.get("enabled", False):
                m["enabled"] = True
                changes.append(f"Aktifkan model: {m.get('label')} ({pid})")
            m["endpoint"] = "/uapi/v1/video-gen/veo"
            m["body"] = "multipart"
            params = dict(m.get("provider_params") or {})
            params.setdefault("resolution", "720p")
            params.setdefault("mode_image", "frame")
            m["provider_params"] = params
            if 8 in omni_prices and m.get("credits") != omni_prices[8]:
                old_kr = m.get("credits")
                m["credits"] = omni_prices[8]
                changes.append(f"Update kredit {m.get('label')}: {old_kr} -> {omni_prices[8]} KR")

    # 3. Auto-add any newly introduced models under /uapi/v1/video-gen/veo
    for mid, desc in available_ids.items():
        if mid in known_provider_ids:
            continue
        new_key = re.sub(r"[^a-z0-9]+", "_", mid.lower()).strip("_")
        if any(m.get("key") == new_key for m in updated):
            continue
        short_label = desc.split("(")[0].strip() or mid
        credits_val = omni_prices.get(8, 20) if "omni" in mid else 20
        updated.append({
            "key": new_key,
            "label": short_label,
            "type": "video",
            "credits": credits_val,
            "enabled": True,
            "options": {"aspect": ["9:16", "16:9"], "duration": [4, 6, 8]},
            "supports_image_ref": True,
            "est_seconds": 90,
            "endpoint": "/uapi/v1/video-gen/veo",
            "body": "multipart",
            "provider_model_id": mid,
            "provider_params": {"resolution": "720p", "mode_image": "frame"},
        })
        changes.append(f"Tambah model baru dari SnapGen: {short_label} ({mid})")

    return updated, changes


async def sync_catalog_from_snapgen_docs(timeout: float = 15.0) -> Dict[str, Any]:
    """Fetch live SnapGen docs catalog, merge changes into models.json, and reload AppState."""
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(
            SNAPGEN_DOCS_DUMP_URL,
            headers={"User-Agent": "SnapGen-Studio/1.6"},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Gagal mengambil katalog dari docs.snapgen.ai (HTTP {resp.status_code})")

    docs = parse_snapgen_docs_dump(resp.text)
    veo_doc = docs.get("docs/2.resources/1.0.video-generation.md", "")
    if not veo_doc:
        raise RuntimeError("Format dokumentasi SnapGen tidak memuat daftar model video.")

    parsed = parse_veo_endpoint_doc(veo_doc)
    current_catalog = load_models_catalog()
    updated_catalog, changes = apply_veo_doc_updates(current_catalog, parsed)

    if changes:
        save_models_catalog(updated_catalog)
    app_state.load_catalog()

    synced_at = now().isoformat()
    _sync_status["last_synced_at"] = synced_at
    _sync_status["last_sync_source"] = "docs.snapgen.ai"
    _sync_status["last_sync_error"] = None
    _sync_status["last_changes"] = changes

    logger.info(f"Synced catalog from SnapGen docs: {len(changes)} changes")
    return {
        "synced_at": synced_at,
        "source": "docs.snapgen.ai",
        "changes": changes,
        "available_veo_models": [mid for mid, _ in parsed.get("available", [])],
        "models": app_state.models,
    }
