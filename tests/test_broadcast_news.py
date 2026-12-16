import copy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

import acgnx_watch as aw
from watcher_core import broadcast_news as bn, fallback_wait as fw
from watcher_core import outbox, outbox_policy, release_identity, watchlist

AT = datetime(2026, 12, 5, 9, tzinfo=timezone.utc)
RESUME = datetime(2026, 12, 5, 15, 30, tzinfo=timezone.utc)
NOTICE = '''<article><h1>生徒会にも穴はある！ 特番が放送決定</h1>
<time>2026.11.25</time><p>第9話放送について</p>
<p>12月5日（土）24時30分より放送・配信予定。</p></article>'''
SOURCE = 'https://official.invalid/news/?article_id=9'


def rule():
    return {'id': 'r', 'name': '学生会也有洞', 'group': ['Primary'],
            'broadcast_sources': ['https://official.invalid/news/'],
            'broadcast_aliases': ['生徒会にも穴はある']}


def item(ep='09', btih='a' * 40, fallback=True):
    return {'_rid': 'r', '_rule': rule(), 'episode': ep, 'btih': btih,
            'title': '[Other] 学生会也有洞 - ' + ep + ' [1080p]', 'author': 'Other',
            '_fallback': fallback, '_tier': 1, '_rev': 1, '_seen': '1:1',
            'pub_dt': AT, '_variant': '简日双语', 'magnet': 'magnet:test'}


def schedule_state():
    return {'episodes': {}, 'broadcast_news': {'r': {
        'status': 'ok', 'events': bn.parse_notice(NOTICE, SOURCE, ['生徒会にも穴はある'], AT)}}}


class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def fetch(self, url, payload=None):
        self.calls.append((url, payload))
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return value


