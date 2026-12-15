import base64
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import Mock, patch

from media import MediaCatalog, magnet_info, parse_size_bytes, poster_url, resource
from services import OpenList, ServiceError
from torrents import QBittorrent, TorrentWorkflow, relative_file

HASH = '0123456789abcdef0123456789abcdef01234567'
MAGNET = 'magnet:?xt=urn:btih:' + HASH
META = {'title':'测试影片', 'year':'2020', 'poster':'', 'aliases':['测试影片'], 'query':'测试影片'}


class MediaInputTests(unittest.TestCase):
    def test_discovery_manual_refresh_bypasses_hour_cache_but_limits_repeat_requests(self):
        with tempfile.TemporaryDirectory() as td:
            catalog=MediaCatalog(td)
            with patch.object(catalog.http,'json',side_effect=[{'subjects':[{'id':'1','title':'旧目录'}]},
                    {'subjects':[{'id':'2','title':'新目录'}]}]) as upstream, patch('media.time.time',return_value=1000) as clock:
                first=catalog.discover()
                clock.return_value=1120
                self.assertEqual(catalog.discover()['items'][0]['title'],'旧目录')
                refreshed=catalog.discover(force=True)
                self.assertEqual(refreshed['items'][0]['title'],'新目录')
                self.assertGreater(refreshed['updated_at'],first['updated_at'])
                clock.return_value=1150
                self.assertEqual(catalog.discover(force=True),refreshed)
                self.assertEqual(upstream.call_count,2)

    def test_discovery_failed_refresh_preserves_last_successful_timestamp(self):
        with tempfile.TemporaryDirectory() as td:
            catalog=MediaCatalog(td)
            with patch.object(catalog.http,'json',return_value={'subjects':[{'title':'已有目录'}]}), patch('media.time.time',return_value=1000):
                first=catalog.discover()
            with patch.object(catalog.http,'json',side_effect=ServiceError('timeout')), patch('media.time.time',return_value=1200):
                stale=catalog.discover(force=True)
            self.assertTrue(stale['stale']);self.assertEqual(stale['updated_at'],first['updated_at'])

    def test_poster_proxy_only_allows_exact_douban_image_paths(self):
        good = 'https://img9.doubanio.com/view/photo/s_ratio_poster/public/p123.jpg'
        self.assertEqual(poster_url(good), good)
        for bad in ['http://127.0.0.1/x.jpg', 'https://img9.doubanio.com.evil.test/view/photo/x.jpg',
                'https://img9.doubanio.com:8080/view/photo/x.jpg', 'https://user@img9.doubanio.com/view/photo/x.jpg',
                'https://img9.doubanio.com/admin', good+'?redirect=http://localhost', 'https://img9.doubanio.com/view/photo/x.svg']:
            with self.assertRaises(ServiceError): poster_url(bad)

    def test_poster_rejects_html_or_svg_as_image(self):
        for data in [b'<html>Error</html>',b'<svg xmlns="http://www.w3.org/2000/svg"></svg>']:
            with self.assertRaises(ServiceError): MediaCatalog.mime(data)
        self.assertEqual(MediaCatalog.mime(b'\xff\xd8\xffdata'), 'image/jpeg')

    def test_magnet_base32_and_hex_deduplicate_to_same_hash(self):
        b32 = base64.b32encode(bytes.fromhex(HASH)).decode()
        self.assertEqual(magnet_info('magnet:?xt=urn:btih:'+b32)['hash'], HASH)
        parsed=magnet_info(MAGNET+'&tr=udp%3A%2F%2Ftracker.example%3A80&x.pe=127.0.0.1:22&xs=http://127.0.0.1/')
        self.assertIn('tracker.example', parsed['magnet'])
        self.assertNotIn('127.0.0.1', parsed['magnet'])
        self.assertNotIn('192.168',magnet_info(MAGNET+'&tr=http%3A%2F%2F192.168.1.1%2F')['magnet'])
        for value in ['http://localhost/admin','magnet:?xt=urn:btih:xyz',MAGNET+'&xt=urn:btih:'+'a'*40,MAGNET+'\nhttp://localhost']:
            with self.assertRaises(ServiceError): magnet_info(value)

    def test_provider_links_are_validated_and_capabilities_distinct(self):
        aliyun=resource({'url':'https://www.alipan.com/s/abc123456','password':'xy12','source':'plugin:hunhepan','note':'测试影片'},'aliyun',META)
        self.assertEqual(aliyun['kind'],'external');self.assertEqual(aliyun['access_code'],'xy12')
        baidu=resource({'url':'https://pan.baidu.com/s/1AbCdEfGhI','password':'xy12','source':'plugin:hunhepan','note':'测试影片'},'baidu',META)
        self.assertEqual(baidu['kind'],'share_link');self.assertEqual(baidu['share_id'],'AbCdEfGhI');self.assertEqual(baidu['access_code'],'xy12')
        quark=resource({'url':'https://pan.quark.cn/s/abc123456789'},'quark',META)
        self.assertEqual(quark['kind'],'share_link')
        self.assertIsNone(resource({'url':'http://localhost/admin'},'quark',META))
        self.assertIsNone(resource({'url':'https://pan.baidu.com.evil.test/s/1AbCdEfGhI'},'baidu',META))
        self.assertEqual(resource({'url':MAGNET},'magnet',META)['kind'],'magnet')
        self.assertIsNone(resource({'url':MAGNET,'note':'测试影片 2019'},'magnet',META))

    def test_misclassified_quark_share_keeps_internal_file_picker(self):
        value=resource({'url':'https://pan.quark.cn/s/abc123456789'},'others',META)
        self.assertEqual(value['provider'],'quark');self.assertEqual(value['kind'],'share_link')
        self.assertIsNone(resource({'url':'https://pan.quark.cn.evil.test/s/abc123456789'},'others',META))
        bd=resource({'url':'https://yun.baidu.com/share/init?surl=AbCdEfGhI&pwd=a1b2'},'others',META)
        self.assertEqual(bd['provider'],'baidu');self.assertEqual(bd['kind'],'share_link');self.assertEqual(bd['share_id'],'AbCdEfGhI');self.assertEqual(bd['access_code'],'a1b2')

    def test_torrent_paths_cannot_escape_cache(self):
        for value in ['../a.mkv','a/../../b','/tmp/file','C:\\file','a//b','a/./b','a\x00b']:
            with self.assertRaises(ServiceError): relative_file(value)
        self.assertEqual(relative_file('电影/字幕/中文.srt'),'电影/字幕/中文.srt')

    def test_parse_size_bytes_extracts_media_sizes_and_ignores_network_labels(self):
        self.assertEqual(parse_size_bytes('走马上任 4K SDR [214.4G] 40集全'), 214_400_000_000)
        self.assertEqual(parse_size_bytes('星际穿越 1080P REMUX 32.5 GB'), 32_500_000_000)
        self.assertEqual(parse_size_bytes('某片 850MB 精简版'), 850_000_000)
        self.assertEqual(parse_size_bytes('蓝光原盘合集 1.2TB'), 1_200_000_000_000)
        self.assertIsNone(parse_size_bytes('支持 5G 网络 4G 观看'))
        cand = resource({'url': 'https://pan.quark.cn/s/abc123456789', 'note': '测试影片 4K 48.2GB'}, 'quark', META)
        self.assertEqual(cand['size'], 48_200_000_000)
        self.assertTrue(cand['size_estimated'])

    def test_multiple_nas_copy_tasks_are_all_returned(self):
        client=OpenList('http://localhost','test')
        with patch.object(client,'request',return_value={'tasks':[{'id':'a'},{'id':'b'}]}):
            self.assertEqual(client.copy_many('/source','/nas',['movie.mkv','subtitle.srt']),['a','b'])


class TorrentWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.qbit=Mock();self.nas=Mock()
        self.config={'torrent_cache':str(self.root),'torrent_host_cache':'/cache',
            'torrent_openlist_root':'/本地/cache','nas_destination':'/NAS','torrent_max_bytes':1000000}
        self.flow=TorrentWorkflow(self.config,self.qbit,self.nas,lambda j,**v:j.update(v))
        self.job={'id':'test-job-1234','torrent_hash':HASH,'title':'测试影片','year':'2020','filename':'test.mkv',
            'status':'metadata','candidate':{'magnet':MAGNET},'engine':'qbittorrent'}
        self.flow.cache(self.job).mkdir()

    def tearDown(self):self.temp.cleanup()

    def test_no_content_starts_before_metadata_size_and_disk_checks(self):
        self.qbit.owned.return_value={'downloaded':0};self.qbit.files.return_value=[{'name':'movie.mkv','size':2000000,'priority':1}]
        with self.assertRaisesRegex(ServiceError,'超过当前缓存上限'):self.flow.poll(self.job)
        self.qbit.stop.assert_called_once();self.qbit.start.assert_not_called()

    def test_metadata_paths_are_checked_before_start(self):
        self.qbit.owned.return_value={};self.qbit.files.return_value=[{'name':'../movie.mkv','size':100,'priority':1}]
        with self.assertRaises(ServiceError):self.flow.poll(self.job)
        self.qbit.start.assert_not_called()

    def test_retry_manifest_includes_already_completed_selected_files(self):
        entries=self.flow.inventory(self.job,[{'name':'complete.mkv','size':100,'priority':1,'is_seed':True},
            {'name':'partial.srt','size':10,'priority':1,'is_seed':False},
            {'name':'excluded.txt','size':20,'priority':0,'is_seed':True}])
        self.assertEqual(entries,[{'name':'complete.mkv','size':100},{'name':'partial.srt','size':10}])

    def test_accepted_magnet_has_grace_period_before_async_task_appears(self):
        self.job['metadata_at']=time.time();self.qbit.info.return_value=None
        self.flow.poll(self.job)
        self.qbit.owned.assert_not_called();self.qbit.files.assert_not_called()
        self.assertEqual(self.job['status'],'metadata')

    def test_retry_can_resume_a_stopped_magnet_without_metadata(self):
        q=QBittorrent({})
        with patch.object(q,'info',return_value={'size':0,'tags':'arthur-'+self.job['id']}),patch.object(q,'start') as start:
            q.add(self.job,'/cache')
        start.assert_called_once_with(self.job)

    def test_cleanup_can_resume_after_restart_once_nas_is_verified(self):
        self.job.update(status='complete',nas_verified=True,cache_retained=True)
        self.qbit.info.return_value=None
        self.flow.cleanup(self.job)
        self.qbit.forget.assert_not_called();self.assertFalse(self.flow.cache(self.job).exists())
        self.assertFalse(self.job['cache_retained'])

    def test_export_waits_for_every_copy_task_before_cleanup(self):
        self.job.update(status='exporting',export_tasks=['a','b'],destination='/NAS/test',manifest=[{'name':'movie.mkv','size':10}])
        self.nas.task.side_effect=[{'state':2,'progress':100},{'state':1,'progress':50}]
        self.flow.poll_export(self.job)
        self.assertEqual(self.job['status'],'exporting');self.qbit.forget.assert_not_called()
        self.assertTrue(self.flow.cache(self.job).exists())

    def test_nas_size_mismatch_preserves_cache(self):
        self.job.update(status='exporting',export_tasks=['a'],destination='/NAS/test',manifest=[{'name':'movie.mkv','size':10}])
        self.nas.task.return_value={'state':2,'progress':100};self.nas.files.return_value=[{'name':'movie.mkv','size':9,'is_dir':False}]
        with self.assertRaisesRegex(ServiceError,'核对未通过'):self.flow.poll_export(self.job)
        self.qbit.forget.assert_not_called();self.assertTrue(self.flow.cache(self.job).exists())

    def test_nested_files_all_verified_before_owned_cache_is_removed(self):
        self.job.update(status='exporting',export_tasks=['a','b'],destination='/NAS/test',manifest=[{'name':'film/movie.mkv','size':10},{'name':'字幕.srt','size':5}])
        self.nas.task.return_value={'state':2,'progress':100}
        self.nas.files.side_effect=[[{'name':'movie.mkv','size':10,'is_dir':False}],[{'name':'字幕.srt','size':5,'is_dir':False}]]
        self.flow.poll_export(self.job)
        self.assertEqual(self.nas.files.call_count,2);self.assertEqual(self.job['status'],'complete')
        self.assertFalse(self.job['cache_retained']);self.assertFalse(self.flow.cache(self.job).exists())

    def test_existing_nas_content_is_never_overwritten(self):
        self.job['manifest']=[{'name':'movie.mkv','size':10}]
        (self.flow.cache(self.job)/'movie.mkv').write_bytes(b'1234567890')
        self.nas.ensure_folder.return_value='/NAS/existing';self.nas.files.return_value=[{'name':'original.mkv'}]
        with self.assertRaisesRegex(ServiceError,'已有内容'):self.flow.begin_export(self.job)
        self.nas.copy_many.assert_not_called()

    def test_cannot_operate_a_torrent_created_outside_this_web_app(self):
        q=QBittorrent({})
        with self.assertRaisesRegex(ServiceError,'未操作其他任务'):
            q.owned(self.job,{'hash':HASH,'tags':'some-other-app'})

    def test_qbittorrent_524_json_add_response_is_supported(self):
        q=QBittorrent({})
        with patch.object(q,'info',return_value=None),patch.object(q,'request',return_value={
                'success_count':1,'failure_count':0,'pending_count':0,'added_torrent_ids':[HASH]}) as request:
            q.add(self.job,'/cache/test-job-1234')
        self.assertEqual(request.call_args.args[1]['stopCondition'],'MetadataReceived')

    def test_qbittorrent_524_login_204_keeps_server_cookie(self):
        q=QBittorrent({'qbittorrent_url':'http://localhost','qbittorrent_username':'test','qbittorrent_password':'test'})
        q.session.cookies.set('QBT_SID_8080','test-session')
        auth=Mock(status_code=204,text='');response=Mock(status_code=200,headers={'Content-Type':'application/json'})
        response.json.return_value=[]
        with patch.object(q.session,'post',return_value=auth),patch.object(q.session,'request',return_value=response):
            self.assertEqual(q.request('torrents/info'),[])

    def test_symlink_cache_or_invalid_job_id_cannot_be_cleaned(self):
        for jid in ['../data','short','/mnt/data','test-job/abc']:
            with self.assertRaises(ServiceError):self.flow.cache({'id':jid})

    def test_discard_removes_only_owned_stopped_torrent_and_cache(self):
        self.job['status']='cancelled'
        cache=self.flow.cache(self.job);(cache/'partial.mkv').write_bytes(b'partial')
        self.qbit.info.return_value={'tags':'arthur-'+self.job['id']}
        self.flow.discard(self.job)
        self.assertFalse(cache.exists());self.qbit.owned.assert_called_once()
        self.qbit.stop.assert_called_once();self.qbit.forget.assert_called_once()
        self.assertEqual(self.nas.mock_calls,[])

    def test_discard_rejects_foreign_torrent_before_deleting_cache(self):
        self.job['status']='failed';cache=self.flow.cache(self.job)
        (cache/'partial.mkv').write_bytes(b'keep')
        self.qbit.owned.side_effect=ServiceError('未操作其他任务')
        with self.assertRaises(ServiceError):self.flow.discard(self.job)
        self.assertTrue((cache/'partial.mkv').exists());self.qbit.forget.assert_not_called()

    def test_discard_preserves_cache_while_nas_copy_is_still_running(self):
        self.job.update(status='failed',export_tasks=['copy-still-running'])
        cache=self.flow.cache(self.job);(cache/'complete.mkv').write_bytes(b'keep')
        self.nas.task.return_value={'state':1,'progress':80}
        with self.assertRaisesRegex(ServiceError,'NAS 仍在转存'):self.flow.discard(self.job)
        self.assertTrue((cache/'complete.mkv').exists());self.qbit.forget.assert_not_called()

    def test_discard_can_remove_cache_after_downloader_task_was_already_removed(self):
        self.job['status']='cancelled';self.qbit.info.return_value=None
        self.flow.discard(self.job)
        self.assertFalse(self.flow.cache(self.job).exists());self.qbit.forget.assert_not_called()

    def test_discard_rejects_active_or_outside_cache_paths(self):
        with self.assertRaises(ServiceError):self.flow.discard(self.job)
        self.job.update(status='cancelled',id='../neighbor')
        with self.assertRaises(ServiceError):self.flow.discard(self.job)
        self.qbit.forget.assert_not_called()

    def test_metadata_poll_records_actual_connections_without_claiming_no_seeders(self):
        self.qbit.info.return_value={'state':'metaDL','size':0}
        self.qbit.owned.return_value={'state':'metaDL','size':0,'num_seeds':0,'num_leechs':2}
        self.qbit.files.return_value=[];self.job['metadata_at']=time.time()
        self.flow.poll(self.job)
        self.assertEqual(self.job['peers'],2);self.assertEqual(self.job['status'],'metadata')
        self.qbit.start.assert_not_called()

    def test_diagnostics_are_read_only_and_do_not_disclose_tracker_credentials(self):
        q=QBittorrent({});self.job['status']='cancelled'
        info={'tags':'arthur-'+self.job['id'],'state':'stoppedDL','size':0,'num_seeds':0,'num_leechs':0}
        data={'app/preferences':{'dht':True,'pex':True,'listen_port':25803},
            'transfer/info':{'dht_nodes':0,'connection_status':'firewalled'},
            'torrents/trackers?hash='+HASH:[{'url':'https://user:private@tracker.example/announce?passkey=secret','status':4,'msg':'private'}]}
        with patch.object(q,'info',return_value=info),patch.object(q,'request',side_effect=lambda path:data[path]) as request:
            report=q.diagnostics(self.job)
        self.assertEqual(report['trackers'][0]['host'],'tracker.example')
        self.assertNotIn('secret',str(report));self.assertNotIn('private',str(report))
        self.assertTrue(any('不能直接判定' in note for note in report['notes']))
        self.assertTrue(any('已停止' in note for note in report['notes']))
        self.assertTrue(all(call.args[0] in data and len(call.args)==1 for call in request.call_args_list))

    def torrent_state(self, **values):
        info = {'state':'stoppedDL', 'downloaded':0, 'progress':0, 'size':100,
            'num_seeds':0, 'num_leechs':0, **values}
        self.qbit.info.return_value=info
        self.qbit.owned.return_value=info
        return info

    def test_valid_metadata_waits_for_payload_slot_without_starting_content(self):
        self.torrent_state()
        self.qbit.files.return_value=[{'name':'movie.mkv','size':100,'priority':1}]
        self.flow.poll(self.job)
        self.assertEqual(self.job['status'],'download_wait')
        self.assertEqual(self.job['size'],100)
        self.qbit.stop.assert_called_once();self.qbit.start.assert_not_called()

    def test_metadata_timeout_uses_attempt_time_and_retains_cache(self):
        self.torrent_state(state='metaDL',size=0,last_activity=1000)
        self.qbit.files.return_value=[];self.job['metadata_at']=100
        with patch('torrents.time.time',return_value=1000),self.assertRaisesRegex(ServiceError,'等待种子信息已超过'):
            self.flow.poll(self.job)
        self.assertEqual(self.job['timeout_stage'],'metadata')
        self.qbit.stop.assert_called_once();self.qbit.start.assert_not_called()
        self.assertTrue(self.flow.cache(self.job).exists());self.assertEqual(self.nas.mock_calls,[])

    def test_payload_does_not_start_when_another_job_owns_slot(self):
        self.job.update(status='download_wait',size=100)
        self.torrent_state()
        self.flow.poll(self.job,allow_download=False)
        self.qbit.start.assert_not_called()
        self.assertEqual(self.job['status'],'download_wait')

    def test_low_disk_waits_then_starts_when_space_returns(self):
        self.job.update(status='download_wait',size=100)
        self.torrent_state()
        with patch('torrents.shutil.disk_usage',return_value=Mock(free=10)):
            self.flow.poll(self.job)
        self.assertEqual(self.job['status'],'download_wait');self.assertIn('缓存空间不足',self.job['queue_note'])
        self.qbit.start.assert_not_called()
        with patch('torrents.shutil.disk_usage',return_value=Mock(free=3*1024**3)):
            self.flow.poll(self.job)
        self.assertEqual(self.job['status'],'downloading');self.assertEqual(self.job['queue_note'],'')
        self.qbit.start.assert_called_once()

    def test_tracker_activity_does_not_reset_payload_stall_timer(self):
        self.job.update(status='downloading',last_data_at=100,observed_downloaded=10)
        self.torrent_state(state='stalledDL',downloaded=10,last_activity=1101)
        with patch('torrents.time.time',return_value=1101),self.assertRaisesRegex(ServiceError,'没有收到新的下载数据'):
            self.flow.poll(self.job)
        self.assertEqual(self.job['timeout_stage'],'download')
        self.qbit.stop.assert_called_once();self.qbit.forget.assert_not_called()
        self.assertTrue(self.flow.cache(self.job).exists())

    def test_new_payload_resets_stall_timer_even_when_current_speed_is_zero(self):
        self.job.update(status='downloading',last_data_at=100,observed_downloaded=10)
        self.torrent_state(state='stalledDL',downloaded=20,dlspeed=0)
        with patch('torrents.time.time',return_value=1101):self.flow.poll(self.job)
        self.assertEqual(self.job['last_data_at'],1101)
        self.assertEqual(self.job['downloaded_bytes'],20);self.qbit.stop.assert_not_called()

    def test_old_running_record_initializes_payload_timer_without_restart(self):
        self.job.update(status='downloading',started_at=1)
        self.torrent_state(state='downloading',downloaded=10)
        with patch('torrents.time.time',return_value=100000):self.flow.poll(self.job)
        self.assertEqual(self.job['status'],'downloading');self.assertEqual(self.job['last_data_at'],100000)
        self.qbit.start.assert_not_called();self.qbit.stop.assert_not_called()

    def test_completed_payload_waits_for_nas_slot_without_creating_copy(self):
        self.job.update(status='downloading')
        self.torrent_state(state='stoppedUP',progress=1,downloaded=100)
        self.flow.poll(self.job)
        self.assertEqual(self.job['status'],'export_wait');self.assertEqual(self.job['speed'],0)
        self.assertEqual(self.nas.mock_calls,[])
        with patch.object(self.flow,'begin_export') as export:
            self.flow.poll(self.job,allow_export=False)
            export.assert_not_called()
            self.flow.poll(self.job,allow_export=True)
            export.assert_called_once_with(self.job)

    def test_standalone_metadata_precheck_exposes_only_validated_file_details(self):
        q=QBittorrent({})
        raw={'info':{'files':[{'path':'example/file.txt','length':10}]},
            'trackers':[{'url':'https://private:password@tracker.invalid/secret'}],'comment':'private comment'}
        with patch.object(q,'request',return_value=raw) as request:
            result=q.metadata(MAGNET)
        self.assertEqual(result,{'status':'ready','size':10,'file_count':1,
            'files':[{'name':'example/file.txt','size':10}],'truncated':False})
        self.assertEqual(request.call_args.args[0],'torrents/fetchMetadata')
        self.assertEqual(magnet_info(request.call_args.args[1]['source'])['hash'],HASH)
        self.assertEqual(request.call_count,1)
        self.assertNotIn('private',str(result))

    def test_standalone_metadata_precheck_pending_does_not_add_a_torrent(self):
        q=QBittorrent({})
        with patch.object(q,'request',return_value={'infohash_v1':HASH}) as request:
            self.assertEqual(q.metadata(MAGNET),{'status':'pending'})
        self.assertEqual(request.call_count,1);self.assertNotIn('torrents/add',str(request.call_args))

    def test_standalone_metadata_rejects_paths_and_arbitrary_http_sources(self):
        q=QBittorrent({})
        with patch.object(q,'request',return_value={'info':{'files':[{'path':'../unsafe','length':10}]}}):
            with self.assertRaises(ServiceError):q.metadata(MAGNET)
        with patch.object(q,'request') as request:
            with self.assertRaises(ServiceError):q.metadata('http://127.0.0.1/private')
            request.assert_not_called()


if __name__=='__main__':unittest.main()
