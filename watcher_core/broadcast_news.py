"""Read dated broadcast changes from official news and delay only affected episodes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as clock, timedelta, timezone
from html.parser import HTMLParser
import hashlib
import ipaddress
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request

from .parsing import norm, extract_season, special_episode
from .release_identity import numbers, is_animation
from .rules import base_name, normalized, display_name
from . import season_status, sequel, finale_evidence

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
CHANGE = re.compile(r'放送休止|放送延期|放送.{0,12}(?:変更|延期)|特別番組|特番|特別編|振替|休止|延期|停播|顺延|順延|延後|延后|お休み', re.I)
EPISODE = re.compile(r'第\s*([0-9一二三四五六七八九十百零〇]+)\s*[話话集]|\bepisode\s+(\d+)\b', re.I)
MONTH_DAY = re.compile(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日')
FULL_DATE = re.compile(r'\b(20\d{2})[./-](\d{1,2})[./-](\d{1,2})\b')
BROADCAST = re.compile(r'放送|配信|播出|播映|复播|復播', re.I)
PAUSE = re.compile(r'放送.{0,40}(?:休止|延期|中止|見合)|(?:休止|延期|中止).{0,40}放送|停播|暂停播出|暫停播出|播出.{0,8}(?:延期|推迟)|放送休止', re.I)


def reason_of(text):
    reasons = [
        (r'制作.{0,12}(?:都合|遅延|遅れ|事情|原因|进度|進度)', '制作安排或进度调整'),
        (r'品質|クオリティ|质量|品質向上', '制作质量调整'),
        (r'特別番組|特番|特别节目|特別節目|オーディオコメンタリー', '当周改播特别节目'),
        (r'地震|台風|災害|灾害', '灾害影响'),
        (r'スポーツ|体育赛事|體育賽事|スポーツ中継', '体育赛事转播安排'),
        (r'編成.{0,8}(?:都合|変更)|节目编排|節目編排', '节目编排调整'),
        (r'体調不良|健康上|身体原因|身體原因|因病', '相关人员健康原因'),
    ]
    for pattern, label in reasons:
        if re.search(pattern, text):
            return label
    explanation = re.search(r'[^。！？!?]{0,80}(?:に伴い|のため|により|由于|由於|因为|因為)[^。！？!?]{0,100}', text)
    if explanation:
        return '官方说明（原文）：' + explanation[0].strip()
    return '官方未公布具体原因'


def event_time(event):
    return datetime.fromisoformat(event['resume_at']) if event.get('resume_at') else None


def relevant(event, at):
    resume = event_time(event)
    return at - timedelta(days=30) <= resume <= at + timedelta(days=120) if resume else True


def now():
    return datetime.now(UTC)


def safe_url(value):
    try:
        parts = urllib.parse.urlsplit(value)
        host = (parts.hostname or '').lower()
        if parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443):
            return False
        if not host or '.' not in host or host.endswith(('.local', '.internal', '.localhost', '.localdomain', '.lan', '.home')):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            return True
    except (TypeError, ValueError):
        return False


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl):
            raise ValueError('Unsafe news redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, proxy='', seconds=45):
        self.deadline = time.monotonic() + seconds
        self.proxy = proxy

    def fetch(self, url, payload=None):
        if not safe_url(url):
            raise ValueError('Invalid public HTTPS news URL')
        remaining = min(10, self.deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError('Broadcast news budget exhausted')
        headers = {'User-Agent': 'acgnx-watcher/1.0 (+https://github.com/H-ym0422/acgnx-watcher)',
                   'Accept': 'text/html,application/json', 'Accept-Encoding': 'identity'}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        handlers = [SafeRedirect()]
        if self.proxy:
            handlers.append(urllib.request.ProxyHandler({'http': self.proxy, 'https': self.proxy}))
        request = urllib.request.Request(url, data=body, headers=headers)
        with urllib.request.build_opener(*handlers).open(request, timeout=remaining) as response:
            if not safe_url(response.geturl()):
                raise ValueError('Invalid news response URL')
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError('News page too large')
            return raw.decode('utf-8', 'replace')


class Page(HTMLParser):
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self.scripts = [], [], []
        self.hidden = 0
        self.catalogue_links = []
        self.anchor = None
        self.feed(value)
        self.text = unicodedata.normalize('NFKC', ' '.join(self.parts))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style', 'nav', 'footer', 'header'):
            self.hidden += 1
        if tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])
        if tag == 'a' and self.hidden and attrs.get('href'):
            self.catalogue_links.append((attrs['href'], ''))
        if tag == 'a' and not self.hidden:
            self.anchor = [attrs.get('href', ''), []]
        if tag == 'meta' and attrs.get('property') == 'og:title':
            self.parts.append(attrs.get('content', ''))

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'nav', 'footer', 'header') and self.hidden:
            self.hidden -= 1
        if tag == 'a' and self.anchor is not None:
            self.links.append((self.anchor[0], ' '.join(self.anchor[1])))
            self.anchor = None

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())
            if self.anchor is not None:
                self.anchor[1].append(data.strip())


def episode_number(value):
    if value.isdigit():
        return int(value)
    digits = {'零': 0, '〇': 0, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
              '六': 6, '七': 7, '八': 8, '九': 9}
    result, current = 0, 0
    for char in value:
        if char in digits:
            current = digits[char]
        elif char in ('十', '百'):
            result += (current or 1) * {'十': 10, '百': 100}[char]
            current = 0
    return result + current


def resume_fields(segment, published_on, at, history_days=30):
    for day in MONTH_DAY.finditer(segment):
        tail = segment[day.end():day.end() + 75]
        if not BROADCAST.search(tail):
            continue
        if PAUSE.search(tail) and not re.search(r'より放送|から放送|复播|復播|放送再開', tail):
            continue
        year = int(day[1]) if day[1] else published_on.year
        month, dom = int(day[2]), int(day[3])
        if not day[1] and month < published_on.month - 6:
            year += 1
        timing = re.match(r'[\s(（)）月火水木金土日祝曜]*?(\d{1,2})(?:時|:|：)\s*(\d{1,2})?(?:分)?', tail)
        try:
            announced_day = date(year, month, dom)
            resume = datetime.combine(announced_day, clock(), JST)
            if timing:
                hour, minute = int(timing[1]), int(timing[2] or 0)
                if hour > 47 or minute > 59:
                    continue
                resume += timedelta(hours=hour, minutes=minute)
            else:
                resume += timedelta(days=1)
        except ValueError:
            continue
        if not at - timedelta(days=history_days) <= resume <= at + timedelta(days=120):
            continue
        return {'resume_at': resume.astimezone(UTC).isoformat(), 'resume_date_jst': announced_day.isoformat(), 'time_known': bool(timing)}
    return None


def pause_date(text, event, published_on):
    resume_day = date.fromisoformat(event['resume_date_jst']) if event.get('resume_date_jst') else None
    if not resume_day:
        return None
    dates = list(MONTH_DAY.finditer(text))
    candidates = []
    for idx, match in enumerate(dates):
        year = int(match[1]) if match[1] else published_on.year
        if not match[1] and int(match[2]) < published_on.month - 6:
            year += 1
        try:
            day = date(year, int(match[2]), int(match[3]))
        except ValueError:
            continue
        if not published_on - timedelta(days=30) <= day < resume_day:
            continue
        stop = dates[idx + 1].start() if idx + 1 < len(dates) else len(text)
        clause = text[match.end():min(stop, match.end() + 240)]
        transition = text[match.end():match.end() + 100]
        if (PAUSE.search(clause) or re.search(r'特番|特別番組|特別編|特别节目|特別節目|停播', clause)
                or re.match(r'[^。]{0,15}から[^。]{0,60}(?:延期|変更)', transition)):
            candidates.append(day)
    return min(candidates).isoformat() if candidates else None


def parse_notice(body, url, aliases, at=None):
    at = at or now()
    text = Page(body).text
    if not (CHANGE.search(text) or PAUSE.search(text) or re.search(r'放送再開|恢复播出|恢復播出|复播|復播', text)) or not any(norm(alias) in norm(text) for alias in aliases if alias):
        return []
    published = FULL_DATE.search(text)
    try:
        published_on = date(*map(int, published.groups())) if published else at.astimezone(JST).date()
    except ValueError:
        return []
    matches = list(EPISODE.finditer(text))
    events = []
    for idx, match in enumerate(matches):
        segment = text[match.end():min(matches[idx + 1].start() if idx + 1 < len(matches) else len(text), match.end() + 240)]
        timing = resume_fields(segment, published_on, at)
        if timing:
            ep = episode_number(match[1] or match[2])
            if 1 <= ep <= 9999:
                events.append({'episode': f'{ep:02d}', **timing, 'published_on': published_on.isoformat(),
                               'source': url, 'reason': reason_of(text), 'summary': f'第 {ep:02d} 集官方播出日程变更'})
        if not any(e['episode'] == f'{episode_number(match[1] or match[2]):02d}' for e in events):
            if (PAUSE.search(segment) or (len(matches) == 1 and PAUSE.search(text))) and abs((published_on - at.astimezone(JST).date()).days) <= 30:
                ep = episode_number(match[1] or match[2])
                if 1 <= ep <= 9999:
                    events.append({'episode': f'{ep:02d}', 'resume_at': None, 'time_known': False,
                                   'published_on': published_on.isoformat(), 'source': url,
                                   'reason': reason_of(text), 'summary': f'第 {ep:02d} 集延期，复播日期未公布'})
    if not matches and (PAUSE.search(text) or re.search(r'放送再開|恢复播出|恢復播出|复播|復播', text)) and abs((published_on - at.astimezone(JST).date()).days) <= 30:
        timing = resume_fields(text, published_on, at) if re.search(r'放送再開|恢复播出|恢復播出|复播|復播', text) else None
        events.append({'episode': '*', **(timing or {'resume_at': None, 'time_known': False}),
                       'published_on': published_on.isoformat(), 'source': url,
                       'reason': reason_of(text), 'summary': '全剧播出日程变更'})
    for event in events:
        event['verified_at'] = at.isoformat()
        event['pause_date_jst'] = pause_date(text, event, published_on)
        commentary = re.search(r'第\s*([0-9一二三四五六七八九十百零〇]+)\s*[話话集][^。]{0,60}(?:オーディオコメンタリー|配音演员评论)', text)
        if commentary and event['pause_date_jst']:
            event['replacement_episode'] = episode_number(commentary[1])
    return events


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for entry in value:
            yield from _strings(entry)
    elif isinstance(value, dict):
        for entry in value.values():
            yield from _strings(entry)


def discover(rule, client):
    query = base_name(rule)
    season = sequel.rule_season(rule)
    def clean(value):
        return normalized(norm(sequel.unseasoned(value)))
    candidates = []
    for keyword in dict.fromkeys([display_name(rule), query]):
        data = json.loads(client.fetch('https://api.bgm.tv/v0/search/subjects?limit=5',
                                      {'keyword': keyword, 'filter': {'type': [2]}}))
        for entry in data.get('data', []):
            names = [entry.get(k) or '' for k in ('name', 'name_cn')]
            seasons = {extract_season(n) for n in names} - {None}
            if ((seasons or {1}) == {season} and clean(query) in {clean(n) for n in names}
                    and entry.get('platform') in (None, '', 'TV')):
                candidates.append(entry)
        if candidates:
            break
    if len(candidates) != 1:
        return [], []
    selected = candidates[0]
    subject = json.loads(client.fetch('https://api.bgm.tv/v0/subjects/' + str(int(selected['id']))))
    sources, aliases = [], [query, subject.get('name', ''), subject.get('name_cn', '')]
    for info in subject.get('infobox', []):
        if info.get('key') in ('官方网站', '公式サイト', '官方網站'):
            sources.extend(value for value in _strings(info.get('value')) if safe_url(value))
        if info.get('key') in ('别名', '別名'):
            aliases.extend(_strings(info.get('value')))
    return list(dict.fromkeys(sources))[:2], list(dict.fromkeys(alias for alias in aliases if alias))


def source_news(source, aliases, client, at=None, follow_index=True, completions=None, season=None, sequels=None, announcements=None, clues=None):
    body = client.fetch(source)
    events, candidates, failures = [], [], 0
    endings, upcoming = [], []
    parsed = Page(body)
    source_identity = parsed.text[:500]
    if clues is not None:
        if (any(norm(a) in norm(parsed.text) for a in aliases if a)
                and (extract_season(parsed.text) or 1) == (season or 1)):
            match = re.search(r'第2クール(?:は|[:：])?\s*(20\d\d)年(1[0-2]|0?[1-9])月(?:より|から)?放送', parsed.text)
            if match:
                clues['resume'] = {'resume_month': f'{match[1]}-{int(match[2]):02d}', 'source': source}
        finale_evidence.collect(parsed, source, clues)
    def read_document(value, url, identity=''):
        events.extend(parse_notice(value, url, aliases, at))
        if completions is not None:
            record = season_status.parse(value, url, aliases, at or now(), season, announcements)
            if record:
                completions.append(record)
        if sequels is not None:
            record = sequel.parse(Page(value).text, url, aliases, season or 1, at or now(), identity)
            if record:
                sequels.append(record)
    if re.search(r'article_id=|[?&]id=|/index\d+[.]html|/details/|/news/detail[_/-]', source) or re.search(r'news[_-]detail[^>]*content|newsArticle__cont', body):
        read_document(body, source)
    if announcements is not None:
        for post in re.findall(r'<blockquote[^>]*twitter-tweet[^>]*>(.*?)</blockquote>', body, re.I | re.S):
            season_status.parse(post, source, aliases, at or now(), season, announcements)
    for href, title in parsed.links:
        target = urllib.parse.urljoin(source, href)
        if (CHANGE.search(title) or PAUSE.search(title) or re.search(r'放送再開|恢复播出|恢復播出|复播|復播', title)) and safe_url(target) and urllib.parse.urlsplit(target).netloc == urllib.parse.urlsplit(source).netloc:
            candidates.append((target, None))
        elif completions is not None and season_status.NEWS_HINT.search(title) and safe_url(target) and urllib.parse.urlsplit(target).netloc == urllib.parse.urlsplit(source).netloc:
            endings.append((target, None))
        elif sequels is not None and sequel.title_hint(title) and safe_url(target) and urllib.parse.urlsplit(target).netloc == urllib.parse.urlsplit(source).netloc:
            upcoming.append((target, None))
    if not candidates and not events and follow_index:
        indexes = list(dict.fromkeys(urllib.parse.urljoin(source, href) for href, title in parsed.links
                                    if re.fullmatch(r'\s*(?:news|ニュース|お知らせ|新闻|新聞|资讯|資訊)\s*', title, re.I)
                                    and safe_url(urllib.parse.urljoin(source, href))
                                    and urllib.parse.urlsplit(urllib.parse.urljoin(source, href)).netloc == urllib.parse.urlsplit(source).netloc
                                    and urllib.parse.urljoin(source, href) != source))
        for index in indexes[:2]:
            try:
                found, missed = source_news(index, aliases, client, at, follow_index=False, completions=completions, season=season, sequels=sequels, announcements=announcements, clues=clues)
                events.extend(found)
                failures += missed
            except Exception:
                failures += 1
    if any('news.module' in script for script in parsed.scripts) or source.endswith('newslist.json'):
        feed_url = source if source.endswith('newslist.json') else urllib.parse.urljoin(source, '/news/newslist.json')
        rows = json.loads(body if source == feed_url else client.fetch(feed_url))
        for row in rows[:60]:
            is_change = CHANGE.search(row.get('title', ''))
            is_end = completions is not None and season_status.NEWS_HINT.search(row.get('title', ''))
            is_sequel = sequels is not None and sequel.title_hint(row.get('title', ''))
            if not is_change and not is_end and not is_sequel:
                continue
            ident = str(row.get('uniqueId', ''))
            if re.fullmatch(r'[A-Za-z0-9_-]+', ident):
                root = urllib.parse.urljoin(feed_url, './')
                detail = urllib.parse.urljoin(root, 'details/' + ident + '.html')
                heading = ' '.join(aliases) + ' ' + row['title'] + ' ' + '.'.join(str(row.get(k, '')) for k in ('date_y', 'date_m', 'date_d'))
                if clues is not None and is_end:
                    try:
                        posted = date(*(int(row[k]) for k in ('date_y', 'date_m', 'date_d')))
                    except (ValueError, TypeError, KeyError):
                        posted = None
                    if posted:
                        clues['titles'].append((row['title'], detail, posted))
                (candidates if is_change else endings if is_end else upcoming).append((detail, heading))
    visited = set()
    for url, heading in [*candidates[:4], *endings[:2]]:
        if url in visited:
            continue
        visited.add(url)
        try:
            text = client.fetch(url)
            read_document((heading or '') + ' ' + text, url)
        except Exception:
            failures += 1
    for url, heading in upcoming[:3]:
        if url in visited:
            continue
        visited.add(url)
        try:
            read_document((heading or '') + ' ' + client.fetch(url), url, source_identity)
        except Exception:
            continue
    return events, failures


def _signature(rule):
    fields = {'name': base_name(rule), 'season': rule.get('season'),
              'sources': rule.get('broadcast_sources'), 'aliases': rule.get('broadcast_aliases')}
    if rule.get('subject_ids'):
        fields['subject_ids'] = rule['subject_ids']
    if rule.get('cour_break'):
        fields['cour_break'] = rule['cour_break']
    if rule.get('verified_finale'):
        fields['verified_finale'] = rule['verified_finale']
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _refresh_rule(rule, previous, client, at, hours):
    signature = _signature(rule)
    old = previous if previous.get('signature') == signature else {}
    announcements, combined = [], []
    resume = old.get('cour_resume')
    sources = rule.get('broadcast_sources') or old.get('sources') or []
    aliases = list(dict.fromkeys([base_name(rule), *(rule.get('broadcast_aliases') or []), *(old.get('aliases') or [])]))
    try:
        if not sources:
            sources, discovered = discover(rule, client)
            aliases = list(dict.fromkeys([*aliases, *discovered]))
        events, successes, failures, errors = [], 0, 0, []
        completions, sequels = [], []
        for source in sources[:2]:
            try:
                clues = {'packages': set(), 'titles': []}
                found, missed = source_news(source, aliases, client, at, completions=completions,
                                            season=rule.get('season') or extract_season(base_name(rule)), sequels=sequels, announcements=announcements, clues=clues)
                resume = clues.get('resume', resume)
                if not announcements and not completions and not rule.get('verified_finale'):
                    evidence = finale_evidence.combine(clues, aliases, rule.get('season') or extract_season(base_name(rule)), client, at)
                    if evidence:
                        combined.append(evidence)
                events.extend(found)
                successes += 1
                failures += missed
            except Exception as error:
                failures += 1
                errors.append({'source': source, 'type': type(error).__name__, 'http_status': getattr(error, 'code', None)})
        status = 'ok' if successes and not failures else 'partial' if successes else 'unavailable' if sources else 'needs_source'
    except Exception:
        events, completions, sequels, status, errors = [], [], [], 'unavailable', [{'type': 'discovery_unavailable'}]
    retained = [event for event in old.get('events', []) if relevant(event, at)]
    by_episode = {}
    for event in [*retained, *events]:
        current = by_episode.get(event['episode'])
        rank = lambda e: (e['published_on'], bool(e.get('resume_at')), e.get('resume_at') or '')
        if current is None or rank(event) >= rank(current):
            by_episode[event['episode']] = event
    whole = by_episode.get('*')
    if whole and whole.get('resume_at'):
        by_episode = {ep: event for ep, event in by_episode.items() if event.get('resume_at') or event['published_on'] > whole['published_on']}
    announcement = old.get('announcement')
    if announcements:
        announcement = announcements[0] if len({a['final_episode'] for a in announcements}) == 1 else None
    if not announcement and not announcements and len({a['final_episode'] for a in combined}) == 1:
        combined_hint = combined[0]
    else:
        combined_hint = None
    return {'cour_resume': resume, 'cour_break': rule.get('cour_break') or old.get('cour_break'), 'combined_hint': combined_hint, 'announcement': announcement, 'signature': signature, 'news_version': 5, 'sources': sources, 'aliases': aliases, 'status': status,
            'errors': errors, 'checked_at': at.isoformat(), 'next_check': (at + timedelta(hours=hours if status == 'ok' else 1)).isoformat(),
            'events': list(by_episode.values()),
            'sequel': sequel.merge([old.get('sequel'), *sequels]),
            'completion': season_status.delayed(season_status.merge(old.get('completion'), completions), events, at)}


def refresh(cfg, state, at=None, client=None):
    at = at or now()
    settings = cfg.get('settings', {})
    if not settings.get('broadcast_news_enabled', False):
        return
    cache = state.setdefault('broadcast_news', {})
    for rid, entry in cache.items():
        for event in entry.get('events', []):
            ident = event_id(rid, event)
            legacy = state.get('broadcast_notifications', {}).get(ident)
            if legacy:
                state.setdefault('broadcast_reminders', {}).setdefault(rid + '|' + event['episode'], {
                    'first_sent': legacy, 'last_sent': legacy, 'event_id': ident, 'resume_at': event.get('resume_at')})
    rules = [rule for rule in cfg.get('rules', []) if rule.get('enabled', True)]
    observed = {r['id']: set() for r in rules}
    for key in state.get('deliveries', {}):
        rid, _, tail = key.partition('|')
        if rid in observed:
            observed[rid].update(numbers(tail.split('|')[0]) or ())
    hints = {rid: set() for rid in observed}
    for item in cfg.get('_matches', []):
        if (item.get('_rid') in observed and not item.get('_fallback')
                and is_animation(item) and not special_episode(item.get('title', ''))
                and (extract_season(item.get('title', '')) or sequel.rule_season(item['_rule'])) == sequel.rule_season(item['_rule'])):
            covered = numbers(item.get('episode')) or set()
            observed[item['_rid']].update(covered)
            if re.search(r'\b(?:END|FIN|FINAL)\b|完[結结]|最終話|最终[话集]', item.get('title', ''), re.I):
                hints[item['_rid']].update(covered)

    def is_due(rule):
        entry = cache.get(rule['id'], {})
        if settings.get('season_profiles') and ('profile' not in entry or (
                entry.get('checks', {}).get('bangumi') == 'conflicting_totals'
                and 'counts' not in entry['profile'].get('bangumi', {}))):
            return True
        if hints[rule['id']] - set(entry.get('end_hints', [])) and not entry.get('completion'):
            return True
        if entry.get('news_version') != 5:
            return True
        if entry.get('signature') != _signature(rule):
            return True
        completion = entry.get('completion') or {}
        latest = max(observed[rule['id']], default=0)
        expected = (entry.get('announcement') or entry.get('combined_hint') or {}).get('final_episode') or entry.get('expected_final')
        expected = expected or entry.get('profile', {}).get('total')
        if not expected and entry.get('cour_break'):
            expected = entry['cour_break']['episode']
        if latest > entry.get('observed_max', 0) and latest >= (expected or 1) and (
                not completion or latest == completion.get('final_episode')):
            return True
        if entry.get('status') == 'ok' and completion.get('completed_after'):
            boundary = datetime.fromisoformat(completion['completed_after'])
            if datetime.fromisoformat(completion['verified_at']) < boundary <= at:
                checked = datetime.fromisoformat(entry.get('checked_at') or '1970-01-01T00:00:00+00:00')
                if checked < boundary or checked <= at - timedelta(hours=1):
                    return True
        if entry.get('status') == 'ok' and any(notice_due(state, rule['id'], e, at) and not verified(e, at)
                                             for e in entry.get('events', [])):
            checked = datetime.fromisoformat(entry.get('checked_at') or '1970-01-01T00:00:00+00:00')
            confirmed = [datetime.fromisoformat(e['verified_at']) for e in entry.get('events', []) if e.get('verified_at')]
            if not confirmed or checked <= max(confirmed) or checked <= at - timedelta(hours=1):
                return True
        try:
            return datetime.fromisoformat(entry['next_check']) <= at
        except (KeyError, TypeError, ValueError):
            return True
    due = [rule for rule in rules if is_due(rule)]
    if not due:
        return
    client = client or Client(settings.get('proxy', ''))
    hours = settings.get('broadcast_news_check_hours', 6)
    def check(rule):
        from . import finale
        rid = rule['id']
        entry = _refresh_rule(rule, cache.get(rid, {}), client, at, hours)
        prior = cache.get(rid, {})
        if prior.get('signature') != entry['signature']:
            prior = {}
        entry['end_hints'] = sorted(hints[rid])
        entry['observed_max'] = max(observed[rid], default=0)
        if settings.get('season_profiles'):
            entry['profile'] = dict(prior.get('profile', {}))
        enabled = rule.get('anibt_only') or ('anibt' in settings.get('extra_rss_sites', []) and not rule.get('nyaa_only'))
        finale.supplement(rule, entry, at, client, observed[rid], use_anibt=enabled)
        part = entry.get('cour_break')
        resume = entry.get('cour_resume')
        if not part and resume and entry.get('expected_final') and entry.get('listing_day'):
            gap = date.fromisoformat(resume['resume_month'] + '-01') - date.fromisoformat(entry['listing_day'])
            if gap.days >= 28:
                part = entry['cour_break'] = dict(resume, episode=entry['expected_final'])
        if part:
            expected = entry.get('expected_final')
            if expected and season_status.final_episode(state, rid, rule, {'final_episode': expected}) <= part['episode']:
                entry.pop('expected_final')
            for key in ('completion', 'announcement', 'combined_hint'):
                record = entry.get(key)
                if record and season_status.final_episode(state, rid, rule, record) <= part['episode']:
                    entry[key] = None
        if 'profile' in entry:
            entry['checks']['official'] = entry['status']
            entry['checks']['release'] = 'end_hint' if hints[rid] else 'no_end_hint'
            finale.profiles.schedule(entry, at, hours)
        return entry

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [(rule, pool.submit(check, rule)) for rule in due[:6]]
        for rule, job in jobs:
            try:
                cache[rule['id']] = job.result()
            except Exception:
                previous = cache.get(rule['id'], {})
                cache[rule['id']] = dict(previous, status='unavailable', checked_at=at.isoformat(),
                                         next_check=(at + timedelta(hours=1)).isoformat())


def resume_floor(state, rid, episode):
    wanted = numbers(episode)
    if not wanted:
        return None
    dates = [datetime.fromisoformat(event['resume_at']) for event in state.get('broadcast_news', {}).get(rid, {}).get('events', [])
             if event.get('resume_at') and (event['episode'] == '*' or wanted.intersection(numbers(event['episode']) or ()))]
    part = state.get('broadcast_news', {}).get(rid, {}).get('cour_break')
    if part and max(wanted) > part['episode']:
        dates.append(datetime.fromisoformat(part['resume_month'] + '-01T00:00:00+09:00'))
    return max(dates) if dates else None


def fallback_not_before(state, rid, episode):
    if season_status.aired(state, rid, episode):
        return None
    resume = resume_floor(state, rid, episode)
    return resume + timedelta(days=7) if resume else None


def blocked(state, rid, episode, at=None):
    if season_status.aired(state, rid, episode, at):
        return False
    if numbers(episode) and any(not event.get('resume_at') and (event['episode'] == '*' or
            (numbers(episode) or set()).intersection(numbers(event['episode']) or ()))
            for event in state.get('broadcast_news', {}).get(rid, {}).get('events', [])):
        return True
    floor = fallback_not_before(state, rid, episode)
    return floor is not None and (at or now()) < floor


def note(state, rid, at=None):
    at = at or now()
    entries = state.get('broadcast_news', {}).get(rid, {})
    active = [e for e in entries.get('events', []) if not event_time(e) or at < event_time(e) + timedelta(days=7)]
    if not active:
        return '播出资讯待核实' if entries.get('status') in ('needs_source', 'unavailable') else ''
    event = min(active, key=lambda e: e.get('resume_at') or '')
    if not event_time(event):
        label = '全剧' if event['episode'] == '*' else f"第{event['episode']}集"
        return f"[{label}延期，复播日期未公布]({event['source']})，暂停受影响集数兜底"
    resume = event_time(event)
    label = resume.astimezone(timezone(timedelta(hours=8))).strftime('%m-%d %H:%M') if event.get('time_known') else event['resume_date_jst'] + '（日本日期）'
    episode = '全剧' if event['episode'] == '*' else f"第{event['episode']}集"
    return f"[{episode}延期至 {label}]({event['source']})，兜底从复播后等待7天"


def event_id(rid, event):
    value = [rid, event['episode'], event.get('resume_at'), event.get('reason') or '官方未公布具体原因']
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def verified(event, at):
    try:
        age = at - datetime.fromisoformat(event['verified_at'])
        return timedelta() <= age <= timedelta(minutes=5)
    except (KeyError, TypeError, ValueError):
        return False


def notice_end(event):
    resume = event_time(event)
    if not resume or event.get('time_known'):
        return resume
    return datetime.combine(date.fromisoformat(event['resume_date_jst']), clock(), JST)


def notice_progress(state, rid, event):
    key = rid + '|' + event['episode']
    progress = state.get('broadcast_reminders', {}).get(key)
    if progress:
        return progress
    legacy = state.get('broadcast_notifications', {}).get(event_id(rid, event))
    return {'first_sent': legacy, 'last_sent': legacy} if legacy else {}


def notice_due(state, rid, event, at):
    if season_status.confirmed(state, rid, at=at):
        return False
    end = notice_end(event)
    if not end or at >= end:
        return False
    progress = notice_progress(state, rid, event)
    if not progress:
        return True
    pause = event.get('pause_date_jst')
    if not pause or (date.fromisoformat(event['resume_date_jst']) - date.fromisoformat(pause)).days <= 7:
        return False
    return at >= datetime.fromisoformat(progress['last_sent']) + timedelta(days=7)


def notice_allowed(message, state, at=None):
    at = at or now()
    rid, meta = message['rule_id'], message['broadcast_notice']
    entry = state.get('broadcast_news', {}).get(rid, {})
    if entry.get('status') != 'ok':
        return False
    return any(event_id(rid, e) == meta['event_id'] and verified(e, at) and notice_due(state, rid, e, at)
               and meta.get('expected_last_sent') == notice_progress(state, rid, e).get('last_sent')
               for e in entry.get('events', []))


def record_notice_sent(state, message, sent_at):
    rid, meta = message['rule_id'], message['broadcast_notice']
    event = next(e for e in state['broadcast_news'][rid]['events'] if event_id(rid, e) == meta['event_id'])
    progress = notice_progress(state, rid, event)
    state.setdefault('broadcast_reminders', {})[rid + '|' + event['episode']] = {
        'first_sent': progress.get('first_sent') or sent_at, 'last_sent': sent_at,
        'event_id': meta['event_id'], 'resume_at': event['resume_at']}
    state.setdefault('broadcast_notifications', {})[meta['event_id']] = sent_at


def notice_date(event, at):
    resume = event_time(event)
    if not resume:
        return '官方尚未公布'
    tz = timezone(timedelta(hours=8))
    day = resume.astimezone(tz).date() if event.get('time_known') else date.fromisoformat(event['resume_date_jst'])
    return (f'{day.year}年' if day.year != at.astimezone(tz).year else '') + f'{day.month}月{day.day}日'


def notice_content(rule, event, at):
    label = '全剧' if event['episode'] == '*' else f"第{int(event['episode'])}集"
    reason = event.get('reason') or '官方未公布具体原因'
    if event.get('replacement_episode') and event.get('pause_date_jst'):
        day = date.fromisoformat(event['pause_date_jst'])
        year = f'{day.year}年' if day.year != at.astimezone(timezone(timedelta(hours=8))).year else ''
        reason = f"{year}{day.month}月{day.day}日改播「第{event['replacement_episode']}集配音演员评论特别篇」"
    groups = ' / '.join(g for g in rule.get('group', []) if not g.endswith('*'))
    release = f'{groups} 实际发布符合条件的资源后，仍正常推送。' if groups else '符合订阅条件的资源实际发布后，仍正常推送。'
    title = f'【播出变更】{display_name(rule)}｜{label}延期'
    body = '\n\n'.join(['原因：' + reason.rstrip('。') + '。', '复播时间：' + notice_date(event, at),
                          f'追更处理：{label}兜底至少等待至复播后满7天；' + release,
                          '官方公告：' + event['source']])
    return title, body


def enqueue_notices(cfg, state, enqueue, at=None):
    at = at or now()
    if not cfg.get('settings', {}).get('broadcast_news_enabled', False):
        return
    for rule in cfg.get('rules', []):
        if not rule.get('enabled', True):
            continue
        rid = rule['id']
        for event in state.get('broadcast_news', {}).get(rid, {}).get('events', []):
            ident = event_id(rid, event)
            meta = {'event_id': ident, 'expected_last_sent': notice_progress(state, rid, event).get('last_sent')}
            probe = {'rule_id': rid, 'broadcast_notice': meta}
            if not notice_allowed(probe, state, at):
                continue
            title, body = notice_content(rule, event, at)
            key = enqueue(state, rid, title, body)
            state['pending_notifications'][key]['broadcast_notice'] = meta
