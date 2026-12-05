import copy
from datetime import timedelta
import unittest
from unittest.mock import patch

import acgnx_watch as aw
from watcher_core import broadcast_news as bn, fallback_wait as fw, release_identity as ri
from watcher_core import outbox, outbox_policy, parsing
from test_broadcast_news import AT, RESUME, NOTICE, SOURCE, rule, item, schedule_state, FakeClient


class BroadcastNoticeTests(unittest.TestCase):
    def cfg(self):
        return {'settings': {'broadcast_news_enabled': True, 'push_min_interval_seconds': 0}, 'rules': [rule()]}

    def queue(self, state, at=AT):
        bn.enqueue_notices(self.cfg(), state, aw.enqueue_notification, at)

    def send(self, state, ok=True, rules=None):
        with patch.object(bn, 'now', return_value=AT), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(ok, '')) as send:
            aw.deliver_pending(state, self.cfg()['settings'], rules=rules if rules is not None else [rule()])
        return send

    def test_notice_contains_episode_reason_compact_date_and_official_source(self):
        state = schedule_state()
        self.queue(state)
        msg = next(iter(state['pending_notifications'].values()))
        self.assertEqual(msg['title'], '【播出变更】学生会也有洞｜第9集延期')
        for text in ['当周改播特别节目', '复播时间：12月5日\n', SOURCE, '复播后满7天']:
            self.assertIn(text, msg['body'])
        body = '''<article>とある暗部の少女共棲 2026.12.05
        12月11日の放送は第9話 オーディオコメンタリー付き特別編をお届けします。
        第10話は12月18日より放送。</article>'''
        special = bn.parse_notice(body, SOURCE, ['とある暗部の少女共棲'], AT)[0]
        title, content = bn.notice_content(dict(rule(), name='某暗部的少女共栖', group=['NEST']), special, AT)
        self.assertEqual(title, '【播出变更】某暗部的少女共栖｜第10集延期')
        self.assertEqual(content, '原因：12月11日改播「第9集配音演员评论特别篇」。\n\n'
                         '复播时间：12月18日\n\n'
                         '追更处理：第10集兜底至少等待至复播后满7天；NEST 实际发布符合条件的资源后，仍正常推送。\n\n'
                         '官方公告：' + SOURCE)
        event = state['broadcast_news']['r']['events'][0]
        event.update(resume_at='2026-12-18T15:00:00+00:00', resume_date_jst='2026-12-18', time_known=False)
        self.assertEqual(bn.notice_date(event, AT), '12月18日')
        event.update(resume_at='2027-01-02T15:00:00+00:00', resume_date_jst='2027-01-02')
        self.assertEqual(bn.notice_date(event, AT), '2027年1月2日')
        event.update(resume_at='2026-12-31T16:30:00+00:00', time_known=True)
        self.assertEqual(bn.notice_date(event, AT), '2027年1月1日')
        self.assertEqual(bn.notice_date(event, AT.replace(year=2027, month=1, day=1)), '1月1日')

    def test_success_is_not_sent_again_on_later_cycles_or_source_url_change(self):
        state = schedule_state()
        self.queue(state)
        self.send(state).assert_called_once()
        state['broadcast_news']['r']['events'][0]['source'] += '&mirror=1'
        self.queue(state)
        self.send(state).assert_not_called()
        self.assertEqual(len(state['broadcast_notifications']), 1)

    def test_failure_remains_queued_and_success_is_the_only_dedup_checkpoint(self):
        state = schedule_state()
        self.queue(state)
        self.send(state, False).assert_called_once()
        self.assertFalse(state.get('broadcast_notifications'))
        self.queue(state)
        self.assertEqual(len(state['pending_notifications']), 1)
        self.send(state).assert_called_once()
        self.assertFalse(state['pending_notifications'])

    def test_changed_resume_date_sends_one_update_and_drops_old_unsent_notice(self):
        state = schedule_state()
        self.queue(state)
        event = state['broadcast_news']['r']['events'][0]
        event['resume_at'] = (RESUME + timedelta(days=7)).isoformat()
        self.queue(state)
        self.send(state).assert_called_once()
        self.assertEqual(len(state['broadcast_notifications']), 1)
        self.assertFalse(state['pending_notifications'])
        self.queue(state)
        self.send(state).assert_not_called()

    def test_deleted_or_paused_subscription_cancels_queued_notice(self):
        for rules in [[], [dict(rule(), enabled=False)]]:
            state = schedule_state()
            self.queue(state)
            self.send(state, rules=rules).assert_not_called()
            self.assertFalse(state['pending_notifications'])

    def test_past_and_disabled_news_do_not_send_backdated_notices(self):
        state = schedule_state()
        self.queue(state, RESUME + timedelta(seconds=1))
        self.assertFalse(state.get('pending_notifications'))
        cfg = self.cfg()
        cfg['settings']['broadcast_news_enabled'] = False
        bn.enqueue_notices(cfg, state, aw.enqueue_notification, AT)
        self.assertFalse(state.get('pending_notifications'))

    def test_notices_do_not_change_resource_receipts_or_last_resource_delivery(self):
        state = schedule_state()
        state['deliveries'] = {'r|08|Primary': {'btih': 'a' * 40}}
        before = copy.deepcopy(state['deliveries'])
        self.queue(state)
        self.send(state)
        self.assertEqual(state['deliveries'], before)
        self.assertNotIn('last_delivery', state.get('health', {}))

    def test_new_subscription_discovers_homepage_then_news_without_extra_configuration(self):
        r = dict(rule(), broadcast_sources=[])
        client = FakeClient({
            'https://api.bgm.tv/v0/search/subjects?limit=5': '{"data":[{"id":2,"name_cn":"学生会也有洞"}]}',
            'https://api.bgm.tv/v0/subjects/2': '{"name":"生徒会にも穴はある","infobox":[{"key":"官方网站","value":"https://official.invalid/"}]}',
            'https://official.invalid/': '<a href="/news/">NEWS</a>',
            'https://official.invalid/news/': '<a href="?article_id=9">特番のお知らせ</a>',
            SOURCE: NOTICE,
        })
        cfg = dict(self.cfg(), rules=[r])
        state = {}
        bn.refresh(cfg, state, AT, client)
        bn.enqueue_notices(cfg, state, aw.enqueue_notification, AT)
        self.assertEqual(state['broadcast_news']['r']['status'], 'ok')
        self.assertEqual(len(state['pending_notifications']), 1)

    def test_cycle_sends_broadcast_notice_even_when_rss_is_unavailable(self):
        state = dict(schedule_state(), initialized=True)
        with patch.object(bn, 'refresh'), patch.object(bn, 'now', return_value=AT), \
             patch.object(aw, 'collect', return_value=aw.health.CollectionResult([], 0)), \
             patch.object(aw, 'save_state'), patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.run_cycle(self.cfg(), state)
        send.assert_called_once()
        self.assertTrue(send.call_args[0][0].startswith('【播出变更】'))


