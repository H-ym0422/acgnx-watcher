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
