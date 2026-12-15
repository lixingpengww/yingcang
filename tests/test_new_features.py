import importlib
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

from werkzeug.security import generate_password_hash

from notifier import Notifier
from organizer import (
    build_strm_url,
    fetch_subtitle_bytes,
    parse_episode_info,
    search_subtitles,
    standardize_media_filename,
    strm_filename_for,
)
from services import ServiceError


class OrganizerTests(unittest.TestCase):
    def test_parse_episode_info_variants(self):
        self.assertEqual(parse_episode_info("Show.S02E05.2160p.mkv"), (2, 5))
        self.assertEqual(parse_episode_info("走马上任.EP12.4K.mp4"), (1, 12))
        self.assertEqual(parse_episode_info("繁花 第08集 1080p.mkv"), (1, 8))
        self.assertEqual(parse_episode_info("狂飙 03.mp4"), (1, 3))
        self.assertEqual(parse_episode_info("纯电影.2024.4K.mkv"), (None, None))

    def test_standardize_media_filename_tv_and_disguised_ext(self):
        name, sub = standardize_media_filename(
            "庆余年", "2024", "庆余年.第05集.4K.mkv1", media_type="tv", restore_disguised=True
        )
        self.assertEqual(name, "庆余年 S01E05.mkv")
        self.assertEqual(sub, "Season 01")

        name_zip, _ = standardize_media_filename(
            "星际穿越", "2014", "Interstellar.2014.4K.zip", media_type="movie", restore_disguised=True
        )
        self.assertEqual(name_zip, "星际穿越 (2014).mkv")

        name_keep, _ = standardize_media_filename(
            "星际穿越", "2014", "Interstellar.2014.4K.mp4", media_type="movie", restore_disguised=False
        )
        self.assertEqual(name_keep, "星际穿越 (2014).mp4")

    def test_strm_helpers(self):
        self.assertEqual(strm_filename_for("庆余年 S01E01.mkv"), "庆余年 S01E01.strm")
        url = build_strm_url("http://127.0.0.1:5244", "/影视下载源/quark/庆余年 S01E01.mkv")
        self.assertEqual(url, "http://127.0.0.1:5244/d/%E5%BD%B1%E8%A7%86%E4%B8%8B%E8%BD%BD%E6%BA%90/quark/%E5%BA%86%E4%BD%99%E5%B9%B4%20S01E01.mkv")

    def test_search_subtitles_filters_disallowed_hosts(self):
        fake_resp = Mock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "data": [
                {"name": "双语特效.ass", "url": "https://subtitle.v.geilijiasu.com/sub/1.ass", "ext": "ass", "languages": ["简体中文"]},
                {"name": "恶意链接.srt", "url": "https://evil.example.com/1.srt", "ext": "srt", "languages": ["中文"]},
            ]
        }
        with patch("organizer.requests.Session.get", return_value=fake_resp):
            items = search_subtitles(filename="Interstellar.2014.mkv", title="星际穿越", year="2014")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["ext"], ".ass")

    def test_fetch_subtitle_bytes_enforces_allowlist(self):
        with self.assertRaises(ServiceError):
            fetch_subtitle_bytes("https://evil.example.com/sub.srt")
        fake_resp = Mock()
        fake_resp.status_code = 200
        fake_resp.iter_content.return_value = [b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"]
        fake_resp.__enter__ = lambda s: s
        fake_resp.__exit__ = lambda s, *a: None
        with patch("organizer.requests.Session.get", return_value=fake_resp):
            data = fetch_subtitle_bytes("https://subtitle.v.geilijiasu.com/sub/1.srt")
        self.assertIn(b"Hello", data)


class NotifierTests(unittest.TestCase):
    def test_masked_public_config_and_keep_secret(self):
        with tempfile.TemporaryDirectory() as td:
            n = Notifier(Path(td) / "notifications.json")
            pub = n.update({
                "enabled": True,
                "bark_url": "https://api.day.app/secretkey123",
                "ha_url": "http://127.0.0.1:8123",
                "ha_token": "long-lived-ha-token",
                "ha_service": "notify/mobile_app_phone",
                "tg_bot_token": "123456:ABCDEF",
                "tg_chat_id": "99887766",
            })
            self.assertTrue(pub["enabled"])
            self.assertTrue(pub["bark_configured"])
            self.assertTrue(pub["ha_configured"])
            self.assertTrue(pub["tg_configured"])
            self.assertNotIn("secretkey123", json.dumps(pub))
            self.assertNotIn("long-lived-ha-token", json.dumps(pub))
            self.assertNotIn("123456:ABCDEF", json.dumps(pub))

            # Keeping existing secrets when UI sends __KEEP__
            pub2 = n.update({"bark_url": "__KEEP__", "ha_token": "__KEEP__", "tg_bot_token": "__KEEP__", "on_fail": False})
            self.assertTrue(pub2["bark_configured"])
            self.assertTrue(pub2["ha_configured"])
            self.assertTrue(pub2["tg_configured"])
            self.assertFalse(pub2["on_fail"])

    def test_send_test_delivers_to_configured_channels(self):
        with tempfile.TemporaryDirectory() as td:
            n = Notifier(Path(td) / "notifications.json")
            n.update({
                "enabled": True,
                "bark_url": "https://api.day.app/secretkey123",
                "webhook_url": "https://hook.example.com/notify",
            })
            ok_resp = Mock(status_code=200)
            with patch("notifier.requests.Session.get", return_value=ok_resp) as m_get, \
                 patch("notifier.requests.Session.post", return_value=ok_resp) as m_post:
                res = n.send_test()
            self.assertIn("Bark", res["sent"])
            self.assertIn("Webhook", res["sent"])
            self.assertEqual(res["errors"], [])
            m_get.assert_called_once()
            m_post.assert_called_once()


class NewRoutesTests(unittest.TestCase):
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
        (self.root / "quark.txt").write_text("__puus=test", encoding="utf-8")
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

    def test_notifications_api_roundtrip(self):
        csrf = self.login()
        r = self.client.post(
            "/api/notifications",
            json={"enabled": True, "bark_url": "https://api.day.app/demoKey"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["notifications"]["bark_configured"])
        g = self.client.get("/api/notifications")
        self.assertEqual(g.status_code, 200)
        self.assertTrue(g.json["notifications"]["enabled"])

    def test_media_detail_reports_in_library(self):
        self.login()
        self.module.library_names_cache["at"] = 0
        self.module.detail_cache.clear()
        with patch.object(self.module.openlist, "files", return_value=[{"name": "流浪地球2（2023）", "is_dir": True}]), \
             patch("app.HTTP.json", return_value={
                 "title": "流浪地球2", "year": "2023", "rating": {"value": 8.3},
                 "genres": ["科幻", "灾难"], "actors": [{"name": "吴京"}, {"name": "刘德华"}],
                 "intro": "太阳即将毁灭，人类启动流浪地球计划。",
             }):
            r = self.client.get("/api/media/detail?title=流浪地球2&id=35267208&kind=movie")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["in_library"])
        self.assertEqual(r.json["rating"], "8.3")
        self.assertIn("吴京", r.json["casts"])

    def test_strm_create_and_stream_302(self):
        csrf = self.login()
        self.module.studio_store.configure({"auto_rename": True, "restore_disguised": True})
        self.module.candidates["ep1"] = {
            "id": "ep1", "kind": "personal", "provider": "quark",
            "title": "繁花", "year": "2023", "filename": "繁花.第01集.4K.mkv",
            "parent_fid": "fid0", "size": 1024 * 1024 * 500, "added_at": time.time(),
        }
        uploaded = []
        def fake_upload(ol, target_dir, filename, data):
            uploaded.append((target_dir, filename, data.decode("utf-8")))
            return target_dir.rstrip("/") + "/" + filename
        with patch.object(self.module.openlist, "ensure_nas_ready"), \
             patch.object(self.module.openlist, "ensure_folder", side_effect=lambda root, name: root.rstrip("/") + "/" + name), \
             patch.object(self.module.openlist, "ensure_quark", return_value="/影视下载源/quark"), \
             patch("app.upload_text_to_openlist", side_effect=fake_upload):
            r = self.client.post(
                "/api/strm/create",
                json={"candidate_ids": ["ep1"], "media_type": "tv", "openlist_base": "http://127.0.0.1:5244"},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["created"], 1)
        self.assertEqual(uploaded[0][1], "繁花 S01E01.strm")
        self.assertIn("/Season 01", uploaded[0][0])

        with patch.object(self.module.openlist, "request", return_value={"raw_url": "https://cdn.example.com/video.mkv"}):
            redir = self.client.get("/api/stream/302?path=/NAS/影视/电影/demo.mkv")
        self.assertEqual(redir.status_code, 302)
        self.assertEqual(redir.headers["Location"], "https://cdn.example.com/video.mkv")

        bad = self.client.get("/api/stream/302?path=/etc/passwd")
        self.assertEqual(bad.status_code, 400)

    def test_subtitles_save_and_path_guard(self):
        csrf = self.login()
        with patch("app.fetch_subtitle_bytes", return_value=b"1\n00:00:01,000 --> 00:00:02,000\nHi\n"), \
             patch("app.upload_text_to_openlist", return_value="/NAS/影视/电影/Demo/Demo.zh.srt") as m_up:
            r = self.client.post(
                "/api/subtitles/save",
                json={"video_path": "/NAS/影视/电影/Demo/Demo.mkv", "url": "https://subtitle.v.geilijiasu.com/a.srt", "ext": "srt"},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["filename"], "Demo.zh.srt")
        m_up.assert_called_once()

        bad = self.client.post(
            "/api/subtitles/save",
            json={"video_path": "/NAS/影视/电影/../etc/passwd", "url": "https://subtitle.v.geilijiasu.com/a.srt", "ext": "srt"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(bad.status_code, 400)

    def test_incremental_series_follow_auto_enqueues_only_new_episodes(self):
        csrf = self.login()
        item, _ = self.module.studio_store.add({"title": "庆余年", "year": "2024", "media_type": "tv"})
        r_bind = self.client.post(
            f"/api/studio/items/{item['id']}/follow",
            json={"share_url": "https://pan.quark.cn/s/abc123456789", "auto_follow": True},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r_bind.status_code, 200)
        ep1 = {"id": "c-ep1", "fid": "fid-1", "kind": "share", "provider": "quark", "title": "庆余年", "year": "2024",
               "filename": "庆余年.E01.mkv", "size": 600 * 1024 * 1024, "quality": "4K", "source": "连载追更", "media_type": "tv"}
        ep2 = {"id": "c-ep2", "fid": "fid-2", "kind": "share", "provider": "quark", "title": "庆余年", "year": "2024",
               "filename": "庆余年.E02.mkv", "size": 600 * 1024 * 1024, "quality": "4K", "source": "连载追更", "media_type": "tv"}
        trailer = {"id": "c-tr", "fid": "fid-tr", "kind": "share", "provider": "quark", "title": "庆余年", "year": "2024",
                   "filename": "预告.mp4", "size": 5 * 1024 * 1024, "quality": "1080P", "source": "连载追更", "media_type": "tv"}

        with patch.object(self.module.searcher, "resolve_share", return_value=[ep1, trailer]):
            r1 = self.client.post(f"/api/studio/items/{item['id']}/follow-check", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json["new_count"], 1)
        self.assertEqual(r1.json["enqueued"], 1)

        # Second check with ep1 + ep2 should only enqueue ep2
        with patch.object(self.module.searcher, "resolve_share", return_value=[ep1, ep2]):
            r2 = self.client.post(f"/api/studio/items/{item['id']}/follow-check", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json["new_count"], 1)
        self.assertEqual(r2.json["enqueued"], 1)

        # Third check with same files finds 0 new
        with patch.object(self.module.searcher, "resolve_share", return_value=[ep1, ep2]):
            r3 = self.client.post(f"/api/studio/items/{item['id']}/follow-check", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json["new_count"], 0)
        self.assertEqual(r3.json["enqueued"], 0)


class SetupWizardTests(unittest.TestCase):
    def test_first_boot_setup_wizard_creates_config_and_locks_afterwards(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "config.json"
            os.environ["MOVIE_CONFIG"] = str(cfg_path)
            os.environ["MOVIE_DATA"] = str(root)
            os.environ["MOVIE_DISABLE_WORKERS"] = "1"
            import app as app_module
            mod = importlib.reload(app_module)
            self.assertTrue(mod.SETUP_MODE)
            client = mod.app.test_client()

            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn("首次启动配置向导", home.get_data(as_text=True))

            done = client.post("/api/setup/complete", json={
                "username": "admin",
                "password": "my-strong-password",
                "openlist_url": "http://127.0.0.1:5244",
                "openlist_token": "ol-secret",
                "nas_destination": "/NAS/影视/电影",
                "nas_tv_destination": "/NAS/影视/电视剧",
            })
            self.assertEqual(done.status_code, 200)
            self.assertTrue(cfg_path.is_file())
            self.assertFalse(mod.SETUP_MODE)

            # Setup endpoint must now be locked
            again = client.post("/api/setup/complete", json={"password": "another-password"})
            self.assertEqual(again.status_code, 403)

            # Newly created password works for login
            login = client.post("/api/login", json={"username": "admin", "password": "my-strong-password"})
            self.assertEqual(login.status_code, 200)
            self.assertTrue(login.json.get("csrf"))


if __name__ == "__main__":
    unittest.main()
