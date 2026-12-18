from __future__ import annotations
from urllib.parse import quote
import re

SITES = {'anibt': 'https://anibt.net/rss/magnets.xml?q=',
         'nyaa': 'https://nyaa.si/?page=rss&c=1_0&q=',
         'mikan': 'https://mikanani.me/RSS/Search?searchstr='}


def extra_search(keyword, settings, api):
    for site in settings.get('extra_rss_sites', []):
        url = SITES[site] + quote(keyword, safe='')
        body = api.http_get(url, timeout=6, retry=1, proxy=settings.get('proxy') or '')
        if not api.valid_feed(body):
            yield site, None
            continue
        items = [it for it in api.parse_feed(body)
                 if (site != 'anibt' or it.get('_anibt')) and re.fullmatch('[a-f0-9]{40}', it['btih']) and it.get('title')]
        yield site, None if not items and '<item' in body else items


def fetch_search_feed(base, keyword, timeout=15, retry=2, proxy='', *, api):
    mirrors = list(dict.fromkeys([base, *api.BASES]))
    query = api.urllib.parse.quote(keyword, safe='')
    for path in ['/rss.xml?keyword=', '/topics/rss/rss.xml?keyword=']:
        for mirror in mirrors:
            attempts = retry if mirror == base and path == '/rss.xml?keyword=' else 1
            body = api.http_get(mirror + path + query, timeout=timeout, retry=attempts, proxy=proxy)
            if api.valid_feed(body):
                return body
    return None
