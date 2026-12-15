import hashlib
import importlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from indexers import (
    IndexerStore,
    boost_magnet,
    parse_batch_magnets,
    parse_release_tags,
    parse_torrent_bytes,
    quality_score,
)
from services import OpenList, Quark, ServiceError
from werkzeug.security import generate_password_hash


def bencode(obj):
    if isinstance(obj, int):
        return b"i" + str(obj).encode() + b"e"
    if isinstance(obj, bytes):
        return str(len(obj)).encode() + b":" + obj
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        return str(len(b)).encode() + b":" + b
    if isinstance(obj, list):
        return b"l" + b"".join(bencode(x) for x in obj) + b"e"
    if isinstance(obj, dict):
        items = sorted((k.encode("utf-8") if isinstance(k, str) else k, v) for k, v in obj.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(type(obj))


class MultiJobQueueFixTests(unittest.TestCase):
    def test_ensure_quark_preserves_healthy_rotated_cookie_and_avoids_reload(self):
        client = OpenList("http://localhost", "tok")
        calls = []

        def fake_req(path, payload=None):
            calls.append(path)
            if path == "/api/admin/storage/list":
                return {"content": [{"id": 6, "mount_path": "/影视下载源/folder123"}]}
            if path == "/api/admin/storage/get?id=6":
                return {
                    "id": 6,
                    "mount_path": "/影视下载源/folder123",
                    "remark": "arthur-movie-web",
                    "status": "work",
                    "addition": json.dumps({"cookie": "__puus=rotated-fresh", "root_folder_id": "folder123"}),
                }
            return {}

        with patch.object(client, "request", side_effect=fake_req), patch("services.time.sleep"):
            mount = client.ensure_quark("folder123", "__puus=older-file-cookie")
        self.assertEqual(mount, "/影视下载源/folder123")
        self.assertNotIn("/api/admin/storage/update", calls)

        # Force sync or unhealthy status MUST update storage.
        calls.clear()
        with patch.object(client, "request", side_effect=fake_req), patch("services.time.sleep"):
            client.ensure_quark("folder123", "__puus=new-qr-cookie", force_cookie=True)
        self.assertIn("/api/admin/storage/update", calls)

    def test_find_file_retries_eventual_consistency(self):
        client = OpenList("http://localhost", "tok")
        with patch.object(
            client,
            "files",
            side_effect=[[], [{"name": "movie.mkv", "is_dir": False, "size": 5000}]],
        ) as listing, patch("services.time.sleep"):
            found = client.find_file("/影视下载源/abc", "movie.mkv", 5000, attempts=3, delay=0.01)
        self.assertEqual(found["name"], "movie.mkv")
        self.assertEqual(listing.call_count, 2)

    def test_quark_save_selected_scans_next_page_when_queued_item_shifted(self):
        cloud = Quark("unused")
        selected = {"share_id": "abc123456789", "fid": "target-fid", "filename": "movie.mkv", "size": 9000000, "parent_fid": "0"}
        page1 = [{"fid": f"other-{i}", "size": 100} for i in range(100)]
        page2 = [{"fid": "target-fid", "size": 9000000, "share_fid_token": "fresh-tok"}]
        with patch.object(cloud, "mkdir", return_value="dst"), \
                patch.object(cloud, "files", side_effect=[[], [{"fid": "saved-1", "file_name": "movie.mkv", "size": 9000000}]]), \
                patch.object(cloud, "share_token", return_value="st"), \
                patch.object(cloud, "shared_files", return_value=page1), \
                patch.object(cloud, "shared_page", return_value=page2), \
                patch.object(cloud, "request", return_value={"data": {"save_as": {"save_as_top_fids": ["saved-1"]}}}):
            self.assertEqual(cloud.save_selected(selected), ("saved-1", "dst", "movie.mkv"))


class IndexerAndTorrentTests(unittest.TestCase):
    def test_release_tags_and_quality_score_rank_4k_seeded_first(self):
        tags = parse_release_tags("Interstellar.2014.2160p.UHD.BluRay.REMUX.DV.HEVC.Atmos.中英双语.mkv")
        self.assertIn("4K", tags)
        self.assertIn("REMUX", tags)
        self.assertIn("DV", tags)
        self.assertIn("中字", tags)
        good = {"filename": "Movie.2024.2160p.REMUX.中字.mkv", "seeders": 20}
        dead = {"filename": "Movie.2024.720p.mkv", "seeders": 0}
        self.assertGreater(quality_score(good), quality_score(dead))

    def test_parse_torrent_bytes_single_and_multifile_and_rejects_traversal(self):
        info = {
            "name": "TestMovie.2024.1080p",
            "piece length": 16384,
            "pieces": b"\x00" * 20,
            "files": [
                {"length": 10000, "path": ["movie.mkv"]},
                {"length": 500, "path": ["subs", "zh.srt"]},
            ],
        }
        raw = bencode({
            "announce": "udp://tracker.opentrackr.org:1337/announce",
            "announce-list": [["http://127.0.0.1:8080/announce"]],
            "info": info,
        })
        parsed = parse_torrent_bytes(raw)
        self.assertEqual(parsed["hash"], hashlib.sha1(bencode(info)).hexdigest())
        self.assertEqual(parsed["size"], 10500)
        self.assertEqual(parsed["file_count"], 2)
        self.assertNotIn("127.0.0.1", parsed["magnet"])

        evil = bencode({"info": {"name": "x", "piece length": 16384, "pieces": b"\x00" * 20, "files": [{"length": 10, "path": ["..", "etc", "passwd"]}]}})
        with self.assertRaises(ServiceError):
            parse_torrent_bytes(evil)

    def test_boost_and_batch_magnets(self):
        h1 = "0123456789abcdef0123456789abcdef01234567"
        h2 = "abcdef0123456789abcdef0123456789abcdef01"
        boosted = boost_magnet("magnet:?xt=urn:btih:" + h1)
        self.assertIn("tracker.opentrackr.org", boosted)
        batch = parse_batch_magnets(f"magnet:?xt=urn:btih:{h1}\nmagnet:?xt=urn:btih:{h1}\nmagnet:?xt=urn:btih:{h2}")
        self.assertEqual([x["hash"] for x in batch], [h1, h2])

    def test_torznab_store_masks_apikey_parses_xml_and_cools_down_failures(self):
        with tempfile.TemporaryDirectory() as td:
            store = IndexerStore(Path(td) / "indexers.json")
            listed = store.add("Prowlarr", "http://192.168.1.10:9696/1/api", "secret-api-key")
            self.assertEqual(len(listed), 1)
            self.assertTrue(listed[0]["has_key"])
            self.assertNotIn("secret-api-key", json.dumps(listed))

            xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
              <channel>
                <item>
                  <title>Interstellar 2014 2160p BluRay x265 中英字幕</title>
                  <size>8000000000</size>
                  <torznab:attr name="seeders" value="42"/>
                  <torznab:attr name="peers" value="50"/>
                  <torznab:attr name="infohash" value="0123456789abcdef0123456789abcdef01234567"/>
                </item>
              </channel>
            </rss>"""
            fake_resp = Mock(status_code=200, text=xml)
            meta = {"title": "星际穿越", "query": "星际穿越", "year": "2014", "poster": "", "aliases": ["星际穿越"]}
            with patch("indexers.requests.Session.get", return_value=fake_resp):
                items = store.search_all(meta)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["seeders"], 42)
            self.assertEqual(items[0]["size"], 8000000000)
            self.assertIn("4K", items[0]["tags"])


class AppUpgradeEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        data = Path(cls.temp.name)
        (data / "cookie").write_text("__puus=test")
        config = {
            "session_secret": "test-only-session-secret",
            "password_hash": generate_password_hash("test-pass", method="pbkdf2:sha256:1000"),
            "quark_cookie": str(data / "cookie"),
            "openlist_url": "http://127.0.0.1:9",
            "openlist_token": "not-a-real-token",
            "nas_destination": "/NAS/影视/电影",
            "pansou_url": "",
        }
        (data / "config.json").write_text(json.dumps(config), encoding="utf-8")
        os.environ.update(MOVIE_DATA=str(data), MOVIE_CONFIG=str(data / "config.json"), MOVIE_DISABLE_WORKERS="1")
        cls.module = importlib.reload(sys.modules["app"]) if "app" in sys.modules else importlib.import_module("app")
        cls.module.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = self.module.app.test_client()
        self.module.jobs.clear()
        self.module.candidates.clear()
        self.module.magnet_probes.clear()
        self.module.login_attempts.clear()

    def login(self):
        r = self.client.post("/api/login", json={"password": "test-pass"})
        return r.get_json()["csrf"]

    def test_quark_failed_job_can_now_be_retried(self):
        csrf = self.login()
        self.module.jobs.append({"id": "q-fail-1", "title": "测试", "status": "failed", "engine": "quark", "error": "context canceled", "progress": 0})
        r = self.client.post("/api/jobs/q-fail-1/retry", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["job"]["status"], "queued")
        self.assertEqual(r.get_json()["job"]["error"], "")

    def test_torrent_upload_preloads_metadata_without_qbit_poll(self):
        csrf = self.login()
        raw = bencode({"info": {"name": "Sample.2024.1080p.mkv", "piece length": 16384, "pieces": b"\x00" * 20, "length": 4096000}})
        r = self.client.post(
            "/api/torrents/upload",
            data={"title": "样本影片", "file": (io.BytesIO(raw), "sample.torrent")},
            headers={"X-CSRF-Token": csrf},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["metadata"]["status"], "ready")
        self.assertEqual(body["metadata"]["file_count"], 1)
        cid = body["candidate"]["id"]
        # Subsequent metadata call returns cached instant result without touching qbit.
        with patch.object(self.module.qbit, "metadata", side_effect=AssertionError("should use preloaded metadata")):
            m = self.client.post(f"/api/magnets/{cid}/metadata", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(m.status_code, 200)
        self.assertEqual(m.get_json()["status"], "ready")

    def test_library_files_validates_nas_prefix_and_returns_stream_paths(self):
        self.login()
        bad = self.client.get("/api/library/files?path=/etc/passwd")
        self.assertEqual(bad.status_code, 400)
        with patch.object(self.module.openlist, "files", return_value=[{"name": "movie.2160p.mkv", "is_dir": False, "size": 9000000}, {"name": "readme.txt", "is_dir": False, "size": 10}]):
            ok = self.client.get("/api/library/files?path=/NAS/影视/电影/星际穿越（2014）")
        self.assertEqual(ok.status_code, 200)
        files = ok.get_json()["files"]
        self.assertEqual(len(files), 1)
        self.assertIn("4K", files[0]["tags"])
        self.assertTrue(files[0]["stream_path"].startswith("/d/"))


if __name__ == "__main__":
    unittest.main()
