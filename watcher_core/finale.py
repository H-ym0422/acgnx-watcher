"""Cross-check TV episode lists and deduplicate season finale notices."""
from datetime import date, datetime, time, timedelta
import json
from urllib.parse import quote

from . import season_status, sequel
from .parsing import norm, extract_season
from .rules import display_name, normalized
from .release_identity import numbers


def listing(rule, client, at, *, anibt=False):
    from .broadcast_news import JST
    name = display_name(rule)
    season = sequel.rule_season(rule)

    def title_key(value):
        return normalized(norm(sequel.unseasoned(value)))

    titles = {title_key(value) for value in [name, *rule.get('broadcast_aliases', [])] if value}

    def matches_name(names):
        seasons = {extract_season(n) for n in names} - {None}
        return ((seasons or {1}) == {season}
                and any(title_key(n) in titles for n in names))

    def matches(subject):
        return (subject.get('platform') == 'TV' and subject.get('type') == 2
                and matches_name([subject.get(field) or '' for field in ('name_cn', 'name')]))

    root = 'https://api.bgm.tv/v0/'
    expected = None
    if anibt:
        result = json.loads(client.fetch('https://anibt.net/api/bgm/search?q=' + quote(name, safe='')))
        candidates = [s for s in result['data'] if matches_name([s.get('nameCn') or '', s.get('name') or ''])]
        if result.get('ok') is not True or len(candidates) != 1:
            return None
        sid = int(candidates[0]['bgmId'])
        expected = candidates[0].get('totalEpisodes')
    else:
        data = json.loads(client.fetch(root + 'search/subjects?limit=5',
                                       {'keyword': name, 'filter': {'type': [2]}}))
        candidates = [s for s in data['data'] if matches(s)]
        if len(candidates) != 1:
            return None
        sid = int(candidates[0]['id'])
    subject = json.loads(client.fetch(root + f'subjects/{sid}'))
    total = subject.get('eps') or subject.get('total_episodes')
    if not matches(subject) or not isinstance(total, int) or not 1 <= total <= 100:
        return None
    if expected not in (None, 0, total) or subject.get('total_episodes') not in (None, 0, total):
        return None
    result = json.loads(client.fetch(root + f'episodes?subject_id={sid}&type=0&limit=100'))
    rows = result['data']
    if (result['total'] != total or len(rows) != total or any(e['type'] != 0 for e in rows)
            or {e.get('ep') or e['sort'] for e in rows} != set(range(1, total + 1))):
        return None
    last = next(e for e in rows if (e.get('ep') or e['sort']) == total)
    day = date.fromisoformat(last['airdate'])
    if any(date.fromisoformat(e['airdate']) > day for e in rows):
        return None
    return {'final_episode': total, 'season': season, 'source': f'https://bgm.tv/subject/{sid}/ep',
            'published_on': day.isoformat(), 'kind': 'listing', 'verified_at': at.isoformat(),
            'completed_after': datetime.combine(day + timedelta(days=1), time(), JST).isoformat()}


def supplement(rule, entry, at, client, observed, *, use_anibt=False):
    from .broadcast_news import JST, event_time
    manual = rule.get('verified_finale')
    if manual and manual['title'] == display_name(rule):
        boundary = datetime.combine(date.fromisoformat(manual['confirmed_on']), time(), JST)
        if any(e['episode'] in ('*', f"{manual['episode']:02d}") and
               (not event_time(e) or event_time(e) >= boundary) for e in entry.get('events', [])):
            return
        if boundary <= at and not entry.get('completion'):
            entry['completion'] = dict(final_episode=manual['episode'], season=sequel.rule_season(rule),
                                       source=manual['source'], published_on=manual['confirmed_on'],
                                       kind='verified', verified_at=at.isoformat(), completed_after=boundary.isoformat())
        return
    if not observed or entry.get('completion'):
        return
    try:
        record = listing(dict(rule, broadcast_aliases=entry.get('aliases') or rule.get('broadcast_aliases', [])), client, at)
    except Exception as exc:
        entry['listing_error'] = type(exc).__name__
        record = None
    if not record and use_anibt:
        try:
            record = listing(dict(rule, broadcast_aliases=entry.get('aliases') or rule.get('broadcast_aliases', [])), client, at, anibt=True)
            if record:
                entry.pop('listing_error', None)
                entry['listing_lookup'] = 'anibt'
        except Exception as exc:
            entry['anibt_lookup_error'] = type(exc).__name__
    if not record:
        return
    final = record['final_episode']
    entry['expected_final'] = final
    entry['listing_day'] = record['published_on']
    announced = entry.get('announcement')
    if announced and announced['final_episode'] != final:
        return
    if final not in observed or max(observed) > final or at < datetime.fromisoformat(record['completed_after']):
        return
    for event in entry.get('events', []):
        if event['episode'] in ('*', f'{final:02d}'):
            resume = event_time(event)
            if not resume or resume.astimezone(JST).date() >= at.astimezone(JST).date():
                return
    entry['completion'] = record


