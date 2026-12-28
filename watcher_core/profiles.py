"""Season-scoped metadata, separate from resource delivery receipts."""
from datetime import date, datetime, timedelta, time
import json
import re
from urllib.parse import quote

from . import sequel
from .parsing import norm, extract_season, special_episode, RE_THEME
from .rules import display_name, normalized

BGM = 'https://api.bgm.tv/v0/'
ANILIST = 'https://graphql.anilist.co'
FIELDS = 'id title { native romaji english } format episodes status startDate { year month day } endDate { year month day }'


class Unverified(ValueError):
    pass


def count(value):
    return value if type(value) is int and 1 <= value <= 9999 else None


def same(rule, names):
    keys = [display_name(rule), *rule.get('broadcast_aliases', [])]
    clean = lambda s: normalized(norm(sequel.unseasoned(s)))
    names = [n for n in names if n]
    seasons = {extract_season(n) for n in names} - {None}
    return (seasons or {1}) == {sequel.rule_season(rule)} and bool(
        {clean(n) for n in names} & {clean(n) for n in keys if n} - {''})


def unique(rows):
    if len(rows) != 1:
        raise Unverified('ambiguous' if rows else 'no_match')
    return rows[0]


def anibt(rule, client):
    data = json.loads(client.fetch('https://anibt.net/api/bgm/search?q=' + quote(display_name(rule), safe='')))
    if data.get('ok') is not True:
        raise Unverified('invalid_response')
    row = unique([r for r in data['data'] if same(rule, [r.get('nameCn'), r.get('name')])])
    return dict(id=int(row['bgmId']), total=count(row.get('totalEpisodes')), title=row.get('name'))


def anilist(rule, client, sid):
    if sid:
        payload = dict(query='query($id:Int!){ Media(id:$id,type:ANIME){ '+FIELDS+' } }', variables=dict(id=sid))
    else:
        query = 'query($q:String!){ Page(perPage:10){ media(search:$q,type:ANIME,format:TV){ '+FIELDS+' } } }'
        terms = rule.get('broadcast_aliases') or []
        term = next((s for s in terms if re.search('[ぁ-ヿ]', s) and
                     (extract_season(s) or 1) == sequel.rule_season(rule)), display_name(rule))
        payload = dict(query=query, variables=dict(q=term))
    result = json.loads(client.fetch(ANILIST, payload))
    if result.get('errors'):
        raise Unverified('graphql_error')
    data = result['data']
    rows = [data['Media']] if sid else data['Page']['media']
    row = unique([r for r in rows if r and r.get('format') == 'TV' and same(rule, r['title'].values())])
    def stamp(d):
        try:
            return date(d['year'], d['month'], d['day']).isoformat()
        except (KeyError, TypeError, ValueError):
            return None
    return dict(id=int(row['id']), title=row['title'].get('native'), total=count(row.get('episodes')),
                status=row.get('status'), start=stamp(row.get('startDate')), end=stamp(row.get('endDate')))


def bangumi(rule, client, sid):
    def matches(row):
        return (row.get('type') == 2 and row.get('platform') == 'TV'
                and same(rule, [row.get('name'), row.get('name_cn')]))
    if not sid:
        data = json.loads(client.fetch(BGM+'search/subjects?limit=5',
                                       {'keyword': display_name(rule), 'filter': {'type': [2]}}))
        sid = int(unique([r for r in data['data'] if matches(r)])['id'])
    row = json.loads(client.fetch(BGM+f'subjects/{sid}'))
    if not matches(row):
        raise Unverified('identity_mismatch')
    eps = count(row.get('eps'))
    chapters = count(row.get('total_episodes'))
    info = dict(id=sid, total=eps, title=row.get('name'), start=row.get('date'),
                counts={k: row.get(k) for k in ('eps', 'total_episodes')})
    result = None
    try:
        result = json.loads(client.fetch(BGM+f'episodes?subject_id={sid}&type=0&limit=100'))
        rows = result['data']
        total = count(result['total'])
        info['directory_total'] = total
        if total and total > 100:
            return dict(info, reason='directory_limit')
        if not total or len(rows) != total or any(e['type'] != 0 for e in rows):
            return dict(info, reason='incomplete_directory')
        indices = [e.get('ep') or e['sort'] for e in rows]
        if set(indices) != set(range(1, total + 1)):
            return dict(info, reason='incomplete_directory')
        if any(special_episode(e.get(k) or '') or RE_THEME.fullmatch(e.get(k) or '') for e in rows for k in ('name', 'name_cn')):
            return dict(info, reason='mixed_directory')
        dates = [date.fromisoformat(e['airdate']) for e in rows]
        if dates[indices.index(total)] != max(dates):
            return dict(info, reason='date_order')
        if eps != total:
            if eps and chapters != total:
                return dict(info, total=None, reason='conflicting_totals')
            info['reason'] = 'directory_resolved' if eps else 'directory_only'
        elif chapters and chapters != total:
            info['reason'] = 'directory_resolved'
        return dict(info, total=total, end=max(dates).isoformat())
    except Exception as exc:
        if result is not None:
            return dict(info, reason='incomplete_directory')
        return dict(info, reason='directory_'+type(exc).__name__)


