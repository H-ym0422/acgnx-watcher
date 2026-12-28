import unittest
from unittest.mock import patch
import issue_commands as api
import acgnx_watch as aw
from watcher_core import telegram_sync


class Management(unittest.TestCase):
    def setUp(self):
        self.cfg = {'settings': {}, 'rules': [{'id': 'r', 'name': '学生会有洞'}]}
        self.state = {'episodes': {'r|03|A': '1:1', 'r|04|A': '1:1', 'r|OVA03': '1:1'},
                      'deliveries': {'r|03|A': {'btih': 'a'*40, 'group': 'A', 'time': '2026-12-01'}}}
        for name, value in [('load_config', self.cfg), ('load_state', self.state), ('save_state', None),
                            ('send_notification', (True, ''))]:
            obj = patch.object(aw, name, return_value=value)
            setattr(self, name, obj.start())
            self.addCleanup(obj.stop)

    def run_command(self, title, event='issues'):
        return api.handle({'issue': {'title': title}, 'sender': {'login': 'me'},
                           'repository': {'owner': {'login': 'me'}}}, event)

    def test_history(self):
        self.assertIn('2026-12-01', self.run_command('查看学生会有洞已推送的全部记录')['text'])
        self.assertNotIn('2026-12-01', self.run_command('推送历史学生会有洞第四集')['text'])
        self.save_state.assert_not_called()

    def test_resend(self):
        self.run_command('重新推送学生会有洞第三集')
        self.assertIn('a'*40, self.send_notification.call_args.args[1])
        self.assertTrue(self.send_notification.call_args.args[2]['feishu_only'])
        self.save_state.assert_not_called()

    def test_legacy_recovery(self):
        del self.state['deliveries']['r|03|A']['btih']
        self.cfg['rules'][0]['include_any'] = ['学生会有洞']
        item = {'title': '[A] 学生会有洞 - 03 [简日双语]', 'author': 'A', 'episode': '03', 'btih': 'c'*40}
        with patch.object(api.ar, 'search', return_value=[dict(item, episode='04', btih='d'*40), item]):
            self.run_command('补发学生会有洞第三集')
        self.assertIn('c'*40, self.send_notification.call_args.args[1])
        self.assertIn('重新检索', self.send_notification.call_args.args[1])

    def test_reset(self):
        self.run_command('重置学生会有洞第三集', 'issue_comment')
        self.save_state.assert_not_called()
        self.run_command('重置学生会有洞第三集')
        self.assertEqual(set(self.state['episodes']), {'r|04|A', 'r|OVA03'})
        self.assertFalse(self.state['deliveries'])

    def test_pack(self):
        self.state['episodes']['r|01-12'] = '1:1'
        with self.assertRaises(ValueError):
            self.run_command('重置学生会有洞第三集')
        self.save_state.assert_not_called()

    def test_bot(self):
        with patch.object(telegram_sync, 'exchange', return_value={'id': 5, 'title': '给我找 推送历史学生会有洞'}) as exchange:
            telegram_sync.process()
            self.assertIn('2026-12-01', exchange.call_args.kwargs['text'])

    def test_scoped_source(self):
        rule = {'id': 'n', 'keywords': ['Show'], 'include_any': ['Show'], 'nyaa_only': True}
        item = {'title': 'Show - 03', 'episode': '03', 'btih': 'a'*40, 'author': ''}
        with patch.object(aw, 'pick_base', return_value=(None, None)), patch(
                'watcher_core.collection.extra_search', return_value=iter([('nyaa', [item])])) as search:
            result = aw.collect({'settings': {}, 'rules': [rule]})
            self.assertEqual(search.call_args.args[1]['extra_rss_sites'], ['nyaa'])
            self.assertEqual(result[0]['from'], {'nyaa'})
            self.assertEqual(result.rule_sources['n']['successful_sources'], 1)

    def test_cross_site(self):
        nyaa = '<item xmlns:n="https://nyaa.si/xmlns/nyaa"><title>Show - 03</title><n:infoHash>' + 'a'*40 + '</n:infoHash></item>'
        mikan = '<item><title>Show - 03</title><link>https://mikanani.me/Home/Episode/' + 'a'*40 + '</link></item>'
        def fetch(url, **kwargs):
            return '<rss><channel>' + (nyaa if 'nyaa.si' in url else mikan) + '</channel></rss>'
        with patch.object(aw, 'pick_base', return_value=(None, None)), patch.object(aw, 'http_get', side_effect=fetch):
            result = aw.collect({'settings': {'extra_rss_sites': ['nyaa', 'mikan']},
                                 'rules': [{'id': 'r', 'keywords': ['Show'], 'include_any': ['Show']}]})
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]['from'], {'nyaa', 'mikan'})


