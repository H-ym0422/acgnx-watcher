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

from .parsing import norm, extract_season
from .release_identity import numbers
from .rules import base_name, normalized

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
CHANGE = re.compile(r'放送休止|放送延期|放送.{0,12}(?:変更|延期)|特別番組|特番|特別編|振替|休止|延期|停播|顺延|順延|延後|延后|お休み', re.I)
EPISODE = re.compile(r'第\s*([0-9一二三四五六七八九十百零〇]+)\s*[話话集]|\bepisode\s+(\d+)\b', re.I)
MONTH_DAY = re.compile(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日')
FULL_DATE = re.compile(r'\b(20\d{2})[./-](\d{1,2})[./-](\d{1,2})\b')
BROADCAST = re.compile(r'放送|配信|播出|播映|复播|復播', re.I)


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
        self.anchor = None
        self.feed(value)
        self.text = unicodedata.normalize('NFKC', ' '.join(self.parts))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style', 'nav', 'footer', 'header'):
            self.hidden += 1
        if tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])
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


def parse_notice(body, url, aliases, at=None):
    at = at or now()
    text = Page(body).text
    if not CHANGE.search(text) or not any(norm(alias) in norm(text) for alias in aliases if alias):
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
        for day in MONTH_DAY.finditer(segment):
            tail = segment[day.end():day.end() + 75]
            if not BROADCAST.search(tail):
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
            if not at - timedelta(days=30) <= resume <= at + timedelta(days=120):
                continue
            ep = episode_number(match[1] or match[2])
            if not 1 <= ep <= 9999:
                continue
            events.append({'episode': f'{ep:02d}', 'resume_at': resume.astimezone(UTC).isoformat(),
                           'resume_date_jst': announced_day.isoformat(), 'time_known': bool(timing),
                           'published_on': published_on.isoformat(), 'source': url,
                           'summary': f'第 {ep:02d} 集官方播出日程变更'})
            break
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
    data = json.loads(client.fetch('https://api.bgm.tv/v0/search/subjects?limit=5',
                                  {'keyword': query, 'filter': {'type': [2]}}))
    wanted = normalized(norm(query))
    candidates = [entry for entry in data.get('data', [])
                  if wanted in {normalized(norm(entry.get('name', ''))), normalized(norm(entry.get('name_cn', '')))}
                  and (not rule.get('season') or any(extract_season(entry.get(k, '')) == rule['season'] for k in ('name', 'name_cn')))]
    if not candidates:
        return [], []
    selected = max(candidates, key=lambda entry: entry.get('date') or '')
    subject = json.loads(client.fetch('https://api.bgm.tv/v0/subjects/' + str(int(selected['id']))))
    sources, aliases = [], [query, subject.get('name', ''), subject.get('name_cn', '')]
    for info in subject.get('infobox', []):
        if info.get('key') in ('官方网站', '公式サイト', '官方網站'):
            sources.extend(value for value in _strings(info.get('value')) if safe_url(value))
        if info.get('key') in ('别名', '別名'):
            aliases.extend(_strings(info.get('value')))
    return list(dict.fromkeys(sources))[:2], list(dict.fromkeys(alias for alias in aliases if alias))


def source_news(source, aliases, client, at=None):
    body = client.fetch(source)
    events, candidates = [], []
    parsed = Page(body)
    if re.search(r'article_id=|[?&]id=|/index\d+[.]html|/details/', source) or re.search(r'news[_-]detail[^>]*content|newsArticle__cont', body):
        events.extend(parse_notice(body, source, aliases, at))
    for href, title in parsed.links:
        target = urllib.parse.urljoin(source, href)
        if CHANGE.search(title) and safe_url(target) and urllib.parse.urlsplit(target).netloc == urllib.parse.urlsplit(source).netloc:
            candidates.append((target, None))
    if any('news.module' in script for script in parsed.scripts) or source.endswith('newslist.json'):
        feed_url = source if source.endswith('newslist.json') else urllib.parse.urljoin(source, '/news/newslist.json')
        rows = json.loads(body if source == feed_url else client.fetch(feed_url))
        for row in rows[:60]:
            if not CHANGE.search(row.get('title', '')):
                continue
            ident = str(row.get('uniqueId', ''))
            if re.fullmatch(r'[A-Za-z0-9_-]+', ident):
                root = urllib.parse.urljoin(feed_url, './')
                detail = urllib.parse.urljoin(root, 'details/' + ident + '.html')
                heading = ' '.join(aliases) + ' ' + row['title'] + ' ' + '.'.join(str(row.get(k, '')) for k in ('date_y', 'date_m', 'date_d'))
                candidates.append((detail, heading))
    visited = set()
    failures = 0
    for url, heading in candidates[:4]:
        if url in visited:
            continue
        visited.add(url)
        try:
            text = client.fetch(url)
            events.extend(parse_notice((heading or '') + ' ' + text, url, aliases, at))
        except Exception:
            failures += 1
    return events, failures