class NewsTests(unittest.TestCase):
    def test_official_episode_nine_notice_normalizes_japanese_24_hour_clock(self):
        events = bn.parse_notice(NOTICE, SOURCE, ['生徒会にも穴はある'], AT)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['episode'], '09')
        self.assertEqual(datetime.fromisoformat(events[0]['resume_at']), RESUME)
        self.assertTrue(events[0]['time_known'])

    def test_commentary_of_episode_nine_only_delays_the_new_episode_ten(self):
        text = '''<article>とある暗部の少女共棲 特別番組のお知らせ 2026.12.05
        12月11日に第9話 オーディオコメンタリー特別編を放送。
        なお、第10話（最新話）は翌週12月18日(金)より放送。</article>'''
        events = bn.parse_notice(text, SOURCE, ['とある暗部の少女共棲'], AT)
        self.assertEqual([e['episode'] for e in events], ['10'])
        self.assertEqual(events[0]['resume_date_jst'], '2026-12-18')
        self.assertFalse(events[0]['time_known'])

    def test_ordinary_promotion_footer_and_other_series_do_not_create_a_pause(self):
        for text, aliases in [
            ('生徒会にも穴はある！ 第9話予告。12月5日24時30分より放送。', ['生徒会にも穴はある']),
            ('<article>生徒会にも穴はある！ 第9話 12月5日24時30分より放送。</article><footer>放送日時変更</footer>',
             ['生徒会にも穴はある']),
            (NOTICE, ['完全不同的作品']),
        ]:
            with self.subTest(text=text):
                self.assertEqual(bn.parse_notice(text, SOURCE, aliases, AT), [])

    def test_old_and_invalid_announcements_do_not_delay_current_episodes(self):
        for text in [NOTICE.replace('2026.11.25', '2025.11.25'),
                     NOTICE.replace('2026.11.25', '2026.99.99')]:
            self.assertEqual(bn.parse_notice(text, SOURCE, ['生徒会にも穴はある'], AT), [])

    def test_new_year_resume_date_uses_the_year_after_the_announcement(self):
        text = '生徒会にも穴はある 特番 2026.12.20 第十話 1月9日24時30分より放送。'
        events = bn.parse_notice(text, SOURCE, ['生徒会にも穴はある'], datetime(2026, 12, 21, tzinfo=timezone.utc))
        self.assertEqual(events[0]['episode'], '10')
        self.assertTrue(events[0]['resume_at'].startswith('2027-01-09T15:30'))

    def test_refresh_fetches_official_articles_and_respects_the_six_hour_cache(self):
        r = rule()
        client = FakeClient({r['broadcast_sources'][0]: '<a href="?article_id=9">特番のお知らせ</a>',
                             SOURCE: NOTICE})
        cfg = {'settings': {'broadcast_news_enabled': True}, 'rules': [r]}
        state = {}
        bn.refresh(cfg, state, AT, client)
        self.assertEqual(state['broadcast_news']['r']['events'][0]['episode'], '09')
        event = state['broadcast_news']['r']['events'][0]
        state['broadcast_notifications'] = {bn.event_id('r', event): AT.isoformat()}
        before = len(client.calls)
        bn.refresh(cfg, state, AT + timedelta(hours=5), client)
        self.assertEqual(len(client.calls), before)
        client.pages[r['broadcast_sources'][0]] = OSError('offline')
        bn.refresh(cfg, state, AT + timedelta(hours=7), client)
        self.assertEqual(state['broadcast_news']['r']['status'], 'unavailable')
        self.assertEqual(state['broadcast_news']['r']['events'][0]['episode'], '09')

    def test_bangumi_discovery_selects_the_exact_anime_instead_of_its_promotional_cm(self):
        r = dict(rule(), broadcast_sources=[])
        r['name'] = '学生会也有洞'
        client = FakeClient({
            'https://api.bgm.tv/v0/search/subjects?limit=5': json.dumps({'data': [
                {'id': 1, 'name_cn': '学生会也有洞！动画CM', 'date': '2026-11-01'},
                {'id': 2, 'name_cn': '学生会也有洞！', 'date': '2026-10-03'}]}),
            'https://api.bgm.tv/v0/subjects/2': json.dumps({
                'name': '生徒会にも穴はある！', 'name_cn': '学生会也有洞！',
                'infobox': [{'key': '官方网站', 'value': 'https://official.invalid/'}]}),
        })
        urls, aliases = bn.discover(r, client)
        self.assertEqual(urls, ['https://official.invalid/'])
        self.assertIn('生徒会にも穴はある！', aliases)

    def test_unknown_source_does_not_invent_a_hiatus(self):
        r = dict(rule(), broadcast_sources=[])
        client = FakeClient({'https://api.bgm.tv/v0/search/subjects?limit=5': '{"data":[]}'})
        state = {}
        bn.refresh({'settings': {'broadcast_news_enabled': True}, 'rules': [r]}, state, AT, client)
        self.assertEqual(state['broadcast_news']['r']['status'], 'needs_source')
        self.assertEqual(state['broadcast_news']['r']['events'], [])
        self.assertFalse(bn.blocked(state, 'r', '09', AT))

    def test_only_same_official_host_links_are_followed(self):
        source = 'https://official.invalid/news/'
        client = FakeClient({source: '<a href="https://unrelated.invalid/9">特番</a>'})
        events, failures = bn.source_news(source, ['生徒会にも穴はある'], client, AT)
        self.assertEqual(events, [])
        self.assertEqual(failures, 0)
        self.assertEqual(len(client.calls), 1)

    def test_non_public_or_credential_bearing_source_urls_are_rejected(self):
        for url in ['http://official.invalid/news/', 'https://127.0.0.1/', 'https://[::1]/',
                    'https://localhost/', 'https://host.local/', 'https://user:secret@official.invalid/']:
            self.assertFalse(bn.safe_url(url), url)
        self.assertTrue(bn.safe_url(SOURCE))

    def test_disabled_news_check_makes_no_requests(self):
        client = FakeClient({})
        state = {}
        bn.refresh({'settings': {'broadcast_news_enabled': False}, 'rules': [rule()]}, state, AT, client)
        self.assertEqual(client.calls, [])
        self.assertEqual(state, {})


class SchedulePolicyTests(unittest.TestCase):
    def test_affected_episode_waits_until_resume_plus_a_full_week(self):
        state = schedule_state()
        early = AT - timedelta(days=10)
        fw.apply_wait([item()], state, [rule()], early)
        self.assertEqual(fw.apply_wait([], state, [rule()], AT), [])
        self.assertEqual(fw.apply_wait([], state, [rule()], RESUME + timedelta(days=7, seconds=-1)), [])
        ready = fw.apply_wait([], state, [rule()], RESUME + timedelta(days=7))
        self.assertEqual([r['episode'] for r in ready], ['09'])
        self.assertEqual(state['fallback_waiting']['r|09']['first_seen'], early.isoformat())

    def test_historical_episodes_and_primary_group_are_not_delayed(self):
        state = schedule_state()
        fw.apply_wait([item('08')], state, [rule()], AT - timedelta(days=8))
        ready = fw.apply_wait([item(fallback=False)], state, [rule()], AT)
        self.assertEqual({r['episode'] for r in ready}, {'08', '09'})

    def test_batch_containing_the_delayed_episode_is_also_held(self):
        state = schedule_state()
        self.assertTrue(bn.blocked(state, 'r', '01-12', AT))
        self.assertFalse(bn.blocked(state, 'r', '01-08', AT))

    def test_failed_fallback_queue_obeys_newly_discovered_broadcast_delay(self):
        state = schedule_state()
        source = item()
        message = {'rule_id': 'r', 'title': 'old', 'body': 'body', 'source': fw.freeze(source),
                   'delivery': outbox.resource_receipt(source, 'r|09|Other')}
        self.assertTrue(outbox_policy.allowed(message, rule(), state))
        with patch.object(bn, 'now', return_value=AT):
            self.assertTrue(outbox_policy.deferred(message, state))
        with patch.object(bn, 'now', return_value=RESUME + timedelta(days=7)):
            self.assertFalse(outbox_policy.deferred(message, state))

    def test_watchlist_note_contains_the_real_source_and_affected_episode(self):
        text = bn.note(schedule_state(), 'r', AT)
        self.assertIn('第09集延期', text)
        self.assertIn('12-05 23:30', text)
        self.assertIn(SOURCE, text)


