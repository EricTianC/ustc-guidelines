"""USTC MinerU V1 Tasks API client (https://llm.ustc.edu.cn/guide/mineru-api/)."""

from __future__ import annotations

import hashlib
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from ustc_kb import EXIT_RUNTIME, FacilityError, MissingDependencyError
from ustc_kb.store import get_mineru_api_key, get_mineru_base_url

RESTRICTED_UPLOAD_HEADERS = {
    "authorization",
    "host",
    "cookie",
    "proxy-authorization",
    "content-length",
    "transfer-encoding",
    "connection",
}


def _import_httpx() -> Any:
    try:
        import httpx  # Lazy import
        return httpx
    except ImportError as exc:
        raise MissingDependencyError(
            "httpx is required for MinerU API operations. Run with `uv sync --extra ingest`.",
            code="MISSING_HTTPX",
        ) from exc


def _segment(value: str) -> str:
    if not isinstance(value, str) or not value.isprintable() or value in {"", ".", ".."}:
        raise FacilityError(f"Invalid MinerU task/file identifier: {value!r}", code="MINERU_PROTOCOL_ERROR")
    return quote(value, safe="")


def transfer_target(base_url: str, link: str, expected_path: str, auth_header: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Resolve gateway path vs presigned object-storage URL; NEVER leak Bearer key to third-party hosts."""
    base = base_url.rstrip("/")
    parts = urlsplit(link)
    base_parts = urlsplit(base)
    returned = [unquote(s) for s in parts.path.removeprefix("/").split("/") if s != ""]
    expected = [unquote(s) for s in expected_path.lstrip("/").split("/") if s != ""]
    base_prefix = [unquote(s) for s in base_parts.path.strip("/").split("/") if s != ""]
    matches = returned in (expected, [*base_prefix, *expected])

    if parts.username is not None or parts.password is not None or parts.fragment:
        raise FacilityError("Invalid transfer URL returned by MinerU API.", code="MINERU_PROTOCOL_ERROR")

    if (
        parts.scheme == "https"
        and parts.netloc
        and parts.netloc != base_parts.netloc
        and (parts.query or not matches)
    ):
        # Independent presigned object storage URL: do NOT pass platform Authorization header!
        return link, {}

    if not matches or parts.scheme not in ("", "http", "https") or (parts.netloc and not parts.scheme):
        raise FacilityError(
            f"MinerU transfer URL path mismatch: got {link!r}, expected {expected_path!r}",
            code="MINERU_PROTOCOL_ERROR",
        )
    target = base + expected_path + ("?" + parts.query if parts.query else "")
    return target, auth_header


def _http_error_message(resp: Any) -> tuple[str, str]:
    status = resp.status_code
    body = ""
    try:
        payload = resp.json()
        err_obj = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err_obj, dict):
            body = str(err_obj.get("message") or payload)
        else:
            body = str(payload)
    except Exception:
        body = resp.text[:400]

    if status == 401:
        return "MINERU_AUTH_FAILED", f"HTTP 401: API key invalid or missing ({body})."
    if status == 403:
        return (
            "MINERU_FORBIDDEN",
            f"HTTP 403: API key does not have `mineru` route authorization enabled on llm.ustc.edu.cn ({body}).",
        )
    return f"MINERU_HTTP_{status}", f"HTTP {status} from MinerU API: {body}"


def download_and_verify_zip(client: Any, url: str, headers: dict[str, str], output: Path) -> None:
    tmp = output.with_suffix(".zip.part")
    if tmp.exists():
        tmp.unlink()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code >= 400:
                code, msg = _http_error_message(resp)
                raise FacilityError(msg, exit_code=EXIT_RUNTIME, code=code)
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes():
                    fh.write(chunk)
        with zipfile.ZipFile(tmp) as zf:
            zf.getinfo("markdown.md")
            bad = zf.testzip()
            if bad is not None:
                raise zipfile.BadZipFile(f"CRC check failed on {bad}")
        tmp.replace(output)
    except (zipfile.BadZipFile, KeyError) as exc:
        if tmp.exists():
            tmp.unlink()
        raise FacilityError(f"Downloaded MinerU artifact is not a valid ZIP containing markdown.md: {exc}", code="MINERU_BAD_ZIP") from exc
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


def submit_and_wait_single(
    root: Path,
    file_path: Path,
    output_zip: Path,
    *,
    ocr_mode: str = "auto",
    tier: str | None = None,
    page_range: str | None = None,
    wait_seconds: int = 600,
    poll_interval: float = 2.0,
    resume_task_id: str | None = None,
    resume_file_id: str | None = None,
    on_task_created: Any | None = None,
) -> dict[str, Any]:
    """Submit one file to USTC MinerU V1 Tasks API (or resume an existing task) and save result ZIP."""
    httpx = _import_httpx()
    api_key = get_mineru_api_key(root)
    base_url = get_mineru_base_url(root)
    auth = {"Authorization": f"Bearer {api_key}"}

    byte_count = file_path.stat().st_size
    if byte_count <= 0:
        raise FacilityError(f"Input file is empty: {file_path}", code="EMPTY_FILE")

    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    file_sha256 = h.hexdigest()

    with httpx.Client(timeout=httpx.Timeout(60.0, write=180.0), follow_redirects=False) as client:
        if resume_task_id and resume_file_id:
            task_id = resume_task_id
            file_id = resume_file_id
            uploaded = True
            item: dict[str, Any] = {"file_id": file_id, "status": "pending"}
        else:
            payload: dict[str, Any] = {
                "files": [
                    {
                        "file_name": file_path.name,
                        "bytes": byte_count,
                        "sha256sum": file_sha256,
                    }
                ],
                "ocr_mode": ocr_mode,
                "output_formats": ["default"],
            }
            if tier:
                payload["tier"] = tier
            if page_range:
                payload["page_range"] = page_range

            resp = client.post(f"{base_url}/v1/tasks", headers=auth, json=payload)
            if resp.status_code >= 400:
                code, msg = _http_error_message(resp)
                raise FacilityError(msg, exit_code=EXIT_RUNTIME, code=code)
            receipt = resp.json()
            task_id = str(receipt["task_id"])
            item = receipt["files"][0]
            file_id = str(item["file_id"])
            uploaded = False
            if on_task_created is not None:
                on_task_created(task_id, file_id)

        task_path = "/v1/tasks/" + _segment(task_id)
        file_seg = _segment(file_id)
        status_url = base_url + task_path

        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if item.get("status") == "waiting-file" and item.get("upload") and not uploaded:
                upload = item["upload"]
                up_url, up_auth = transfer_target(base_url, upload["url"], f"{task_path}/uploads/{file_seg}", auth)
                up_headers = {
                    k: v
                    for k, v in (upload.get("headers") or {}).items()
                    if k.lower() not in RESTRICTED_UPLOAD_HEADERS
                }
                with file_path.open("rb") as src_fh:
                    r_up = client.put(up_url, headers={**up_headers, **up_auth}, content=src_fh)
                if r_up.status_code >= 400:
                    code, msg = _http_error_message(r_up)
                    raise FacilityError(msg, exit_code=EXIT_RUNTIME, code=code)
                uploaded = True

            r_detail = client.get(status_url, headers=auth)
            if r_detail.status_code >= 400:
                code, msg = _http_error_message(r_detail)
                raise FacilityError(msg, exit_code=EXIT_RUNTIME, code=code)
            detail = r_detail.json()
            item = next((f for f in detail.get("files", []) if f.get("file_id") == file_id), None) or {}
            status = item.get("status")
            if status == "completed":
                res_url, res_auth = transfer_target(base_url, item["result_url"], f"/v1/files/{file_seg}/content", auth)
                download_and_verify_zip(client, res_url, res_auth, output_zip)
                return {
                    "task_id": task_id,
                    "file_id": file_id,
                    "status": "completed",
                    "parse": item.get("parse") or {},
                    "zip_path": str(output_zip),
                }
            if status in ("failed", "canceled"):
                err_info = item.get("error") or detail.get("error") or {}
                err_msg = err_info.get("message") if isinstance(err_info, dict) else str(err_info)
                raise FacilityError(
                    f"MinerU task {task_id} ended with status '{status}': {err_msg or 'unknown error'}",
                    code="MINERU_TASK_FAILED",
                )
            time.sleep(min(poll_interval, max(0.2, deadline - time.monotonic())))

        raise FacilityError(
            f"Timed out waiting for MinerU task {task_id}. Re-run with --resume to continue polling.",
            code="MINERU_TIMEOUT",
            details={"task_id": task_id, "file_id": file_id},
        )


def check_mineru_health(root: Path) -> dict[str, Any]:
    """Check whether MINERU_API_KEY is present and authorized for the USTC MinerU gateway."""
    try:
        api_key = get_mineru_api_key(root)
    except MissingDependencyError as exc:
        return {"configured": False, "authorized": False, "detail": exc.message}

    httpx = _import_httpx()
    base_url = get_mineru_base_url(root)
    auth = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=15.0, follow_redirects=False) as client:
            r = client.get(f"{base_url}/v1/tiers", headers=auth)
            if r.status_code == 200:
                return {"configured": True, "authorized": True, "base_url": base_url, "tiers": r.json()}
            if r.status_code == 404:
                # Some deployments omit /v1/tiers; test empty POST /v1/tasks expecting 400 (authorized) vs 401/403
                r2 = client.post(f"{base_url}/v1/tasks", headers=auth, json={})
                if r2.status_code == 400:
                    return {"configured": True, "authorized": True, "base_url": base_url, "tiers": None}
                code, msg = _http_error_message(r2)
                return {"configured": True, "authorized": False, "base_url": base_url, "code": code, "detail": msg}
            code, msg = _http_error_message(r)
            return {"configured": True, "authorized": False, "base_url": base_url, "code": code, "detail": msg}
    except Exception as exc:
        return {"configured": True, "authorized": False, "base_url": base_url, "detail": str(exc)}
