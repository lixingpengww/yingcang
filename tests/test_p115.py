import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from p115 import P115, parse_115_cookie_input, parse_115_share
from services import OpenList, Searcher, ServiceError
from werkzeug.security import generate_password_hash


class P115ParsingAndClientTests(unittest.TestCase):
    def test_parse_115_share_variants_and_full_text(self):
        self.assertEqual(
            parse_115_share("https://115cdn.com/s/sw3abcd1234?password=ab12"),
            ("sw3abcd1234", "ab12", "https://115cdn.com/s/sw3abcd1234"),
        )
        self.assertEqual(
            parse_115_share("分享链接 https://115.com/s/sw3abcd1234 访问码：xy98"),
            ("sw3abcd1234", "xy98", "https://115cdn.com/s/sw3abcd1234"),
        )
        self.assertEqual(
            parse_115_share("https://anxia.com/s/sw3abcd1234 提取码: 9k8m"),
            ("sw3abcd1234", "9k8m", "https://115cdn.com/s/sw3abcd1234"),
        )
        self.assertEqual(
            parse_115_share("https://115cdn.com/s/sw3abcd1234?password=1111", "2222"),
            ("sw3abcd1234", "2222", "https://115cdn.com/s/sw3abcd1234"),
        )

    def test_parse_115_share_rejects_untrusted_hosts_ports_and_credentials(self):
        bad_inputs = [
            "https://115cdn.com.evil.test/s/sw3abcd1234",
            "https://115.com:8443/s/sw3abcd1234",
            "https://user:pass@115cdn.com/s/sw3abcd1234",
            "http://127.0.0.1/s/sw3abcd1234",
            "https://115cdn.com/s/abc",
            "https://115cdn.com/s/sw3abcd1234 访问码：bad!code",
        ]
        for value in bad_inputs:
            with self.subTest(value=value), self.assertRaises(ServiceError):
                parse_115_share(value)

    def test_parse_115_cookie_input_requires_uid_cid_seid(self):
        parsed = parse_115_cookie_input("foo=1; UID=123_A1_1; CID=abc; SEID=def; KID=ghi")
        self.assertEqual(parsed, "UID=123_A1_1; CID=abc; SEID=def; KID=ghi")
        for bad in ["UID=1; CID=2", "UID=1; SEID=3", "UID=1\nCID=2; SEID=3", ""]:
            with self.subTest(bad=bad), self.assertRaises(ServiceError):
                parse_115_cookie_input(bad)

    def test_save_selected_reuses_existing_owned_file_without_transfer(self):
        with tempfile.TemporaryDirectory() as td:
            client = P115(Path(td) / "p115.cookie")
            client.save_cookie("UID=1; CID=2; SEID=3")
            with patch.object(client, "mkdir", return_value="8888"), \
                    patch.object(client, "files", return_value=[{"fid": "999", "dir": False, "file_name": "movie.mkv", "size": 9000000}]), \
                    patch.object(client.http, "json", side_effect=AssertionError("must not transfer again")):
                res = client.save_selected({"filename": "movie.mkv", "size": 9000000})
            self.assertEqual(res, ("999", "8888", "movie.mkv"))

    def test_save_selected_verifies_fresh_file_and_transfers_only_selected_fid(self):
        with tempfile.TemporaryDirectory() as td:
            client = P115(Path(td) / "p115.cookie")
            client.save_cookie("UID=1; CID=2; SEID=3")
            selected = {
                "share_id": "sw3abcd1234",
                "password": "ab12",
                "fid": "123456",
                "filename": "movie.2025.mkv",
                "size": 9000000,
                "parent_fid": "555",
                "share_page": 2,
            }
            with patch.object(client, "mkdir", return_value="8888"), \
                    patch.object(client, "files", side_effect=[[], [{"fid": "777", "dir": False, "file_name": "movie.2025.mkv", "size": 9000000}]]), \
                    patch.object(client, "shared_page", return_value=[{"fid": "123456", "dir": False, "file_name": "movie.2025.mkv", "size": 9000000}]) as page, \
                    patch.object(client.http, "json", return_value={"state": True}) as transfer:
                res = client.save_selected(selected)
            self.assertEqual(res, ("777", "8888", "movie.2025.mkv"))
            page.assert_called_once_with("sw3abcd1234", "ab12", "555", 2)
            self.assertEqual(transfer.call_args.kwargs["data"]["file_id"], "123456")
            self.assertEqual(transfer.call_args.kwargs["data"]["cid"], "8888")

    def test_save_selected_refuses_changed_or_missing_share_file(self):
        with tempfile.TemporaryDirectory() as td:
            client = P115(Path(td) / "p115.cookie")
            client.save_cookie("UID=1; CID=2; SEID=3")
            selected = {"share_id": "sw3abcd1234", "fid": "123456", "filename": "movie.mkv", "size": 9000000}
            for items in [[], [{"fid": "123456", "dir": False, "file_name": "movie.mkv", "size": 123}]]:
                with self.subTest(items=items), \
                        patch.object(client, "mkdir", return_value="8888"), \
                        patch.object(client, "files", return_value=[]), \
                        patch.object(client, "shared_page", return_value=items), \
                        patch.object(client.http, "json", side_effect=AssertionError("must not transfer")):
                    with self.assertRaisesRegex(ServiceError, "已删除或大小已变化"):
                        client.save_selected(selected)