def record(total, day, url, rule, at):
    from .broadcast_news import JST
    boundary = datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(), JST)
    return dict(final_episode=total, season=sequel.rule_season(rule), source=url, published_on=day,
                kind='listing', verified_at=at.isoformat(), completed_after=boundary.isoformat())


def check(rule, entry, client, at, use_anibt):
    from .broadcast_news import JST
    profile = entry['profile']
    current = {}
    log = entry['checks'] = {}
    ids = rule.get('subject_ids', {})
    def lookup(name, fetch):
        try:
            data = fetch()
            current[name] = data
            log[name] = data.get('reason') or ('ok' if data.get('total') else 'missing_total')
            if data.get('total'):
                data['last_good_total'] = data['total']
            elif name in profile:
                data['last_good_total'] = profile[name].get('last_good_total', profile[name].get('total'))
            profile[name] = dict(data, checked_at=at.isoformat())
        except Exception as exc:
            log[name] = str(exc) if isinstance(exc, Unverified) else type(exc).__name__
    if use_anibt:
        lookup('anibt', lambda: anibt(rule, client))
    sid = ids.get('bangumi') or profile.get('bangumi', {}).get('id')
    lookup('bangumi', lambda: bangumi(rule, client, sid))
    backup = current.get('anibt', {}).get('id')
    if 'bangumi' not in current and backup and backup != sid:
        log['primary_lookup'] = log['bangumi']
        lookup('bangumi', lambda: bangumi(rule, client, backup))
        if 'bangumi' in current:
            entry['listing_lookup'] = 'anibt'
    lookup('anilist', lambda: anilist(rule, client, ids.get('anilist') or profile.get('anilist', {}).get('id')))
    b, a = current.get('bangumi', {}), current.get('anilist', {})
    totals = {v['total'] for v in (b, a) if v.get('total')}
    aux = current.get('anibt', {}).get('total')
    if aux and not (b.get('end') and aux == b['counts']['total_episodes'] and aux != b['total']):
        totals.add(aux)
    announced = entry.get('announcement')
    if announced and totals and announced['final_episode'] not in totals:
        entry['decision'] = 'conflict'
        return None
    if len(totals) > 1 or (backup and b and b['id'] != backup) or b.get('reason') == 'conflicting_totals':
        entry['decision'] = 'conflict'
        return None
    if not totals:
        entry['decision'] = 'no_current_total'
        return None
    total = totals.pop()
    if entry.get('observed_max', 0) > total:
        entry['decision'] = 'higher_episode_seen'
        return None
    profile.update(total=total, last_success=at.isoformat())
    if b.get('reason') in ('mixed_directory', 'incomplete_directory', 'date_order', 'directory_limit') or (
            b.get('reason') in ('directory_resolved', 'directory_only')
            and b['counts']['eps'] != total and a.get('total') != total):
        entry['decision'] = 'estimate_only'
        return None
    day = b.get('end')
    if day and b.get('total') == total:
        url = f"https://bgm.tv/subject/{b['id']}/ep"
    elif (b.get('total') == a.get('total') == total and a.get('end')
          and a.get('status') == 'FINISHED'):
        day, url = a['end'], f"https://anilist.co/anime/{a['id']}/"
    else:
        entry['decision'] = 'estimate_only'
        return None
    if a.get('end') and a['end'] > at.astimezone(JST).date().isoformat() >= day:
        entry['decision'] = 'conflict'
        return None
    entry['decision'] = 'awaiting_airdate' if day > at.astimezone(JST).date().isoformat() else 'directory_verified'
    return record(total, day, url, rule, at)


def schedule(entry, at, hours):
    target = entry.get('expected_final') or entry.get('profile', {}).get('total')
    part = entry.get('cour_break')
    if part and target and target <= part['episode']:
        target = None
        entry['decision'] = 'cour_break'
    if entry.get('completion') and entry['completion'].get('completed_after'):
        boundary = datetime.fromisoformat(entry['completion']['completed_after'])
        if boundary <= at and datetime.fromisoformat(entry['completion']['verified_at']) >= boundary:
            entry['decision'] = 'completed'
            entry['next_check'] = (at + timedelta(hours=24)).isoformat()
            return
    remaining = target - entry['observed_max'] if target else 99
    interval = min(hours, 1 if remaining <= 1 else 3 if remaining == 2 else 6)
    entry['next_check'] = min(entry['next_check'], (at + timedelta(hours=interval)).isoformat())
