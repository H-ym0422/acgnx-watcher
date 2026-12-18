import copy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

import acgnx_watch as aw
import add_rule as ar
from watcher_core import broadcast_news as bn, season_status as ss, fallback_wait as fw, outbox
from test_broadcast_news import rule, item, FakeClient, SOURCE

AT = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
ALIASES = ['生徒会にも穴はある']
FINALE = '<article>生徒会にも穴はある 2026.11.25 第12話（最終話）は12月1日24時30分より放送。</article>'


def state_for(r=None, body=FINALE):
    r = r or rule()
    record = ss.parse(body, SOURCE, ALIASES, AT, r.get('season'))
    return {'initialized': True, 'episodes': {}, 'broadcast_news': {'r': {
        'signature': bn._signature(r), 'status': 'ok', 'news_version': 4, 'events': [], 'completion': record}}}


class CompletionEvidenceTests(unittest.TestCase):
    def test_explicit_final_episode_and_past_broadcast_date_confirm_completion(self):
        state = state_for()
        record = ss.confirmed(state, 'r', rule(), AT)
        self.assertEqual(record['final_episode'], 12)
        self.assertEqual(record['source'], SOURCE)
        self.assertEqual(record['completed_after'], '2026-12-02T15:00:00+00:00')

    def test_upcoming_finale_does_not_mark_the_season_complete(self):
        state = state_for(body=FINALE.replace('12月1日', '12月25日'))
        self.assertIsNone(ss.confirmed(state, 'r', rule(), AT))
        later = datetime(2026, 12, 27, tzinfo=timezone.utc)
        self.assertIsNone(ss.confirmed(state, 'r', rule(), later))
        confirmed = ss.parse(FINALE.replace('12月1日', '12月25日'), SOURCE, ALIASES, later)
        state['broadcast_news']['r']['completion'] = ss.merge(state['broadcast_news']['r']['completion'], [confirmed])
        self.assertIsNotNone(ss.confirmed(state, 'r', rule(), later))

    def test_explicit_ending_message_supports_a_missing_broadcast_date(self):
        text = '<article>生徒会にも穴はある 2026.12.11 第十二話（最終話） ご視聴ありがとうございました。</article>'
        record = ss.parse(text, SOURCE, ALIASES, AT)
        self.assertEqual(record['final_episode'], 12)
        self.assertEqual(record['completed_after'], AT.isoformat())

    def test_explicit_total_episode_count_with_all_broadcasts_ended(self):
        text = '<article>生徒会にも穴はある 2026.12.11 全12話の放送が終了しました。ご視聴ありがとうございました。</article>'
        self.assertEqual(ss.parse(text, SOURCE, ALIASES, AT)['final_episode'], 12)

    def test_total_count_finale_promotion_or_release_title_alone_is_insufficient(self):
        for text in ['生徒会にも穴はある 全12話 Blu-ray発売決定！',
                     '生徒会にも穴はある 第12話（最終話）予告映像公開！',
                     '生徒会にも穴はある 第12話 END [1080p]',
                     '生徒会にも穴はある 2026.12.11 第12話 最終決戦 12月1日24時30分より放送。']:
            self.assertIsNone(ss.parse(text, SOURCE, ALIASES, AT), text)

    def test_manga_completion_ova_and_other_series_cannot_finish_tv_subscription(self):
        for text in [FINALE.replace('生徒会にも穴はある', '完全不同的番剧'),
                     '生徒会にも穴はある 原作漫画第12話（最終話） ご視聴ありがとうございました。',
                     '生徒会にも穴はある OVA 第1話（最終話） ご視聴ありがとうございました。',
                     '生徒会にも穴はある 第1話（最終話）特別編 ご視聴ありがとうございました。',
                     FINALE + '<footer>第2季最終話の放送終了</footer>']:
            if '<footer>' in text:
                self.assertEqual(ss.parse(text, SOURCE, ALIASES, AT)['final_episode'], 12)
            else:
                self.assertIsNone(ss.parse(text, SOURCE, ALIASES, AT), text)

    def test_wrong_or_unmarked_season_is_not_applied_to_an_explicit_season(self):
        self.assertIsNone(ss.parse(FINALE, SOURCE, ALIASES, AT, season=3))
        self.assertIsNone(ss.parse(FINALE.replace('2026.11.25', '第2季 2026.11.25'), SOURCE, ALIASES, AT, season=3))
        record = ss.parse(FINALE.replace('2026.11.25', '第3季 2026.11.25'), SOURCE, ALIASES, AT, season=3)
        self.assertEqual(record['season'], 3)

    def test_mixed_unscoped_multiple_seasons_or_conflicting_final_numbers_are_rejected(self):
        self.assertIsNone(ss.parse(FINALE.replace('2026.11.25', '第2季 2026.11.25'), SOURCE, ALIASES, AT))
        self.assertIsNone(ss.parse(FINALE + '第13話（最終話）12月2日より放送。', SOURCE, ALIASES, AT))

    def test_a_later_finale_postponement_revokes_the_old_completion_boundary(self):
        previous = ss.parse(FINALE, SOURCE, ALIASES, AT)
        pending = ss.parse('生徒会にも穴はある 2026.12.10 第12話（最終話）の放送延期。再開時期は未定。', SOURCE, ALIASES, AT)
        self.assertIsNone(pending['completed_after'])
        state = state_for()
        state['broadcast_news']['r']['completion'] = ss.merge(previous, [pending])
        self.assertIsNone(ss.confirmed(state, 'r', rule(), AT))

    def test_newer_dated_rescheduling_updates_the_finale_boundary(self):
        state = state_for()
        later = ss.parse('生徒会にも穴はある 2026.12.10 第12話（最終話）は12月25日24時30分より放送。', SOURCE, ALIASES, AT)
        state['broadcast_news']['r']['completion'] = ss.merge(state['broadcast_news']['r']['completion'], [later])
        self.assertIsNone(ss.confirmed(state, 'r', rule(), AT))

    def test_broadcast_deadline_rechecks_website_and_offline_does_not_confirm_completion(self):
        cfg = {'settings': {'broadcast_news_enabled': True}, 'rules': [rule()]}
        earlier = datetime(2026, 11, 30, tzinfo=timezone.utc)
        record = ss.parse(FINALE, SOURCE, ALIASES, earlier)
        state = state_for()
        state['broadcast_news']['r'].update(completion=record, next_check=(AT + timedelta(hours=6)).isoformat())
        client = FakeClient({rule()['broadcast_sources'][0]: OSError('offline')})
        bn.refresh(cfg, state, AT, client)
        self.assertEqual(len(client.calls), 1)
        self.assertIsNone(ss.confirmed(state, 'r', rule(), AT))

    def test_final_episode_delay_without_repeating_finale_word_updates_known_final_episode(self):
        cfg = {'settings': {'broadcast_news_enabled': True}, 'rules': [rule()]}
        state = state_for()
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">放送延期のお知らせ</a>',
                             SOURCE: '生徒会にも穴はある 2026.12.10 第12話の放送延期。再開時期は未定。'})
        bn.refresh(cfg, state, AT, client)
        self.assertIsNone(state['broadcast_news']['r']['completion']['completed_after'])
        self.assertIsNone(ss.confirmed(state, 'r', rule(), AT))

    def test_official_news_link_is_read_once_and_cache_survives_network_failure(self):
        cfg = {'settings': {'broadcast_news_enabled': True}, 'rules': [rule()]}
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">第12話（最終話）放送のお知らせ</a>', SOURCE: FINALE})
        state = {}
        bn.refresh(cfg, state, AT, client)
        self.assertIsNotNone(ss.confirmed(state, 'r', rule(), AT))
        self.assertEqual(sum(url == SOURCE for url, _ in client.calls), 1)
        before = len(client.calls)
        bn.refresh(cfg, state, AT + timedelta(hours=5), client)
        self.assertEqual(len(client.calls), before)
        client.pages[rule()['broadcast_sources'][0]] = OSError('offline')
        bn.refresh(cfg, state, AT + timedelta(hours=7), client)
        self.assertEqual(state['broadcast_news']['r']['status'], 'unavailable')
        self.assertIsNotNone(ss.confirmed(state, 'r', rule(), AT + timedelta(hours=7)))

    def test_changing_season_or_source_does_not_reuse_old_completion(self):
        state = state_for()
        self.assertIsNone(ss.confirmed(state, 'r', dict(rule(), season=3), AT))
        self.assertIsNone(ss.confirmed(state, 'r', dict(rule(), broadcast_sources=['https://new.invalid/']), AT))

    def test_javascript_official_feed_also_reads_finale_articles(self):
        origin = 'https://official.invalid/'
        client = FakeClient({origin: '<script src="/assets/js/news.module.js"></script>',
            origin + 'news/newslist.json': json.dumps([{'uniqueId': 'final', 'title': '第12話（最終話）放送のお知らせ', 'date_y': 2026, 'date_m': 11, 'date_d': 25}]),
            origin + 'news/details/final.html': '<p>第12話（最終話）は12月1日24時30分より放送。</p>'})
        found = []
        bn.source_news(origin, ALIASES, client, AT, completions=found)
        self.assertEqual(found[0]['final_episode'], 12)


class CompletionDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.rule = rule()
        self.cfg = {'settings': {'push_min_interval_seconds': 0}, 'rules': [self.rule]}
        self.state = state_for()

    def release(self, ep='12', primary=True, btih='b' * 40, rev=1):
        return dict(item(ep, btih, fallback=not primary), _rule=self.rule,
                    title=f'[{"Primary" if primary else "Other"}] 学生会也有洞 - {ep} [1080p]',
                    author='Primary' if primary else 'Other', _rev=rev, _seen=f'1:{rev}', pub_dt=AT)

    def cycle(self, resources, ok=True, dry=False):
        with patch.object(bn, 'now', return_value=AT), patch.object(fw, 'now', return_value=AT), \
             patch.object(aw, 'collect', return_value=resources), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(ok, '')) as send:
            aw.run_cycle(self.cfg, self.state, dry_run=dry)
        return send

    def test_listing_rechecked_when_final_arrives_before_next_poll(self):
        subject = dict(type=2, platform='TV', name_cn=self.rule['name'], id=1, eps=12)
        rows = [dict(type=0, ep=i, airdate='2026-12-09') for i in range(1, 13)]
        root = 'https://api.bgm.tv/v0/'
        pages = {self.rule['broadcast_sources'][0]: '<html></html>',
                 root + 'search/subjects?limit=5': json.dumps(dict(data=[subject])),
                 root + 'subjects/1': json.dumps(subject),
                 root + 'episodes?subject_id=1&type=0&limit=100': json.dumps(dict(data=rows, total=12))}
        self.cfg['settings']['broadcast_news_enabled'] = True
        state = {}
        bn.refresh(dict(self.cfg, _matches=[self.release('11')]), state, AT, FakeClient(pages))
        self.assertEqual(state['broadcast_news']['r']['expected_final'], 12)
        self.assertIsNone(ss.confirmed(state, 'r', self.rule, AT))
        for day, expected in [('2026-12-12', False), ('2026-12-09', True)]:
            snapshot = copy.deepcopy(state)
            rows[-1]['airdate'] = day
            pages[root + 'episodes?subject_id=1&type=0&limit=100'] = json.dumps(dict(data=rows, total=12))
            bn.refresh(dict(self.cfg, _matches=[self.release()]), snapshot, AT, FakeClient(pages))
            self.assertEqual(bool(ss.confirmed(snapshot, 'r', self.rule, AT)), expected)

    def test_official_embedded_post_marks_release_before_completion_without_second_notice(self):
        source = self.rule['broadcast_sources'][0]
        post = '<blockquote class="twitter-tweet">TVアニメ 生徒会にも穴はある AT-X 最終回 第十二話 放送開始！</blockquote>'
        self.cfg['settings']['broadcast_news_enabled'] = True
        bn.refresh(self.cfg, self.state, AT, FakeClient({source: post}))
        self.cfg['settings']['broadcast_news_enabled'] = False
        entry = self.state['broadcast_news']['r']
        entry['completion'] = None
        self.assertEqual(entry['announcement']['final_episode'], 12)
        send = self.cycle([self.release()])
        send.assert_called_once()
        title, body, _ = send.call_args.args
        self.assertIn('【最终话】', title)
        self.assertIn('全12集', body)
        self.assertNotIn('已完结', body)
        self.state['broadcast_news']['r']['completion'] = state_for()['broadcast_news']['r']['completion']
        self.cycle([]).assert_not_called()

    def test_delayed_or_conflicting_announcement_is_not_used_for_early_release(self):
        entry = self.state['broadcast_news']['r']
        entry.update(completion=None, announcement={'final_episode': 12},
                     events=[dict(episode='12', resume_at=None)])
        from watcher_core import finale
        self.assertIsNone(finale.announced_final(self.state, self.rule))
        entry.update(events=[], expected_final=13)
        self.assertIsNone(finale.announced_final(self.state, self.rule))

    def test_fx_official_clues_without_manual_override_or_bangumi(self):
        from watcher_core import finale
        at = datetime.fromisoformat('2026-12-18T14:01:00+08:00')
        root = 'https://fxkurumi-info.com/'
        r = dict(self.rule, name='FX战士久留美', broadcast_sources=[root], broadcast_aliases=['FX戦士くるみちゃん'])
        cfg = dict(settings={'broadcast_news_enabled': True}, rules=[r])
        tv = dict(uniqueId='tv', title='TVアニメ「FX戦士くるみちゃん」最終回直前！上映会', date_y=2026, date_m=11, date_d=19)
        live = dict(uniqueId='live', title='12月17日(木)20時30分よりWEBラジオ最終回直前生配信すたーと！',
                    date_y=2026, date_m=12, date_d=14)
        discs = 'FX戦士くるみちゃん 全巻購入特典 第1巻 収録内容：第1話〜第4話 第2巻 収録内容：第5話〜第8話 第3巻 収録内容：第9話〜第12話'

        def simulate(rows, catalogue=discs):
            state = {'deliveries': {'r|11|Primary': {}}}
            pages = {root: '<nav><a href="/pkg/">Blu-ray</a></nav><script src="/news.module.js"></script>',
                     root + 'news/newslist.json': json.dumps(rows), root + 'pkg/': catalogue}
            bn.refresh(cfg, state, at, FakeClient(pages))
            return state

        with patch.object(bn, 'now', return_value=at):
            state = simulate([tv, live])
            self.assertEqual(finale.announced_final(state, r), 12)
            self.assertIsNone(ss.confirmed(state, 'r', r, at))
            entry = state['broadcast_news']['r']
            entry['events'] = [dict(episode='12', resume_at=None)]
            self.assertIsNone(finale.announced_final(state, r))
            for rows, package in [([live], discs), ([tv], discs), ([tv, dict(live, date_y=2025)], discs),
                                  ([tv, live], discs.replace('第5話', '第6話')),
                                  ([tv, live], discs.replace('くるみちゃん', '別作品')),
                                  ([tv, live], discs.replace('第3巻', '第4巻'))]:
                self.assertIsNone(finale.announced_final(simulate(rows, package), r))

    def test_primary_group_first_finale(self):
        self.state['episodes'] = {'r|11|Primary': '1:1'}
        send = self.cycle([self.release()])
        send.assert_called_once()
        title, body, _ = send.call_args.args
        self.assertTrue(title.startswith('【最终话】'))
        self.assertIn('第12集（全12集）', body)
        self.cycle([]).assert_not_called()

    def test_late_confirmation_retries_once_without_resource(self):
        self.state['deliveries'] = {'r|12|Primary': {'group': 'Primary'}}
        self.cfg['settings']['resources_feishu_only'] = True
        self.cycle([], ok=False).assert_called_once()
        send = self.cycle([])
        send.assert_called_once()
        title, body, route = send.call_args.args
        self.assertIn('【最终话】', title)
        self.assertTrue(route['feishu_only'])
        self.assertNotIn('magnet:', body)
        self.cycle([]).assert_not_called()
        self.assertNotIn('仍未检测到', body)

    def test_older_batch_and_specials_are_all_backfills(self):
        batch = self.release('01-12')
        self.assertEqual(ss.backfill(self.state, self.rule, batch, AT), 12)
        for ep in ['OVA', 'OVA01', 'OAD01']:
            special = dict(self.release(ep), title=f'[Primary] 学生会也有洞 {ep} [1080p]')
            self.assertEqual(ss.backfill(self.state, self.rule, special, AT), 12)

    def test_ova_and_oad_are_sent_as_backfills_with_independent_ids(self):
        resources = [dict(self.release(ep, btih=code * 40), title=f'[Primary] 学生会也有洞 {ep} [1080p]')
                     for ep, code in [('OVA01', 'a'), ('OAD01', 'b')]]
        send = self.cycle(resources)
        self.assertEqual(send.call_count, 2)
        self.assertEqual([args.args[0] for args in send.call_args_list],
                         ['【资源补档】《学生会也有洞》｜OVA 01（Primary）',
                          '【资源补档】《学生会也有洞》｜OAD 01（Primary）'])
        self.assertTrue(all('本季已完结，本次补档为动画特别篇。' in args.args[1] for args in send.call_args_list))

    def test_revision_and_better_subtitles_for_tv_ova_and_oad_are_marked_backfill(self):
        self.state['episodes'] = {f'r|{ep}|Primary': '2:1' for ep in ('12', 'OVA01', 'OAD01')}
        send = self.cycle([self.release(ep, btih=code * 40, rev=2)
                           for ep, code in [('12', 'a'), ('OVA01', 'b'), ('OAD01', 'c')]])
        self.assertEqual(send.call_count, 3)
        for args in send.call_args_list:
            self.assertTrue(args.args[0].startswith('【资源补档】（修正版·更优字幕）'))
            self.assertIn('版本：v2', args.args[1])

    def test_previously_queued_update_is_relabelled_even_if_body_already_mentions_completion(self):
        source = self.release('OVA01', rev=2)
        key = aw.enqueue_notification(self.state, 'r', '【资源更新】（修正版）旧标题', '本季已完结；本条为版本更新。')
        self.state['pending_notifications'][key].update(source=fw.freeze(source),
            rule_signature=fw.signature(self.rule), delivery=outbox.resource_receipt(source, 'r|OVA01|Primary'))
        send = self.cycle([])
        send.assert_called_once()
        self.assertIn('【资源补档】（修正版）', send.call_args.args[0])

    def test_other_group_backfill_still_waits_seven_days_and_uses_neutral_copy(self):
        source = self.release(primary=False)
        self.cycle([source]).assert_not_called()
        self.state['fallback_waiting']['r|12']['first_seen'] = (AT - timedelta(days=8)).isoformat()
        send = self.cycle([])
        send.assert_called_once()
        self.assertTrue(send.call_args.args[0].startswith('【资源补档】'))
        self.assertIn('补档兜底', send.call_args.args[1])
        self.assertNotIn('仍未检测到', send.call_args.args[1])

    def test_old_queued_resource_is_relabelled_before_outage_retry(self):
        source = self.release(primary=False)
        key = aw.enqueue_notification(self.state, 'r', '【新番速递】旧消息', '仍未检测到 Primary')
        self.state['pending_notifications'][key].update(source=fw.freeze(source),
            rule_signature=fw.signature(self.rule), delivery=outbox.resource_receipt(source, 'r|12|Other'))
        send = self.cycle(aw.health.CollectionResult([], 0))
        send.assert_called_once()
        self.assertTrue(send.call_args.args[0].startswith('【资源补档】'))
        self.assertIn('补档兜底', send.call_args.args[1])

    def test_no_resource_next_week_cannot_invent_episode_thirteen_or_a_missing_group_warning(self):
        self.state['episodes'] = {'r|12|Primary': '1:1'}
        self.cycle([]).assert_not_called()
        self.assertFalse(self.state.get('pending_notifications'))
        self.assertFalse(self.state.get('fallback_waiting'))
        self.assertNotIn('r|13', self.state['episodes'])

    def test_stale_broadcast_delay_reminders_stop_after_official_completion(self):
        event = {'episode': '12', 'resume_at': '2026-12-25T15:00:00+00:00', 'resume_date_jst': '2026-12-25',
                 'pause_date_jst': '2026-12-11', 'reason': 'old pause', 'verified_at': AT.isoformat()}
        self.state['broadcast_news']['r']['events'] = [event]
        self.assertFalse(bn.notice_due(self.state, 'r', event, AT))
        with patch.object(bn, 'now', return_value=AT):
            self.assertFalse(bn.blocked(self.state, 'r', '12', AT))
            self.assertIsNone(bn.fallback_not_before(self.state, 'r', '12'))

    def test_other_seasons_and_unrecognized_higher_episodes_are_not_mislabelled_backfill(self):
        other = dict(self.release('01'), title='[Primary] 学生会也有洞 第二季 - 01 [1080p]')
        self.assertIsNone(ss.backfill(self.state, self.rule, other, AT))
        self.assertIsNone(ss.backfill(self.state, self.rule, dict(other, episode='OVA01'), AT))
        self.assertIsNone(ss.backfill(self.state, self.rule, self.release('13'), AT))

    def test_cumulative_finale_number_uses_existing_episode_mapping(self):
        self.state['broadcast_news']['r']['completion']['final_episode'] = 24
        self.state['episode_maps'] = {'r': {'24': '12'}}
        self.assertEqual(ss.backfill(self.state, self.rule, self.release(), AT), 12)

    def test_dry_run_preserves_all_history_and_never_sends(self):
        before = copy.deepcopy(self.state)
        with patch('builtins.print'):
            self.cycle([self.release()], dry=True).assert_not_called()
        self.assertEqual(self.state, before)

    def test_watchlist_marks_completion_without_disabling_subscription(self):
        with patch.object(aw, 'load_config', return_value=self.cfg), patch.object(aw, 'load_state', return_value=self.state), \
             patch.object(bn, 'now', return_value=AT):
            text = ar.render_watchlist()
        self.assertIn('本季已完结·继续补档', text)
        self.assertIn('官方完结公告', text)
        self.assertIn('最终第12集', text)
        self.assertTrue(self.rule.get('enabled', True))