class AniBT(unittest.TestCase):
    feed = """<rss xmlns:a="https://anibt.net/xmlns/rss/1.0/"><channel><item>
    <title>Show</title><link>https://anibt.net/release/rel_test</link>
    <a:type>anime</a:type><a:episode>3</a:episode><a:version>v2</a:version>
    <a:groupName>ExampleSubs</a:groupName><a:fileSize>1048576</a:fileSize>
    <a:language>CHS</a:language><a:language>JP</a:language><a:subtitle>INTERNAL</a:subtitle>
    <torrent xmlns="https://anibt.moe/xmlns/0.1/"><infohash>""" + 'A'*40 + """</infohash></torrent>
    <enclosure url="https://anibt.net/api/torrent/rel_test.torrent"/>
    </item></channel></rss>"""
    rule = dict(id='a', keywords=['Show'], include_any=['Show'], anibt_only=True)

    def test_anibt_only_uses_structured_fields_and_no_other_sites(self):
        with patch.object(aw, 'pick_base') as base, patch.object(aw, 'http_get', return_value=self.feed) as get:
            result = aw.collect(dict(settings={}, rules=[self.rule]))
            base.assert_not_called()
            self.assertEqual(get.call_args.args[0], 'https://anibt.net/rss/magnets.xml?q=Show')
            row, = result
            self.assertEqual((row['episode'], row['author'], row['_variant'], row['_rev']),
                             ('03', 'ExampleSubs', '简日内封', 2))
            self.assertEqual(row['magnet'], 'magnet:?xt=urn:btih:' + 'a'*40)
            self.assertEqual(row['size'], '1.0 MiB')

    def test_profiled_feed_separates_extras_and_explicit_seasons(self):
        settings = dict(broadcast_news_enabled=True, season_profiles=True)
        for marker, expected in [('OP1', []), ('ED', []), ('NCOP01', []), ('NCED02', []), ('[01-12+NCOP]', ['01-12']),
                                 ('第二季 - 03', []), ('S02E03', []), ('SP03', ['特别篇03']),
                                 ('総集編 03', ['总集篇03']), ('OAV03', ['OVA03']),
                                 ('OAD03', ['OAD03']), ('[01-12+SP]', ['01-12']),
                                 ('[03] END', ['03'])]:
            feed = self.feed.replace('>Show<', '>Show '+marker+'<')
            with self.subTest(marker=marker), patch.object(aw, 'http_get', return_value=feed):
                rows = aw.collect(dict(settings=settings, rules=[self.rule]))
                self.assertEqual([r['episode'] for r in rows], expected)
        with patch.object(aw, 'http_get', return_value=self.feed.replace('>Show<', '>Show S02E03<')):
            rows = aw.collect(dict(settings=settings, rules=[dict(self.rule, season=2)]))
            self.assertEqual([r['episode'] for r in rows], ['03'])

    def test_shared_search_and_isolation(self):
        nyaa = '<rss><channel><item xmlns:n="https://nyaa.si/xmlns/nyaa"><title>Show - 03</title><n:infoHash>' + 'a'*40 + '</n:infoHash></item></channel></rss>'
        rules = [dict(self.rule, id='all', anibt_only=False), self.rule, dict(self.rule, id='n', anibt_only=False, nyaa_only=True)]
        with patch.object(aw, 'pick_base', return_value=(None, None)), patch.object(aw, 'http_get',
                side_effect=lambda url, **kw: nyaa if 'nyaa.si' in url else self.feed) as get:
            rows = aw.collect(dict(settings={'extra_rss_sites': ['nyaa', 'anibt']}, rules=rules))
            self.assertEqual(get.call_count, 2)
            self.assertEqual([r['from'] for r in rows], [{'nyaa', 'anibt'}, {'anibt'}, {'nyaa'}])

    def test_bad_hash_is_not_an_empty_success_or_description_magnet(self):
        body = self.feed.replace('A'*40, 'bad').replace('<title>', '<description>magnet:?xt=urn:btih:' + 'b'*40 + '</description><title>')
        with patch.object(aw, 'http_get', return_value=body):
            rows = aw.collect(dict(settings={}, rules=[self.rule]))
            self.assertFalse(rows)
            self.assertEqual(rows.rule_sources['a']['failed_sources'], 1)

    def test_metadata_requires_matching_bangumi_episode_list(self):
        import json
        from datetime import datetime, timezone
        from watcher_core import finale
        from test_broadcast_news import FakeClient
        subject = dict(type=2, platform='TV', name='Show', eps=2)
        pages = {'https://anibt.net/api/bgm/search?q=Show': json.dumps(dict(ok=True, data=[dict(name='Show', bgmId=7, totalEpisodes=2)])),
                 'https://api.bgm.tv/v0/subjects/7': json.dumps(subject),
                 'https://api.bgm.tv/v0/episodes?subject_id=7&type=0&limit=100': json.dumps(dict(total=2, data=[
                     dict(type=0, ep=i, airdate='2026-12-01') for i in (1, 2)]))}
        entry = {}
        finale.supplement(dict(name='Show'), entry, datetime(2026, 12, 2, tzinfo=timezone.utc), FakeClient(pages), {2}, use_anibt=True)
        self.assertEqual(entry['listing_lookup'], 'anibt')
        self.assertEqual(entry['completion']['final_episode'], 2)
        pages['https://api.bgm.tv/v0/subjects/7'] = json.dumps(dict(subject, eps=3))
        self.assertIsNone(finale.listing(dict(name='Show'), FakeClient(pages), None, anibt=True))
