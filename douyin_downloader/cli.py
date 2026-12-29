"""Command-line interface for Douyin watermark-free original-quality downloader."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .downloader import DownloadProgress, DouyinDownloader
from .parser import ParseError, extract_links, parse_douyin_url


def format_bytes(num: float) -> str:
    units = ["B", "KB", "MB", "GB"]
    size = float(num)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.2f} GB"


def _render_progress(progress: DownloadProgress) -> None:
    if progress.stage == "verifying":
        sys.stdout.write("\r  [校验中] 正在核验视频画质与完整性...                       ")
        sys.stdout.flush()
        return

    bar_width = 24
    filled = int(bar_width * progress.percent / 100.0)
    bar = "█" * filled + "░" * (bar_width - filled)
    speed = format_bytes(progress.speed_bps) + "/s" if progress.speed_bps > 0 else "--"
    total_str = format_bytes(progress.total_bytes) if progress.total_bytes > 0 else "未知大小"
    item_tag = f" ({progress.current_item}/{progress.total_items})" if progress.total_items > 1 else ""
    sys.stdout.write(
        f"\r  [{bar}] {progress.percent:5.1f}%  "
        f"{format_bytes(progress.downloaded_bytes)}/{total_str}  {speed}{item_tag}   "
    )
    sys.stdout.flush()


def process_text(text: str, downloader: DouyinDownloader, info_only: bool = False) -> int:
    """Extract all links from text, parse and optionally download each. Returns failure count."""
    links = extract_links(text)
    if not links:
        print("未识别到有效的抖音链接，请粘贴包含 v.douyin.com 或 douyin.com 的完整分享文案。")
        return 1

    print(f"共识别到 {len(links)} 个抖音链接：\n")
    failures = 0

    for idx, link in enumerate(links, start=1):
        print(f"[{idx}/{len(links)}] 正在解析：{link}")
        try:
            media = parse_douyin_url(link)
        except ParseError as exc:
            print(f"  ✗ 解析失败：{exc}\n")
            failures += 1
            continue

        kind_label = "图文" if media.media_type == "images" else "视频"
        print(f"  类型：{kind_label} | 作者：{media.author}")
        if media.title:
            preview = media.title.replace("\n", " ")
            if len(preview) > 70:
                preview = preview[:70] + "..."
            print(f"  标题：{preview}")
        size_hint = f" | 约 {format_bytes(media.estimated_size)}" if media.estimated_size else ""
        print(f"  画质：{media.quality_label}{size_hint}")

        if info_only:
            if media.media_type == "video":
                print(f"  直链：{media.video_url}\n")
            else:
                print(f"  图片数：{len(media.images)} 张\n")
            continue

        try:
            result = downloader.download(media, on_progress=_render_progress)
            sys.stdout.write("\r" + " " * 90 + "\r")
            sys.stdout.flush()
            spec_str = ""
            if result.inspection and result.inspection.width:
                insp = result.inspection
                spec_str = (
                    f" | 实测 {insp.width}×{insp.height} "
                    f"{insp.codec.upper()} {insp.fps}fps {insp.bitrate_kbps}kbps"
                )
            print(f"  ✓ 下载完成：{format_bytes(result.file_size)}{spec_str}")
            print(f"  保存路径：{result.saved_path}\n")
        except Exception as exc:
            sys.stdout.write("\n")
            print(f"  ✗ 下载失败：{exc}\n")
            failures += 1

    return failures


def run_interactive(downloader: DouyinDownloader) -> int:
    print("=" * 62)
    print("  抖音无水印原画质下载器 — 命令行交互模式")
    print(f"  保存目录：{downloader.download_dir}")
    print("  提示：直接粘贴抖音分享文案后回车（支持一次粘贴多条），输入 q 退出")
    print("=" * 62)

    while True:
        try:
            raw = input("\n请粘贴抖音链接或分享文案 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return 0

        if not raw:
            continue
        if raw.lower() in {"q", "quit", "exit"}:
            print("已退出。")
            return 0

        process_text(raw, downloader)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="g-downloader",
        description="抖音无水印原画质视频 & 图文下载器（支持本地网页界面与命令行双模式）",
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        help="抖音分享文案或链接（可传入多条；不传参数且不加 -i 时默认启动本地网页界面）",
    )
    parser.add_argument(
        "-f",
        "--file",
        type=str,
        help="从文本文件批量读取抖音分享文案或链接",
    )
    default_output = os.environ.get("DOWNLOAD_DIR", "downloads")
    default_host = os.environ.get("HOST", "127.0.0.1")
    try:
        default_port = int(os.environ.get("PORT", "8765"))
    except ValueError:
        default_port = 8765
    default_no_browser = os.environ.get("NO_BROWSER", "").strip().lower() in {"1", "true", "yes"}

    parser.add_argument(
        "-o",
        "--output",
        type=str,
        default=default_output,
        help="下载保存目录（默认：./downloads 或环境变量 DOWNLOAD_DIR）",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="进入命令行交互粘贴模式",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="仅解析展示视频信息与画质，不下载文件",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="启动本地网页版可视化下载界面",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=default_host,
        help="网页服务监听地址（默认：127.0.0.1 或环境变量 HOST）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help="网页服务端口（默认：8765 或环境变量 PORT，占用时自动顺延）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        default=default_no_browser,
        help="启动网页服务时不自动打开浏览器（也可通过环境变量 NO_BROWSER=1 设置）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    # Ensure UTF-8 console output on Windows terminals when possible.
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    args = build_arg_parser().parse_args(argv)
    downloader = DouyinDownloader(download_dir=Path(args.output))

    # Explicit web mode OR no CLI input provided -> launch local Web UI.
    if args.web or (not args.inputs and not args.file and not args.interactive):
        from .server import run_server

        run_server(
            download_dir=downloader.download_dir,
            host=args.host,
            port=args.port,
            open_browser=not args.no_browser,
        )
        return 0

    if args.interactive:
        return run_interactive(downloader)

    combined_parts: list[str] = []
    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            print(f"错误：找不到输入文件 {file_path}")
            return 1
        combined_parts.append(file_path.read_text(encoding="utf-8", errors="ignore"))
    if args.inputs:
        combined_parts.append("\n".join(args.inputs))

    failures = process_text("\n".join(combined_parts), downloader, info_only=args.info)
    return 0 if failures == 0 else 1
