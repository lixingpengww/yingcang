import importlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from baidu import (
    BAIDU_SAVE_DIR,
    Baidu,
    BaiduWorkflow,
    parse_baidu_share,
    parse_cookie_input,
    validate_baidu_path,
)
from scheduling import next_download, next_export, next_start, queue_details
from services import OpenList, Searcher, ServiceError
from werkzeug.security import generate_password_hash


class BaiduParsingAndClientTests(unittest.TestCase):
    def test_parse_baidu_share_variants_and_full_text(self):
        self.assertEqual(
            parse_baidu_share("链接：https://pan.baidu.com/s/1AbCdEfGhI 提取码：a1b2"),
            ("AbCdEfGhI", "a1b2", "https://pan.baidu.com/s/1AbCdEfGhI"),
        )
        self.assertEqual(
            parse_baidu_share("https://yun.baidu.com/share/init?surl=XyZ12345&pwd=9k8m"),
            ("XyZ12345", "9k8m", "https://pan.baidu.com/s/1XyZ12345"),
        )
        self.assertEqual(
            parse_baidu_share("https://pan.baidu.com/s/1AbCdEfGhI?pwd=1111", "2222"),
            ("AbCdEfGhI", "2222", "https://pan.baidu.com/s/1AbCdEfGhI"),
        )

    def test_parse_baidu_share_rejects_untrusted_hosts_ports_and_credentials(self):
        bad_inputs = [
            "https://pan.baidu.com.evil.test/s/1AbCdEfGhI",
            "https://pan.baidu.com:8443/s/1AbCdEfGhI",
            "https://user:pass@pan.baidu.com/s/1AbCdEfGhI",
            "http://127.0.0.1/s/1AbCdEfGhI",
            "https://pan.baidu.com/s/abc",
            "https://pan.baidu.com/share/init?surl=../../etc",
            "https://pan.baidu.com/s/1AbCdEfGhI 提取码：bad!code",
        ]
        for value in bad_inputs:
            with self.subTest(value=value), self.assertRaises(ServiceError):
                parse_baidu_share(value)

    def test_validate_baidu_path_blocks_traversal_and_control_chars(self):
        self.assertEqual(validate_baidu_path("0"), "/")
        self.assertEqual(validate_baidu_path("/"), "/")
        self.assertEqual(validate_baidu_path("/电影/2025/"), "/电影/2025")
        for bad in ["../secret", "/电影/../etc", "relative/path", "/a\\b", "/a\x00b"]:
            with self.subTest(bad=bad), self.assertRaises(ServiceError):
                validate_baidu_path(bad)

    def test_parse_cookie_input_requires_bduss_and_stoken(self):
        parsed = parse_cookie_input("foo=1; BDUSS=secret-bduss; STOKEN=secret-stoken; PANPSC=p1")
        self.assertEqual(parsed, "BDUSS=secret-bduss; STOKEN=secret-stoken; PANPSC=p1")
        for bad in ["BDUSS=only", "STOKEN=only", "BDUSS=a\nSTOKEN=b", ""]:
            with self.subTest(bad=bad), self.assertRaises(ServiceError):
                parse_cookie_input(bad)

    def test_save_selected_reuses_existing_owned_file_without_transfer(self):
        with tempfile.TemporaryDirectory() as td:
            client = Baidu(Path(td) / "baidu.cookie")
            client.save_cookie("BDUSS=test; STOKEN=tok")
            with patch.object(client, "mkdir", return_value=BAIDU_SAVE_DIR), \
                    patch.object(client, "files", return_value=[{"fs_id": 999, "isdir": 0, "server_filename": "movie.mkv", "size": 9000000, "path": BAIDU_SAVE_DIR + "/movie.mkv"}]), \
                    patch.object(client.http, "json", side_effect=AssertionError("must not transfer again")):
                res = client.save_selected({"filename": "movie.mkv", "size": 9000000})
            self.assertEqual(res, ("999", BAIDU_SAVE_DIR, "movie.mkv", BAIDU_SAVE_DIR + "/movie.mkv"))

    def test_save_selected_verifies_fresh_file_and_transfers_only_selected_fs_id(self):
        with tempfile.TemporaryDirectory() as td:
            client = Baidu(Path(td) / "baidu.cookie")
            client.save_cookie("BDUSS=test; STOKEN=tok")
            selected = {
                "share_id": "AbCdEfGhI",
                "password": "a1b2",
                "fid": "123456",
                "filename": "movie.2025.mkv",
                "size": 9000000,
                "parent_fid": "/电影",
                "share_page": 2,
            }
            with patch.object(client, "mkdir", return_value=BAIDU_SAVE_DIR), \
                    patch.object(client, "files", side_effect=[[], [{"fs_id": 777, "isdir": 0, "server_filename": "movie.2025 (1).mkv", "size": 9000000, "path": BAIDU_SAVE_DIR + "/movie.2025 (1).mkv"}]]), \
                    patch.object(client, "verify_share", return_value="fresh-randsk") as verify, \
                    patch.object(client, "shared_page", return_value={"share_id": "555", "uk": "888", "items": [{"fs_id": 123456, "isdir": 0, "size": 9000000, "server_filename": "movie.2025.mkv"}]}) as page, \
                    patch.object(client, "bdstoken", return_value=("fresh-bds", "u1")), \
                    patch.object(client.http, "json", return_value={"errno": 0, "extra": {"list": [{"to": BAIDU_SAVE_DIR + "/movie.2025 (1).mkv"}]}}) as transfer:
                res = client.save_selected(selected)
            self.assertEqual(res, ("777", BAIDU_SAVE_DIR, "movie.2025 (1).mkv", BAIDU_SAVE_DIR + "/movie.2025 (1).mkv"))
            verify.assert_called_once_with("AbCdEfGhI", "a1b2", refresh=True)
            page.assert_called_once_with("AbCdEfGhI", "fresh-randsk", "/电影", 2)
            self.assertEqual(transfer.call_args.kwargs["data"]["fsidlist"], "[123456]")

    def test_save_selected_refuses_changed_or_missing_share_file(self):
        with tempfile.TemporaryDirectory() as td:
            client = Baidu(Path(td) / "baidu.cookie")
            client.save_cookie("BDUSS=test; STOKEN=tok")
            selected = {"share_id": "AbCdEfGhI", "fid": "123456", "filename": "movie.mkv", "size": 9000000}
            for items in [[], [{"fs_id": 123456, "isdir": 0, "size": 123}]]:
                with self.subTest(items=items), \
                        patch.object(client, "mkdir", return_value=BAIDU_SAVE_DIR), \
                        patch.object(client, "files", return_value=[]), \
                        patch.object(client, "verify_share", return_value="rk"), \
                        patch.object(client, "shared_page", return_value={"share_id": "5", "uk": "8", "items": items}), \
                        patch.object(client.http, "json", side_effect=AssertionError("must not transfer")):
                    with self.assertRaisesRegex(ServiceError, "已删除或大小已变化"):
                        client.save_selected(selected)

    def test_searcher_browses_baidu_share_and_personal_files(self):
        bd = Mock()
        bd.verify_share.return_value = "rk"
        bd.shared_page.return_value = {
            "share_id": "55",
            "uk": "66",
            "items": [
                {"fs_id": 1, "isdir": 1, "server_filename": "4K合集", "path": "/4K合集"},
                {"fs_id": 2, "isdir": 0, "server_filename": "星际穿越.2014.2160p.mkv", "size": 8000000, "path": "/星际穿越.2014.2160p.mkv"},
                {"fs_id": 3, "isdir": 0, "server_filename": "说明.txt", "size": 9000000, "path": "/说明.txt"},
            ],
        }
        search = Searcher({}, Mock(), baidu=bd)
        meta = {"title": "星际穿越", "query": "星际穿越", "year": "2014", "aliases": ["星际穿越"], "poster": ""}
        link = {"provider": "baidu", "share_id": "AbCdEfGhI", "password": "a1b2", "source": "添加的分享"}
        res = search.browse_files(meta, "/", 1, link)
        self.assertEqual(res["folders"], [{"id": "/4K合集", "name": "4K合集"}])
        self.assertEqual(len(res["files"]), 1)
        self.assertEqual(res["files"][0]["provider"], "baidu")
        self.assertEqual(res["files"][0]["fid"], "2")
        self.assertEqual(res["files"][0]["share_page"], 1)

    def test_openlist_ensure_baidu_uses_official_api(self):
        client = OpenList("http://localhost", "tok")
        created = {}
        def fake_req(path, payload=None):
            if path == "/api/admin/storage/list":
                return {"content": []}
            if path == "/api/admin/storage/create":
                created.update(payload)
                return {"id": 10}
            raise AssertionError(path)
        with patch.object(client, "request", side_effect=fake_req):
            mount = client.ensure_baidu(BAIDU_SAVE_DIR, "test-refresh-token")
        self.assertTrue(mount.startswith("/影视下载源/bd_"))
        self.assertEqual(created["driver"], "BaiduNetdisk")
        addition = json.loads(created["addition"])
        self.assertEqual(addition["download_api"], "official")
        self.assertEqual(addition["root_folder_path"], BAIDU_SAVE_DIR)


