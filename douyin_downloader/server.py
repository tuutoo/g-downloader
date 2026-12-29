"""Local & Docker-ready HTTP server for the Douyin watermark-free downloader Web UI."""

from __future__ import annotations

import json
import mimetypes
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .downloader import DownloadProgress, DouyinDownloader, _guess_image_ext, build_base_name
from .parser import MOBILE_UA, DouyinMedia, ImageItem, ParseError, extract_links, parse_douyin_url

STATIC_DIR = Path(__file__).resolve().parent / "static"

ALLOWED_IMAGE_HOSTS = (
    "douyinpic.com",
    "byteimg.com",
    "ibytedtos.com",
    "snssdk.com",
    "bytedance.com",
    "zjcdn.com",
    "douyin.com",
)


def _is_running_in_docker() -> bool:
    if os.environ.get("IN_DOCKER", "").strip().lower() in {"1", "true", "yes"}:
        return True
    return Path("/.dockerenv").exists()


def _is_allowed_image_host(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_IMAGE_HOSTS)


def _build_content_disposition(filename: str, fallback_ascii: str) -> str:
    """Build an RFC 5987 Content-Disposition header compatible with desktop and mobile browsers."""
    safe_ascii = "".join(c if (32 <= ord(c) < 127 and c not in '"\\;') else "_" for c in fallback_ascii)
    if not safe_ascii:
        safe_ascii = "download"
    encoded = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


def _open_in_file_manager(target_path: Path, select_file: bool = False) -> None:
    resolved = target_path.resolve()
    if sys.platform == "win32":
        if select_file and resolved.is_file():
            subprocess.Popen(["explorer", f"/select,{resolved}"])
        else:
            folder = resolved if resolved.is_dir() else resolved.parent
            os.startfile(str(folder))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        if select_file and resolved.is_file():
            subprocess.Popen(["open", "-R", str(resolved)])
        else:
            subprocess.Popen(["open", str(resolved if resolved.is_dir() else resolved.parent)])
    else:
        folder = resolved if resolved.is_dir() else resolved.parent
        subprocess.Popen(["xdg-open", str(folder)])


class ExportManager:
    """Short-lived token registry for direct browser downloads (without saving to server disk)."""

    def __init__(self, ttl_seconds: int = 900, max_items: int = 200) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_items = max_items
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, DouyinMedia, str]] = {}

    def _cleanup_locked(self) -> None:
        now = time.time()
        expired = [k for k, (ts, _, _) in self._store.items() if now - ts > self.ttl_seconds]
        for k in expired:
            del self._store[k]
        if len(self._store) > self.max_items:
            oldest = sorted(self._store.items(), key=lambda kv: kv[1][0])[: len(self._store) - self.max_items]
            for k, _ in oldest:
                del self._store[k]

    def register(self, media: DouyinMedia) -> tuple[str, str]:
        base = build_base_name(media)
        ext = ".zip" if media.media_type == "images" else ".mp4"
        filename = f"{base}{ext}"
        token = uuid.uuid4().hex
        with self._lock:
            self._cleanup_locked()
            self._store[token] = (time.time(), media, filename)
        return token, filename

    def get(self, token: str) -> tuple[DouyinMedia, str] | None:
        with self._lock:
            self._cleanup_locked()
            entry = self._store.get(token)
            if not entry:
                return None
            return entry[1], entry[2]


