import copy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

import acgnx_watch as aw
from watcher_core import broadcast_news as bn, outbox_policy
from test_broadcast_news import AT, SOURCE, FakeClient, rule


def announcement(resume='12月25日', start='12月11日'):
    return f'''<article>生徒会にも穴はある 2026.12.05
    {start}の放送は特別番組をお届けします。
    第9話は{resume}より放送予定です。</article>'''


class WeeklyBroadcastTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {'settings': {'broadcast_news_enabled': True, 'push_min_interval_seconds': 0}, 'rules': [rule()]}
        self.state = {'broadcast_news': {'r': {'status': 'ok', 'signature': bn._signature(rule()), 'news_version': 4,
            'next_check': (AT + timedelta(hours=6)).isoformat(),
            'events': bn.parse_notice(announcement(), SOURCE, ['生徒会にも穴はある'], AT)}}}

    def event(self):
        return self.state['broadcast_news']['r']['events'][0]

    def queue(self, at, fresh=True):
        if fresh:
            self.event()['verified_at'] = at.isoformat()
        bn.enqueue_notices(self.cfg, self.state, aw.enqueue_notification, at)

    def send(self, at, ok=True):
        with patch.object(bn, 'now', return_value=at), patch.object(aw, 'save_state'), \
             patch.object(aw.health, 'now', return_value=at.isoformat()), \
             patch.object(aw, 'send_notification', return_value=(ok, '')) as send:
            aw.deliver_pending(self.state, self.cfg['settings'], rules=[rule()])
        return send.call_count

    def deliver(self, at):
        self.queue(at)
        return self.send(at)

    def test_one_week_pause_not_early_announcement_window_controls_frequency(self):
        self.state['broadcast_news']['r']['events'] = bn.parse_notice(announcement('12月18日'), SOURCE, ['生徒会にも穴はある'], AT)
        self.assertEqual(self.event()['pause_date_jst'], '2026-12-11')
        self.assertEqual(self.deliver(AT), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 0)
        self.assertEqual(self.deliver(AT + timedelta(days=12)), 0)

    def test_long_pause_sends_at_most_once_each_seven_days_until_resume(self):
        self.assertEqual(self.event()['pause_date_jst'], '2026-12-11')
        self.assertEqual(self.deliver(AT), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=7, seconds=-1)), 0)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=14)), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=21)), 0)

    def test_eight_day_pause_qualifies_for_weekly_reminder(self):
        self.event().update(pause_date_jst='2026-12-11', resume_date_jst='2026-12-19', resume_at='2026-12-19T15:00:00+00:00')
        self.assertEqual(self.deliver(AT), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 1)

    def test_missed_weeks_never_cause_a_burst_of_catchup_notifications(self):
        self.assertEqual(self.deliver(AT), 1)
        late = AT + timedelta(days=15)
        self.assertEqual(self.deliver(late), 1)
        self.assertEqual(self.deliver(late), 0)
        self.assertEqual(self.deliver(late + timedelta(days=1)), 0)

    def test_failed_weekly_send_does_not_advance_last_success(self):
        self.deliver(AT)
        retry = AT + timedelta(days=7)
        self.queue(retry)
        self.assertEqual(self.send(retry, False), 1)
        self.assertEqual(self.state['broadcast_reminders']['r|09']['last_sent'], AT.isoformat())
        self.queue(retry + timedelta(minutes=5))
        self.assertEqual(self.send(retry + timedelta(minutes=5)), 1)
        self.assertFalse(self.state['pending_notifications'])
        self.assertEqual(self.state['broadcast_reminders']['r|09']['last_sent'], (retry + timedelta(minutes=5)).isoformat())

    def test_legacy_success_is_respected_without_immediate_repeat_on_upgrade(self):
        ident = bn.event_id('r', self.event())
        self.state['broadcast_notifications'] = {ident: AT.isoformat()}
        self.assertEqual(self.deliver(AT + timedelta(days=1)), 0)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 1)
        self.assertEqual(self.state['broadcast_reminders']['r|09']['first_sent'], AT.isoformat())

    def test_changed_resume_date_keeps_the_weekly_limit(self):
        self.deliver(AT)
        self.event().update(resume_at='2026-12-30T15:00:00+00:00', resume_date_jst='2026-12-30')
        self.assertEqual(self.deliver(AT + timedelta(days=1)), 0)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 1)

    def test_legacy_receipt_is_migrated_before_a_changed_announcement_is_loaded(self):
        self.state['broadcast_notifications'] = {bn.event_id('r', self.event()): AT.isoformat()}
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">特番のお知らせ</a>', SOURCE: announcement('12月30日')})
        at = AT + timedelta(days=1)
        bn.refresh(self.cfg, self.state, at, client)
        self.assertEqual(self.event()['resume_date_jst'], '2026-12-30')
        self.assertEqual(self.state['broadcast_reminders']['r|09']['last_sent'], AT.isoformat())
        self.queue(at, fresh=False)
        self.assertEqual(self.send(at), 0)

    def test_shortened_pause_and_resumption_cancel_unsent_weekly_notice(self):
        self.deliver(AT)
        at = AT + timedelta(days=7)
        self.queue(at)
        self.event().update(resume_at='2026-12-12T01:00:00+00:00', resume_date_jst='2026-12-12', time_known=True)
        self.assertEqual(self.send(at), 0)
        self.assertFalse(self.state['pending_notifications'])

    def test_date_only_resume_stops_reminders_at_start_of_announced_date(self):
        self.deliver(AT)
        start = datetime(2026, 12, 25, tzinfo=bn.JST)
        self.assertEqual(self.deliver(start), 0)
        self.assertLess(start, bn.event_time(self.event()))

    def test_unknown_resume_does_not_notify_but_still_protects_fallback(self):
        self.event().update(resume_at=None)
        self.assertEqual(self.deliver(AT), 0)
        self.assertTrue(bn.blocked(self.state, 'r', '09', AT))

    def test_missing_pause_start_allows_one_verified_notice_without_guessing_length(self):
        self.event()['pause_date_jst'] = None
        self.assertEqual(self.deliver(AT), 1)
        self.assertEqual(self.deliver(AT + timedelta(days=7)), 0)

    def test_old_unavailable_or_partial_news_cannot_send_a_notice(self):
        for status in ['unavailable', 'partial']:
            self.state['broadcast_news']['r']['status'] = status
            self.assertEqual(self.deliver(AT), 0)
        self.state['broadcast_news']['r']['status'] = 'ok'
        self.queue(AT + timedelta(minutes=6), fresh=False)
        self.assertEqual(self.send(AT + timedelta(minutes=6)), 0)

    def test_queued_retry_is_rechecked_and_stale_data_cannot_be_sent(self):
        self.queue(AT)
        self.assertEqual(self.send(AT + timedelta(minutes=6)), 0)
        self.assertFalse(self.state['pending_notifications'])

    def test_retry_without_explicit_rule_list_still_checks_freshness_and_resume(self):
        self.queue(AT)
        later = AT + timedelta(minutes=6)
        with patch.object(bn, 'now', return_value=later), patch.object(aw, 'save_state'), \
             patch.object(aw, 'send_notification', return_value=(True, '')) as send:
            aw.deliver_pending(self.state, self.cfg['settings'])
        send.assert_not_called()
        self.assertFalse(self.state['pending_notifications'])

    def test_weekly_due_forces_fresh_official_check_before_six_hour_cache_expires(self):
        self.deliver(AT)
        due = AT + timedelta(days=7)
        self.event()['verified_at'] = (due - timedelta(hours=1)).isoformat()
        self.state['broadcast_news']['r']['next_check'] = (due + timedelta(hours=5)).isoformat()
        client = FakeClient({rule()['broadcast_sources'][0]: '<a href="?article_id=9">特番のお知らせ</a>', SOURCE: announcement()})
        bn.refresh(self.cfg, self.state, due, client)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(self.event()['verified_at'], due.isoformat())
        self.queue(due, fresh=False)
        self.assertEqual(self.send(due), 1)

    def test_failed_fresh_check_keeps_wait_protection_without_sending_or_looping(self):
        self.deliver(AT)
        due = AT + timedelta(days=7)
        client = FakeClient({rule()['broadcast_sources'][0]: OSError('offline')})
        bn.refresh(self.cfg, self.state, due, client)
        self.queue(due, fresh=False)
        self.assertEqual(self.send(due), 0)
        before = len(client.calls)
        bn.refresh(self.cfg, self.state, due + timedelta(minutes=5), client)
        self.assertEqual(len(client.calls), before)
        self.assertTrue(bn.blocked(self.state, 'r', '09', due))

    def test_successful_index_fetch_without_reconfirming_article_does_not_verify_retained_event(self):
        due = AT + timedelta(hours=7)
        client = FakeClient({rule()['broadcast_sources'][0]: '<p>其他普通新闻</p>'})
        bn.refresh(self.cfg, self.state, due, client)
        self.assertEqual(self.state['broadcast_news']['r']['status'], 'ok')
        self.assertEqual(self.event()['verified_at'], AT.isoformat())
        self.queue(due, fresh=False)
        self.assertEqual(self.send(due), 0)
        before = len(client.calls)
        bn.refresh(self.cfg, self.state, due + timedelta(minutes=5), client)
        self.assertEqual(len(client.calls), before)

    def test_two_pending_copies_of_one_weekly_notice_are_delivered_once(self):
        self.deliver(AT)
        due = AT + timedelta(days=7)
        self.queue(due)
        message = copy.deepcopy(next(iter(self.state['pending_notifications'].values())))
        message['body'] += '\ncopy'
        self.state['pending_notifications']['copy'] = message
        self.assertEqual(self.send(due), 1)
        self.assertFalse(self.state['pending_notifications'])
