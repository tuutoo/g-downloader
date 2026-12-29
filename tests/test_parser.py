"""Unit tests for Douyin link extraction, filename sanitization, and router data parsing."""

from __future__ import annotations

import json
import unittest

from douyin_downloader.downloader import build_base_name, sanitize_filename
from douyin_downloader.parser import DouyinMedia, ParseError, _extract_router_data, extract_links
from douyin_downloader.server import ExportManager, _build_content_disposition


class TestParserAndUtils(unittest.TestCase):
    def test_extract_links_from_share_text(self) -> None:
        text = (
            "5.84 复制打开抖音，看看【Muse的作品】Muse 跳舞啦 背上的小爱心亮起来，"
            "就忍不住想跳... https://v.douyin.com/V8FmwWwS1Cg/ C@u.fo :3pm 05/30 ATl:/"
        )
        self.assertEqual(extract_links(text), ["https://v.douyin.com/V8FmwWwS1Cg/"])

    def test_extract_multiple_deduplicated_links(self) -> None:
        text = """
        第一条 https://v.douyin.com/AAA111/ 分享文案
        重复一条 https://v.douyin.com/AAA111/
        第二条 https://www.douyin.com/video/7723564323976629539，不错！
        第三条 https://www.douyin.com/jingxuan?modal_id=7723564323976629539
        """
        links = extract_links(text)
        self.assertEqual(
            links,
            [
                "https://v.douyin.com/AAA111/",
                "https://www.douyin.com/video/7723564323976629539",
                "https://www.douyin.com/jingxuan?modal_id=7723564323976629539",
            ],
        )

    def test_extract_raw_aweme_id(self) -> None:
        self.assertEqual(
            extract_links("7723564323976629539"),
            ["https://www.iesdouyin.com/share/video/7723564323976629539/"],
        )

    def test_sanitize_filename(self) -> None:
        raw = '  Muse: 跳舞/啦?* "测试" <1>...\n  '
        cleaned = sanitize_filename(raw)
        self.assertEqual(cleaned, "Muse 跳舞啦 测试 1")

    def test_build_base_name(self) -> None:
        media = DouyinMedia(
            aweme_id="7723564323976629539",
            media_type="video",
            title="Muse 跳舞啦💗 #可爱",
            author="Muse",
        )
        self.assertEqual(build_base_name(media), "Muse_Muse 跳舞啦💗 #可爱")

    def test_extract_router_data(self) -> None:
        payload = {"loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": []}}}}
        html = f"<html><script>window._ROUTER_DATA = {json.dumps(payload)}</script></html>"
        self.assertEqual(_extract_router_data(html), payload)

    def test_extract_router_data_missing_raises(self) -> None:
        with self.assertRaises(ParseError):
            _extract_router_data("<html><body>empty</body></html>")

    def test_content_disposition_utf8(self) -> None:
        header = _build_content_disposition("Muse_跳舞.mp4", "douyin_123.mp4")
        self.assertIn('attachment; filename="douyin_123.mp4"', header)
        self.assertIn("filename*=UTF-8''Muse_%E8%B7%B3%E8%88%9E.mp4", header)

    def test_export_manager_register_and_lookup(self) -> None:
        mgr = ExportManager()
        video = DouyinMedia(aweme_id="123456", media_type="video", title="测试", author="作者")
        token, filename = mgr.register(video)
        self.assertEqual(filename, "作者_测试.mp4")
        found = mgr.get(token)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found[0].aweme_id, "123456")

        imgs = DouyinMedia(aweme_id="789", media_type="images", title="图集", author="作者")
        _, zip_name = mgr.register(imgs)
        self.assertEqual(zip_name, "作者_图集.zip")


if __name__ == "__main__":
    unittest.main()