class ResourceSafetyTests(unittest.TestCase):
    def test_both_screenshot_music_archives_are_rejected_even_without_a_category(self):
        for title in [
            '[Nipponsei] Seitokai ni mo Ana wa Aru! OP Single - Kaze no Naka wa Hashirukkya nai! [Sangatsu no Phantasia].zip',
            '[Nipponsei] Seitokai ni mo Ana wa Aru! ED Single - Pi [Nanao Akari].zip',
        ]:
            for category in ['', '音樂']:
                self.assertFalse(release_identity.is_animation({'title': title, 'category': category}))

    def test_music_classification_and_audio_files_are_rejected_without_excluding_musical_anime(self):
        self.assertFalse(release_identity.is_animation({'title': '节目名称', 'category': '音樂'}))
        self.assertFalse(release_identity.is_animation({'title': '节目名称.flac'}))
        self.assertTrue(release_identity.is_animation({'title': '[字幕组] 孤独摇滚 - 01 [1080p AAC].mkv', 'category': '動畫'}))
        self.assertTrue(release_identity.is_animation({'title': '[字幕组] 孤独摇滚 - 01.1080p.BluRay.FLAC.x264.mkv', 'category': '動畫'}))

    def test_unknown_episode_is_not_automatically_used_as_a_fallback(self):
        state = {'episodes': {}}
        unknown = item('')
        self.assertEqual(fw.apply_wait([unknown], state, [rule()], AT), [])
        self.assertEqual(state['fallback_waiting'], {})
        primary = dict(unknown, _fallback=False)
        self.assertEqual(fw.apply_wait([primary], state, [rule()], AT), [primary])

    def test_obsolete_music_cache_is_removed_without_resetting_delivery_or_dedup_history(self):
        source = dict(item('', 'b' * 40), title='[Nipponsei] demo OP Single.zip', category='音樂')
        old = AT - timedelta(days=8)
        state = {'episodes': {'r|01|Primary': '1:1'}, 'deliveries': {
            'r|08|Primary': {'group': 'Primary', 'fallback': False, 'episode_known': True,
                              'variant': '简日双语', 'time': '2026-12-01T00:00:00+08:00'},
            'r|' + source['btih'] + '|Nipponsei': {'group': 'Nipponsei', 'fallback': True,
                                                   'episode_known': False, 'time': '2026-12-05T00:00:00+08:00'}},
                 'fallback_waiting': {'r|' + source['btih']: {
                     'first_seen': old.isoformat(), 'candidate': fw.freeze(source), 'signature': fw.signature(rule())}}}
        before = copy.deepcopy(state['episodes'])
        self.assertEqual(fw.apply_wait([], state, [rule()], AT), [])
        self.assertEqual(state['fallback_waiting'], {})
        self.assertEqual(state['episodes'], before)
        self.assertEqual(len(state['deliveries']), 2)
        self.assertIn('第 08 集', watchlist.last_delivery(state['deliveries'], 'r'))

    def queue(self, state, source, text):
        source = dict(source, _fallback=False, author='Primary')
        key = aw.enqueue_notification(state, source['_rid'], text, text)
        message = state['pending_notifications'][key]
        message['source'] = fw.freeze(source)
        message['delivery'] = outbox.resource_receipt(source, source['_rid'] + '|09|Primary')
        return key

    def deliver(self, state):
        with patch.object(aw, 'save_state'), patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.deliver_pending(state, {'push_min_interval_seconds': 0}, rules=[rule(), dict(rule(), id='r2')])
        return send.call_count

    def test_same_hash_different_message_times_is_delivered_only_once(self):
        state = {}
        self.queue(state, item(), 'first message time')
        self.queue(state, item(), 'second message time')
        self.assertEqual(self.deliver(state), 1)
        self.assertEqual(state['pending_notifications'], {})

    def test_hash_receipts_preserve_previous_versions_after_an_upgrade(self):
        state = {}
        self.queue(state, item(btih='a' * 40), 'first')
        self.assertEqual(self.deliver(state), 1)
        self.queue(state, dict(item(btih='b' * 40), _rev=2, _seen='1:2'), 'upgraded')
        self.assertEqual(self.deliver(state), 1)
        self.queue(state, item(btih='a' * 40), 'first again')
        self.assertEqual(self.deliver(state), 0)
        self.assertEqual(len(state['deliveries']['r|09|Primary']['btih_history']), 2)

    def test_distinct_subscription_rules_do_not_share_their_delivery_dedup(self):
        state = {}
        self.queue(state, item(), 'one rule')
        self.queue(state, dict(item(), _rid='r2'), 'another rule')
        self.assertEqual(self.deliver(state), 2)


