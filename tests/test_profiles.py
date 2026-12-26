from datetime import timedelta
import json
import unittest
from unittest.mock import patch
from watcher_core import broadcast_news as bn, finale, profiles
from test_broadcast_news import FakeClient, item, rule
from test_season_completion import AT


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.r = rule()
        self.cfg = dict(settings=dict(broadcast_news_enabled=True, season_profiles=True,
                                      extra_rss_sites=['anibt']), rules=[self.r])
        self.subject = dict(id=7, name_cn=self.r['name'], platform='TV', type=2, eps=11)
        self.anime = dict(id=8, title=dict(native=self.r['name']), episodes=11, format='TV',
                          endDate=dict(year=2026, month=12, day=10), status='FINISHED')
        self.pages = {self.r['broadcast_sources'][0]: '<p>News</p>',
                      profiles.BGM+'search/subjects?limit=5': json.dumps(dict(data=[self.subject])),
                      profiles.BGM+'subjects/7': json.dumps(self.subject),
                      profiles.BGM+'episodes?subject_id=7&type=0&limit=100': json.dumps(dict(total=11, data=[
                          dict(type=0, ep=i, airdate='2026-12-10') for i in range(1, 12)]))}
        self.state = {}

    def run_check(self, n=0, at=AT):
        self.pages[profiles.ANILIST] = json.dumps(dict(data=dict(Page=dict(media=[self.anime]), Media=self.anime)))
        client = FakeClient(self.pages)
        matches = [item(f'{n:02d}', fallback=False)] if n else []
        bn.refresh(dict(self.cfg, _matches=matches), self.state, at, client)
        return self.state['broadcast_news']['r'], client

    def test_preload_id_reuse_early_recheck_and_outage(self):
        entry, _ = self.run_check()
        self.assertEqual(entry['profile']['total'], 11)
        self.assertFalse(entry['completion'])
        self.pages.clear()
        entry, client = self.run_check(11, AT+timedelta(minutes=5))
        self.assertEqual(entry['profile']['total'], 11)
        self.assertNotIn(profiles.BGM+'search/subjects?limit=5', [url for url, _ in client.calls])
        self.assertIsNone(entry['completion'])
        self.assertIn('bangumi', entry['checks'])

    def test_conflict_blocks_final(self):
        self.anime['episodes'] = 12
        entry, _ = self.run_check(11)
        self.assertEqual(entry['decision'], 'conflict')
        self.assertIsNone(finale.announced_final(self.state, self.r))
        self.assertFalse(entry['completion'])

    def test_partial_directory_with_independent_confirmation_and_receipt(self):
        del self.pages[profiles.BGM+'episodes?subject_id=7&type=0&limit=100']
        self.state['deliveries'] = {'r|11|NEST': {}}
        entry, _ = self.run_check(11)
        self.assertEqual(entry['completion']['final_episode'], 11)
        self.assertIn('directory_', entry['checks']['bangumi'])
        with patch.object(bn, 'now', return_value=AT):
            key = finale.due(self.state, self.r, True)
            self.assertTrue(key)
            self.state['finale_notifications'] = {key: AT.isoformat()}
            self.assertIsNone(finale.due(self.state, self.r, True))

    def test_dynamic_intervals(self):
        for episode, hours in [(7, 6), (9, 3), (10, 1), (11, 24)]:
            self.state = {}
            entry, _ = self.run_check(episode)
            self.assertEqual(entry['next_check'], (AT + timedelta(hours=hours)).isoformat())

    def test_disagreeing_counts_require_directory_and_independent_total(self):
        self.pages[profiles.BGM+'subjects/7'] = json.dumps(dict(self.subject, eps=12, total_episodes=11))
        entry, _ = self.run_check(11)
        self.assertEqual(entry['checks']['bangumi'], 'directory_resolved')
        self.assertEqual(entry['completion']['final_episode'], 11)
        self.state = {}
        self.anime['episodes'] = 12
        entry, _ = self.run_check(11)
        self.assertEqual(entry['decision'], 'conflict')
        self.assertIsNone(entry['completion'])
