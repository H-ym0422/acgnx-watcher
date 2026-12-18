import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import acgnx_watch as aw
from watcher_core import broadcast_news as bn, finale, season_status, remote_checkpoint
from test_broadcast_news import FakeClient, item
from test_season_completion import AT


class CourTests(unittest.TestCase):
    def setUp(self):
        self.rule = dict(id='r', name='药屋少女的呢喃', season=3, season_start_episode=49,
                         keywords=['药屋'], include_any=['药屋'], group=['Primary'],
                         broadcast_sources=['https://example.org/onair/'],
                         cour_break=dict(episode=12, resume_month='2027-04', source='https://example.org/onair/'))
        self.state = {'initialized': True, 'episodes': {}, 'broadcast_news': {'r': {
            'signature': bn._signature(self.rule), 'cour_break': self.rule['cour_break'],
            'expected_final': 12, 'listing_day': '2026-12-01', 'events': [],
            'completion': dict(final_episode=12, verified_at=AT.isoformat(), completed_after=AT.isoformat())}}}

    def test_first_part_is_not_final_and_does_not_stop_following(self):
        r = self.rule
        self.assertIsNone(season_status.confirmed(self.state, 'r', r, AT))
        self.assertIsNone(finale.announced_final(self.state, r))
        self.assertTrue(bn.blocked(self.state, 'r', '13', AT))
        self.assertFalse(bn.blocked(self.state, 'r', '12', AT))
        cfg = dict(settings={'push_min_interval_seconds': 0}, rules=[r])
        with patch.object(bn, 'now', return_value=AT), patch.object(aw, 'save_state'), patch.object(
                aw, 'send_notification', return_value=(True, '')) as send:
            for n in (12, 12, 13):
                resource = dict(item(str(n), str(n - 10)*40, False), _rule=r, author='Primary',
                                title=f'[Primary] 药屋少女的呢喃 第三季 - {n} [1080p]')
                with patch.object(aw, 'collect', return_value=[resource]):
                    aw.run_cycle(cfg, self.state)
            self.assertEqual(send.call_count, 2)
            title, body, _ = send.call_args_list[0].args
            self.assertIn('【阶段完结】', title)
            self.assertIn('2027年4月', body)
            self.assertNotIn('全12集', body)
            self.assertIn('【新番速递】', send.call_args_list[1].args[0])
            other = dict(r, id='another', group=['Other'])
            self.assertIsNone(finale.due(self.state, other, False))
            self.state['broadcast_news']['r']['completion']['final_episode'] = 24
            self.assertIsNotNone(season_status.confirmed(self.state, 'r', r, AT))

    def test_two_groups_get_both_resources_but_one_cour_notice(self):
        other = dict(self.rule, id='other', group=['Other'])
        cfg = dict(settings={'push_min_interval_seconds': 0}, rules=[self.rule, other])
        releases = [dict(item('12', code*40, False), _rid=r['id'], _rule=r, author=r['group'][0],
                         title=f"[{r['group'][0]}] 药屋少女的呢喃 第三季 - 12 [1080p]")
                    for r, code in zip(cfg['rules'], 'ab')]
        with patch.object(bn, 'now', return_value=AT), patch.object(aw, 'save_state'), patch.object(
                aw, 'send_notification', return_value=(True, '')) as send, patch.object(aw, 'collect', return_value=releases):
            aw.run_cycle(cfg, self.state)
            aw.run_cycle(cfg, self.state)
            self.assertCountEqual([c.args[0].split('】')[0] for c in send.call_args_list], ['【阶段完结', '【新番速递'])

    def test_official_schedule_and_listing_without_override(self):
        r = self.rule
        del r['cour_break']
        r['broadcast_aliases'] = ['薬屋のひとりごと']
        from datetime import datetime
        at = datetime.fromisoformat('2026-12-19T10:00:00+08:00')
        pages = {r['broadcast_sources'][0]: 'TVアニメ『薬屋のひとりごと』第3期 第2クールは2027年4月放送'}
        record = dict(final_episode=12, published_on='2026-12-18', completed_after=AT.isoformat(), verified_at=at.isoformat())
        state = {'deliveries': {'r|12|Primary': {}}}
        with patch.object(finale, 'listing', return_value=record):
            bn.refresh(dict(settings=dict(broadcast_news_enabled=True), rules=[r]), state, at, FakeClient(pages))
        self.assertEqual(state['broadcast_news']['r']['cour_break']['episode'], 12)
        self.assertIsNone(season_status.confirmed(state, 'r', r, at))

    def test_discovery_matches_season_without_sequel_parent(self):
        root = 'https://api.bgm.tv/v0/'
        pages = {root+'search/subjects?limit=5': json.dumps(dict(data=[
            dict(id=1, name_cn='药屋少女的呢喃'), dict(id=3, name_cn='药屋少女的呢喃 第三季')])),
            root+'subjects/3': json.dumps(dict(infobox=[dict(key='官方网站', value='https://example.org/season3/')]))}
        self.assertEqual(bn.discover(self.rule, FakeClient(pages))[0], ['https://example.org/season3/'])


class ConcurrentPush(unittest.TestCase):
    def test_remote_code_and_dirty_generated_file_survive_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(folder, *args):
                subprocess.run(['git', '-C', str(folder), *args], capture_output=True, check=True)
            origin = Path(tmp) / 'origin.git'
            git(tmp, 'init', '--bare', '-b', 'main', str(origin))
            def clone(name):
                folder = Path(tmp) / name
                git(tmp, 'clone', str(origin), str(folder))
                git(folder, 'config', 'user.email', 'test@example.org')
                git(folder, 'config', 'user.name', 'test')
                return folder
            worker = clone('worker')
            (worker/'state.json').write_text('{}')
            (worker/'list.md').write_text('old')
            git(worker, 'add', '.')
            git(worker, 'commit', '-m', 'initial')
            git(worker, 'push', 'origin', 'main')
            other = clone('other')
            (other/'code.py').write_text('pass')
            git(other, 'add', '.')
            git(other, 'commit', '-m', 'concurrent code')
            git(other, 'push', 'origin', 'main')
            (worker/'list.md').write_text('local')
            (worker/'state.json').write_text('{"sent":true}')
            from contextlib import chdir
            with chdir(worker), patch.dict(os.environ, GITHUB_ACTIONS='true', ACGNX_REMOTE_CHECKPOINT='1'):
                remote_checkpoint.publish()
            check = clone('check')
            self.assertEqual((check/'code.py').read_text(), 'pass')
            self.assertEqual((check/'state.json').read_text(), '{"sent":true}')
            self.assertEqual((check/'list.md').read_text(), 'old')
            self.assertEqual((worker/'list.md').read_text(), 'local')
