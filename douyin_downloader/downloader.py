"""Streaming downloader, filename sanitization, ffprobe verification, and history store."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .parser import MOBILE_UA, DouyinMedia, ParseError, parse_douyin_url

ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WHITESPACE_RE = re.compile(r"\s+")
CHUNK_SIZE = 256 * 1024  # 256 KB


@dataclass
class DownloadProgress:
    downloaded_bytes: int = 0
    total_bytes: int = 0
    percent: float = 0.0
    speed_bps: float = 0.0
    current_item: int = 1
    total_items: int = 1
    stage: str = "downloading"


@dataclass
class MediaInspection:
    width: int = 0
    height: int = 0
    codec: str = ""
    fps: float = 0.0
    duration_sec: float = 0.0
    bitrate_kbps: int = 0


@dataclass
class DownloadResult:
    aweme_id: str
    media_type: str
    author: str
    title: str
    saved_path: str
    saved_files: list[str] = field(default_factory=list)
    file_size: int = 0
    quality_label: str = ""
    cover_url: str = ""
    source_url: str = ""
    downloaded_at: str = ""
    inspection: MediaInspection | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Clean a string into a safe Windows/POSIX filename stem."""
    cleaned = ILLEGAL_FILENAME_CHARS.sub("", name or "")
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip()
    cleaned = cleaned.rstrip(". ")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(". ")
    return cleaned or "douyin_media"


def build_base_name(media: DouyinMedia) -> str:
    """Format output base name as '作者_标题' (with safe fallback)."""
    author = sanitize_filename(media.author, max_len=24)
    # Remove excessive newlines/hashtags only if needed; keep original readable title up to 54 chars.
    title_raw = (media.title or "").replace("\r", " ").replace("\n", " ").strip()
    title = sanitize_filename(title_raw, max_len=54) if title_raw else ""

    if author and title:
        return sanitize_filename(f"{author}_{title}", max_len=80)
    if author and media.aweme_id:
        return sanitize_filename(f"{author}_{media.aweme_id}", max_len=80)
    return sanitize_filename(media.aweme_id or "douyin_video", max_len=80)


def _unique_path(directory: Path, stem: str, suffix: str, aweme_id: str) -> Path:
    """Return a clean path; append short aweme_id or counter if a different file exists."""
    candidate = directory / f"{stem}{suffix}"
    if not candidate.exists():
        return candidate

    short_id = aweme_id[-6:] if len(aweme_id) >= 6 else aweme_id
    if short_id:
        with_id = directory / f"{stem}_{short_id}{suffix}"
        if not with_id.exists():
            return with_id

    index = 2
    while True:
        numbered = directory / f"{stem} ({index}){suffix}"
        if not numbered.exists():
            return numbered
        index += 1


def _unique_dir(directory: Path, stem: str, aweme_id: str) -> Path:
    candidate = directory / stem
    if not candidate.exists():
        return candidate
    short_id = aweme_id[-6:] if len(aweme_id) >= 6 else aweme_id
    if short_id:
        with_id = directory / f"{stem}_{short_id}"
        if not with_id.exists():
            return with_id
    index = 2
    while True:
        numbered = directory / f"{stem} ({index})"
        if not numbered.exists():
            return numbered
        index += 1


