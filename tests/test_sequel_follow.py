from datetime import timedelta
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import acgnx_watch as aw
import issue_commands
from watcher_core import broadcast_news as bn, fallback_wait, group_policy, season_status, sequel
from test_broadcast_news import FakeClient, item, rule
from test_season_completion import AT, state_for

REPO = 'owner/project'
ORIGIN = 'https://official.invalid/news/'
SOURCE = ORIGIN + 'sequel.html'
GROUP_URL = 'https://group.invalid/news'
NEWS = '生徒会にも穴はある。2026.12.11 第2期の制作が決定！ Season2 は、2027年10月4日から放送開始。'


def successor():
    return dict(rule(), id='next', season=2, sequel_parent='r', group_notice_sources={'Primary': GROUP_URL})


def resource(ep='01', fallback=False, btih='a' * 40):
    r = successor()
    g = 'Other' if fallback else 'Primary'
    return dict(item(ep, btih, fallback), title=f'[{g}] 学生会也有洞 第二季 - {ep} [1080p]',
                _rid='next', _rule=r, author=g, pub_dt=AT)


def issue(title, confirmation, owner='owner'):
    return {'action': 'opened', 'sender': {'login': owner}, 'repository': {'owner': {'login': 'owner'}},
            'issue': {'title': title, 'body': f'- [x] {confirmation}'}}


class SequelTests(unittest.TestCase):
    def test_next_season_reads_confirmation_and_precise_premiere(self):
        found = sequel.parse(NEWS, SOURCE, ['生徒会にも穴はある'], 1, AT)
        self.assertEqual(found['season'], 2)
        self.assertEqual(found['premiere'], '2027-10-04')
        self.assertIsNone(sequel.parse(NEWS, SOURCE, ['他の作品'], 1, AT))
        self.assertIsNone(sequel.parse(NEWS, SOURCE, ['生徒会にも穴はある'], 2, AT))

    def test_rumour_disc_blurbs_and_split_cour_do_not_offer_sequel(self):
        for suffix in ('第2期制作決定という噂があります。', '第2期 Blu-ray発売決定！', '第2クール制作決定！', '第2期の制作は未発表。'):
            self.assertIsNone(sequel.parse('生徒会にも穴はある。' + suffix, SOURCE, ['生徒会にも穴はある'], 1, AT), suffix)

    def test_official_detail_discovery_does_not_follow_another_domain(self):
        pages = {ORIGIN: '<p>生徒会にも穴はある</p><a href="sequel.html">第2期制作決定</a>'
                         '<a href="https://other.invalid/">第2期放送開始</a>', SOURCE: NEWS}
        found = []
        client = FakeClient(pages)
        bn.source_news(ORIGIN, ['生徒会にも穴はある'], client, AT, season=1, sequels=found)
        self.assertEqual([u for u, _ in client.calls], [ORIGIN, SOURCE])
        self.assertEqual(found[0]['premiere'], '2027-10-04')

    def test_notice_is_one_time_and_only_after_completion(self):
        cfg = {'settings': {'broadcast_news_enabled': True, 'push_min_interval_seconds': 0}, 'rules': [rule()]}
        s = state_for()
        evidence = sequel.parse(NEWS, SOURCE, ['生徒会にも穴はある'], 1, AT)
        s['broadcast_news']['r']['sequel'] = evidence
        with patch.object(bn, 'now', return_value=AT), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            sequel.enqueue_notices(cfg, s, aw.enqueue_notification, REPO)
            sequel.enqueue_notices(cfg, s, aw.enqueue_notification, REPO)
            aw.deliver_pending(s, cfg['settings'], rules=cfg['rules'])
            sequel.enqueue_notices(cfg, s, aw.enqueue_notification, REPO)
            aw.deliver_pending(s, cfg['settings'], rules=cfg['rules'])
        send.assert_called_once()
        self.assertIn('2027年10月4日', send.call_args.args[1])
        self.assertNotIn('magnet:', send.call_args.args[1])
        with patch.object(bn, 'now', return_value=AT - timedelta(days=30)):
            self.assertIsNone(sequel.current(s, rule()))

    def test_owner_checked_issue_adds_distinct_season_without_searching_rss(self):
        parent = rule()
        s = state_for(parent)
        evidence = sequel.parse(NEWS, SOURCE, ['生徒会にも穴はある'], 1, AT)
        s['broadcast_news']['r']['sequel'] = evidence
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps({'rules': [parent]}), encoding='utf-8')
            checked = issue(sequel.issue_title(parent, evidence), sequel.CONFIRM)
            with patch.object(aw, 'CONFIG_PATH', str(path)), patch.object(aw, 'load_state', return_value=s), \
                 patch.object(bn, 'now', return_value=AT), patch.object(issue_commands.ar, 'write_watchlist'), \
                 patch.object(aw, 'collect') as collect:
                with self.assertRaises(ValueError):
                    issue_commands.handle(dict(checked, sender={'login': 'visitor'}), 'issues')
                with self.assertRaises(ValueError):
                    issue_commands.handle(dict(checked, issue=dict(checked['issue'], body='- [ ] ' + sequel.CONFIRM)), 'issues')
                self.assertTrue(issue_commands.handle(checked, 'issues')['ok'])
                self.assertTrue(issue_commands.handle(checked, 'issues')['ok'])
                collect.assert_not_called()
            records = json.loads(path.read_text(encoding='utf-8'))['rules']
            self.assertEqual(records[0], parent)
            self.assertEqual(len(records), 2)
            self.assertEqual((records[1]['season'], records[1]['group']), (2, parent['group']))

    def test_archived_new_special_only_uses_new_prefix_with_confirmed_sequel(self):
        s = state_for()
        r = rule()
        special = dict(item('OVA01', fallback=False), title='[Primary] 学生会也有洞 OVA01 [1080p]', _rev=1, pub_dt=AT)
        self.assertEqual(season_status.decorate(s, special, r, AT)['_completed_backfill'], 12)
        s['broadcast_news']['r']['sequel'] = sequel.parse(NEWS, SOURCE, ['生徒会にも穴はある'], 1, AT)
        with patch.object(bn, 'now', return_value=AT + timedelta(days=400)):
            fresh = season_status.decorate(s, special, r, AT + timedelta(days=400))
            self.assertTrue(aw.build_push_content(fresh, r, '【新番速递】')[0].startswith('【新番速递】'))
            self.assertEqual(season_status.decorate(s, dict(special, _rev=2), r)['_completed_backfill'], 12)
            s['deliveries'] = {'r|OVA01|Primary': {'btih': 'y'}}
            self.assertEqual(season_status.decorate(s, special, r)['_completed_backfill'], 12)
        self.assertFalse(season_status.matches_completed_season(s, r, resource()))


