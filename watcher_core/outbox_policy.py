"""Revalidate queued messages against current user choices before every send."""
from .release_identity import is_animation, fallback_eligible, numbers, primary_covers, canonical_episode, effective_floor, covers
from .parsing import special_episode
from .fallback_wait import signature
from .release_identity import season_evidence
from .matching import match_rule, fallback_match
from .broadcast_news import blocked, notice_allowed
from . import season_status, group_policy


def deferred(message, state):
    delivery = message.get('delivery') or {}
    if not delivery.get('fallback'):
        return False
    rid, ep = delivery['state_key'].split('|')[:2]
    return covers(state.get('season_ambiguous', {}).get(rid, []), ep) or blocked(state, rid, ep)


def allowed(message, rule, state):
    if not rule or not rule.get('enabled', True):
        return False
    if message.get('broadcast_notice'):
        return notice_allowed(message, state)
    source = message.get('source')
    if source and (not is_animation(source) or ((message.get('delivery') or {}).get('fallback') and not fallback_eligible(source))):
        return False
    if source:
        if not season_status.matches_completed_season(state, rule, source):
            return False
        tracked = group_policy.tracking(state, rule)
        delivery = message.get('delivery') or {}
        if tracked and not tracked['approved'] and not delivery.get('fallback'):
            covered = numbers(source.get('episode'))
            first = numbers(tracked.get('first_fallback_episode')) or {1}
            if covered and max(covered) >= min(first):
                return False
        source = dict(source)
        source.setdefault('author', '')
        source['_season_evidence'] = season_evidence(source, rule, state.get('episode_maps', {}).get(rule['id'], {}))
        primary = match_rule(source, rule)
        if not primary and not (rule.get('fallback_any_group', True) and fallback_match(source, rule)):
            return False
    elif message.get('rule_signature') and message['rule_signature'] != signature(rule):
        # An aggregate legacy/backfill notification cannot safely be split here.
        return False
    delivery = message.get('delivery') or {}
    if delivery:
        parts = delivery['state_key'].split('|')
        extra = special_episode((source or {}).get('title', ''))
        ep = extra or canonical_episode({'episode': parts[1]}, rule, state.get('episode_maps', {}).get(rule['id'], {}))
        if extra and message['source'].get('episode') != extra:
            message['source']['episode'] = extra
            message['refresh_episode'] = True
        parts[1] = ep
        delivery['state_key'] = '|'.join(parts)
        covered = numbers(ep)
        if covered and max(covered) < effective_floor(rule, state.get('episode_maps', {}).get(rule['id'], {})):
            return False
        if delivery.get('fallback') and not fallback_eligible(dict(source or {}, episode=ep)):
            return False
        if delivery.get('fallback') and (not rule.get('fallback_any_group', True)
                                         or primary_covers(state, rule['id'], ep)):
            return False
    return True


def already_delivered(message, state):
    source = message.get('source') or {}
    btih = str(source.get('btih') or '').lower()
    if not btih:
        return False
    rid = message.get('rule_id', '')
    for key, delivery in state.get('deliveries', {}).items():
        parts = key.split('|', 2)
        if len(parts) < 2 or parts[0] != rid:
            continue
        previous = str(delivery.get('btih') or parts[1]).lower()
        if previous == btih or btih in delivery.get('btih_history', []):
            return True
    return False
