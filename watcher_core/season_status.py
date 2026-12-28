from datetime import date, datetime, timedelta, timezone, time
import re

from .parsing import norm, extract_season, special_episode
from .release_identity import numbers, canonical_episode, covers

NEWS_HINT = re.compile(r'最終話|最終回|最終集|最终[话集]|大结局|大結局|全[\s\d話话集の放送配信が]{0,20}(?:終了|已播毕|已完结)|全季完结|本季已完结|\bfinale\b|\bfinal\s+episode\b', re.I)
ENDED = re.compile(r'全(?:\s*\d+\s*)?[話话集].{0,12}(?:放送|配信).{0,8}終了|ご視聴.{0,12}ありがとうございました|本季.{0,5}已完结|全季.{0,5}已播毕|全\s*\d+\s*集.{0,5}(?:已播毕|已完结)', re.I)
BOOK_END = re.compile(r'(?:漫画|漫畫|コミック|小説|小说|小說)[^。]{0,20}(?:完結|完结|最終巻|最終話|最终话)')
GAP = re.compile(r'[\s()（）\[\]【】:：/・]*(?:となる)?[\s()（）\[\]【】:：/・]*')


def parse(body, url, aliases, at, season=None, announcements=None):
    from . import broadcast_news as news
    text = news.Page(body).text
    if (not NEWS_HINT.search(text) or BOOK_END.search(text) or special_episode(text)
            or re.search(r'特別編|特别篇|總集篇|総集編', text)
            or not any(norm(a) in norm(text) for a in aliases if a)):
        return None
    got_season = extract_season(text)
    if (season and got_season != season) or (not season and got_season not in (None, 1)):
        return None
    if re.search(r'尚未完结|尚未完結|未完结|未完結|まだ.{0,8}完結していません', text):
        return None
    candidates = []
    for marker in NEWS_HINT.finditer(text):
        for episode in news.EPISODE.finditer(text):
            if episode.end() <= marker.start() and marker.start() - episode.end() <= 18:
                gap = text[episode.end():marker.start()]
            elif marker.end() <= episode.start() and episode.start() - marker.end() <= 18:
                gap = text[marker.end():episode.start()]
            else:
                continue
            if GAP.fullmatch(gap):
                candidates.append((news.episode_number(episode[1] or episode[2]), min(episode.start(), marker.start()),
                                   max(episode.end(), marker.end())))
    if not candidates and ENDED.search(text):
        total = re.search(r'全\s*(\d{1,4})\s*[話话集]', text)
        if total:
            candidates.append((int(total[1]), total.start(), total.end()))
    if len({c[0] for c in candidates}) != 1:
        return None
    final, begin, end = candidates[0]
    if not 1 <= final <= 9999:
        return None
    if (announcements is not None and not news.PAUSE.search(text)
            and not re.search(r'最終(?:回|話)ではない|最終(?:回|話)直前|并非最终|不是最终|再放送', text)):
        announcements.append(dict(final_episode=final, source=url, verified_at=at.isoformat()))
    published = news.FULL_DATE.search(text)
    try:
        published_on = date(*map(int, published.groups())) if published else at.astimezone(news.JST).date()
    except ValueError:
        return None
    segment = text[max(0, begin - 75):end + 220]
    timings = []
    if published or re.search(r'20\d{2}\s*年', segment):
        for day in news.MONTH_DAY.finditer(segment):
            timing = news.resume_fields(segment[day.start():], published_on, at, history_days=36500)
            if timing:
                timings.append(timing)
    if news.PAUSE.search(segment) and re.search(r'再開.{0,6}未定|振替.{0,6}未定|放送日.{0,6}未定|复播.{0,6}未定|另行通知', segment):
        completed_after = None
    elif timings:
        timing = max(timings, key=lambda value: value['resume_at'])
        air = datetime.fromisoformat(timing['resume_at'])
        completed_after = (datetime.combine(air.astimezone(news.JST).date() + timedelta(days=1), time(), news.JST)
                           if timing['time_known'] else air)
    elif ENDED.search(segment) and not news.PAUSE.search(segment):
        completed_after = at
    else:
        return None
    return {'final_episode': final, 'completed_after': completed_after.astimezone(timezone.utc).isoformat() if completed_after else None,
            'published_on': published_on.isoformat(), 'source': url, 'season': got_season,
            'verified_at': at.isoformat()}


def merge(previous, found):
    records = ([previous] if previous else []) + found
    return max(records, key=lambda entry: (entry['published_on'], entry['completed_after'] is None,
                                           entry['completed_after'] or '', entry['final_episode'], entry.get('verified_at', '')), default=None)