class OpenList115MountTests(unittest.TestCase):
    def test_ensure_115_creates_mount_and_preserves_healthy_existing_mount(self):
        ol = OpenList("http://openlist.test", "secret")
        existing_healthy = {
            "id": 9,
            "mount_path": "/影视下载源/115_8888",
            "driver": "115 Cloud",
            "remark": "arthur-movie-web",
            "status": "work",
            "addition": json.dumps({"cookie": "UID=rotated; CID=2; SEID=3", "root_folder_id": "8888"}),
        }
        with patch.object(ol, "request", side_effect=[{"content": [existing_healthy]}, existing_healthy]) as req:
            path = ol.ensure_115("8888", "UID=old; CID=2; SEID=3", force_cookie=False)
        self.assertEqual(path, "/影视下载源/115_8888")
        # Must NOT call /storage/update on healthy mount when force_cookie is False
        self.assertEqual(req.call_count, 2)
        self.assertEqual(req.call_args_list[0].args[0], "/api/admin/storage/list")
        self.assertEqual(req.call_args_list[1].args[0], "/api/admin/storage/get?id=9")

    def test_ensure_115_updates_when_force_cookie_is_true(self):
        ol = OpenList("http://openlist.test", "secret")
        existing = {
            "id": 9,
            "mount_path": "/影视下载源/115_8888",
            "driver": "115 Cloud",
            "remark": "arthur-movie-web",
            "status": "work",
            "addition": json.dumps({"cookie": "UID=old; CID=2; SEID=3", "root_folder_id": "8888"}),
        }
        with patch.object(ol, "request", side_effect=[{"content": [existing]}, dict(existing), {}]) as req, \
                patch("services.time.sleep"):
            path = ol.ensure_115("8888", "UID=new; CID=2; SEID=3", force_cookie=True)
        self.assertEqual(path, "/影视下载源/115_8888")
        self.assertEqual(req.call_count, 3)
        self.assertEqual(req.call_args_list[2].args[0], "/api/admin/storage/update")
        sent = json.loads(req.call_args_list[2].args[1]["addition"])
        self.assertEqual(sent["cookie"], "UID=new; CID=2; SEID=3")
        self.assertEqual(sent["root_folder_id"], "8888")


class Searcher115Tests(unittest.TestCase):
    def test_resolve_and_browse_115_share(self):
        with tempfile.TemporaryDirectory() as td:
            p115 = P115(Path(td) / "p115.cookie")
            p115.save_cookie("UID=1; CID=2; SEID=3")
            searcher = Searcher({}, quark=None, p115=p115)
            share_items = [
                {"fid": "901", "dir": True, "file_name": "4K合集", "size": 0, "pdir_fid": "0"},
                {"fid": "902", "dir": False, "file_name": "星际穿越.2014.2160p.mkv", "size": 8_000_000_000, "pdir_fid": "0"},
            ]
            with patch.object(p115, "shared_page", side_effect=[share_items, []]):
                resolved = searcher.resolve_share(
                    {"share_id": "sw3abcd1234", "password": "ab12", "provider": "115", "source": "添加的分享"},
                    {"title": "星际穿越", "year": "2014", "query": "星际穿越", "aliases": ["星际穿越"]},
                )
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["provider"], "115")
            self.assertEqual(resolved[0]["kind"], "share")
            self.assertEqual(resolved[0]["fid"], "902")

            with patch.object(p115, "shared_page", return_value=share_items):
                listing = searcher.browse_files(
                    {"title": "星际穿越", "year": "2014", "query": "星际穿越", "aliases": ["星际穿越"]},
                    "0",
                    1,
                    link={"provider": "115", "kind": "share_link", "share_id": "sw3abcd1234", "password": "ab12", "source": "添加的分享"},
                )
            self.assertEqual(len(listing["folders"]), 1)
            self.assertEqual(len(listing["files"]), 1)
            self.assertEqual(listing["files"][0]["provider"], "115")