class JobManager:
    """Tracks asynchronous server-side download tasks and exposes live progress to the Web UI."""

    def __init__(self, downloader: DouyinDownloader, max_workers: int = 3) -> None:
        self.downloader = downloader
        self._pool = ThreadPoolExecutor(max_workers=max_workers)
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def create_job(self, media: DouyinMedia) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "aweme_id": media.aweme_id,
            "media_type": media.media_type,
            "author": media.author,
            "title": media.title,
            "cover_url": media.cover_url,
            "quality_label": media.quality_label,
            "status": "queued",  # queued | downloading | verifying | done | error
            "percent": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": media.estimated_size,
            "speed_bps": 0.0,
            "current_item": 1,
            "total_items": len(media.images) if media.media_type == "images" else 1,
            "saved_path": "",
            "relative_path": "",
            "file_size": 0,
            "inspection": None,
            "error": "",
            "created_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job

        self._pool.submit(self._run_job, job_id, media)
        return dict(job)

    def _run_job(self, job_id: str, media: DouyinMedia) -> None:
        def on_progress(p: DownloadProgress) -> None:
            with self._lock:
                job = self._jobs.get(job_id)
                if not job:
                    return
                job["status"] = "verifying" if p.stage == "verifying" else "downloading"
                job["percent"] = p.percent
                job["downloaded_bytes"] = p.downloaded_bytes
                job["total_bytes"] = p.total_bytes
                job["speed_bps"] = p.speed_bps
                job["current_item"] = p.current_item
                job["total_items"] = p.total_items

        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id]["status"] = "downloading"

        try:
            result = self.downloader.download(media, on_progress=on_progress)
            rel_path = ""
            try:
                rel_path = (
                    Path(result.saved_path)
                    .resolve()
                    .relative_to(self.downloader.download_dir.resolve())
                    .as_posix()
                )
            except ValueError:
                rel_path = ""

            with self._lock:
                job = self._jobs.get(job_id)
                if job:
                    job["status"] = "done"
                    job["percent"] = 100.0
                    job["downloaded_bytes"] = result.file_size
                    job["total_bytes"] = result.file_size
                    job["speed_bps"] = 0.0
                    job["saved_path"] = result.saved_path
                    job["relative_path"] = rel_path
                    job["file_size"] = result.file_size
                    job["quality_label"] = result.quality_label
                    job["inspection"] = result.to_dict().get("inspection")
        except Exception as exc:
            with self._lock:
                job = self._jobs.get(job_id)
                if job:
                    job["status"] = "error"
                    job["error"] = str(exc)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(j) for j in self._jobs.values()]
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items[:50]


def _media_from_payload(payload: dict[str, Any]) -> DouyinMedia:
    images = [
        ImageItem(
            url=str(img.get("url") or ""),
            width=int(img.get("width") or 0),
            height=int(img.get("height") or 0),
        )
        for img in (payload.get("images") or [])
        if isinstance(img, dict) and img.get("url")
    ]
    return DouyinMedia(
        aweme_id=str(payload.get("aweme_id") or ""),
        media_type=str(payload.get("media_type") or "video"),
        title=str(payload.get("title") or ""),
        author=str(payload.get("author") or "未知作者"),
        author_id=str(payload.get("author_id") or ""),
        cover_url=str(payload.get("cover_url") or ""),
        source_url=str(payload.get("source_url") or ""),
        share_url=str(payload.get("share_url") or ""),
        duration_ms=int(payload.get("duration_ms") or 0),
        width=int(payload.get("width") or 0),
        height=int(payload.get("height") or 0),
        video_uri=str(payload.get("video_uri") or ""),
        video_url=str(payload.get("video_url") or ""),
        quality_label=str(payload.get("quality_label") or ""),
        estimated_size=int(payload.get("estimated_size") or 0),
        images=images,
        music_url=str(payload.get("music_url") or ""),
        music_title=str(payload.get("music_title") or ""),
        create_time=int(payload.get("create_time") or 0),
    )


class AppHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, server_address: tuple[str, int], downloader: DouyinDownloader) -> None:
        self.downloader = downloader
        self.jobs = JobManager(downloader)
        self.exports = ExportManager()
        self.in_docker = _is_running_in_docker()
        super().__init__(server_address, DouyinRequestHandler)