def _signature(rule):
    fields = {'name': base_name(rule), 'season': rule.get('season'),
              'sources': rule.get('broadcast_sources'), 'aliases': rule.get('broadcast_aliases')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _refresh_rule(rule, previous, client, at, hours):
    signature = _signature(rule)
    old = previous if previous.get('signature') == signature else {}
    sources = rule.get('broadcast_sources') or old.get('sources') or []
    aliases = list(dict.fromkeys([base_name(rule), *(rule.get('broadcast_aliases') or []), *(old.get('aliases') or [])]))
    try:
        if not sources:
            sources, discovered = discover(rule, client)
            aliases = list(dict.fromkeys([*aliases, *discovered]))
        events, successes, failures, errors = [], 0, 0, []
        for source in sources[:2]:
            try:
                found, missed = source_news(source, aliases, client, at)
                events.extend(found)
                successes += 1
                failures += missed
            except Exception as error:
                failures += 1
                errors.append({'source': source, 'type': type(error).__name__, 'http_status': getattr(error, 'code', None)})
        status = 'ok' if successes and not failures else 'partial' if successes else 'unavailable' if sources else 'needs_source'
    except Exception:
        events, status, errors = [], 'unavailable', [{'type': 'discovery_unavailable'}]
    retained = [event for event in old.get('events', [])
                if at - timedelta(days=30) <= datetime.fromisoformat(event['resume_at']) <= at + timedelta(days=120)]
    by_episode = {}
    for event in [*retained, *events]:
        current = by_episode.get(event['episode'])
        if current is None or (event['published_on'], event['resume_at']) >= (current['published_on'], current['resume_at']):
            by_episode[event['episode']] = event
    return {'signature': signature, 'sources': sources, 'aliases': aliases, 'status': status,
            'errors': errors, 'checked_at': at.isoformat(), 'next_check': (at + timedelta(hours=hours if status == 'ok' else 1)).isoformat(),
            'events': list(by_episode.values())}


def refresh(cfg, state, at=None, client=None):
    at = at or now()
    settings = cfg.get('settings', {})
    if not settings.get('broadcast_news_enabled', False):
        return
    cache = state.setdefault('broadcast_news', {})
    rules = [rule for rule in cfg.get('rules', []) if rule.get('enabled', True)]
    def is_due(rule):
        entry = cache.get(rule['id'], {})
        if entry.get('signature') != _signature(rule):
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
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [(rule, pool.submit(_refresh_rule, rule, cache.get(rule['id'], {}), client, at, hours)) for rule in due[:6]]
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
             if wanted.intersection(numbers(event['episode']) or ())]
    return max(dates) if dates else None


def fallback_not_before(state, rid, episode):
    resume = resume_floor(state, rid, episode)
    return resume + timedelta(days=7) if resume else None


def blocked(state, rid, episode, at=None):
    floor = fallback_not_before(state, rid, episode)
    return floor is not None and (at or now()) < floor


def note(state, rid, at=None):
    at = at or now()
    entries = state.get('broadcast_news', {}).get(rid, {})
    active = [e for e in entries.get('events', []) if at < datetime.fromisoformat(e['resume_at']) + timedelta(days=7)]
    if not active:
        return '播出资讯待核实' if entries.get('status') in ('needs_source', 'unavailable') else ''
    event = min(active, key=lambda e: e['resume_at'])
    resume = datetime.fromisoformat(event['resume_at'])
    label = resume.astimezone(timezone(timedelta(hours=8))).strftime('%m-%d %H:%M') if event.get('time_known') else event['resume_date_jst'] + '（日本日期）'
    return f"[第{event['episode']}集延期至 {label}]({event['source']})，兜底从复播后等待7天"