class UndatedPauseTests(unittest.TestCase):
    def pause(self, episode=True):
        return '<article>生徒会にも穴はある 2026.12.05 ' + ('第9話の' if episode else '') + \
               '放送は制作上の都合により延期。再開時期は未定です。</article>'

    def state(self, episode=True):
        events = bn.parse_notice(self.pause(episode), SOURCE, ['生徒会にも穴はある'], AT)
        return {'episodes': {}, 'broadcast_news': {'r': {'events': events}}}

    def test_unknown_resume_has_explicit_reason_and_no_invented_date(self):
        state = self.state()
        event = state['broadcast_news']['r']['events'][0]
        self.assertIsNone(event['resume_at'])
        self.assertEqual(event['reason'], '制作安排或进度调整')
        bn.enqueue_notices(BroadcastNoticeTests().cfg(), state, aw.enqueue_notification, AT)
        self.assertFalse(state.get('pending_notifications'))
        self.assertIn('复播日期未公布', bn.note(state, 'r', AT))

    def test_undated_pause_holds_only_affected_tv_episode_and_allows_primary(self):
        state = self.state()
        fw.apply_wait([item(), item('08')], state, [rule()], AT - timedelta(days=8))
        ready = fw.apply_wait([item(fallback=False)], state, [rule()], AT)
        self.assertEqual([(x['episode'], x['_fallback']) for x in ready], [('09', False), ('08', True)])
        self.assertFalse(state['fallback_waiting']['r|09']['ready'])
        message = {'delivery': outbox.resource_receipt(item(), 'r|09|Other')}
        with patch.object(bn, 'now', return_value=AT):
            self.assertTrue(outbox_policy.deferred(message, state))

    def test_undated_series_pause_does_not_invent_an_episode_or_block_specials(self):
        state = self.state(False)
        self.assertEqual(state['broadcast_news']['r']['events'][0]['episode'], '*')
        self.assertTrue(bn.blocked(state, 'r', '09', AT))
        self.assertFalse(bn.blocked(state, 'r', 'OVA01', AT))

    def test_cancelled_broadcast_date_is_not_misread_as_the_resume_date(self):
        text = '生徒会にも穴はある 2026.12.05 第9話 12月5日の放送は休止。再開未定。'
        event = bn.parse_notice(text, SOURCE, ['生徒会にも穴はある'], AT)[0]
        self.assertIsNone(event['resume_at'])

    def test_no_reason_is_guessed_when_official_only_says_pause(self):
        text = '生徒会にも穴はある 2026.12.05 第9話 放送延期のお知らせ。'
        event = bn.parse_notice(text, SOURCE, ['生徒会にも穴はある'], AT)[0]
        self.assertEqual(event['reason'], '官方未公布具体原因')

    def test_unclassified_official_reason_is_kept_verbatim_instead_of_claimed_missing(self):
        text = '生徒会にも穴はある 2026.12.05 第9話は機材の故障により放送延期となります。'
        event = bn.parse_notice(text, SOURCE, ['生徒会にも穴はある'], AT)[0]
        self.assertIn('機材の故障により', event['reason'])
        self.assertTrue(event['reason'].startswith('官方说明（原文）'))

    def test_old_cache_upgrade_failure_waits_one_hour_before_another_request(self):
        state = schedule_state()
        state['broadcast_news']['r']['signature'] = bn._signature(rule())
        del state['broadcast_news']['r']['events'][0]['reason']
        client = FakeClient({rule()['broadcast_sources'][0]: OSError('offline')})
        cfg = BroadcastNoticeTests().cfg()
        bn.refresh(cfg, state, AT, client)
        bn.refresh(cfg, state, AT + timedelta(minutes=5), client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(state['broadcast_news']['r']['status'], 'unavailable')

    def test_new_resume_announcement_replaces_undated_pause(self):
        state = self.state()
        previous = state['broadcast_news']['r']
        previous['signature'] = bn._signature(rule())
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">特番のお知らせ</a>', SOURCE: NOTICE.replace('2026.11.25', '2026.12.05')})
        cfg = BroadcastNoticeTests().cfg()
        bn.refresh(cfg, state, AT, client)
        self.assertEqual(len(state['broadcast_news']['r']['events']), 1)
        self.assertEqual(bn.resume_floor(state, 'r', '09'), RESUME)

    def test_whole_series_resumption_clears_older_undated_episode_pauses(self):
        state = self.state()
        state['broadcast_news']['r']['signature'] = bn._signature(rule())
        body = '<article>生徒会にも穴はある 2026.12.06 放送再開のお知らせ。12月12日24時30分より放送を再開。</article>'
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">放送再開のお知らせ</a>', SOURCE: body})
        bn.refresh(BroadcastNoticeTests().cfg(), state, AT + timedelta(days=1), client)
        self.assertEqual([e['episode'] for e in state['broadcast_news']['r']['events']], ['*'])
        resume = bn.resume_floor(state, 'r', '09')
        self.assertIsNotNone(resume)
        self.assertFalse(bn.blocked(state, 'r', '09', resume + timedelta(days=7)))

    def test_news_index_failure_is_reported_as_partial_and_keeps_cached_protection(self):
        cfg = BroadcastNoticeTests().cfg()
        cfg['rules'][0]['broadcast_sources'] = ['https://official.invalid/']
        state = self.state()
        state['broadcast_news']['r']['signature'] = bn._signature(cfg['rules'][0])
        client = FakeClient({'https://official.invalid/': '<a href="/news/">NEWS</a>',
                             'https://official.invalid/news/': OSError('offline')})
        bn.refresh(cfg, state, AT, client)
        self.assertEqual(state['broadcast_news']['r']['status'], 'partial')
        self.assertTrue(bn.blocked(state, 'r', '09', AT))


class SpecialEpisodeTests(unittest.TestCase):
    def test_ova_oav_and_oad_have_separate_identities_from_tv(self):
        for label, expected in [('OVA 01', 'OVA01'), ('OAV 01', 'OVA01'), ('OAD 01', 'OAD01'),
                                ('OVA', 'OVA'), ('OAD [02]', 'OAD02'), ('OVA 01-03', 'OVA01-03'),
                                ('OVA [01-03]', 'OVA01-03'), ('OAD 第2话', 'OAD02')]:
            source = dict(item(), title=f'[Primary] 学生会也有洞 {label} [1080p]', _fallback=False, author='Primary')
            source['episode'] = parsing.extract_episode(source['title'])
            self.assertEqual(source['episode'], expected)
            self.assertTrue(ri.is_animation(source))
            self.assertTrue(ri.fallback_eligible(source))
            self.assertTrue(aw.match_rule(source, rule()))
            self.assertEqual(ri.canonical_episode(source, dict(rule(), season_start_episode=25), {'01': '07'}), expected)

    def test_tv_coverage_and_broadcast_pause_cannot_suppress_or_delay_ova(self):
        state = dict(schedule_state(), primary_episodes={'r|01-12': True})
        special = dict(item('OVA01'), title='[Other] 学生会也有洞 OVA 01 [1080p]')
        self.assertFalse(ri.primary_covers(state, 'r', 'OVA01'))
        fw.apply_wait([special], state, [rule()], AT - timedelta(days=8))
        ready = fw.apply_wait([], state, [rule()], AT)
        self.assertEqual([x['episode'] for x in ready], ['OVA01'])
        message = {'rule_id': 'r', 'source': fw.freeze(special), 'delivery': outbox.resource_receipt(special, 'r|OVA01|Other')}
        self.assertTrue(outbox_policy.allowed(message, rule(), state))
        self.assertFalse(outbox_policy.deferred(message, state))

    def test_ova_primary_suppresses_only_same_special_not_tv_or_oad(self):
        state = {'primary_episodes': {'r|OVA01-03': True}}
        self.assertTrue(ri.primary_covers(state, 'r', 'OVA02'))
        self.assertFalse(ri.primary_covers(state, 'r', '02'))
        self.assertFalse(ri.primary_covers(state, 'r', 'OAD02'))

    def test_specials_still_obey_music_filters_and_explicit_season_selection(self):
        for title in ['[Other] demo OVA OP Single.zip', '[Other] demo OAD.flac']:
            self.assertFalse(ri.is_animation({'title': title}))
        source = dict(item('OVA01'), title='[Primary] 学生会也有洞 第二季 OVA 01 [1080p]', author='Primary')
        self.assertFalse(aw.match_rule(source, dict(rule(), season=3)))
        self.assertEqual(parsing.extract_episode('[Primary] demo [01-12+OVA] [1080p]'), '01-12')

    def test_tv_and_ova_same_number_are_both_delivered(self):
        sources = [dict(item(ep), _fallback=False, author='Primary', title=f'[Primary] 学生会也有洞 {label} [1080p]', btih=digit * 40)
                   for ep, label, digit in [('01', '- 01', 'a'), ('OVA01', 'OVA 01', 'b'), ('OAD01', 'OAD 01', 'c')]]
        cfg = {'settings': {'push_min_interval_seconds': 0}, 'rules': [rule()]}
        state = {'initialized': True, 'episodes': {}}
        with patch.object(aw, 'collect', return_value=sources), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.run_cycle(cfg, state)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(len(state['deliveries']), 3)
        self.assertIn('OVA01（动画特别篇）', send.call_args_list[1][0][1])