def delayed(record, events, at):
    if not record:
        return None
    from . import broadcast_news as news
    for event in events:
        if (event['episode'] != f"{record['final_episode']:02d}" or event['published_on'] < record['published_on']
                or not news.verified(event, at)):
            continue
        resume = news.event_time(event)
        end = (datetime.combine(resume.astimezone(news.JST).date() + timedelta(days=1), time(), news.JST)
               if resume and event.get('time_known') else resume)
        if event['published_on'] == record['published_on'] and end and record.get('completed_after') and end <= datetime.fromisoformat(record['completed_after']):
            continue
        record = dict(record, completed_after=end.astimezone(timezone.utc).isoformat() if end else None,
                      published_on=event['published_on'], source=event['source'], verified_at=event['verified_at'])
    return record


def confirmed(state, rid, rule=None, at=None):
    from . import broadcast_news as news
    at = at or news.now()
    entry = state.get('broadcast_news', {}).get(rid, {})
    if rule and entry.get('signature') != news._signature(rule):
        return None
    record = entry.get('completion')
    if not record or not record.get('completed_after') or at < datetime.fromisoformat(record['completed_after']):
        return None
    if datetime.fromisoformat(record['verified_at']) < datetime.fromisoformat(record['completed_after']):
        return None
    part = (rule or {}).get('cour_break') or entry.get('cour_break')
    if part and final_episode(state, rid, rule or {}, record) <= part['episode']:
        return None
    return record


def final_episode(state, rid, rule, record):
    number = canonical_episode({'episode': f"{record['final_episode']:02d}"}, rule, state.get('episode_maps', {}).get(rid, {}))
    return int(number) if number.isdigit() else record['final_episode']


def aired(state, rid, episode, at=None):
    record = confirmed(state, rid, at=at)
    covered = numbers(episode)
    if not record or not covered:
        return False
    mapping = state.get('episode_maps', {}).get(rid, {})
    final = mapping.get(f"{record['final_episode']:02d}", str(record['final_episode']))
    return str(final).isdigit() and max(covered) <= int(final)


def backfill(state, rule, item, at=None):
    record = confirmed(state, rule['id'], rule, at)
    if not record:
        return None
    season = extract_season(item.get('title', ''))
    if season and season != (rule.get('season') or record.get('season') or 1):
        return None
    ep = item.get('episode') or ''
    covered = numbers(ep)
    maximum = final_episode(state, rule['id'], rule, record)
    if ((covered and min(covered) >= 1 and max(covered) <= maximum) or ep == '合集'
            or special_episode(item.get('title', '')) or re.fullmatch(r'(?:OVA|OAD|特别篇|总集篇)(?:\d{2,3}(?:-\d{2,3})?)?', ep)):
        return maximum
    return None


def matches_completed_season(state, rule, item):
    record = confirmed(state, rule['id'], rule)
    explicit = extract_season(item.get('title', ''))
    if explicit and 'profile' in state.get('broadcast_news', {}).get(rule['id'], {}):
        from .sequel import rule_season
        return explicit == rule_season(rule)
    return not (record and explicit and explicit != (rule.get('season') or record.get('season') or 1))


def decorate(state, item, rule, at=None):
    result = dict(item)
    result.pop('_completed_backfill', None)
    result.pop('_sequel_special_news', None)
    final = backfill(state, rule, item, at)
    if final:
        result['_completed_backfill'] = final
        from . import sequel
        ep = item.get('episode') or ''
        stamp = item.get('pub_dt')
        completion = confirmed(state, rule['id'], rule, at)
        aired_after = datetime.fromisoformat(completion['completed_after'])
        if (ep.startswith(('OVA', 'OAD')) and stamp and stamp >= aired_after and item.get('_rev', 1) <= 1
                and sequel.current(state, rule)):
            sent = [key.split('|', 2)[1] for key in state.get('deliveries', {}) if key.startswith(rule['id'] + '|')]
            if not covers(sent, ep):
                result['_sequel_special_news'] = True
                result.pop('_completed_backfill', None)
    return result


def note(state, rule, at=None):
    record = confirmed(state, rule['id'], rule, at)
    if not record:
        return ''
    final = final_episode(state, rule['id'], rule, record)
    label = '完结依据' if record.get('kind') else '官方完结公告'
    return f"[{label}]({record['source']})，最终第{final:02d}集；继续监听补档、修正版及OVA/OAD"
