"""Combine dated official TV news with the same site's disc catalogue."""
from datetime import date, timedelta
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from .parsing import norm, extract_season


def collect(page, source, clues):
    from .broadcast_news import safe_url
    for href, title in page.links + page.catalogue_links:
        target = urljoin(source, href)
        if urlsplit(target).netloc != urlsplit(source).netloc or not safe_url(target):
            continue
        if re.search(r'/(?:pkg|blu-?ray|bd|package)/?(?:index\.html)?$', urlsplit(target).path, re.I):
            clues['packages'].add(target)
        if '最終' in title:
            clues['titles'].append((title, target, None))


def same_work(text, aliases, season):
    return (any(norm(alias) in norm(text) for alias in aliases if alias)
            and (extract_season(text) or 1) == (season or 1))


def catalogue(text, aliases, season):
    if not same_work(text, aliases, season) or '全巻' not in text:
        return None
    spans = re.findall(r'収録(?:内容|話数)\s*:?\s*第?\s*(\d+)\s*話?\s*[〜~–-]\s*第?\s*(\d+)\s*話', text)
    volumes = {int(v) for v in re.findall(r'第\s*(\d+)\s*巻', text)}
    if len(spans) < 2 or volumes != set(range(1, len(spans) + 1)):
        return None
    end = 0
    for lo, hi in sorted((int(a), int(b)) for a, b in spans):
        if lo != end + 1 or hi < lo or hi > 9999:
            return None
        end = hi
    return end


def combine(clues, aliases, season, client, at):
    from .broadcast_news import Page, JST
    if len(clues['packages']) != 1:
        return None
    today = at.astimezone(JST).date()
    tv, dates = None, {}
    for title, url, posted in clues['titles']:
        if posted and not today - timedelta(days=45) <= posted <= today:
            continue
        title = unicodedata.normalize('NFKC', title)
        if not re.search(r'最終(?:回|話)直前', title) or re.search('延期|中止|再放送', title):
            continue
        if 'TVアニメ' in title and 'ラジオ' not in title and same_work(title, aliases, season):
            tv = url
        if not re.search(r'生配信|生放送|放送開始', title):
            continue
        for match in re.finditer(r'(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日', title):
            for year in (today.year, today.year - 1):
                try:
                    day = date(int(match[1] or year), int(match[2]), int(match[3]))
                except ValueError:
                    continue
                if posted and not posted <= day <= posted + timedelta(days=14):
                    continue
                if today - timedelta(days=6) <= day <= today:
                    dates[day] = url
    if not tv or len(dates) != 1:
        return None
    url = next(iter(clues['packages']))
    try:
        total = catalogue(Page(client.fetch(url)).text, aliases, season)
    except Exception:
        return None
    if total:
        day, timing = next(iter(dates.items()))
        return dict(final_episode=total, source=tv, timing=timing, catalogue=url,
                    event_day=day.isoformat(), verified_at=at.isoformat(), kind='combined')