def inspect_video_file(file_path: Path) -> MediaInspection | None:
    """Use ffprobe (if available) to verify actual resolution, codec, fps, and bitrate."""
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin or not file_path.exists():
        return None

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,codec_name,r_frame_rate:format=duration,bit_rate",
        "-of",
        "json",
        str(file_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        if not streams:
            return None
        st = streams[0]
        fps = 0.0
        rate = st.get("r_frame_rate") or "0/1"
        if "/" in rate:
            num, den = rate.split("/", 1)
            if float(den) > 0:
                fps = round(float(num) / float(den), 2)
        duration = float(fmt.get("duration") or 0.0)
        bitrate = int(int(fmt.get("bit_rate") or 0) / 1000)
        return MediaInspection(
            width=int(st.get("width") or 0),
            height=int(st.get("height") or 0),
            codec=str(st.get("codec_name") or ""),
            fps=fps,
            duration_sec=round(duration, 2),
            bitrate_kbps=bitrate,
        )
    except Exception:
        return None


def _guess_image_ext(url: str, content_type: str) -> str:
    ctype = (content_type or "").lower()
    if "png" in ctype:
        return ".png"
    if "webp" in ctype:
        return ".webp"
    if "jpeg" in ctype or "jpg" in ctype:
        return ".jpg"
    lower_url = url.lower()
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        if ext in lower_url:
            return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


class HistoryStore:
    """Thread-safe JSON persistence for download history inside downloads/.history.json."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir
        self.history_file = download_dir / ".history.json"
        self._lock = threading.Lock()

    def _read_all(self) -> list[dict[str, Any]]:
        if not self.history_file.exists():
            return []
        try:
            data = json.loads(self.history_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_all(self, entries: list[dict[str, Any]]) -> None:
        self.download_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.history_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.history_file)

    def add(self, result: DownloadResult) -> dict[str, Any]:
        entry = result.to_dict()
        entry["id"] = f"{result.aweme_id}_{int(time.time() * 1000)}"
        with self._lock:
            entries = self._read_all()
            entries.insert(0, entry)
            entries = entries[:200]
            self._write_all(entries)
        return entry

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            entries = self._read_all()
        enriched: list[dict[str, Any]] = []
        for item in entries:
            saved = item.get("saved_path") or ""
            p = Path(saved) if saved else None
            exists = bool(p and p.exists())
            rel_path = ""
            if exists and p is not None:
                try:
                    rel_path = p.resolve().relative_to(self.download_dir.resolve()).as_posix()
                except ValueError:
                    rel_path = ""
            enriched.append({**item, "exists": exists, "relative_path": rel_path})
        return enriched

    def delete(self, entry_id: str) -> bool:
        with self._lock:
            entries = self._read_all()
            new_entries = [e for e in entries if e.get("id") != entry_id]
            if len(new_entries) == len(entries):
                return False
            self._write_all(new_entries)
            return True


class DouyinDownloader:
    """Downloads watermark-free original-quality videos and image notes to disk."""

    def __init__(self, download_dir: str | Path = "downloads", timeout: int = 30) -> None:
        self.download_dir = Path(download_dir).resolve()
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.history = HistoryStore(self.download_dir)

    def _stream_to_file(
        self,
        url: str,
        target_path: Path,
        on_progress: Callable[[DownloadProgress], None] | None = None,
        current_item: int = 1,
        total_items: int = 1,
    ) -> tuple[int, str]:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": MOBILE_UA,
                "Accept": "*/*",
                "Referer": "https://www.douyin.com/",
            },
        )
        part_path = target_path.with_name(target_path.name + ".part")
        start_time = time.monotonic()
        downloaded = 0

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ctype = resp.headers.get("Content-Type") or ""
                if "text/html" in ctype.lower():
                    raise ParseError("下载链接已过期或被拒绝，请重新解析链接")
                length_str = resp.headers.get("Content-Length")
                total = int(length_str) if length_str and length_str.isdigit() else 0

                target_path.parent.mkdir(parents=True, exist_ok=True)
                with open(part_path, "wb") as fp:
                    while True:
                        chunk = resp.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        fp.write(chunk)
                        downloaded += len(chunk)
                        if on_progress:
                            elapsed = max(time.monotonic() - start_time, 0.001)
                            pct = (downloaded / total * 100.0) if total > 0 else 0.0
                            on_progress(
                                DownloadProgress(
                                    downloaded_bytes=downloaded,
                                    total_bytes=total,
                                    percent=round(min(pct, 100.0), 1),
                                    speed_bps=downloaded / elapsed,
                                    current_item=current_item,
                                    total_items=total_items,
                                    stage="downloading",
                                )
                            )
            os.replace(part_path, target_path)
            return downloaded, ctype
        except Exception:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise

    def download(
        self,
        media: DouyinMedia,
        on_progress: Callable[[DownloadProgress], None] | None = None,
        record_history: bool = True,
    ) -> DownloadResult:
        """Download a parsed DouyinMedia (video or image note) to self.download_dir."""
        self.download_dir.mkdir(parents=True, exist_ok=True)
        base_name = build_base_name(media)

        if media.media_type == "images":
            result = self._download_images(media, base_name, on_progress)
        else:
            result = self._download_video(media, base_name, on_progress)

        if record_history:
            self.history.add(result)
        return result

    def _download_video(
        self,
        media: DouyinMedia,
        base_name: str,
        on_progress: Callable[[DownloadProgress], None] | None,
    ) -> DownloadResult:
        target = _unique_path(self.download_dir, base_name, ".mp4", media.aweme_id)
        download_url = media.video_url

        try:
            size, _ = self._stream_to_file(download_url, target, on_progress=on_progress)
        except (urllib.error.HTTPError, ParseError):
            # Signed CDN URL may have expired between parse and download; refresh via aweme_id or video_uri.
            if media.video_uri:
                fresh_url = (
                    f"https://aweme.snssdk.com/aweme/v1/play/"
                    f"?video_id={urllib.parse.quote(media.video_uri)}&ratio=2160p&line=0"
                )
                size, _ = self._stream_to_file(fresh_url, target, on_progress=on_progress)
            elif media.source_url:
                refreshed = parse_douyin_url(media.source_url)
                size, _ = self._stream_to_file(refreshed.video_url, target, on_progress=on_progress)
            else:
                raise

        if on_progress:
            on_progress(
                DownloadProgress(
                    downloaded_bytes=size,
                    total_bytes=size,
                    percent=100.0,
                    speed_bps=0.0,
                    stage="verifying",
                )
            )

        inspection = inspect_video_file(target)
        quality_label = media.quality_label
        if inspection and inspection.width and inspection.height:
            short_edge = min(inspection.width, inspection.height)
            tier = "4K" if short_edge >= 2160 else "2K" if short_edge >= 1440 else "1080P" if short_edge >= 1080 else f"{short_edge}P"
            quality_label = f"原画 {tier} ({inspection.width}×{inspection.height})"

        return DownloadResult(
            aweme_id=media.aweme_id,
            media_type="video",
            author=media.author,
            title=media.title,
            saved_path=str(target),
            saved_files=[str(target)],
            file_size=size,
            quality_label=quality_label,
            cover_url=media.cover_url,
            source_url=media.source_url,
            downloaded_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            inspection=inspection,
        )

    def _download_images(
        self,
        media: DouyinMedia,
        base_name: str,
        on_progress: Callable[[DownloadProgress], None] | None,
    ) -> DownloadResult:
        if not media.images:
            raise ParseError("该图文作品未包含可下载的图片")

        folder = _unique_dir(self.download_dir, base_name, media.aweme_id)
        folder.mkdir(parents=True, exist_ok=True)

        total_items = len(media.images) + (1 if media.music_url else 0)
        saved_files: list[str] = []
        total_size = 0

        for idx, img in enumerate(media.images, start=1):
            temp_ext = _guess_image_ext(img.url, "")
            target = folder / f"{idx:02d}{temp_ext}"
            size, ctype = self._stream_to_file(
                img.url,
                target,
                on_progress=on_progress,
                current_item=idx,
                total_items=total_items,
            )
            real_ext = _guess_image_ext(img.url, ctype)
            if real_ext != temp_ext:
                final_target = folder / f"{idx:02d}{real_ext}"
                os.replace(target, final_target)
                target = final_target
            saved_files.append(str(target))
            total_size += size

        # Also save background audio if available
        if media.music_url:
            bgm_path = folder / "bgm.mp3"
            try:
                bgm_size, _ = self._stream_to_file(
                    media.music_url,
                    bgm_path,
                    on_progress=on_progress,
                    current_item=total_items,
                    total_items=total_items,
                )
                saved_files.append(str(bgm_path))
                total_size += bgm_size
            except Exception:
                # Non-fatal if BGM stream is unavailable
                pass

        return DownloadResult(
            aweme_id=media.aweme_id,
            media_type="images",
            author=media.author,
            title=media.title,
            saved_path=str(folder),
            saved_files=saved_files,
            file_size=total_size,
            quality_label=f"无水印原图 ({len(media.images)} 张)",
            cover_url=media.cover_url,
            source_url=media.source_url,
            downloaded_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            inspection=None,
        )
