import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from werkzeug.security import generate_password_hash

import extra_sources as es
from indexers import IndexerStore
from organizer import build_media_nfo, clean_subtitle_bytes, srt_to_vtt, write_nfo_and_poster
from scripts.privacy_check import scan as privacy_scan


class ExpandedSourcesTests(unittest.TestCase):
    def test_yts_parses_4k_and_1080p_torrents(self):
        payload = {
            "data": {
                "movies": [
                    {
                        "title_english": "Interstellar",
                        "year": 2014,
                        "torrents": [
                            {"quality": "2160p", "type": "bluray", "video_codec": "x265", "hash": "a" * 40, "size_bytes": 6_000_000_000, "seeds": 120},
                            {"quality": "1080p", "type": "web", "video_codec": "x264", "hash": "b" * 40, "size_bytes": 2_200_000_000, "seeds": 80},
                        ],
                    },
                    {
                        "title_english": "Interstellar",
                        "year": 1990,
                        "torrents": [{"quality": "1080p", "hash": "c" * 40, "size_bytes": 2_000_000_000, "seeds": 99}],
                    },
                ]
            }
        }
        with patch.object(es, "_read", return_value=json.dumps(payload).encode()):
            rows = es.yts({"title": "星际穿越", "original_title": "Interstellar", "year": "2014"})
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["seeders"] for r in rows], [120, 80])
        self.assertEqual(rows[0]["source"], "YTS")

    def test_nyaa_parses_rss_namespace_and_human_size(self):
        h = "d" * 40
        xml = (
            '<rss xmlns:nyaa="https://nyaa.si/xmlns/nyaa"><channel>'
            f'<item><title>[SubGroup] Frieren - 01 [1080p]</title>'
            f'<nyaa:infoHash>{h}</nyaa:infoHash>'
            '<nyaa:seeders>45</nyaa:seeders>'
            '<nyaa:size>1.5 GiB</nyaa:size></item>'
            '</channel></rss>'
        )
        with patch.object(es, "_read", return_value=xml.encode()):
            rows = es.nyaa({"title": "葬送的芙莉莲", "original_title": "Frieren", "media_type": "tv"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["hash"], h)
        self.assertEqual(rows[0]["seeders"], 45)
        self.assertEqual(rows[0]["size"], int(1.5 * 1024**3))
        self.assertEqual(rows[0]["media_type"], "tv")

    def test_dmhy_parses_magnet_enclosure(self):
        h = "e" * 40
        xml = (
            '<rss><channel>'
            f'<item><title>[字幕组] 芙莉莲 第01集 1080P</title>'
            f'<enclosure url="magnet:?xt=urn:btih:{h}&amp;dn=test" length="850000000" type="application/x-bittorrent"/></item>'
            '</channel></rss>'
        )
        with patch.object(es, "_read", return_value=xml.encode()):
            rows = es.dmhy({"title": "芙莉莲"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["hash"], h)
        self.assertEqual(rows[0]["source"], "动漫花园")

    def test_knaben_parses_json_hits(self):
        h = "f" * 40
        payload = {"hits": [{"title": "Dune Part Two 2024 2160p BluRay", "hash": h, "bytes": 15_000_000_000, "seeders": 320}]}
        with patch.object(es, "_post_json", return_value=json.dumps(payload).encode()):
            rows = es.knaben({"title": "沙丘2", "original_title": "Dune Part Two", "year": "2024"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["hash"], h)
        self.assertEqual(rows[0]["seeders"], 320)

    def test_custom_rss_indexer_queries_and_extracts_magnets(self):
        h = "1" * 40
        rss_xml = (
            f'<rss><channel><item><title>Demo Movie 2024 4K</title>'
            f'<enclosure url="magnet:?xt=urn:btih:{h}" length="4500000000"/></item></channel></rss>'
        ).encode()
        with tempfile.TemporaryDirectory() as td:
            store = IndexerStore(Path(td) / "indexers.json")
            store.add("我的RSS", "https://feed.example.org/rss?q={query}", "", kind="rss")
            fake_resp = Mock(status_code=200, content=rss_xml)
            with patch("indexers.requests.Session.get", return_value=fake_resp) as m_get:
                found = store.search_all({"title": "Demo Movie", "query": "Demo Movie", "year": "2024", "poster": ""})
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["hash"], h)
            self.assertEqual(found[0]["supplement"], "自定义 RSS")
            self.assertIn("Demo%20Movie", m_get.call_args.args[0])


class NfoSubtitleAndCleanupTests(unittest.TestCase):
    def test_build_nfo_and_write_nfo_poster(self):
        nfo = build_media_nfo("沙丘 & 续篇", year="2024", media_type="movie", summary="史诗科幻", rating="8.3").decode("utf-8")
        self.assertIn("<movie>", nfo)
        self.assertIn("<title>沙丘 &amp; 续篇</title>", nfo)
        self.assertIn("<year>2024</year>", nfo)

        ol = Mock()
        ol.files.return_value = []
        uploaded = []
        with patch("organizer.fetch_poster_bytes", return_value=b"\xff\xd8\xff" + b"0" * 300), \
             patch("organizer.upload_text_to_openlist", side_effect=lambda c, d, fn, data: uploaded.append(fn)):
            written = write_nfo_and_poster(ol, "/NAS/影视/电影/沙丘", "沙丘", "2024", "movie", "https://img9.doubanio.com/a.jpg")
        self.assertEqual(written, ["movie.nfo", "poster.jpg"])
        self.assertEqual(uploaded, ["movie.nfo", "poster.jpg"])

    def test_gbk_subtitle_cleaning_and_srt_to_vtt(self):
        raw_srt = (
            "1\r\n00:00:01,200 --> 00:00:03,500\r\n你好世界\r\n\r\n"
            "2\r\n00:00:04,000 --> 00:00:06,000\r\n本字幕由某公众号提供请勿用于商业\r\n"
        ).encode("gb18030")
        cleaned = clean_subtitle_bytes(raw_srt).decode("utf-8")
        self.assertIn("你好世界", cleaned)
        self.assertNotIn("公众号", cleaned)

        vtt = srt_to_vtt(raw_srt).decode("utf-8")
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertIn("00:00:01.200 --> 00:00:03.500", vtt)
        self.assertNotIn("公众号", vtt)


class PlaybackQrAndMcpRoutesTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.cfg_path = self.root / "config.json"
        self.cfg_path.write_text(json.dumps({
            "username": "admin",
            "session_secret": "test-secret",
            "password_hash": generate_password_hash("test-pass", method="pbkdf2:sha256:1000"),
            "quark_cookie": str(self.root / "quark.txt"),
            "openlist_url": "http://127.0.0.1:5244",
            "openlist_token": "tok",
            "nas_destination": "/NAS/影视/电影",
            "nas_tv_destination": "/NAS/影视/电视剧",
            "pansou_url": "",
        }), encoding="utf-8")
        os.environ["MOVIE_CONFIG"] = str(self.cfg_path)
        os.environ["MOVIE_DATA"] = str(self.root)
        os.environ["MOVIE_DISABLE_WORKERS"] = "1"
        import app as app_module
        self.module = importlib.reload(app_module)
        self.client = self.module.app.test_client()

    def tearDown(self):
        self.tempdir.cleanup()

    def login(self):
        r = self.client.post("/api/login", json={"password": "test-pass"})
        self.assertEqual(r.status_code, 200)
        return r.json["csrf"]

    def test_library_files_subtitles_and_qr(self):
        self.login()
        with patch.object(self.module.openlist, "files", return_value=[
            {"name": "Demo.mkv", "is_dir": False, "size": 1024},
            {"name": "Demo.zh.srt", "is_dir": False, "size": 512},
        ]):
            r = self.client.get("/api/library/files?path=/NAS/影视/电影/Demo")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json["files"]), 1)
        self.assertEqual(len(r.json["subtitles"]), 1)
        self.assertEqual(r.json["subtitles"][0]["name"], "Demo.zh.srt")

        qr = self.client.get("/api/qr?text=http://127.0.0.1:5244/dav/NAS")
        self.assertEqual(qr.status_code, 200)
        self.assertIn("image/svg+xml", qr.content_type)

        bad_qr = self.client.get("/api/qr?text=javascript:alert(1)")
        self.assertEqual(bad_qr.status_code, 400)

    def test_playback_progress_roundtrip(self):
        csrf = self.login()
        r = self.client.post("/api/playback/progress", json={
            "path": "/NAS/影视/电影/Demo/Demo.mkv",
            "title": "Demo",
            "position": 345,
            "duration": 7200,
        }, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200)
        g = self.client.get("/api/playback/progress")
        self.assertEqual(g.status_code, 200)
        self.assertEqual(g.json["items"][0]["position"], 345.0)

    def test_mcp_endpoint_lifecycle_and_tools(self):
        # Disabled by default -> 403
        r0 = self.client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(r0.status_code, 403)

        csrf = self.login()
        tok_resp = self.client.post("/api/mcp/token", json={"clear": False}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(tok_resp.status_code, 200)
        token = tok_resp.json["token"]
        self.assertTrue(token.startswith("yc_mcp_"))

        # Wrong token -> 401
        r1 = self.client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}, headers={"Authorization": "Bearer wrong"})
        self.assertEqual(r1.status_code, 401)

        # Valid token -> initialize & tools/list & watchlist add/list
        hdr = {"Authorization": f"Bearer {token}"}
        init = self.client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}, headers=hdr)
        self.assertEqual(init.status_code, 200)
        self.assertEqual(init.json["result"]["serverInfo"]["name"], "yingcang-mcp")

        tools = self.client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=hdr)
        tool_names = [t["name"] for t in tools.json["result"]["tools"]]
        self.assertIn("yingcang_search_media", tool_names)
        self.assertIn("yingcang_check_library", tool_names)

        add_w = self.client.post("/api/mcp", json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "yingcang_watchlist", "arguments": {"action": "add", "title": "黑客帝国", "year": "1999", "media_type": "movie"}},
        }, headers=hdr)
        self.assertEqual(add_w.status_code, 200)
        self.assertFalse(add_w.json["result"]["isError"])
        self.assertIn("黑客帝国", add_w.json["result"]["content"][0]["text"])

    def test_repo_privacy_gate_passes(self):
        self.assertEqual(privacy_scan(ROOT), [])


if __name__ == "__main__":
    unittest.main()
