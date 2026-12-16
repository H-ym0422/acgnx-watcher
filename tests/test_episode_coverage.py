import unittest
from unittest.mock import patch
from watcher_core import coverage, notifications


class EpisodeCoverage(unittest.TestCase):
    def test_partial_pack_and_separate_types(self):
        state = {'episodes': {'r|01-03|A': '2:1', 'r|05|A': '1:1', 'r|04|B': '1:1'}}
        rule = {'group': ['A', 'B']}
        self.assertEqual(coverage.compare(state, rule, {}, 'r|01-05|A')[2], '04')
        self.assertEqual(coverage.compare(state, rule, {}, 'r|02|A')[0], (2, 1))
        for key in ('r|OVA02|A', 'r|OAD02|A', 's2|02|A', 'r|02|B'):
            self.assertIsNone(coverage.compare(state, rule, {}, key)[0])

    def test_confirmed_source_change(self):
        receipt = {'medium': 'web', 'version': '1:1'}
        state = {'deliveries': {'r|01|A': receipt}}
        item = {'title': 'Anime [BDRip]'}
        self.assertTrue(coverage.compare(state, {}, item, 'r|01|B')[1])
        receipt['medium'] = 'bd'
        self.assertFalse(coverage.compare(state, {}, item, 'r|01|B')[1])

    def test_resource_route_does_not_mute_health(self):
        import acgnx_watch as aw
        state = {'pending_notifications': {
            'summary': {'rule_id': 'r', 'title': 'history', 'body': 'body',
                        'summary_delivery': {'state_key': 'r|02'}},
            'health': {'rule_id': '__health__', 'title': 'health', 'body': 'alert'}}}
        settings = {'resources_feishu_only': True, 'push_min_interval_seconds': 0}
        with patch.object(aw, 'save_state'), patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.deliver_pending(state, settings)
            self.assertEqual([call.args[2].get('feishu_only', False) for call in send.call_args_list], [True, False])

    def test_only_feishu(self):
        settings = {'push_channel': 'auto', 'feishu_only': True, 'pushplus_token': 'test',
                    'webhook_url': 'https://open.feishu.cn/open-apis/bot/v2/hook/test'}
        with patch.dict(notifications.CHANNEL_SENDER, webhook=lambda *args: True,
                        pushplus=lambda *args: self.fail()), patch('watcher_core.telegram_sync.mirror') as mirror:
            self.assertTrue(notifications.send_notification('title', 'body', settings)[0])
            mirror.assert_not_called()
            settings.update(feishu_only=False, push_channel='webhook')
            notifications.send_notification('title', 'body', settings)
            mirror.assert_called_once()