class GroupPolicyTests(unittest.TestCase):
    def test_wait_boundary_and_explicit_statement(self):
        candidate = resource(fallback=True)
        r = successor()
        s = {}
        self.assertFalse(fallback_wait.apply_wait([candidate], s, [r], AT))
        self.assertFalse(fallback_wait.apply_wait([], s, [r], AT + timedelta(days=20, hours=23)))
        selected = fallback_wait.apply_wait([], s, [r], AT + timedelta(days=21))
        self.assertEqual(selected[0]['_fallback_days'], 21)
        source = FakeClient({GROUP_URL: '2026.12.11 本组决定停止制作学生会也有洞第二季。'})
        with patch.object(bn, 'Client', return_value=source):
            group_policy.refresh(s, [r], [candidate], {}, AT)
        self.assertEqual(fallback_wait.apply_wait([], s, [r], AT)[0]['_group_abandonment'], GROUP_URL)

    def test_no_declaration_from_rumour_or_no_release_and_returns_can_cancel_it(self):
        r = successor()
        for text in ('网上说本组停更学生会也有洞第二季。',
                     '本组暂时不做学生会也有洞第二季。',
                     '本组停止制作学生会也有洞第三季。',
                     '本组停止制作学生会也有洞第二季外挂字幕。',
                     '本组不制作学生会也有洞第二季第3集。'):
            self.assertIsNone(group_policy.decisions('2026.12.11 ' + text, GROUP_URL, r, AT), text)
        self.assertFalse(group_policy.decisions('2026.12.11 本组恢复制作学生会也有洞第二季。', GROUP_URL, r, AT)['stop'])

    def test_original_group_inside_wait_is_not_held(self):
        s = {}
        r = successor()
        fallback_wait.apply_wait([resource(fallback=True)], s, [r], AT)
        with patch.object(bn, 'now', return_value=AT + timedelta(days=20)):
            self.assertEqual(group_policy.stage(s, [resource()], [r], aw.enqueue_notification, REPO), [resource()])
        self.assertFalse(s.get('pending_notifications'))

    def test_after_three_weeks_original_is_held_and_notice_has_no_resource_link(self):
        s = {}
        r = successor()
        fallback_wait.apply_wait([resource(fallback=True, btih='b' * 40)], s, [r], AT)
        with patch.object(bn, 'now', return_value=AT + timedelta(days=21)):
            self.assertFalse(group_policy.stage(s, [resource()], [r], aw.enqueue_notification, REPO))
        message = next(iter(s['pending_notifications'].values()))
        self.assertTrue(message['title'].startswith('【原字幕组已更新】'))
        self.assertNotIn('magnet:', message['body'])
        self.assertIn('01', s['sequel_group_state']['next']['held'])

    def test_after_fallback_issue_approval_releases_cached_original_when_rss_empty(self):
        r, s = successor(), {}
        group_policy.fallback_sent(s, r, 'b' * 40, '01')
        self.assertFalse(group_policy.stage(s, [resource()], [r], aw.enqueue_notification, REPO))
        cfg = {'settings': {'push_min_interval_seconds': 0}, 'rules': [r]}
        title = group_policy.TITLE_PREFIX + 'next ' + 'b' * 40
        with patch.object(aw, 'load_config', return_value=cfg), patch.object(aw, 'load_state', return_value=s), \
             patch.object(aw, 'save_state'), patch.object(aw, 'collect', return_value=[]), \
             patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            self.assertTrue(issue_commands.handle(issue(title, group_policy.CONFIRM), 'issues')['ok'])
            aw.run_cycle(cfg, s)
        send.assert_called_once()
        self.assertIn('Primary', send.call_args.args[0])
        self.assertTrue(s['sequel_group_state']['next']['approved'])
