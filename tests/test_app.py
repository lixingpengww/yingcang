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
from services import ServiceError, Searcher, Quark, parse_share, safe_folder, validate_filename
from werkzeug.security import generate_password_hash


class InputAndSourceTests(unittest.TestCase):
    def test_manual_share_browsing_lists_nested_files_without_weakening_search_matching(self):
        cloud=Mock();cloud.share_token.return_value='private-session'
        cloud.shared_page.return_value=[{'fid':'folder1','file_name':'完整影片','dir':True},
            {'fid':'video1','file_name':'another.movie.2024.mkv','size':9000000,'share_fid_token':'private-file-token'},
            {'fid':'text1','file_name':'说明.txt','size':9000000}]
        search=Searcher({},cloud);meta={'title':'测试影片','query':'测试影片','year':'2020','aliases':['测试影片'],'poster':''}
        link={'share_id':'abc123456789','source':'聚合','password':'abcd'}
        self.assertIsNone(search.candidate(cloud.shared_page.return_value[1],meta,'聚合'))
        result=search.browse_files(meta,'folder0',2,link)
        cloud.shared_page.assert_called_once_with('abc123456789','private-session','folder0',2)
        self.assertEqual(result['folders'],[{'id':'folder1','name':'完整影片'}])
        self.assertEqual(len(result['files']),1);self.assertEqual(result['files'][0]['parent_fid'],'folder0')
        self.assertEqual(result['files'][0]['share_page'],2)
        self.assertEqual(result['files'][0]['year'],'2024');self.assertNotIn('manual_selection',result['files'][0])

    def test_cloud_browser_rejects_invalid_folder_and_page_before_cloud_call(self):
        cloud=Mock();search=Searcher({},cloud)
        for parent,page in [('../folder',1),('0',0),('0',True),('0','2')]:
            with self.subTest(parent=parent,page=page),self.assertRaises(ServiceError):
                search.browse_files({},parent,page)
        cloud.files_page.assert_not_called()

    def test_share_parser_only_accepts_quark_host(self):
        self.assertEqual(parse_share("https://pan.quark.cn/s/abc123456789 提取码：a1b2"), ("abc123456789", "a1b2"))
        for value in ["https://pan.quark.cn.evil.test/s/abc123456789", "http://127.0.0.1/admin", "https://evil.test/s/x"]:
            with self.assertRaises(ServiceError):
                parse_share(value)

    def test_nas_filename_cannot_traverse_directories(self):
        for name in ["..", "../movie.mkv", "folder/movie.mkv", "folder\\movie.mkv", "a\x00.mkv"]:
            with self.assertRaises(ServiceError):
                validate_filename(name)
        self.assertEqual(safe_folder('阿凡达3: 火与烬/2025'), '阿凡达3 火与烬 2025')

    def test_chinese_title_resolves_english_filename(self):
        search = Searcher({}, None)
        with patch.object(search.http, "json", return_value=[{"type": "movie", "title": "阿凡达：火与烬",
                "year": "2025", "sub_title": "Avatar: Fire and Ash", "img": ""}]):
            meta = search.metadata("阿凡达3")
        self.assertIn("Avatar", meta["aliases"][:4])
        self.assertEqual(meta["year"], "2025")
        wrong = search.candidate({"fid": "x", "file_name": "Avatar.2009.1080p.mkv", "size": 9000000}, meta, "我的夸克")
        self.assertIsNone(wrong)

    def test_disabled_share_is_not_presented_as_downloadable(self):
        with tempfile.TemporaryDirectory() as td:
            cookie = Path(td) / "cookie"
            cookie.write_text("__puus=test")
            client = Quark(cookie)
            with patch.object(client.http, "json", return_value={"status": 404, "code": 41011, "message": "old"}):
                with self.assertRaisesRegex(ServiceError, "已失效"):
                    client.share_token("abc123456789")

    def test_english_article_does_not_match_unrelated_movies(self):
        search = Searcher({}, None)
        with patch.object(search.http, "json", return_value=[{"type": "movie", "title": "流浪地球2",
                "year": "2023", "sub_title": "The Wandering Earth II", "img": ""}]):
            meta = search.metadata("流浪地球2")
        self.assertNotIn("The", meta["aliases"])
        self.assertIsNone(search.candidate({"fid": "x", "file_name": "The.Little.Mermaid.2023.1080p.mkv", "size": 9000000}, meta, "我的夸克"))
        self.assertIsNotNone(search.candidate({"fid": "y", "file_name": "The.Wandering.Earth.II.2023.2160p.mkv", "size": 9000000}, meta, "我的夸克"))

    def test_collection_only_lists_matching_title_and_keeps_parent(self):
        cloud = Mock()
        cloud.share_token.return_value = "fake-token"
        cloud.shared_files.side_effect = [
            [{"dir": True, "fid": "wanted", "file_name": "阿凡达3 2025"},
             {"fid": "other", "file_name": "Other.Movie.2025.mkv", "size": 9000000}],
            [{"fid": "video", "file_name": "2160p.mkv", "size": 9000000}]]
        search = Searcher({}, cloud)
        result = search.resolve_share({"share_id": "abc123456789", "source": "网盘搜索", "label": "电影合集"},
            {"query": "阿凡达3", "title": "阿凡达3", "aliases": ["阿凡达3", "Avatar"], "year": "2025"})
        self.assertEqual([x["fid"] for x in result], ["video"])
        self.assertEqual(result[0]["parent_fid"], "wanted")

    def test_shared_transfer_uses_new_file_id_even_if_provider_renames_it(self):
        cloud = Quark('unused-in-test')
        selected = {'share_id': 'abc123456789', 'fid': 'shared-fid', 'filename': 'movie.mkv',
            'size': 9000000, 'share_fid_token': 'expired-file-token', 'parent_fid':'nested-folder'}
        with patch.object(cloud, 'mkdir', return_value='destination'), \
                patch.object(cloud, 'share_token', return_value='fresh-share-token') as renew, \
                patch.object(cloud, 'shared_files', return_value=[{'fid':'shared-fid','size':9000000,'share_fid_token':'fresh-file-token'}]) as detail, \
                patch.object(cloud, 'files', side_effect=[[], [{'fid': 'new-fid', 'file_name': 'movie (1).mkv', 'size': 9000000}]]), \
                patch.object(cloud, 'request', side_effect=[{'data': {'task_id': 'save-task'}},
                    {'data': {'status': 2, 'save_as': {'save_as_top_fids': ['new-fid']}}}]) as upstream:
            self.assertEqual(cloud.save_selected(selected), ('new-fid', 'destination', 'movie (1).mkv'))
        renew.assert_called_once_with('abc123456789','',refresh=True)
        detail.assert_called_once_with('abc123456789','fresh-share-token','nested-folder')
        self.assertEqual(upstream.call_args_list[0].args[1]['fid_token_list'],['fresh-file-token'])

    def test_changed_share_file_is_not_silently_transferred_after_queue_wait(self):
        cloud=Quark('unused-in-test')
        selected={'share_id':'abc123456789','fid':'shared-fid','filename':'movie.mkv','size':9000000}
        for fresh in [[],[{'fid':'shared-fid','size':18000000,'share_fid_token':'new'}]]:
            with self.subTest(fresh=fresh), patch.object(cloud,'mkdir',return_value='folder'), \
                    patch.object(cloud,'files',return_value=[]), patch.object(cloud,'share_token',return_value='new'), \
                    patch.object(cloud,'shared_files',return_value=fresh), \
                    patch.object(cloud,'request',side_effect=AssertionError('must not transfer another file')):
                with self.assertRaisesRegex(ServiceError,'已删除或大小已变化'):
                    cloud.save_selected(selected)

    def test_shared_file_selected_on_later_page_refreshes_its_own_page(self):
        cloud=Quark('unused-in-test')
        selected={'share_id':'abc123456789','fid':'selected','filename':'movie.mkv','size':9000000,
            'parent_fid':'folder','share_page':2}
        with patch.object(cloud,'mkdir',return_value='destination'), \
                patch.object(cloud,'files',side_effect=[[],[{'fid':'saved','file_name':'movie.mkv','size':9000000}]]), \
                patch.object(cloud,'share_token',return_value='fresh-session'), \
                patch.object(cloud,'shared_page',return_value=[{'fid':'selected','size':9000000,'share_fid_token':'fresh-file'}]) as page, \
                patch.object(cloud,'shared_files',side_effect=AssertionError('file is on page two')), \
                patch.object(cloud,'request',return_value={'data':{'save_as':{'save_as_top_fids':['saved']}}}):
            self.assertEqual(cloud.save_selected(selected),('saved','destination','movie.mkv'))
        page.assert_called_once_with('abc123456789','fresh-session','folder',2)

    def test_share_session_can_be_refreshed_despite_unexpired_search_cache(self):
        cloud=Quark('unused-in-test')
        cloud.share_cache[('abc123456789','')]=(__import__('time').time(),'old-share-token')
        with patch.object(cloud,'request',return_value={'data':{'stoken':'fresh-share-token'}}) as upstream:
            self.assertEqual(cloud.share_token('abc123456789'),'old-share-token')
            upstream.assert_not_called()
            self.assertEqual(cloud.share_token('abc123456789',refresh=True),'fresh-share-token')

    def test_already_saved_share_does_not_create_another_cloud_copy(self):
        cloud = Quark('unused-in-test')
        with patch.object(cloud, 'mkdir', return_value='folder'), \
                patch.object(cloud, 'files', return_value=[{'fid': 'owned', 'file_name': 'movie.mkv', 'size': 9000000}]), \
                patch.object(cloud, 'request', side_effect=AssertionError('must not transfer again')):
            self.assertEqual(cloud.save_selected({'filename': 'movie.mkv', 'size': 9000000}), ('owned', 'folder', 'movie.mkv'))


class AuthenticationAndDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        data = Path(cls.temp.name)
        (data / "cookie").write_text("__puus=test")
        config = {"session_secret": "test-only-session-secret", "password_hash": generate_password_hash("test-pass", method="pbkdf2:sha256:1000"),
            "quark_cookie": str(data / "cookie"), "openlist_url": "http://127.0.0.1:9", "openlist_token": "not-a-real-token",
            "nas_destination": "/NAS/影视/电影", "pansou_url": ""}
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
        self.module.searches.clear()
        self.module.magnet_probes.clear()

    def login(self):
        result = self.client.post("/api/login", json={"password": "test-pass"})
        self.assertEqual(result.status_code, 200)
        return result.json["csrf"]

    def test_download_endpoint_requires_login_and_csrf(self):
        self.assertEqual(self.client.post("/api/download", json={}).status_code, 401)
        csrf = self.login()
        self.assertEqual(self.client.post("/api/download", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/download", json={}, headers={"X-CSRF-Token": csrf, "Origin": "http://other.test"}).status_code, 403)

    def test_only_configured_username_can_sign_in(self):
        rejected = self.client.post('/api/login', json={'username': 'other', 'password': 'test-pass'})
        self.assertEqual(rejected.status_code, 401)
        accepted = self.client.post('/api/login', json={'username': 'admin', 'password': 'test-pass'})
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.json.get('csrf'))

    def test_duplicate_running_movie_reuses_existing_job(self):
        csrf = self.login()
        self.module.jobs.append({"id": "existing", "source_fid": "same-fid", "filename": "movie.mkv", "status": "downloading"})
        self.module.candidates["selected"] = {"id": "selected", "fid": "same-fid", "filename": "movie.mkv", "added_at": __import__("time").time()}
        with patch.object(self.module.openlist, "request", side_effect=AssertionError("must not create another task")):
            result = self.client.post("/api/download", json={"candidate_id": "selected"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json["reused"])
        self.assertEqual(result.json["job"]["id"], "existing")

    def test_frontend_candidates_never_include_cloud_credentials(self):
        value = self.module.public_candidate({"id": "x", "fid": "private", "title": "movie", "share_fid_token": "private-token", "password": "private-code"})
        self.assertNotIn("share_fid_token", value)
        self.assertNotIn("password", value)
        self.assertNotIn("fid", value)

    def test_saved_share_cannot_be_queued_twice_after_its_fid_changes(self):
        csrf = self.login()
        self.module.jobs.append({"id": "existing", "source_fid": "owned-new-fid", "filename": "movie.mkv",
            "candidate": {"id": "selected"}, "status": "downloading"})
        self.module.candidates["selected"] = {"id": "selected", "fid": "original-share-fid", "filename": "movie.mkv",
            "added_at": __import__("time").time()}
        result = self.client.post("/api/download", json={"candidate_id": "selected"}, headers={"X-CSRF-Token": csrf})
        self.assertTrue(result.json["reused"])
        self.assertEqual(len(self.module.jobs), 1)

    def test_cancelled_download_is_available_for_selection_again(self):
        self.module.jobs.append({"id": "old", "source_fid": "same", "status": "cancelled"})
        self.assertIsNone(self.module.public_candidate({"id": "candidate", "fid": "same"})["existing_job"])

    def test_search_requires_explicit_download_selection(self):
        csrf = self.login()
        with patch.object(self.module, "search_work"):
            result = self.client.post("/api/search", json={"query": "阿凡达3"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.module.jobs), 0)

    def test_search_checks_later_network_shares_when_old_catalog_links_fail(self):
        from media import resource
        meta={'query':'测试影片','title':'测试影片','year':'2020','aliases':['测试影片']}
        network=[resource({'url':'https://pan.quark.cn/s/'+f'a{i:011d}','note':'测试影片','source':'聚合'},'quark',meta) for i in range(1,31)]
        old=[{'share_id':f'b{i:011d}','source':'小雅目录','label':'旧目录'} for i in range(1,5)]
        def resolve(link, _):
            if link['share_id']==f'a{12:011d}':
                return [{'id':'matched-video','kind':'share','provider':'quark','filename':'测试影片.2020.mkv','size':9000000,'year':'2020'}]
            raise ServiceError('好友已取消了分享')
        self.module.searches['test']={'candidates':[],'notices':[],'unavailable':0,'status':'searching'}
        with patch.object(self.module.searcher,'metadata',return_value=meta), patch.object(self.module.searcher,'personal',return_value=[]), \
                patch.object(self.module.searcher,'pansou',return_value=network), patch.object(self.module.searcher,'xiaoya',return_value=old), \
                patch.object(self.module.searcher,'resolve_share',side_effect=resolve) as resolver:
            self.module.search_work('test','测试影片')
        result=self.module.searches['test'];by_id={c['id']:c for c in result['candidates']}
        self.assertEqual(result['status'],'complete');self.assertIn('matched-video',by_id)
        self.assertEqual(by_id[network[11]['id']]['check_status'],'valid')
        self.assertEqual(by_id[network[0]['id']]['check_status'],'unavailable')
        self.assertEqual(by_id[network[29]['id']]['check_status'],'unchecked')
        self.assertLessEqual(resolver.call_count,30);self.assertEqual(self.module.jobs,[])

    def test_public_supplement_timeout_does_not_mask_other_results_or_queue(self):
        m = self.module
        meta = {'query':'Test','title':'Test','original_title':'Test','year':'2021'}
        row = m.extra_sources._candidate(meta, 'APIBay','Test 2021','a'*40,30000000,8)
        original = dict(row, source='main', seeders=None)
        m.searches['test']={'created':0, 'candidates':[],'notices':[],'unavailable':0,'status':'searching'}
        with patch.dict(m.CONFIG, public_indexes=True), patch.object(m.searcher,'metadata',return_value=meta), \
                patch.object(m.searcher,'personal',return_value=[]), patch.object(m.searcher,'xiaoya',return_value=[]), \
                patch.object(m.searcher,'pansou',return_value=[original]), \
                patch.object(m.extra_sources,'anime',side_effect=TimeoutError('private information')), \
                patch.object(m.extra_sources,'movies',return_value=[row]):
            m.search_work('test', 'Test')
        result=m.searches['test']
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(result['candidates']),1)
        self.assertEqual(result['candidates'][0]['seeders'],8)
        self.assertEqual(result['supplements'],{'APIBay':1,'蜜柑计划':-1})
        self.assertNotIn('private information',str(result['notices']))
        self.assertEqual(m.jobs,[])

    def test_share_without_matching_file_is_distinct_from_expired_share(self):
        c={'id':'share','kind':'share_link','share_id':'abc123456789','source':'聚合'}
        self.module.searches['test']={'candidates':[],'notices':[],'unavailable':0}
        self.module.add_candidates('test',[c])
        with patch.object(self.module.searcher,'resolve_share',return_value=[]):
            files,error=self.module.check_share('test',c,{})
        self.assertEqual((files,error),([],''));self.assertEqual(c['check_status'],'no_match')
        self.assertEqual(self.module.searches['test']['unavailable'],0)

    def test_expired_quark_login_can_be_reconnected_inside_portal(self):
        c={'id':'share','kind':'share_link','share_id':'abc123456789','source':'聚合'}
        self.module.searches['test']={'candidates':[],'notices':[],'unavailable':0}
        self.module.add_candidates('test',[c])
        with patch.object(self.module.searcher,'resolve_share',side_effect=ServiceError('夸克登录已过期',31001)):
            self.module.check_share('test',c,{})
        self.assertTrue(self.module.searches['test']['quark_login_required'])
        self.assertEqual(self.module.public_candidate(c)['check_status'],'login_required')

    def test_previously_verified_share_opens_files_without_another_network_request(self):
        csrf=self.login();now=__import__('time').time()
        self.module.candidates['video']={'id':'video','kind':'share','filename':'movie.mkv','size':9000000,'added_at':now}
        self.module.candidates['share']={'id':'share','title':'测试影片','kind':'share_link','metadata':{},
            'check_status':'valid','resolved_at':now,'resolved_ids':['video'],'added_at':now}
        with patch.object(self.module.searcher,'resolve_share',side_effect=AssertionError('must use verified file cache')):
            r=self.client.post('/api/candidates/share/inspect',json={},headers={'X-CSRF-Token':csrf})
            result=self.client.get('/api/search/'+r.json['id'])
        self.assertEqual(result.json['status'],'complete')
        self.assertEqual(result.json['candidates'][0]['id'],'video');self.assertEqual(self.module.jobs,[])

    def test_discovery_refresh_request_reaches_catalog(self):
        self.login()
        with patch.object(self.module.catalog,'discover',return_value={'items':[]}) as discover:
            self.assertEqual(self.client.get('/api/discover?type=tv&refresh=1').status_code,200)
        discover.assert_called_once_with('tv',force=True)

    def test_login_qr_svg_is_available_only_after_portal_login(self):
        self.assertEqual(self.client.get('/api/quark/connect/test/image').status_code, 401)
        csrf = self.login()
        with patch.object(self.module.HTTP, 'json', return_value={'data': {'members': {'token': 'fake-login-token'}}}):
            result = self.client.post('/api/quark/connect', json={}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(result.status_code, 200)
        image = self.client.get('/api/quark/connect/' + result.json['id'] + '/image')
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.mimetype, 'image/svg+xml')
        self.assertIn(b'<svg', image.data)

    def test_long_smb_copy_keeps_metadata_connection_alive(self):
        job = {'id': 'long-copy', 'task_id': 'task', 'status': 'downloading', 'size': 100000000,
            'filename': 'movie.mkv', 'destination': '/NAS/影视/电影/测试', 'progress': 10}
        self.module.jobs.append(job)
        with patch.object(self.module.openlist, 'files', return_value=[]) as keepalive, \
                patch.object(self.module.openlist, 'task', return_value={'state': 1, 'progress': 12, 'error': ''}), \
                patch.object(self.module.time, 'monotonic', return_value=100), \
                patch.object(self.module.time, 'sleep', side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.module.watch_jobs()
        keepalive.assert_called_once_with('/NAS/影视/电影')
        self.assertEqual(job['status'], 'downloading')
        self.assertEqual(job['progress'], 12)

    def test_magnet_preview_requires_confirmation_and_does_not_start_downloader(self):
        csrf=self.login()
        with patch.object(self.module.qbit, 'request', side_effect=AssertionError('preview must not start a torrent')):
            r=self.client.post('/api/magnets/preview',json={'title':'测试影片','magnet':'magnet:?xt=urn:btih:'+'a'*40},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);self.assertEqual(r.json['candidate']['kind'],'magnet')
        self.assertEqual(len(self.module.jobs),0)

    def test_unresolved_share_cannot_be_presented_as_direct_download(self):
        csrf=self.login()
        self.module.candidates['share-link']={'id':'share-link','kind':'external','filename':'测试影片',
            'added_at':__import__('time').time()}
        r=self.client.post('/api/download',json={'candidate_id':'share-link'},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);self.assertEqual(self.module.jobs,[])

    def test_same_magnet_hash_reuses_job_even_with_different_title(self):
        self.module.jobs.append({'id':'old','status':'downloading','torrent_hash':'a'*40,'filename':'file1'})
        c={'id':'new','kind':'magnet','hash':'a'*40,'filename':'file2'}
        self.assertEqual(self.module.public_candidate(c)['existing_job'],'old')

    def test_library_excludes_known_partial_downloads(self):
        self.login()
        base='/NAS/影视/电影'
        self.module.jobs.extend([{'id':'active','destination':base+'/partial','status':'downloading'},
            {'id':'done','destination':base+'/finished','status':'complete','title':'完整影片'}])
        with patch.object(self.module.openlist,'files',side_effect=lambda p:[
                {'name':'partial','is_dir':True},{'name':'finished','is_dir':True},{'name':'manually-saved','is_dir':True}] if p==base else []):
            r=self.client.get('/api/library')
        self.assertEqual([x['title'] for x in r.json['items']],['完整影片','manually-saved'])
        self.assertTrue(r.json['items'][0]['verified']);self.assertFalse(r.json['items'][1]['verified'])

    def test_cloud_file_picker_is_authenticated_and_requires_csrf(self):
        self.assertEqual(self.client.post('/api/quark/files',json={}).status_code,401)
        self.login()
        self.assertEqual(self.client.post('/api/quark/files',json={}).status_code,403)
        self.assertEqual(self.client.post('/api/jobs/test/delete',json={}).status_code,403)

    def test_browsing_share_creates_selectable_files_but_does_not_download(self):
        csrf=self.login();now=__import__('time').time()
        self.module.candidates['link']={'id':'link','kind':'share_link','metadata':{},'added_at':now,'share_id':'abc123456789'}
        file={'id':'chosen','kind':'share','fid':'private-fid','share_fid_token':'private-token','title':'测试影片',
            'year':'2020','filename':'movie.mkv','size':9000000,'quality':'1080P','source':'聚合'}
        with patch.object(self.module.searcher,'browse_files',return_value={'folders':[],'files':[file],'page':1,'has_more':False}):
            r=self.client.post('/api/candidates/link/files',json={'parent':'0'},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);self.assertEqual(self.module.jobs,[])
        self.assertNotIn('private-token',r.get_data(as_text=True));self.assertNotIn('private-fid',r.get_data(as_text=True))
        queued=self.client.post('/api/download',json={'candidate_id':'chosen'},headers={'X-CSRF-Token':csrf})
        self.assertEqual(queued.status_code,200);self.assertEqual(len(self.module.jobs),1)
        self.assertEqual(self.module.jobs[0]['status'],'queued')

    def test_personal_quark_file_can_be_selected_without_share_transfer(self):
        csrf=self.login()
        file={'id':'own-file','kind':'personal','fid':'private-fid','title':'影片','year':'',
            'filename':'own.mkv','size':9000000,'quality':'未标注','source':'我的夸克'}
        with patch.object(self.module.searcher,'browse_files',return_value={'folders':[],'files':[file],'page':1,'has_more':False}):
            r=self.client.post('/api/quark/files',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.json['files'][0]['kind'],'personal');self.assertEqual(self.module.jobs,[])
        self.assertIn('own-file',self.module.candidates)

    def test_unresolved_or_expired_share_cannot_be_browsed(self):
        csrf=self.login()
        self.module.candidates['old']={'id':'old','kind':'share_link','added_at':0,'metadata':{}}
        with patch.object(self.module.searcher,'browse_files',side_effect=AssertionError('must not call expired share')):
            r=self.client.post('/api/candidates/old/files',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400)

    def test_running_download_cannot_be_deleted(self):
        csrf=self.login();self.module.jobs.append({'id':'active','status':'downloading','engine':'qbittorrent'})
        with patch.object(self.module.torrents,'discard') as discard:
            r=self.client.post('/api/jobs/active/delete',json={'remove_cache':True},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);discard.assert_not_called();self.assertEqual(len(self.module.jobs),1)

    def test_cancelled_magnet_deletion_requires_cache_confirmation(self):
        csrf=self.login();self.module.jobs.append({'id':'cancelled','status':'cancelled','engine':'qbittorrent'})
        with patch.object(self.module.torrents,'discard') as discard:
            r=self.client.post('/api/jobs/cancelled/delete',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);discard.assert_not_called();self.assertEqual(self.module.jobs[0]['status'],'cancelled')

    def test_cancelled_task_can_be_removed_without_touching_nas(self):
        csrf=self.login();self.module.jobs.append({'id':'cancelled','status':'cancelled','engine':'qbittorrent'})
        with patch.object(self.module.torrents,'discard') as discard,patch.object(self.module.openlist,'request',side_effect=AssertionError('must preserve NAS')):
            r=self.client.post('/api/jobs/cancelled/delete',json={'remove_cache':True},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);self.assertTrue(r.json['nas_untouched']);discard.assert_called_once()
        self.assertEqual(self.module.jobs,[])

    def test_failed_delete_restores_record_so_user_can_retry(self):
        csrf=self.login();self.module.jobs.append({'id':'failed','status':'failed','engine':'qbittorrent'})
        with patch.object(self.module.torrents,'discard',side_effect=ServiceError('下载器暂时不可用')):
            r=self.client.post('/api/jobs/failed/delete',json={'remove_cache':True},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);self.assertEqual(self.module.jobs[0]['status'],'failed')

    def test_completed_download_deletes_only_history(self):
        csrf=self.login();self.module.jobs.append({'id':'done','status':'complete','engine':'quark','destination':'/NAS/keep'})
        with patch.object(self.module.torrents,'discard',side_effect=AssertionError('must preserve files')), \
                patch.object(self.module.openlist,'request',side_effect=AssertionError('must preserve NAS')):
            r=self.client.post('/api/jobs/done/delete',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);self.assertFalse(r.json['cache_removed']);self.assertEqual(self.module.jobs,[])

    def test_delete_returns_busy_instead_of_deadlocking_job_watcher(self):
        csrf=self.login()
        with patch.object(self.module.torrents,'operation_lock') as operation:
            operation.acquire.return_value=False
            r=self.client.post('/api/jobs/test/delete',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);operation.release.assert_not_called()

    def test_watcher_starts_second_probe_while_first_waits_for_metadata(self):
        first={'id':'old-probe','engine':'qbittorrent','status':'metadata'}
        second={'id':'next-probe','engine':'qbittorrent','status':'queued'}
        self.module.jobs[:]=[second,first]
        with patch.object(self.module.torrents,'poll'),patch.object(self.module.threading,'Thread') as thread, \
                patch.object(self.module,'launch_lock') as launcher, \
                patch.object(self.module.time,'sleep',side_effect=StopIteration):
            launcher.acquire.return_value=True
            with self.assertRaises(StopIteration):self.module.watch_jobs()
        self.assertEqual(first['status'],'metadata');self.assertEqual(second['status'],'preparing')
        self.assertEqual(thread.call_args.kwargs['args'],(second,))
        thread.return_value.start.assert_called_once()

    def test_payload_and_export_wait_can_be_cancelled_without_nas_operations(self):
        csrf=self.login()
        for status in ['download_wait','export_wait']:
            with self.subTest(status=status):
                self.module.jobs[:]=[{'id':'waiting','engine':'qbittorrent','status':status,'torrent_hash':'a'*40}]
                with patch.object(self.module.qbit,'stop') as stop,patch.object(self.module.openlist,'request') as nas:
                    r=self.client.post('/api/jobs/waiting/cancel',json={},headers={'X-CSRF-Token':csrf})
                self.assertEqual(r.status_code,200);self.assertEqual(self.module.jobs[0]['status'],'cancelled')
                stop.assert_called_once();nas.assert_not_called()

    def test_public_queue_explains_wait_without_exposing_candidate(self):
        self.login()
        self.module.jobs[:]=[{'id':'queued','engine':'qbittorrent','status':'download_wait',
            'candidate':{'magnet':'private-magnet'}},{'id':'running','engine':'qbittorrent','status':'downloading'}]
        r=self.client.get('/api/jobs')
        self.assertIn('前一项磁力下载',r.json['jobs'][0]['queue_reason'])
        self.assertNotIn('private-magnet',r.get_data(as_text=True))

    def test_metadata_precheck_is_authenticated_csrf_protected_and_explicit(self):
        self.assertEqual(self.client.post('/api/magnets/c/metadata',json={}).status_code,401)
        csrf=self.login()
        self.assertEqual(self.client.post('/api/magnets/c/metadata',json={}).status_code,403)
        self.module.candidates['c']={'kind':'magnet','magnet':'magnet:?xt=urn:btih:'+'a'*40,'added_at':__import__('time').time()}
        result={'status':'ready','size':100,'file_count':1,'files':[{'name':'example.txt','size':100}],'truncated':False}
        with patch.object(self.module.qbit,'metadata',return_value=result) as metadata,patch.object(self.module.qbit,'add') as add:
            r=self.client.post('/api/magnets/c/metadata',json={},headers={'X-CSRF-Token':csrf})
            again=self.client.post('/api/magnets/c/metadata',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);self.assertEqual(again.json,result)
        metadata.assert_called_once();add.assert_not_called();self.assertEqual(self.module.jobs,[])

    def test_metadata_precheck_throttles_polling_and_bounds_parallel_work(self):
        csrf=self.login();headers={'X-CSRF-Token':csrf}
        for key,char in [('a','a'),('b','b'),('c','c')]:
            self.module.candidates[key]={'kind':'magnet','magnet':'magnet:?xt=urn:btih:'+char*40,'added_at':__import__('time').time()}
        with patch.object(self.module.qbit,'metadata',return_value={'status':'pending'}) as metadata:
            for key in ['a','a','b']:
                self.assertEqual(self.client.post('/api/magnets/'+key+'/metadata',json={},headers=headers).status_code,200)
            self.assertEqual(self.client.post('/api/magnets/c/metadata',json={},headers=headers).status_code,400)
        self.assertEqual(metadata.call_count,2);self.assertEqual(self.module.jobs,[])

    def test_metadata_precheck_rejects_other_providers_before_network_call(self):
        csrf=self.login();self.module.candidates['external']={'kind':'external','added_at':__import__('time').time()}
        with patch.object(self.module.qbit,'metadata') as metadata:
            r=self.client.post('/api/magnets/external/metadata',json={},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);metadata.assert_not_called()

    def test_studio_requires_login_and_csrf_and_does_not_create_downloads(self):
        self.assertEqual(self.client.get('/api/studio/state').status_code,401)
        csrf=self.login()
        self.assertEqual(self.client.post('/api/studio/items',json={'title':'接口测试'}).status_code,403)
        r=self.client.post('/api/studio/items',json={'title':'接口测试','year':'2024'},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,200);jid=r.json['item']['id']
        try:
            self.assertEqual(self.module.jobs,[])
            state=self.client.get('/api/studio/state').json
            self.assertEqual(state['selection_mode'],'manual');self.assertEqual(state['storage_mode'],'nas')
            self.assertIn(jid,[i['id'] for i in state['items']])
            self.assertEqual(self.client.get('/studio').status_code,200)
        finally:self.module.studio_store.action(jid,'remove')

    def test_confirmed_download_can_be_linked_to_watchlist_without_auto_start(self):
        csrf=self.login();item,_=self.module.studio_store.add({'title':'绑定测试','year':'2024'})
        self.module.candidates['studio-candidate']={'id':'studio-candidate','kind':'magnet','hash':'d'*40,
            'magnet':'magnet:?xt=urn:btih:'+'d'*40,'title':'绑定测试','year':'2024','filename':'测试磁力',
            'size':None,'quality':'未标注','source':'自建测试','added_at':__import__('time').time()}
        try:
            with patch.dict(self.module.CONFIG,{'qbittorrent_url':'http://localhost:9'}),patch.object(self.module.qbit,'add') as add:
                r=self.client.post('/api/download',json={'candidate_id':'studio-candidate','watch_id':item['id']},headers={'X-CSRF-Token':csrf})
            self.assertEqual(r.status_code,200);self.assertEqual(r.json['job']['status'],'queued')
            self.assertEqual(self.module.studio_store.get(item['id'])['job_id'],r.json['job']['id'])
            add.assert_not_called()
        finally:self.module.studio_store.action(item['id'],'remove')

    def test_missing_watchlist_item_cannot_create_a_download(self):
        csrf=self.login()
        r=self.client.post('/api/download',json={'candidate_id':'any','watch_id':'missing'},headers={'X-CSRF-Token':csrf})
        self.assertEqual(r.status_code,400);self.assertEqual(self.module.jobs,[])


if __name__ == "__main__":
    unittest.main()