class P115AppEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_env = os.environ.copy()
        data = Path(self.tmp.name)
        (data / "quark.cookie").write_text("__puus=test", encoding="utf-8")
        config = {
            "session_secret": "test-only-session-secret",
            "password_hash": generate_password_hash("TestPass!123", method="pbkdf2:sha256:1000"),
            "quark_cookie": str(data / "quark.cookie"),
            "p115_cookie": str(data / "p115.cookie"),
            "baidu_cookie": str(data / "baidu.cookie"),
            "baidu_refresh_token": str(data / "baidu.token"),
            "baidu_cache": str(data / "baidu-cache"),
            "openlist_url": "http://127.0.0.1:9",
            "openlist_token": "not-a-real-token",
            "nas_destination": "/NAS/影视/电影",
            "pansou_url": "",
        }
        (data / "config.json").write_text(json.dumps(config), encoding="utf-8")
        os.environ.update(
            MOVIE_DATA=str(data),
            MOVIE_CONFIG=str(data / "config.json"),
            MOVIE_DISABLE_WORKERS="1",
        )
        if "app" in sys.modules:
            self.app_mod = importlib.reload(sys.modules["app"])
        else:
            self.app_mod = importlib.import_module("app")
        self.app_mod.app.config["TESTING"] = True
        self.client = self.app_mod.app.test_client()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def login(self):
        r = self.client.post("/api/login", json={"username": "admin", "password": "TestPass!123"})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["csrf"]

    def test_p115_endpoints_require_auth_and_csrf(self):
        self.assertEqual(self.client.post("/api/p115/connect", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/p115/files", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/p115/cookie", json={"cookie": "UID=1; CID=2; SEID=3"}).status_code, 401)
        self.login()
        # Authenticated without CSRF token must fail with 403
        self.assertEqual(self.client.post("/api/p115/connect", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/p115/cookie", json={"cookie": "UID=1; CID=2; SEID=3"}).status_code, 403)

    def test_p115_cookie_validation_and_bootstrap_status(self):
        csrf = self.login()
        boot = self.client.get("/api/bootstrap").get_json()
        self.assertFalse(boot["p115_connected"])

        with patch.object(self.app_mod.P115, "connected", return_value=True):
            r = self.client.post(
                "/api/p115/cookie",
                json={"cookie": "UID=100_A1_1; CID=200; SEID=300"},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        self.assertNotIn("SEID", r.get_data(as_text=True))

        boot2 = self.client.get("/api/bootstrap").get_json()
        self.assertTrue(boot2["p115_connected"])
        self.assertNotIn("300", json.dumps(boot2))

    def test_p115_personal_files_and_download_queue(self):
        csrf = self.login()
        self.app_mod.p115.save_cookie("UID=1; CID=2; SEID=3")
        with patch.object(
            self.app_mod.p115,
            "files_page",
            return_value=[{"fid": "501", "dir": False, "file_name": "沙丘2.2024.2160p.mkv", "size": 12_000_000_000, "pdir_fid": "0"}],
        ):
            r = self.client.post("/api/p115/files", json={"parent": "0", "page": 1}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200)
        files = r.get_json()["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["provider"], "115")

        cid = files[0]["id"]
        dl = self.client.post("/api/download", json={"candidate_id": cid}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(dl.status_code, 200)
        job = dl.get_json()["job"]
        self.assertEqual(job["engine"], "115")
        self.assertEqual(job["status"], "queued")

    def test_p115_offline_magnet_and_batch_tv_download(self):
        csrf = self.login()
        self.app_mod.p115.save_cookie("UID=12345_A1_1; CID=2; SEID=3")
        with patch.object(self.app_mod.p115, "mkdir", return_value="7788"), \
                patch.object(
                    self.app_mod.p115.http,
                    "json",
                    side_effect=[
                        {"sign": "sig123", "time": 1700000000},
                        {"state": True},
                    ],
                ):
            r = self.client.post(
                "/api/p115/offline",
                json={"magnet": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["folder_cid"], "7788")

        # Batch TV episodes enqueue in exact episode order under one shared NAS folder
        with patch.object(
            self.app_mod.p115,
            "files_page",
            return_value=[
                {"fid": "601", "dir": False, "file_name": "庆余年.S02E01.2160p.mkv", "size": 3_000_000_000, "pdir_fid": "0"},
                {"fid": "602", "dir": False, "file_name": "庆余年.S02E02.2160p.mkv", "size": 3_100_000_000, "pdir_fid": "0"},
            ],
        ):
            files = self.client.post("/api/p115/files", json={"parent": "0", "page": 1}, headers={"X-CSRF-Token": csrf}).get_json()["files"]
        batch = self.client.post(
            "/api/download/batch",
            json={"candidate_ids": [files[0]["id"], files[1]["id"]], "folder_name": "庆余年 第二季"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(batch.status_code, 200)
        res = batch.get_json()
        self.assertEqual(res["created"], 2)
        self.assertEqual(res["reused"], 0)
        self.assertTrue(res["batch_id"])
        self.assertEqual(res["jobs"][0]["media_type"], "tv")
        self.assertEqual(res["jobs"][0]["batch_total"], 2)
        # Re-submitting same episodes reuses existing jobs
        dup = self.client.post(
            "/api/download/batch",
            json={"candidate_ids": [files[0]["id"], files[1]["id"]], "folder_name": "庆余年 第二季"},
            headers={"X-CSRF-Token": csrf},
        ).get_json()
        self.assertEqual(dup["created"], 0)
        self.assertEqual(dup["reused"], 2)

        # Batch cancel / retry / delete endpoints
        bid = res["batch_id"]
        c_res = self.client.post(f"/api/batches/{bid}/cancel", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(c_res.status_code, 200)
        self.assertEqual(c_res.get_json()["cancelled"], 2)
        r_res = self.client.post(f"/api/batches/{bid}/retry", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r_res.status_code, 200)
        self.assertEqual(r_res.get_json()["retried"], 2)
        self.client.post(f"/api/batches/{bid}/cancel", json={}, headers={"X-CSRF-Token": csrf})
        d_res = self.client.post(f"/api/batches/{bid}/delete", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(d_res.status_code, 200)
        self.assertEqual(d_res.get_json()["removed"], 2)

        # Movie vs TV NAS root routing
        from services import detect_media_type, nas_root_for
        cfg = {"nas_destination": "/NAS/影视/电影"}
        self.assertEqual(nas_root_for(cfg, "movie"), "/NAS/影视/电影")
        self.assertEqual(nas_root_for(cfg, "tv"), "/NAS/影视/电视剧")
        self.assertEqual(detect_media_type({"title": "走马上任", "filename": "S01E01.mkv"}), "tv")
        self.assertEqual(detect_media_type({"title": "星际穿越", "filename": "Interstellar.2014.mkv"}), "movie")

    def test_mobile_zoom_css_and_unified_portal_present(self):
        for rel in ["static/style.css", "static/studio.css"]:
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("font-size:16px!important", text, rel)
        html = self.client.get("/").get_data(as_text=True)
        studio_html = self.client.get("/studio").get_data(as_text=True)
        for marker in ["p115-dialog", "view-watchlist", "batch-bar", "confirm-115-offline"]:
            self.assertIn(marker, html)
            self.assertIn(marker, studio_html)
        app_js = (ROOT / "static/app.js").read_text(encoding="utf-8")
        self.assertNotIn("n.append(icon('film'),el('span','',title))", app_js)

    def test_disguised_zip_drama_files_and_douban_uid_sync(self):
        from studio import parse_douban_uid
        self.assertEqual(parse_douban_uid("https://www.douban.com/people/12345678/"), "12345678")
        self.assertEqual(parse_douban_uid("ahbei"), "ahbei")
        self.assertEqual(parse_douban_uid(""), "")
        with self.assertRaises(ServiceError):
            parse_douban_uid("https://evil.test/people/123")

        # Disguised 6GB .zip drama episodes inside a homophone folder must show up & sort naturally
        fake_quark = type("FakeQuark", (), {})()
        fake_quark.share_token = lambda sid, pwd="": "tok"
        fake_quark.shared_files = lambda sid, tk, parent="0": (
            [{"fid": "dir1", "dir": True, "file_name": "Z 奏麻商人 4K SDR 高码 50帧率 40集全", "size": 0}]
            if parent == "0"
            else [
                {"fid": "f10", "dir": False, "file_name": "10.zip", "size": 6_000_000_000},
                {"fid": "f2", "dir": False, "file_name": "2.zip", "size": 6_100_000_000},
                {"fid": "f1", "dir": False, "file_name": "1.zip", "size": 5_900_000_000},
            ]
        )
        fake_quark.shared_page = lambda sid, tk, parent="0", page=1: fake_quark.shared_files(sid, tk, parent)
        searcher = Searcher({}, quark=fake_quark)
        meta = {"query": "走马上任", "title": "走马上任", "year": "", "aliases": ["走马上任"]}
        resolved = searcher.resolve_share(
            {"provider": "quark", "share_id": "70dcfb242857", "source": "PanSou", "label": "电视剧《走马上任》夸克网盘链接"},
            meta,
        )
        self.assertEqual([c["filename"] for c in resolved], ["1.zip", "2.zip", "10.zip"])
        self.assertIn("改后缀/压缩包", resolved[0].get("tags", []))

        browsed = searcher.browse_files(meta, "dir1", 1, link={"provider": "quark", "share_id": "70dcfb242857", "source": "PanSou"})
        self.assertEqual([c["filename"] for c in browsed["files"]], ["1.zip", "2.zip", "10.zip"])

        # Douban wish sync endpoint imports movies & TV shows and queues radar checks
        self.assertEqual(self.client.post("/api/studio/douban", json={"uid": "ahbei"}).status_code, 401)
        csrf = self.login()
        self.assertEqual(self.client.post("/api/studio/douban", json={"uid": "ahbei"}).status_code, 403)
        with patch(
            "studio.fetch_douban_wish",
            return_value=[
                {"title": "沙丘2", "year": "2024", "media_type": "movie", "poster": ""},
                {"title": "走马上任", "year": "2026", "media_type": "tv", "poster": ""},
            ],
        ):
            res = self.client.post(
                "/api/studio/douban",
                json={"uid": "https://www.douban.com/people/ahbei/", "auto_sync": True, "sync": True},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["douban"]["uid"], "ahbei")
        self.assertEqual(body["added"], 2)
        state = self.client.get("/api/studio/state").get_json()
        self.assertEqual(len(state["items"]), 2)
        self.assertTrue(all(i["manual_requested"] for i in state["items"]))

    def test_openlist_nas_auto_heal_and_clean_title_pansou(self):
        from scheduling import next_start
        ol = OpenList("http://openlist.test", "secret")
        smb_entry = {"id": 2, "mount_path": "/NAS", "driver": "SMB", "status": "no route to host", "disabled": False}
        with patch.object(ol, "files", side_effect=[ServiceError("no route to host"), [{"name": "a"}]]) as f_mock, \
                patch.object(ol, "request", side_effect=[{"content": [smb_entry]}, dict(smb_entry), {}]) as r_mock, \
                patch("services.time.sleep"):
            self.assertTrue(ol.ensure_nas_ready("/NAS/影视/电影"))
        self.assertEqual(f_mock.call_count, 2)
        self.assertEqual(r_mock.call_args_list[2].args[0], "/api/admin/storage/update")

        # Cooldown retry_after prevents immediate re-launch
        now = __import__("time").time()
        self.assertIsNone(next_start([{"id": "j1", "engine": "quark", "status": "queued", "retry_after": now + 60}]))
        self.assertIsNotNone(next_start([{"id": "j2", "engine": "quark", "status": "queued", "retry_after": now - 1}]))

        # PanSou strips trailing year from clean title query
        searcher = Searcher({"pansou_url": "http://ps.test", "pansou_username": "u", "pansou_password": "p"}, quark=None)
        searcher.pansou_token = "tok"
        searcher.pansou_token_at = now
        seen_kws = []
        def fake_json(method, url, **kwargs):
            if url.endswith("/api/search"):
                seen_kws.append(kwargs["json"]["kw"])
                return {"data": {"merged_by_type": {"quark": [{"url": f"https://pan.quark.cn/s/abcd1234ef{i:02d}", "note": "巴黎夜旅人"} for i in range(22)]}}}
            return {}
        with patch.object(searcher.http, "json", side_effect=fake_json):
            res = searcher.pansou({"query": "巴黎夜旅人 2022", "title": "巴黎夜旅人 2022", "year": "2022", "aliases": ["巴黎夜旅人"]})
        self.assertEqual(seen_kws[0], "巴黎夜旅人")
        self.assertGreaterEqual(len(res), 20)


if __name__ == "__main__":
    unittest.main()