class BaiduWorkflowAndSchedulingTests(unittest.TestCase):
    def test_scheduling_shares_payload_and_nas_slots_with_bt_and_quark(self):
        bd = {"id": "bd1", "engine": "baidu", "status": "queued"}
        bt = {"id": "bt1", "engine": "qbittorrent", "status": "metadata"}
        bt2 = {"id": "bt2", "engine": "qbittorrent", "status": "metadata"}
        # Two BT probes do not block Baidu share transfer preparation.
        self.assertEqual(next_start([bd, bt2, bt])["id"], "bd1")
        # Baidu cache download shares single payload writer with BT.
        bd_wait = {"id": "bd1", "engine": "baidu", "status": "download_wait"}
        bt_dl = {"id": "bt1", "engine": "qbittorrent", "status": "downloading"}
        self.assertIsNone(next_download([bd_wait, bt_dl]))
        bt_dl["status"] = "export_wait"
        self.assertEqual(next_download([bd_wait, bt_dl])["id"], "bd1")
        # Baidu export shares FIFO NAS slot with Quark.
        quark_q = {"id": "q1", "engine": "quark", "status": "queued"}
        bd_exp = {"id": "bd1", "engine": "baidu", "status": "export_wait"}
        self.assertEqual(next_export([quark_q, bd_exp])["id"], "bd1")
        self.assertIn("等待 NAS 转存名额", queue_details(bd_exp, [bd_exp, {"id": "q0", "engine": "quark", "status": "downloading"}])["queue_reason"])

    def test_resumable_download_and_verified_nas_export_cleans_owned_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            baidu = Mock()
            openlist = Mock()
            config = {
                "baidu_cache": str(root / "cache"),
                "baidu_openlist_root": "/local/movie-web/torrent-cache/baidu",
                "nas_destination": "/NAS/影视/电影",
                "baidu_min_free_bytes": 1,
            }
            job = {
                "id": "baidu-job-1234",
                "title": "星际穿越",
                "year": "2014",
                "filename": "movie.mkv",
                "size": 10,
                "status": "download_wait",
                "engine": "baidu",
                "baidu_remote_path": "/亚瑟影视下载/movie.mkv",
            }
            flow = BaiduWorkflow(config, baidu, openlist, lambda j, **v: j.update(v))
            cache_dir = flow.cache(job)
            cache_dir.mkdir(parents=True, exist_ok=True)
            # Pre-seed 4 bytes to verify HTTP Range resume!
            (cache_dir / "movie.mkv.part").write_bytes(b"0123")

            class FakeResp:
                status_code = 206
                def __enter__(self): return self
                def __exit__(self, *a): pass
                def iter_content(self, _n): yield b"456789"

            baidu.download_link.return_value = ("https://d.baidupcs.com/file", {"Cookie": "BDUSS=a; STOKEN=b"})
            with patch("baidu.requests.Session.get", return_value=FakeResp()) as get_req:
                flow._download_worker(job, threading.Event())
            self.assertEqual(get_req.call_args.kwargs["headers"]["Range"], "bytes=4-")
            self.assertEqual(job["status"], "export_wait")
            self.assertEqual((cache_dir / "movie.mkv").read_bytes(), b"0123456789")

            # Export to NAS and verify size + cache cleanup.
            openlist.ensure_folder.return_value = "/NAS/影视/电影/星际穿越（2014）"
            openlist.files.side_effect = [[], [{"name": "movie.mkv", "is_dir": False, "size": 10}]]
            openlist.copy.return_value = "copy-task-1"
            flow.start_export(job)
            self.assertEqual(job["status"], "exporting")
            openlist.task.return_value = {"state": 2, "progress": 100}
            flow.poll_export(job)
            self.assertEqual(job["status"], "complete")
            self.assertFalse(job["cache_retained"])
            self.assertFalse(cache_dir.exists())


class BaiduEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        data = Path(cls.temp.name)
        (data / "cookie").write_text("__puus=test")
        config = {
            "session_secret": "test-only-session-secret",
            "password_hash": generate_password_hash("test-pass", method="pbkdf2:sha256:1000"),
            "quark_cookie": str(data / "cookie"),
            "baidu_cookie": str(data / "baidu_cookie.txt"),
            "baidu_refresh_token": str(data / "baidu_refresh.txt"),
            "baidu_cache": str(data / "baidu-cache"),
            "openlist_url": "http://127.0.0.1:9",
            "openlist_token": "not-a-real-token",
            "nas_destination": "/NAS/影视/电影",
            "pansou_url": "",
        }
        (data / "config.json").write_text(json.dumps(config), encoding="utf-8")
        os.environ.update(MOVIE_DATA=str(data), MOVIE_CONFIG=str(data / "config.json"), MOVIE_DISABLE_WORKERS="1")
        if "app" in sys.modules:
            cls.module = importlib.reload(sys.modules["app"])
        else:
            cls.module = importlib.import_module("app")
        cls.module.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = self.module.app.test_client()
        self.module.jobs.clear()
        self.module.searches.clear()
        self.module.candidates.clear()
        self.module.login_attempts.clear()

    def login(self):
        r = self.client.post("/api/login", json={"password": "test-pass"})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["csrf"]

    def test_baidu_endpoints_require_auth_and_csrf(self):
        self.assertEqual(self.client.post("/api/baidu/files", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/baidu/connect", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/baidu/cookie", json={"cookie": "BDUSS=a; STOKEN=b"}).status_code, 401)
        csrf = self.login()
        self.assertEqual(self.client.post("/api/baidu/files", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/baidu/openlist-token", json={"refresh_token": "tok"}, headers={"X-CSRF-Token": csrf}).status_code, 200)
        boot = self.client.get("/api/bootstrap").get_json()
        self.assertTrue(boot["baidu_openlist_enabled"])
        self.assertNotIn("tok", json.dumps(boot))
        # Clear token cleanly
        self.client.post("/api/baidu/openlist-token", json={"refresh_token": ""}, headers={"X-CSRF-Token": csrf})

    def test_manual_baidu_share_search_never_downloads_and_exposes_share_link(self):
        csrf = self.login()
        with patch.object(self.module.searcher, "metadata", return_value={"title": "星际穿越", "query": "星际穿越", "year": "2014", "poster": "", "aliases": ["星际穿越"], "subjects": []}), \
                patch.object(self.module.searcher, "resolve_share", side_effect=ServiceError("请先连接百度网盘", "baidu_login_required")):
            r = self.client.post("/api/search", json={
                "query": "星际穿越 2014",
                "share_url": "链接：https://pan.baidu.com/s/1AbCdEfGhI 提取码：a1b2",
                "provider": "baidu",
            }, headers={"X-CSRF-Token": csrf})
            self.assertEqual(r.status_code, 200)
            sid = r.get_json()["id"]
            for _ in range(30):
                snap = self.client.get(f"/api/search/{sid}").get_json()
                if snap["status"] != "searching":
                    break
                time.sleep(0.05)
        self.assertEqual(snap["status"], "complete")
        self.assertTrue(snap["baidu_login_required"])
        self.assertEqual(len(self.module.jobs), 0)
        self.assertEqual(len(snap["candidates"]), 1)
        self.assertEqual(snap["candidates"][0]["provider"], "baidu")
        self.assertEqual(snap["candidates"][0]["kind"], "share_link")
        self.assertEqual(snap["candidates"][0]["access_code"], "a1b2")

    def test_baidu_download_selects_engine_and_never_leaks_credentials(self):
        csrf = self.login()
        self.module.baidu.save_cookie("BDUSS=top-secret-bduss; STOKEN=top-secret-stoken")
        self.module.baidu.save_refresh_token("")
        self.module.candidates["bd-file-1"] = {
            "id": "bd-file-1",
            "title": "星际穿越",
            "year": "2014",
            "filename": "Interstellar.2014.mkv",
            "size": 5000000,
            "quality": "1080P",
            "source": "添加的分享",
            "provider": "baidu",
            "provider_name": "百度网盘",
            "kind": "share",
            "fid": "123456",
            "parent_fid": "/",
            "share_id": "AbCdEfGhI",
            "password": "a1b2",
            "added_at": time.time(),
        }
        r = self.client.post("/api/download", json={"candidate_id": "bd-file-1"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200)
        job = r.get_json()["job"]
        self.assertEqual(job["engine"], "baidu")
        self.assertNotIn("top-secret", json.dumps(job))
        # Unfinished Baidu job requires explicit remove_cache confirmation to delete.
        self.module.jobs[0]["status"] = "cancelled"
        bad_del = self.client.post(f"/api/jobs/{job['id']}/delete", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(bad_del.status_code, 400)
        ok_del = self.client.post(f"/api/jobs/{job['id']}/delete", json={"remove_cache": True}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(ok_del.status_code, 200)
        self.assertTrue(ok_del.get_json()["nas_untouched"])


if __name__ == "__main__":
    unittest.main()
