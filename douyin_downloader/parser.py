"""Douyin link extractor and share-page metadata/stream parser."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Any

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.4 Mobile/15E148 Safari/604.1"
)

URL_PATTERN = re.compile(
    r"https?://(?:[a-zA-Z0-9-]+\.)*(?:douyin\.com|iesdouyin\.com)/[^\s\"'<>，。！？、）】\]]+",
    re.IGNORECASE,
)

AWEME_ID_PATTERNS = [
    re.compile(r"/(?:video|note|slides)/(\d{15,25})"),
    re.compile(r"[?&]modal_id=(\d{15,25})"),
    re.compile(r"[?&]item_ids=(\d{15,25})"),
]

RAW_ID_PATTERN = re.compile(r"^\d{15,25}$")
ROUTER_DATA_PATTERN = re.compile(
    r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>",
    re.DOTALL,
)

# Probed in parallel to reliably find the highest available unwatermarked stream.
# Note: ratio=origin on aweme.snssdk.com falls back to 720p, whereas explicit
# high ratios (2160p/1440p/1080p) return the true native highest stream.
QUALITY_PROBES = [
    ("4K (2160p)", "2160p"),
    ("2K (1440p)", "1440p"),
    ("1080p", "1080p"),
    ("720p", "720p"),
]


class ParseError(Exception):
    """Raised when a Douyin link cannot be parsed or is inaccessible."""


@dataclass
class ImageItem:
    url: str
    width: int = 0
    height: int = 0


@dataclass
class DouyinMedia:
    aweme_id: str
    media_type: str  # "video" or "images"
    title: str
    author: str
    author_id: str = ""
    cover_url: str = ""
    source_url: str = ""
    share_url: str = ""
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    video_uri: str = ""
    video_url: str = ""
    quality_label: str = ""
    estimated_size: int = 0
    images: list[ImageItem] = field(default_factory=list)
    music_url: str = ""
    music_title: str = ""
    create_time: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration_sec"] = round(self.duration_ms / 1000.0, 1) if self.duration_ms else 0
        data["image_count"] = len(self.images)
        return data


def extract_links(text: str) -> list[str]:
    """Extract and deduplicate Douyin URLs (or raw aweme IDs) from arbitrary pasted text."""
    if not text or not text.strip():
        return []

    found: list[str] = []
    seen: set[str] = set()

    for match in URL_PATTERN.findall(text):
        cleaned = match.rstrip(".,;:!?)]}，。；：！？）】》")
        if cleaned not in seen:
            seen.add(cleaned)
            found.append(cleaned)

    if not found:
        for line in text.splitlines():
            token = line.strip()
            if RAW_ID_PATTERN.match(token):
                url = f"https://www.iesdouyin.com/share/video/{token}/"
                if url not in seen:
                    seen.add(url)
                    found.append(url)

    return found


def _extract_aweme_id(url: str) -> tuple[str | None, str]:
    """Extract aweme_id and inferred type ('video' or 'note') from a URL."""
    for pat in AWEME_ID_PATTERNS:
        m = pat.search(url)
        if m:
            kind = "note" if ("/note/" in url or "/slides/" in url) else "video"
            return m.group(1), kind
    return None, "video"


def _http_get_text(url: str, timeout: int = 15) -> tuple[str, str]:
    """Perform a standard mobile HTTP GET and return (final_url, html_text)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": MOBILE_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return final_url, raw.decode(charset, errors="ignore")
    except urllib.error.HTTPError as exc:
        raise ParseError(f"请求抖音页面失败（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        raise ParseError(f"网络连接失败：{exc.reason}") from exc
    except TimeoutError as exc:
        raise ParseError("请求抖音页面超时，请检查网络连接后重试") from exc


def _extract_router_data(html: str) -> dict[str, Any]:
    match = ROUTER_DATA_PATTERN.search(html)
    if not match:
        lower = html.lower()
        if any(k in lower for k in ("captcha", "verify", "secsdk", "ttwid", "滑动验证")):
            raise ParseError("抖音触发了人机验证/风控拦截，请稍后重试或更换网络环境")
        raise ParseError("未能在分享页面中找到作品数据，链接可能已失效或格式不受支持")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ParseError(f"解析页面 JSON 数据失败：{exc}") from exc


def _find_video_info_res(router_data: dict[str, Any]) -> dict[str, Any]:
    loader = router_data.get("loaderData") or {}
    for value in loader.values():
        if isinstance(value, dict) and "videoInfoRes" in value:
            res = value["videoInfoRes"]
            if isinstance(res, dict):
                return res
    raise ParseError("页面中不包含作品详情（videoInfoRes），可能不是有效的视频或图文链接")


def _probe_stream(label: str, url: str, timeout: int = 12) -> dict[str, Any] | None:
    """Send a HEAD request (with Range GET fallback) to resolve CDN URL and exact file size."""
    headers = {
        "User-Agent": MOBILE_UA,
        "Accept": "*/*",
    }
    try:
        req = urllib.request.Request(url, headers=headers, method="HEAD")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                return None
            length_str = resp.headers.get("Content-Length")
            size = int(length_str) if length_str and length_str.isdigit() else 0
            return {
                "label": label,
                "probe_url": url,
                "final_url": resp.geturl(),
                "size": size,
                "content_type": ctype,
            }
    except Exception:
        # Some CDN edges reject HEAD; fall back to a 1-byte Range GET.
        try:
            req = urllib.request.Request(
                url,
                headers={**headers, "Range": "bytes=0-0"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    return None
                content_range = resp.headers.get("Content-Range") or ""
                size = 0
                if "/" in content_range:
                    total_part = content_range.rsplit("/", 1)[-1]
                    if total_part.isdigit():
                        size = int(total_part)
                if size == 0:
                    length_str = resp.headers.get("Content-Length")
                    if length_str and length_str.isdigit():
                        size = int(length_str)
                return {
                    "label": label,
                    "probe_url": url,
                    "final_url": resp.geturl(),
                    "size": size,
                    "content_type": ctype,
                }
        except Exception:
            return None


def _select_best_video_stream(
    video_data: dict[str, Any],
    timeout: int = 12,
) -> tuple[str, str, int, str]:
    """Return (best_url, quality_label, estimated_size, video_uri) for the highest quality stream."""
    play_addr = video_data.get("play_addr") or {}
    uri = play_addr.get("uri") or ""
    url_list = play_addr.get("url_list") or []

    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    # 1. If bit_rate list is populated, inspect its highest-bitrate unwatermarked streams first.
    bit_rates = video_data.get("bit_rate") or []
    if isinstance(bit_rates, list) and bit_rates:
        sorted_br = sorted(
            bit_rates,
            key=lambda b: (
                int((b.get("play_addr") or {}).get("width") or 0)
                * int((b.get("play_addr") or {}).get("height") or 0),
                int(b.get("bit_rate") or 0),
                int((b.get("play_addr") or {}).get("data_size") or 0),
            ),
            reverse=True,
        )
        for entry in sorted_br[:2]:
            p = entry.get("play_addr") or {}
            urls = p.get("url_list") or []
            if urls:
                clean_u = urls[0].replace("playwm", "play")
                if clean_u not in seen_urls:
                    seen_urls.add(clean_u)
                    gear = entry.get("gear_name") or "bit_rate"
                    candidates.append((f"原画 ({gear})", clean_u))

    # 2. Construct explicit high-ratio unwatermarked play endpoints from video_id (uri).
    if uri:
        for label, ratio in QUALITY_PROBES:
            probe_url = (
                f"https://aweme.snssdk.com/aweme/v1/play/"
                f"?video_id={urllib.parse.quote(uri)}&ratio={ratio}&line=0"
            )
            if probe_url not in seen_urls:
                seen_urls.add(probe_url)
                candidates.append((label, probe_url))

    # 3. Fallback: play_addr.url_list[0] with playwm -> play.
    if url_list:
        fallback_u = url_list[0].replace("playwm", "play")
        if fallback_u not in seen_urls:
            seen_urls.add(fallback_u)
            candidates.append(("默认无水印", fallback_u))

    if not candidates:
        raise ParseError("未找到可用的视频播放地址")

    # Probe candidates concurrently so we always get the largest / highest-quality stream quickly.
    probed: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool:
        future_map = {
            pool.submit(_probe_stream, label, url, timeout): idx
            for idx, (label, url) in enumerate(candidates)
        }
        results_with_order: list[tuple[int, dict[str, Any]]] = []
        for future in as_completed(future_map):
            res = future.result()
            if res is not None:
                results_with_order.append((future_map[future], res))

    if not results_with_order:
        # All probes failed; still return the best constructed URL so download can attempt direct GET.
        return candidates[0][1], candidates[0][0], 0, uri

    # Sort by largest file size first; break ties by preference order (earlier = higher resolution).
    results_with_order.sort(key=lambda pair: (-pair[1]["size"], pair[0]))
    best = results_with_order[0][1]

    # Friendly quality label based on declared native resolution if available.
    width = int(video_data.get("width") or 0)
    height = int(video_data.get("height") or 0)
    short_edge = min(width, height) if width and height else 0
    if short_edge >= 2160:
        quality_label = f"原画 4K ({width}×{height})"
    elif short_edge >= 1440:
        quality_label = f"原画 2K ({width}×{height})"
    elif short_edge >= 1080:
        quality_label = f"原画 1080P ({width}×{height})"
    elif short_edge >= 720:
        quality_label = f"高清 720P ({width}×{height})"
    elif width and height:
        quality_label = f"原画 ({width}×{height})"
    else:
        quality_label = f"无水印 ({best['label']})"

    # Return the stable probe_url (aweme.snssdk.com) or direct CDN URL:
    # We store final_url for immediate download and keep video_uri so downloader can refresh if expired.
    return best["final_url"], quality_label, best["size"], uri


def _pick_best_image_url(url_list: list[str]) -> str:
    """Prefer jpeg/png unwatermarked image URLs over webp when multiple URLs exist."""
    if not url_list:
        return ""
    for u in url_list:
        lower = u.lower()
        if any(ext in lower for ext in (".jpeg", ".jpg", ".png")) and "webp" not in lower:
            return u
    return url_list[0]


def _pick_first_url(obj: Any) -> str:
    if isinstance(obj, dict):
        urls = obj.get("url_list") or []
        if urls:
            return str(urls[0])
    return ""


def parse_douyin_url(raw_input: str, timeout: int = 15) -> DouyinMedia:
    """Parse a single Douyin share text, short URL, or video/note URL into DouyinMedia."""
    links = extract_links(raw_input)
    if not links:
        raise ParseError("未在输入内容中识别到有效的抖音链接")

    source_url = links[0]
    aweme_id, hinted_kind = _extract_aweme_id(source_url)

    # If the user gave a desktop douyin.com URL directly, fetch the mobile share page directly
    # because desktop douyin.com requires JS/cookies whereas iesdouyin.com/share/ serves SSR data.
    fetch_url = source_url
    parsed = urllib.parse.urlparse(source_url)
    host = (parsed.hostname or "").lower()
    if aweme_id and host.endswith("douyin.com") and host != "v.douyin.com" and "iesdouyin.com" not in host:
        segment = "note" if hinted_kind == "note" else "video"
        fetch_url = f"https://www.iesdouyin.com/share/{segment}/{aweme_id}/"

    final_url, html = _http_get_text(fetch_url, timeout=timeout)

    # If short link redirected to desktop www.douyin.com instead of iesdouyin.com, re-fetch mobile share page.
    final_host = (urllib.parse.urlparse(final_url).hostname or "").lower()
    resolved_id, resolved_kind = _extract_aweme_id(final_url)
    if resolved_id:
        aweme_id = resolved_id
    if "iesdouyin.com" not in final_host and aweme_id:
        segment = "note" if resolved_kind == "note" else "video"
        final_url, html = _http_get_text(
            f"https://www.iesdouyin.com/share/{segment}/{aweme_id}/",
            timeout=timeout,
        )

    router_data = _extract_router_data(html)
    video_info_res = _find_video_info_res(router_data)
    item_list = video_info_res.get("item_list") or []

    if not item_list:
        filter_list = video_info_res.get("filter_list") or []
        if filter_list and isinstance(filter_list[0], dict):
            reason = filter_list[0].get("detail_msg") or filter_list[0].get("notice") or "作品不可访问"
            raise ParseError(f"无法获取该作品：{reason}")
        raise ParseError("该作品不存在、已被删除或设为私密")

    item = item_list[0]
    actual_id = str(item.get("aweme_id") or aweme_id or "")
    desc = str(item.get("desc") or "").strip()
    author_obj = item.get("author") or {}
    author = str(author_obj.get("nickname") or "未知作者").strip()
    author_id = str(author_obj.get("unique_id") or author_obj.get("short_id") or "").strip()
    create_time = int(item.get("create_time") or 0)

    music_obj = item.get("music") or {}
    music_url = _pick_first_url(music_obj.get("play_url"))
    music_title = str(music_obj.get("title") or "").strip()

    # Check if this is an image-note (图文作品)
    raw_images = item.get("images") or []
    if isinstance(raw_images, list) and len(raw_images) > 0:
        images: list[ImageItem] = []
        for img in raw_images:
            if not isinstance(img, dict):
                continue
            u = _pick_best_image_url(img.get("url_list") or [])
            if u:
                images.append(
                    ImageItem(
                        url=u,
                        width=int(img.get("width") or 0),
                        height=int(img.get("height") or 0),
                    )
                )
        cover_url = images[0].url if images else _pick_first_url((item.get("video") or {}).get("cover"))
        return DouyinMedia(
            aweme_id=actual_id,
            media_type="images",
            title=desc,
            author=author,
            author_id=author_id,
            cover_url=cover_url,
            source_url=source_url,
            share_url=final_url,
            width=images[0].width if images else 0,
            height=images[0].height if images else 0,
            quality_label=f"无水印原图 ({len(images)} 张)",
            images=images,
            music_url=music_url,
            music_title=music_title,
            create_time=create_time,
        )

    # Otherwise, standard video work
    video_data = item.get("video") or {}
    cover_url = (
        _pick_first_url(video_data.get("origin_cover"))
        or _pick_first_url(video_data.get("cover"))
        or _pick_first_url(video_data.get("dynamic_cover"))
    )
    duration_ms = int(video_data.get("duration") or item.get("duration") or 0)
    width = int(video_data.get("width") or 0)
    height = int(video_data.get("height") or 0)

    video_url, quality_label, estimated_size, video_uri = _select_best_video_stream(
        video_data,
        timeout=timeout,
    )

    return DouyinMedia(
        aweme_id=actual_id,
        media_type="video",
        title=desc,
        author=author,
        author_id=author_id,
        cover_url=cover_url,
        source_url=source_url,
        share_url=final_url,
        duration_ms=duration_ms,
        width=width,
        height=height,
        video_uri=video_uri,
        video_url=video_url,
        quality_label=quality_label,
        estimated_size=estimated_size,
        music_url=music_url,
        music_title=music_title,
        create_time=create_time,
    )