class DouyinRequestHandler(BaseHTTPRequestHandler):
    server: AppHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console output clean.
        pass

    def _is_local_client(self) -> bool:
        client_ip = (self.client_address[0] if self.client_address else "") or ""
        return client_ip in {"127.0.0.1", "::1", "localhost"}

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 5 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _serve_file(
        self,
        file_path: Path,
        cache_control: str = "no-cache",
        as_attachment: bool = False,
        download_name: str | None = None,
    ) -> None:
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return

        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"
        if not as_attachment and (ctype.startswith("text/") or ctype in ("application/javascript", "application/json")):
            ctype += "; charset=utf-8"

        file_size = file_path.stat().st_size
        range_header = self.headers.get("Range")

        disposition = None
        if as_attachment:
            final_name = download_name or file_path.name
            fallback = f"douyin{file_path.suffix or '.bin'}"
            disposition = _build_content_disposition(final_name, fallback)

        if range_header and range_header.startswith("bytes=") and not as_attachment:
            # Support HTTP Range requests so HTML5 <video> seeking works smoothly.
            try:
                range_spec = range_header.replace("bytes=", "").split(",")[0].strip()
                start_s, end_s = range_spec.split("-", 1)
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else file_size - 1
                start = max(0, min(start, file_size - 1))
                end = max(start, min(end, file_size - 1))
                length = end - start + 1

                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", cache_control)
                self.end_headers()

                with open(file_path, "rb") as fp:
                    fp.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fp.read(min(128 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                return
            except Exception:
                pass

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(file_size))
        self.send_header("Cache-Control", cache_control)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        with open(file_path, "rb") as fp:
            try:
                while True:
                    chunk = fp.read(128 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _serve_directory_as_zip(self, dir_path: Path) -> None:
        if not dir_path.exists() or not dir_path.is_dir():
            self.send_error(HTTPStatus.NOT_FOUND, "Directory not found")
            return

        tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip", prefix="douyin_dir_")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED) as zf:
                for child in sorted(dir_path.rglob("*")):
                    if child.is_file():
                        zf.write(child, arcname=child.relative_to(dir_path).as_posix())
            self._serve_file(
                tmp_path,
                cache_control="no-store",
                as_attachment=True,
                download_name=f"{dir_path.name}.zip",
            )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _stream_video_upstream(
        self,
        media: DouyinMedia,
        filename: str,
        as_attachment: bool,
    ) -> None:
        """Stream unwatermarked original-quality MP4 for inline preview (with Range) or attachment download."""
        req_headers = {
            "User-Agent": MOBILE_UA,
            "Accept": "*/*",
            "Referer": "https://www.douyin.com/",
        }
        client_range = self.headers.get("Range")
        if client_range and not as_attachment:
            req_headers["Range"] = client_range

        urls_to_try = [media.video_url]
        if media.video_uri:
            fresh_url = (
                f"https://aweme.snssdk.com/aweme/v1/play/"
                f"?video_id={urllib.parse.quote(media.video_uri)}&ratio=2160p&line=0"
            )
            if fresh_url not in urls_to_try:
                urls_to_try.append(fresh_url)

        resp = None
        last_err: Exception | None = None
        for candidate in urls_to_try:
            if not candidate:
                continue
            try:
                req = urllib.request.Request(candidate, headers=req_headers)
                r = urllib.request.urlopen(req, timeout=30)
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    r.close()
                    continue
                resp = r
                break
            except Exception as exc:
                last_err = exc

        if resp is None and media.source_url:
            try:
                refreshed = parse_douyin_url(media.source_url)
                req = urllib.request.Request(refreshed.video_url, headers=req_headers)
                resp = urllib.request.urlopen(req, timeout=30)
            except Exception as exc:
                last_err = exc

        if resp is None:
            self.send_error(HTTPStatus.BAD_GATEWAY, f"Failed to stream video: {last_err}")
            return

        try:
            status_code = getattr(resp, "status", HTTPStatus.OK) or HTTPStatus.OK
            length_str = resp.headers.get("Content-Length")
            content_range = resp.headers.get("Content-Range")
            fallback_ascii = f"douyin_{media.aweme_id or 'video'}.mp4"

            self.send_response(status_code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            if content_range:
                self.send_header("Content-Range", content_range)
            if length_str and length_str.isdigit():
                self.send_header("Content-Length", length_str)
            if as_attachment:
                self.send_header("Content-Disposition", _build_content_disposition(filename, fallback_ascii))
                self.send_header("Cache-Control", "no-store")
            else:
                self.send_header("Cache-Control", "private, max-age=300")
            self.end_headers()

            while True:
                chunk = resp.read(128 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            resp.close()

    def _stream_export_video(self, media: DouyinMedia, filename: str) -> None:
        self._stream_video_upstream(media, filename, as_attachment=True)

    def _stream_export_images_zip(self, media: DouyinMedia, filename: str) -> None:
        """Fetch unwatermarked image-note assets and stream as a single ZIP attachment."""
        if not media.images:
            self.send_error(HTTPStatus.BAD_REQUEST, "No images available")
            return

        headers = {
            "User-Agent": MOBILE_UA,
            "Accept": "*/*",
            "Referer": "https://www.douyin.com/",
        }
        tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip", prefix="douyin_imgs_")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)

        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED) as zf:
                for idx, img in enumerate(media.images, start=1):
                    req = urllib.request.Request(img.url, headers=headers)
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        data = resp.read()
                        ctype = resp.headers.get("Content-Type") or ""
                    ext = _guess_image_ext(img.url, ctype)
                    zf.writestr(f"{idx:02d}{ext}", data)

                if media.music_url:
                    try:
                        req = urllib.request.Request(media.music_url, headers=headers)
                        with urllib.request.urlopen(req, timeout=20) as resp:
                            zf.writestr("bgm.mp3", resp.read())
                    except Exception:
                        pass

            self._serve_file(
                tmp_path,
                cache_control="no-store",
                as_attachment=True,
                download_name=filename,
            )
        except Exception as exc:
            self.send_error(HTTPStatus.BAD_GATEWAY, f"Failed to package images: {exc}")
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._serve_file(STATIC_DIR / "index.html")
            return
        if path in ("/style.css", "/app.js"):
            self._serve_file(STATIC_DIR / path.lstrip("/"))
            return

        if path == "/api/config":
            can_open_folder = (not self.server.in_docker) and self._is_local_client()
            self._send_json(
                {
                    "download_dir": str(self.server.downloader.download_dir),
                    "in_docker": self.server.in_docker,
                    "can_open_folder": can_open_folder,
                    "version": "1.1.0",
                }
            )
            return

        if path == "/api/history":
            self._send_json({"items": self.server.downloader.history.list()})
            return

        if path == "/api/jobs":
            self._send_json({"jobs": self.server.jobs.list_all()})
            return

        if path.startswith("/api/jobs/"):
            job_id = path.split("/api/jobs/", 1)[1].strip("/")
            job = self.server.jobs.get(job_id)
            if not job:
                self._send_json({"error": "任务不存在"}, status=404)
                return
            self._send_json({"job": job})
            return

        if path.startswith("/api/preview/"):
            token = path.split("/api/preview/", 1)[1].strip("/")
            entry = self.server.exports.get(token)
            if not entry:
                self.send_error(HTTPStatus.NOT_FOUND, "Preview link expired, please parse again")
                return
            media, filename = entry
            if media.media_type != "video":
                self.send_error(HTTPStatus.BAD_REQUEST, "Preview streaming is only for video items")
                return
            self._stream_video_upstream(media, filename, as_attachment=False)
            return

        if path.startswith("/api/export/"):
            token = path.split("/api/export/", 1)[1].strip("/")
            entry = self.server.exports.get(token)
            if not entry:
                self.send_error(HTTPStatus.NOT_FOUND, "Download link expired, please parse again")
                return
            media, filename = entry
            if media.media_type == "images":
                self._stream_export_images_zip(media, filename)
            else:
                self._stream_export_video(media, filename)
            return

        if path == "/api/proxy-image":
            img_url = (qs.get("url") or [""])[0]
            if not img_url or not _is_allowed_image_host(img_url):
                self.send_error(HTTPStatus.BAD_REQUEST, "Unsupported image host")
                return
            try:
                req = urllib.request.Request(
                    img_url,
                    headers={"User-Agent": MOBILE_UA, "Referer": "https://www.douyin.com/"},
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = resp.read()
                    ctype = resp.headers.get("Content-Type") or "image/jpeg"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(data)
            except Exception:
                self.send_error(HTTPStatus.BAD_GATEWAY, "Failed to fetch thumbnail")
            return

        if path.startswith("/api/media/"):
            rel = urllib.parse.unquote(path[len("/api/media/") :])
            base_dir = self.server.downloader.download_dir.resolve()
            candidate = (base_dir / rel).resolve()
            try:
                candidate.relative_to(base_dir)
            except ValueError:
                self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
                return

            as_download = (qs.get("download") or [""])[0] in {"1", "true", "yes"}
            if candidate.is_dir():
                if as_download:
                    self._serve_directory_as_zip(candidate)
                else:
                    self.send_error(HTTPStatus.BAD_REQUEST, "Use ?download=1 to download a folder")
                return

            self._serve_file(
                candidate,
                cache_control="no-store" if as_download else "private, max-age=60",
                as_attachment=as_download,
            )
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        if path == "/api/parse":
            text = str(body.get("text") or "")
            links = extract_links(text)
            if not links:
                self._send_json(
                    {"error": "未识别到有效的抖音链接，请粘贴包含 v.douyin.com 或 douyin.com 的完整分享文案"},
                    status=400,
                )
                return

            results: list[dict[str, Any]] = []
            for link in links:
                try:
                    media = parse_douyin_url(link)
                    token, filename = self.server.exports.register(media)
                    results.append(
                        {
                            "ok": True,
                            "source_url": link,
                            "media": media.to_dict(),
                            "export_token": token,
                            "filename": filename,
                            "export_url": f"/api/export/{token}",
                            "preview_url": f"/api/preview/{token}" if media.media_type == "video" else "",
                        }
                    )
                except ParseError as exc:
                    results.append({"ok": False, "source_url": link, "error": str(exc)})
                except Exception as exc:
                    results.append({"ok": False, "source_url": link, "error": f"解析异常：{exc}"})
            self._send_json({"count": len(results), "results": results})
            return

        if path == "/api/export/prepare":
            media_payload = body.get("media")
            if isinstance(media_payload, dict):
                media = _media_from_payload(media_payload)
                token, filename = self.server.exports.register(media)
                self._send_json(
                    {
                        "token": token,
                        "filename": filename,
                        "download_url": f"/api/export/{token}",
                    }
                )
                return

            text = str(body.get("text") or "")
            links = extract_links(text)
            if not links:
                self._send_json({"error": "缺少待下载的作品信息或链接"}, status=400)
                return

            exports = []
            errors = []
            for link in links:
                try:
                    media = parse_douyin_url(link)
                    token, filename = self.server.exports.register(media)
                    exports.append(
                        {
                            "source_url": link,
                            "token": token,
                            "filename": filename,
                            "download_url": f"/api/export/{token}",
                            "media": media.to_dict(),
                        }
                    )
                except Exception as exc:
                    errors.append({"source_url": link, "error": str(exc)})
            self._send_json({"exports": exports, "errors": errors})
            return

        if path == "/api/download":
            items = body.get("items")
            if isinstance(items, list) and items:
                created = []
                for item_payload in items:
                    if isinstance(item_payload, dict):
                        media = _media_from_payload(item_payload)
                        created.append(self.server.jobs.create_job(media))
                self._send_json({"jobs": created})
                return

            media_payload = body.get("media")
            if isinstance(media_payload, dict):
                media = _media_from_payload(media_payload)
                job = self.server.jobs.create_job(media)
                self._send_json({"job": job})
                return

            text = str(body.get("text") or "")
            links = extract_links(text)
            if not links:
                self._send_json({"error": "缺少待下载的作品信息或链接"}, status=400)
                return

            created = []
            errors = []
            for link in links:
                try:
                    media = parse_douyin_url(link)
                    created.append(self.server.jobs.create_job(media))
                except Exception as exc:
                    errors.append({"source_url": link, "error": str(exc)})
            self._send_json({"jobs": created, "errors": errors})
            return

        if path == "/api/open-folder":
            if self.server.in_docker or not self._is_local_client():
                self._send_json({"error": "当前为 Docker 或远程访问模式，请使用“下载到本地”按钮保存文件"}, status=400)
                return

            rel = str(body.get("relative_path") or "").strip()
            base_dir = self.server.downloader.download_dir.resolve()
            if rel:
                target = (base_dir / rel).resolve()
                try:
                    target.relative_to(base_dir)
                except ValueError:
                    self._send_json({"error": "非法路径"}, status=403)
                    return
                if target.exists():
                    _open_in_file_manager(target, select_file=target.is_file())
                    self._send_json({"ok": True})
                    return
            base_dir.mkdir(parents=True, exist_ok=True)
            _open_in_file_manager(base_dir, select_file=False)
            self._send_json({"ok": True})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/history/"):
            entry_id = urllib.parse.unquote(path[len("/api/history/") :]).strip("/")
            deleted = self.server.downloader.history.delete(entry_id)
            self._send_json({"ok": deleted})
            return

        self._send_json({"error": "Not found"}, status=404)


def _is_port_in_use(host: str, port: int) -> bool:
    """Detect whether another process is already listening on the given port."""
    probe_hosts = ("127.0.0.1", "::1") if host in ("0.0.0.0", "::", "") else (host, "127.0.0.1", "::1")
    for check_host in probe_hosts:
        try:
            family = socket.AF_INET6 if ":" in check_host else socket.AF_INET
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.15)
                if probe.connect_ex((check_host, port)) == 0:
                    return True
        except OSError:
            continue

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, port))
            return False
        except OSError:
            return True


def _find_available_port(host: str, preferred_port: int) -> int:
    for port in range(preferred_port, preferred_port + 50):
        if not _is_port_in_use(host, port):
            return port
    return preferred_port


def run_server(
    download_dir: Path | str = "downloads",
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    downloader = DouyinDownloader(download_dir=download_dir)
    in_docker = _is_running_in_docker()
    actual_port = port if in_docker else _find_available_port(host, port)
    server = AppHTTPServer((host, actual_port), downloader)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{display_host}:{actual_port}"

    print("=" * 62)
    print("  抖音无水印原画质下载器 — 网页服务已启动")
    print(f"  监听地址：http://{host}:{actual_port}")
    if host == "0.0.0.0":
        print(f"  本机访问：{url}（局域网/手机可通过宿主机 IP:{actual_port} 访问）")
    print(f"  保存目录：{downloader.download_dir}")
    print("  支持双下载模式：内置服务器目录 & 浏览器弹出下载框直存本地")
    print("  按 Ctrl+C 可停止服务")
    print("=" * 62)

    if open_browser and not in_docker:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        server.server_close()
