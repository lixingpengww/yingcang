import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from studio import StudioStore,StudioEngine,matches_quality
from services import ServiceError

POSTER='https://img9.doubanio.com/view/photo/s_ratio_poster/public/p123.jpg'


class StudioFixture:
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'watchlist.sqlite3'
        self.store=StudioStore(self.path)

    def tearDown(self):self.temp.cleanup()

    def add(self,**values):
        return self.store.add({'title':'测试影片','year':'2024','poster':POSTER,**values})[0]


class StudioStoreTests(StudioFixture,unittest.TestCase):
    def test_watchlist_and_preferences_survive_reopening_database(self):
        item=self.add(quality='2160p')
        self.store.configure({'enabled':False,'interval_hours':24})
        reopened=StudioStore(self.path)
        self.assertEqual(reopened.get(item['id'])['quality'],'2160p')
        self.assertEqual(reopened.settings(),{'enabled':False,'interval_hours':24,'auto_rename':False,'restore_disguised':True,'auto_write_nfo':True,'auto_clean_cloud':False})

    def test_duplicate_adds_reuse_item_even_when_requests_overlap(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            values=list(pool.map(lambda _:self.store.add({'title':'同一部影片','year':'2024'}),range(4)))
        self.assertEqual(len({v[0]['id'] for v in values}),1)
        self.assertEqual(sum(not v[1] for v in values),1)

    def test_same_title_different_year_or_type_are_separate_records(self):
        self.add();self.add(year='2023');self.add(media_type='tv')
        self.assertEqual(len(self.store.items()),3)

    def test_untrusted_inputs_and_configuration_are_rejected(self):
        for values in [{'title':''},{'title':'a'*101},{'year':'24'},{'year':2024},{'media_type':[]},
                       {'quality':'8k'},{'not_before':float('nan')},{'not_before':True}]:
            with self.subTest(values=values),self.assertRaises(ServiceError):self.add(**values)
        for values in [{'enabled':'true','interval_hours':6},{'enabled':True,'interval_hours':True},
                       {'enabled':True,'interval_hours':0}]:
            with self.assertRaises(ServiceError):self.store.configure(values)

    def test_unsupported_poster_is_not_saved_as_arbitrary_url(self):
        item=self.add(poster='http://127.0.0.1/private')
        self.assertEqual(item['poster'],'')

    def test_removing_or_marking_watched_only_changes_watchlist(self):
        item=self.add();self.store.link(item['id'],'existing-download')
        self.store.action(item['id'],'watched')
        self.assertFalse(self.store.get(item['id'])['monitoring'])
        self.assertEqual(self.store.get(item['id'])['job_id'],'existing-download')
        self.store.action(item['id'],'remove')
        self.assertEqual(self.store.items(),[])
        self.assertIn('NAS 文件保留',self.store.events()[0]['message'])

    def test_pausing_abandons_pending_scan_without_touching_linked_download(self):
        item=self.add();self.store.update(item['id'],search_id='search',state='checking',job_id='download')
        item=self.store.action(item['id'],'pause')
        self.assertIsNone(item['search_id']);self.assertEqual(item['job_id'],'download')
        self.assertFalse(item['monitoring'])


class StudioEngineTests(StudioFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.begin=Mock(return_value='search-1');self.read=Mock(return_value=None);self.jobs=Mock(return_value=[])
        self.engine=StudioEngine(self.store,self.begin,self.read,self.jobs)

    def test_due_item_starts_only_a_search(self):
        item=self.add();self.engine.tick()
        self.begin.assert_called_once_with('测试影片 2024')
        current=self.store.get(item['id'])
        self.assertEqual(current['state'],'checking');self.assertEqual(current['search_id'],'search-1')
        self.assertIsNone(current['job_id'])

    def test_only_one_scheduled_item_is_checked_at_a_time(self):
        self.add();self.add(title='另一部影片')
        self.engine.tick();self.read.return_value={'status':'searching'};self.engine.tick()
        self.assertEqual(self.begin.call_count,1)

    def test_future_buffer_and_paused_items_do_not_auto_search(self):
        self.add(not_before=time.time()+86400)
        i=self.add(title='已暂停');self.store.action(i['id'],'pause')
        self.engine.tick();self.begin.assert_not_called()

    def test_explicit_one_time_check_works_when_global_radar_is_disabled(self):
        self.store.configure({'enabled':False,'interval_hours':6})
        i=self.add();self.engine.tick();self.begin.assert_not_called()
        self.store.action(i['id'],'check');self.engine.tick();self.begin.assert_called_once()

    def test_result_counts_keep_verified_files_separate_from_magnet_candidates(self):
        i=self.add(quality='2160p');self.engine.tick()
        self.read.return_value={'status':'complete','candidates':[
            {'id':'f','kind':'share','quality':'4K','filename':'movie.mkv'},
            {'id':'m','kind':'magnet','quality':'4K','filename':'movie.mkv'},
            {'id':'s','kind':'share_link','quality':'1080P','filename':'movie.mkv'}],
            'notices':[]}
        self.engine.tick();current=self.store.get(i['id'])
        self.assertEqual(current['state'],'ready')
        self.assertEqual(current['summary']['matching'],2)
        self.assertEqual(current['summary']['verified'],1)
        self.assertEqual(current['summary']['magnets'],1)
        self.assertIsNone(current['job_id'])

    def test_no_results_do_not_claim_movie_has_been_saved(self):
        i=self.add();self.engine.tick();self.read.return_value={'status':'complete','candidates':[]}
        self.engine.tick();current=self.store.get(i['id'])
        self.assertEqual(current['state'],'watching');self.assertIsNone(current['job_id'])
        self.assertEqual(current['summary']['verified'],0)

    def test_missing_search_cache_after_restart_is_recovered_without_starting_download(self):
        i=self.add();self.store.update(i['id'],state='checking',search_id='lost',last_attempt=time.time()-20)
        self.engine.tick();current=self.store.get(i['id'])
        self.assertEqual(current['state'],'watching');self.assertIsNone(current['search_id'])
        self.begin.assert_not_called()

    def test_busy_shared_search_capacity_is_retried_without_false_failure(self):
        i=self.add();self.begin.side_effect=ServiceError('busy',code='search_busy')
        self.engine.tick();self.assertEqual(self.store.get(i['id'])['state'],'watching')

    def test_completed_job_is_saved_once_and_disables_followup_searches(self):
        i=self.add();self.store.link(i['id'],'job-1');self.jobs.return_value=[{'id':'job-1','status':'complete'}]
        self.engine.tick();self.engine.tick();current=self.store.get(i['id'])
        self.assertEqual(current['state'],'saved');self.assertFalse(current['monitoring'])
        self.assertEqual(sum(e['kind']=='download' for e in self.store.events()),1)
        self.begin.assert_not_called()

    def test_failed_download_never_marks_watchlist_as_saved(self):
        i=self.add();self.store.link(i['id'],'job-1');self.jobs.return_value=[{'id':'job-1','status':'failed'}]
        self.store.update(i['id'],next_check=time.time()+1000)
        self.engine.tick();self.assertNotEqual(self.store.get(i['id'])['state'],'saved')

    def test_completed_job_cannot_be_overwritten_by_old_scan_result(self):
        i=self.add();self.store.update(i['id'],state='checking',job_id='job-1',search_id='old')
        self.jobs.return_value=[{'id':'job-1','status':'complete'}]
        self.read.return_value={'status':'complete','candidates':[]}
        self.engine.tick();self.assertEqual(self.store.get(i['id'])['state'],'saved')

    def test_running_download_is_not_automatically_searched_again(self):
        i=self.add();self.store.link(i['id'],'running');self.jobs.return_value=[{'id':'running','status':'downloading'}]
        self.engine.tick();self.begin.assert_not_called()

    def test_version_selection_reuses_live_search_but_starts_fresh_after_expiration(self):
        i=self.add();self.store.update(i['id'],search_id='old')
        self.read.return_value={'status':'complete','candidates':[]}
        self.assertEqual(self.engine.select_search(i['id']),'old');self.begin.assert_not_called()
        self.read.return_value=None
        self.assertEqual(self.engine.select_search(i['id']),'search-1');self.begin.assert_called_once()

    def test_manual_recheck_preserves_saved_and_watched_markers(self):
        for marker in ['saved','watched']:
            with self.subTest(marker=marker):
                i=self.add(title='记录'+marker);self.store.update(i['id'],state=marker,monitoring=False)
                self.read.return_value=None
                self.engine.select_search(i['id'])
                self.read.return_value={'status':'complete','candidates':[]}
                self.engine.tick()
                self.assertEqual(self.store.get(i['id'])['state'],marker)

    def test_search_failure_does_not_erase_saved_status(self):
        i=self.add();self.store.update(i['id'],state='saved',monitoring=False)
        self.engine.select_search(i['id'])
        self.read.return_value={'status':'failed','error':'temporary failure'}
        self.engine.tick();self.assertEqual(self.store.get(i['id'])['state'],'saved')


if __name__=='__main__':unittest.main()
