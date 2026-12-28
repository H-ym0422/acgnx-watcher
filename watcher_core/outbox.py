"""Persist and deliver notifications using current rules and a shared budget."""
from __future__ import annotations

from .parsing import actual_group
from . import coverage, finale
from .broadcast_news import record_notice_sent, notice_allowed
from . import season_status, sequel, group_policy, broadcast_news


def resource_receipt(item, state_key):
    return {'state_key': state_key, 'medium': coverage.medium(item),
            'version': f"{item['_tier']}:{item['_rev']}" if '_tier' in item and '_rev' in item else None, 'group': actual_group(item), 'fallback': bool(item.get('_fallback')),
            'episode_known': bool(item.get('episode')), 'variant': item.get('_variant') or '', 'btih': str(item.get('btih') or '').lower()}


def enqueue_notification(state: dict, rule_id: str, title: str, body: str, *, api) -> str:
    """Persist only message content, never credentials, until delivery succeeds."""
    key = api.hashlib.sha256((rule_id + '\x00' + title + '\x00' + body).encode()).hexdigest()
    state.setdefault('pending_notifications', {}).setdefault(key, {'rule_id': rule_id, 'title': title, 'body': body})
    return key


def deliver_pending(state: dict, settings: dict, only: str | None=None, rules: list[dict] | None=None, budget=None, *, api) -> int:
    pending = state.setdefault('pending_notifications', {})
    active = None if rules is None else {r['id']: r for r in rules}
    budget = budget or api.SendBudget()
    channel = settings.get('push_channel', 'auto')
    channels = api.available_channels(settings) if channel == 'auto' else [channel]
    request_seconds = sum(30 if ch == 'feishu_app' else 15 for ch in channels)
    required_seconds = 95 + max(15, request_seconds)
    sent = attempts = 0
    for (key, message) in list(pending.items()):
        if only is not None and key != only:
            continue
        if message.get('broadcast_notice') and not notice_allowed(message, state):
            del pending[key]
            api.save_state(state)
            continue
        if message.get('sequel_notice') and not sequel.notice_allowed(message, state, active.get(message['rule_id']) if active else None, rules or []):
            del pending[key]
            api.save_state(state)
            continue
        if message.get('group_return_notice') and not group_policy.return_allowed(message, state, active.get(message['rule_id']) if active else None):
            del pending[key]
            api.save_state(state)
            continue
        if api.outbox_policy.already_delivered(message, state):
            del pending[key]
            api.save_state(state)
            continue
        if active is not None and message['rule_id'] != '__health__' and (not api.outbox_policy.allowed(message, active.get(message['rule_id']), state)):
            del pending[key]
            api.save_state(state)
            continue
        if api.outbox_policy.deferred(message, state):
            api.log.info('资源季度或播出日程待确认，暂缓该集兜底重试')
            continue
        rule = active.get(message['rule_id']) if active else None
        marker = message.get('finale_notice')
        if marker and marker != finale.due(state, rule, True):
            del pending[key]
            api.save_state(state)
            continue
        if rule and group_policy.premature(state, rule, message, broadcast_news.now()):
            continue
        if rule and message.get('source'):
            item = season_status.decorate(state, api.fallback_wait.thaw(message['source'], rule), rule)
            if message.get('delivery') and '_tier' in item and '_rev' in item:
                prior, bluray, added = coverage.compare(state, rule, item, message['delivery']['state_key'], sent_only=True)
                if prior and not bluray and item['_tier'] >= prior[0] and item['_rev'] <= prior[1]:
                    del pending[key]
                    api.save_state(state)
                    continue
                if added:
                    item['_new_episodes'] = added
            was_backfill = message['title'].startswith('【资源补档】') and '本季已完结' in message['body']
            abandonment_changed = bool(item.get('_group_abandonment')) and not group_policy.abandonment(state, rule, broadcast_news.now())
            if abandonment_changed:
                item.pop('_group_abandonment', None)
                message['source'].pop('_group_abandonment', None)
            final = item.get('_completed_backfill') or finale.announced_final(state, rule)
            part = finale.part_for(state, rule)
            if part and not final:
                final = part['episode']
            if (final and str(item.get('episode')).isdigit() and int(item['episode']) == final
                    and not item.get('_fallback') and not message.get('resource_update') and item.get('_rev', 1) <= 1):
                marker = finale.due(state, rule, False)
                if marker and marker.startswith('cour|'):
                    item['_cour_text'] = finale.part_text(part)
                elif marker:
                    item['_finale'] = final
                    item['_season_finished'] = bool(item.pop('_completed_backfill', None))
            if message.pop('refresh_episode', False) or marker or message['title'].startswith(('【最终话】', '【阶段完结】')) or item.get('_new_episodes') or bool(item.get('_completed_backfill')) != was_backfill or abandonment_changed:
                update = message.get('resource_update')
                if update is None:
                    update = '·'.join(label for label in ('修正版', '更优字幕') if label in message['title'][:40])
                message['title'], message['body'] = api.build_push_content(item, rule, settings.get('title_prefix') or '【新番速递】', update)
        if not budget.reserve(max(0, int(settings.get('push_min_interval_seconds', 13))), required_seconds):
            api.log.info('本轮发送预算已用完，剩余队列下轮继续')
            break
        attempts += 1
        api.save_state(state)
        budget.mark_attempt()
        try:
            resource = marker or message.get('delivery') or message.get('summary_delivery') or message.get('source')
            route = dict(settings, feishu_only=True) if resource and settings.get('resources_feishu_only') else settings
            (ok, _) = api.send_notification(message['title'], message['body'], route)
        except Exception:
            api.log.exception('Queued notification failed; retained for next cycle')
            ok = False
        if ok:
            if marker:
                state.setdefault('finale_notifications', {})[marker] = api.health.now()
            if message.get('sequel_notice'):
                state.setdefault('sequel_notifications', {})[message['sequel_notice']] = api.health.now()
            if message.get('group_return_notice'):
                state['sequel_group_state'][message['rule_id']]['notified'] = True
            if message.get('broadcast_notice'):
                record_notice_sent(state, message, api.health.now())
            delivery = message.get('delivery') or message.get('summary_delivery')
            if delivery:
                if 'variant' not in delivery and message.get('source'):
                    delivery = resource_receipt(message['source'], delivery['state_key'])
                sent_at = api.health.now()
                receipts = state.setdefault('deliveries', {})
                previous = receipts.get(delivery['state_key'], {})
                hashes = set(previous.get('btih_history', []))
                hashes.update(value for value in [previous.get('btih'), delivery.get('btih')] if value)
                receipts[delivery['state_key']] = {
                    **{k: v for k, v in delivery.items() if k != 'state_key'}, 'time': sent_at,
                    'medium': 'bd' if previous.get('medium') == 'bd' else delivery.get('medium'),
                    'btih_history': sorted(hashes)}
                state.setdefault('health', {})['last_delivery'] = sent_at
                if rule and delivery.get('fallback') and message.get('source'):
                    group_policy.fallback_sent(state, rule, message['source']['btih'], delivery['state_key'].split('|', 2)[1])
            del pending[key]
            sent += 1
            api.save_state(state)
        else:
            api.log.warning('Queued notification retained for retry')
    return sent