class CycleIntegrationTests(unittest.TestCase):
    def test_unavailable_news_does_not_block_primary_resource_delivery(self):
        r = rule()
        primary = dict(item(), _fallback=False, author='Primary', title='[Primary] 学生会也有洞 - 09 [1080p]')
        cfg = {'settings': {'broadcast_news_enabled': True, 'push_min_interval_seconds': 0}, 'rules': [r]}
        client = FakeClient({r['broadcast_sources'][0]: OSError('offline')})
        state = {'initialized': True, 'episodes': {}}
        with patch.object(aw, 'collect', return_value=[primary]), patch.object(bn, 'Client', return_value=client), \
             patch.object(aw, 'save_state'), patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.run_cycle(cfg, state)
        send.assert_called_once()
        self.assertEqual(state['broadcast_news']['r']['status'], 'unavailable')

    def test_dry_run_neither_fetches_news_nor_changes_persisted_schedule_state(self):
        state = schedule_state()
        before = copy.deepcopy(state)
        cfg = {'settings': {'broadcast_news_enabled': True}, 'rules': [rule()]}
        with patch.object(aw, 'collect', return_value=[]), patch.object(bn, 'Client') as network, \
             patch.object(aw, 'save_state') as save:
            aw.run_cycle(cfg, state, dry_run=True)
        network.assert_not_called()
        save.assert_not_called()
        self.assertEqual(state, before)

    def test_even_an_rss_outage_cannot_send_a_queued_fallback_for_a_delayed_episode(self):
        state = schedule_state()
        state['initialized'] = True
        state['pending_notifications'] = {'old': {
            'rule_id': 'r', 'title': 'old', 'body': 'body', 'source': fw.freeze(item()),
            'delivery': outbox.resource_receipt(item(), 'r|09|Other')}}
        cfg = {'settings': {'push_min_interval_seconds': 0}, 'rules': [rule()]}
        with patch.object(aw, 'collect', return_value=aw.health.CollectionResult([], 0)), \
             patch.object(bn, 'now', return_value=AT), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.run_cycle(cfg, state)
        send.assert_not_called()
        self.assertIn('old', state['pending_notifications'])

    def test_failed_rss_does_not_allow_old_music_messages_to_retry(self):
        music = dict(item(''), title='[Nipponsei] 学生会也有洞 ED Single.zip', category='音樂')
        state = {'initialized': True, 'episodes': {}, 'pending_notifications': {'old': {
            'rule_id': 'r', 'title': 'old', 'body': 'body', 'source': fw.freeze(music),
            'delivery': outbox.resource_receipt(music, 'r|' + music['btih'] + '|Nipponsei')}}}
        cfg = {'settings': {'push_min_interval_seconds': 0}, 'rules': [rule()]}
        with patch.object(aw, 'collect', return_value=aw.health.CollectionResult([], 0)), \
             patch.object(aw, 'save_state'), patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.run_cycle(cfg, state)
        send.assert_not_called()
        self.assertEqual(state['pending_notifications'], {})

    def test_javascript_news_list_is_read_without_executing_page_scripts(self):
        origin = 'https://official.invalid/'
        feed = origin + 'news/newslist.json'
        detail = origin + 'news/details/20261125_01.html'
        client = FakeClient({
            origin: '<script src="/assets/js/news.module.js"></script>',
            feed: json.dumps([{'uniqueId': '20261125_01', 'title': '放送延期のお知らせ',
                               'date_y': '2026', 'date_m': '11', 'date_d': '25'}]),
            detail: '<p>第9話は12月5日24時30分より放送予定。</p>',
        })
        events, failed = bn.source_news(origin, ['生徒会にも穴はある'], client, AT)
        self.assertEqual(failed, 0)
        self.assertEqual(events[0]['episode'], '09')
        self.assertEqual(len(client.calls), 3)