def part_for(state, rule):
    from . import broadcast_news as news
    entry = state.get('broadcast_news', {}).get(rule['id'], {})
    if entry.get('signature') == news._signature(rule) and entry.get('cour_break'):
        return entry['cour_break']
    return rule.get('cour_break')


def part_text(part):
    year, month = part['resume_month'].split('-')
    return f'第一部分已结束，第二部分预计于{year}年{int(month)}月播出。原订阅将继续追更。'


def announced_final(state, rule):
    from . import broadcast_news as news
    entry = state.get('broadcast_news', {}).get(rule['id'], {})
    if entry.get('signature') != news._signature(rule):
        return None
    at = news.now()
    record = entry.get('announcement')
    expected = entry.get('expected_final')
    if record and expected and record['final_episode'] != expected:
        return None
    if entry.get('completion'):
        if not entry['completion'].get('completed_after'):
            return None
        if record and entry['completion']['final_episode'] != record['final_episode']:
            return None
        record = entry['completion']
    if not record and expected and entry.get('listing_day', '9999-12-31') <= at.astimezone(news.JST).date().isoformat():
        record = {'final_episode': expected}
    if not record and not expected and entry.get('combined_hint'):
        hint = entry['combined_hint']
        day = date.fromisoformat(hint['event_day'])
        if not 0 <= (at.astimezone(news.JST).date() - day).days <= 6:
            return None
        record = hint
    if not record:
        return None
    final = season_status.final_episode(state, rule['id'], rule, record)
    part = part_for(state, rule)
    if part and final <= part['episode']:
        return None
    if entry.get('observed_max', 0) > final:
        return None
    for event in entry.get('events', []):
        if event['episode'] in ('*', f'{final:02d}'):
            resume = news.event_time(event)
            if not resume or resume > at:
                return None
    return final


def identity(state, rule, early=False):
    if not rule or not rule.get('enabled', True):
        return None
    record = season_status.confirmed(state, rule['id'], rule)
    final = season_status.final_episode(state, rule['id'], rule, record) if record else None
    if not final and early:
        final = announced_final(state, rule)
    part = part_for(state, rule)
    if part and not final and state.get('broadcast_news', {}).get(rule['id'], {}).get('observed_max', 0) <= part['episode']:
        return f"cour|{normalized(norm(sequel.unseasoned(display_name(rule))))}|{sequel.rule_season(rule)}|{part['episode']}"
    if final:
        return f"{normalized(norm(sequel.unseasoned(display_name(rule))))}|{sequel.rule_season(rule)}|{final}"


def delivered(state, rule, final):
    return any(k.startswith(rule['id'] + '|') and final in (numbers(k.split('|')[1]) or ())
               for k in state.get('deliveries', {}))


def due(state, rule, late):
    key = identity(state, rule, early=not late)
    if key and key not in state.get('finale_notifications', {}):
        if delivered(state, rule, int(key.split('|')[-1])) == late:
            return key


def enqueue_late(state, rules, enqueue):
    for rule in rules:
        key = due(state, rule, True)
        if key:
            total = key.split('|')[-1]
            title = f'【最终话】{display_name(rule)} 第{total}集（全{total}集）'
            body = '本季已完结。最终话资源已推送，后续继续监听补档、修正版和特别篇。'
            if key.startswith('cour|'):
                title = f'【阶段完结】{display_name(rule)} 第{total}集'
                body = part_text(part_for(state, rule))
            mid = enqueue(state, rule['id'], title, body)
            state['pending_notifications'][mid]['finale_notice'] = key
