import json
import unittest
from unittest.mock import patch

import extra_sources as es
from services import Searcher, ServiceError


class SupplementTests(unittest.TestCase):
    def test_movie_checks_category_title_year_hash_size_and_dedup(self):
        row = dict(name='Example.Movie.2020.1080p', category='207', info_hash='a'*40,
                   size='40000000', seeders='13')
        rows = [row, row, dict(row, info_hash='x'*40), dict(row, info_hash='0'*40),
                dict(row, info_hash='b'*40, category='600'),
                dict(row, info_hash='c'*40, name='Example.Movie.2022'),
                dict(row, info_hash='d'*40, size=91*1024**3),
                dict(row, info_hash='e'*40, name='Example.Movies.2020'),
                dict(row, info_hash='f'*40, seeders='0')]
        with patch.object(es, '_read', return_value=json.dumps(rows)) as fetch:
            found = es.movies(dict(title='测试电影', year='2020', original_title='Example Movie'))
        self.assertEqual(fetch.call_args.args[1]['q'], 'Example Movie')
        self.assertEqual([x['seeders'] for x in found], [13, 0])
        self.assertTrue(all(x['kind']=='magnet' and x['media_type']=='movie' for x in found))

    def test_tv_matches_show_imdb_and_requested_season(self):
        show = {'show':dict(name='Example', premiered='2010-01-01', externals={'imdb':'tt0123456'})}
        row = dict(title='Example.S02E01', hash='b'*40, size_bytes='80000000', seeds='3', season='2', imdb_id=123456)
        data = dict(torrents=[row, dict(row, hash='a'*40, season=1), dict(row, hash='c'*40, imdb_id=123457)])
        with patch.object(es, '_read', side_effect=[json.dumps([show]), json.dumps(data)]) as fetch:
            items = es.series(dict(query='示例 第二季',title='示例 第二季',original_title='Example'))
        self.assertEqual(fetch.call_args.args[1]['imdb_id'], '0123456')
        self.assertEqual([(i['hash'], i['media_type']) for i in items], [('b'*40,'tv')])

    def test_tv_skip_ambiguous_remake(self):
        shows = [{'show':dict(name='Example', externals={'imdb':'tt'+k*7})} for k in '12']
        with patch.object(es, '_read', return_value=json.dumps(shows)) as fetch:
            self.assertFalse(es.series(dict(title='Example')))
        self.assertEqual(fetch.call_count, 1)

    def test_anime_checks_rss_ids_no_arbitrary_url_fetch(self):
        h = 'c'*40
        item = f'<item><title>测试动画 1080P</title><link>https://mikanani.me/Home/Episode/{h}</link><enclosure length="9999999" url="https://mikanani.me/Download/2026/{h}.torrent"/></item>'
        xml = '<rss><channel>' + item + item.replace(h+'.torrent', 'd'*40+'.torrent').replace('/Episode/'+h,'/Episode/'+'e'*40) + '</channel></rss>'
        with patch.object(es, '_read', return_value=xml.encode()) as fetch:
            rows = es.anime(dict(title='测试动画'))
        self.assertEqual([r['hash'] for r in rows],[h])
        self.assertIsNone(rows[0]['seeders'])
        self.assertEqual(fetch.call_count, 1)

    def test_reject_xml_with_entities(self):
        with patch.object(es, '_read', return_value=b'<!DOCTYPE rss [<!ENTITY x "bad">]><rss/>'):
            with self.assertRaises(ValueError):
                es.anime(dict(title='测试动画'))

    def test_round_robin_excludes_unconnected_accounts(self):
        rows = [dict(provider=p, kind='share_link', supplement=s) for p in ('quark','115','baidu')
                for s in (None,None,'扩展频道')]
        first = es.verification_order(rows, [], True, True)[:6]
        self.assertEqual([i['provider'] for i in first], ['quark','115','baidu']*2)
        self.assertTrue(all(i['supplement'] for i in first[3:]))
        self.assertEqual({i['provider'] for i in es.verification_order(rows, [], False, False)}, {'quark'})

    def test_channels_only_on_extra_request(self):
        searcher = Searcher(dict(pansou_url='http://ps.test',pansou_username='u',pansou_password='p'), None)
        with patch.object(searcher.http,'json',side_effect=[{'token':'fake'}, {'data':{'merged_by_type':{}}}]) as call:
            searcher.pansou(dict(title='测试影片',query='测试影片'), channels=es.CHANNELS)
        payload = call.call_args.kwargs['json']
        self.assertEqual(len(set(payload['channels'])), 9)
        self.assertEqual(payload['src'],'tg')

    def test_cooldown_after_rate_limit(self):
        with patch.object(es, '_cooldown', {}), patch.object(es, '_cache', {}), patch.object(es.requests,'Session') as factory:
            request = factory.return_value.__enter__.return_value.get
            request.return_value.__enter__.return_value.status_code = 429
            for _ in range(2):
                with self.assertRaises(ServiceError):
                    es._read('anime', {'searchstr':'测试'})
            self.assertEqual(request.call_count, 1)
            self.assertFalse(request.call_args.kwargs['allow_redirects'])

    def test_meta_single_word_original_and_tv_season(self):
        s = Searcher({}, None)
        with patch.object(s.http,'json',return_value=[dict(type='movie', title='测试剧 第一季', sub_title='Example ', year='2020')]):
            meta = s.metadata('测试剧 2020')
        self.assertEqual((meta['original_title'],meta['media_type']), ('Example','tv'))
