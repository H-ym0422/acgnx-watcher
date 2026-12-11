from datetime import datetime, timedelta
import re
from urllib.parse import urlencode

from . import sequel
from .parsing import norm, group_eq
from .rules import base_name, display_name
from .release_identity import season_evidence, effective_floor, numbers
from .matching import match_rule

TITLE_PREFIX = '确认恢复原字幕组 '
CONFIRM = '我确认恢复使用原字幕组'
DEFAULT_SOURCES = {
    'nest': 'https://t.me/s/nest_sub',
    '喵萌奶茶屋': 'https://nekomoe.cafe/',
    'nekomoekissaten': 'https://nekomoe.cafe/',
    '绿茶字幕组': 'https://anibt.net/group/studio-greentea',
    '绿茶发布机': 'https://anibt.net/group/studio-greentea',
}
STOP = re.compile(r'(?:本组|我们)[^。！？!?；;]{0,65}(?:不再制作|不会制作|不制作|停止制作|放弃制作|不接手|不接坑|不再做|不会做|弃坑|不再更新|不再跟进)')
CONTINUE = re.compile(r'(?:本组|我们)[^。！？!?；;]{0,65}(?:恢复制作|继续制作|重新接手|决定制作)')
QUALIFIER = re.compile(r'外挂|内嵌|内封|简体版|繁体版|双语版|单语版|简日版|OVA|OAD|OAV|特别篇|本周|暂时|单集|第\s*\d+\s*[集话話]|如果|若是|是否|可能|传闻|据说|网传|网上说|有人说|谣言', re.I)


def wait_days(rule):
    return 21 if rule.get('sequel_parent') else 7


def source_for(rule, group):
    sources = rule.get('group_notice_sources', {})
    return next((url for name, url in sources.items() if group_eq(name, group)), DEFAULT_SOURCES.get(norm(group)))


def decisions(body, url, rule, at):
    from . import broadcast_news as news
    names = [sequel.unseasoned(v) for v in [base_name(rule), *rule.get('include_any', [])]]
    names = [norm(v) for v in names if len(norm(v)) >= 3 and (v == base_name(rule) or len(norm(v)) >= 4)]
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    telegram_feed = parsed.hostname == 't.me' and parsed.path.startswith('/s/')
    posts = re.split(r'(?=data-post="[^"]+")', body) if telegram_feed else [body]
    results = []
    for html in posts:
        post_id = re.match(r'data-post="([A-Za-z0-9_]+/\d+)"', html)
        if telegram_feed and not post_id:
            continue
        stamp = news.FULL_DATE.search(html)
        if post_id:
            channel = parsed.path.removeprefix('/s/').strip('/')
            if not channel or not post_id[1].startswith(channel + '/'):
                continue
            stamp = re.search(r'<time[^>]*\bdatetime="(20\d{2})-(\d{2})-(\d{2})T', html)
        if not stamp:
            continue
        try:
            posted = datetime(*map(int, stamp.groups()), tzinfo=news.JST)
        except ValueError:
            continue
        if posted.date() > at.astimezone(news.JST).date():
            continue
        for raw in re.split(r'[。！？!?；;\n]|\s{2,}', news.Page(html).text):
            sentence = norm(raw)
            if QUALIFIER.search(sentence) or not any(name in sentence for name in names):
                continue
            season = {news.episode_number(m[1] or m[2]) for m in sequel.SEASON.finditer(raw)}
            if season != {rule['season']}:
                continue
            positive, negative = CONTINUE.search(sentence), STOP.search(sentence)
            if bool(positive) == bool(negative):
                continue
            source = 'https://t.me/' + post_id[1] if post_id else url
            results.append({'stop': bool(negative), 'source': source, 'published': posted.date().isoformat()})
    return max(results, key=lambda result: (result['published'], not result['stop']), default=None)


def refresh(state, rules, candidates, settings, at):
    from . import broadcast_news as news
    ids = {item['_rid'] for item in candidates if item.get('_fallback')}
    ids.update(k.split('|', 1)[0] for k in state.get('fallback_waiting', {}))
    targets = [r for r in rules if r.get('sequel_parent') and r.get('enabled', True) and r['id'] in ids]
    if not targets:
        return
    cache = state.setdefault('group_news', {})
    client = news.Client(settings.get('proxy', ''), seconds=15)
    pages = {}
    for rule in targets[:4]:
        sources = {source_for(rule, group) for group in rule.get('group', [])} - {None}
        for url in sorted(sources):
            key = rule['id'] + '|' + url
            old = cache.get(key, {})
            if old.get('next_check', '') > at.isoformat():
                continue
            try:
                if url not in pages:
                    pages[url] = client.fetch(url)
                fresh = decisions(pages[url], url, rule, at)
            except (OSError, ValueError):
                cache[key] = {'next_check': (at + timedelta(hours=1)).isoformat(), 'decision': old.get('decision'),
                              'verified': False}
                continue
            previous = old.get('decision')
            if fresh and previous and fresh['published'] < previous['published']:
                fresh = None
            cache[key] = {'next_check': (at + timedelta(hours=6)).isoformat(), 'decision': fresh or previous,
                          'verified': bool(fresh)}


def abandonment(state, rule, at=None):
    groups = rule.get('group') or []
    if not groups or not rule.get('sequel_parent'):
        return None
    sources = {source_for(rule, group) for group in groups}
    if None in sources:
        return None
    records = [state.get('group_news', {}).get(rule['id'] + '|' + url, {}) for url in sorted(sources)]
    if not all(r.get('verified') and (r.get('decision') or {}).get('stop')
               and (at is None or r.get('next_check', '') > at.isoformat()) for r in records):
        return None
    return records[0]['decision']['source']


def fallback_sent(state, rule, btih, episode):
    if rule.get('sequel_parent') and rule.get('group'):
        if not numbers(episode):
            return
        records = state.setdefault('sequel_group_state', {})
        current = records.get(rule['id'])
        if not current or current.get('groups') != rule['group'] or current.get('season') != rule['season']:
            records[rule['id']] = {
            'generation': btih, 'first_fallback_episode': episode, 'held': {}, 'approved': False, 'notified': False,
            'groups': list(rule['group']), 'season': rule['season'],
            }


def tracking(state, rule):
    record = state.get('sequel_group_state', {}).get(rule['id'])
    return record if (record and rule.get('sequel_parent') and rule.get('enabled', True)
                      and record.get('groups') == rule.get('group') and record.get('season') == rule.get('season')) else None


def return_allowed(message, state, rule):
    record = tracking(state, rule) if rule else None
    return bool(record and not record['approved'] and not record['notified'] and record['held']
                and record['generation'] == message['group_return_notice'])


def stage(state, items, rules, enqueue, repository, dry_run=False):
    from . import broadcast_news, fallback_wait
    output = []
    active = {r['id']: r for r in rules if r.get('enabled', True)}
    tracked = state.get('sequel_group_state', {})
    for rid in list(tracked):
        if rid not in active:
            continue
        if not tracking(state, active[rid]):
            del tracked[rid]
    at = broadcast_news.now()
    for item in items:
        rule = active.get(item['_rid'])
        record = tracking(state, rule) if rule else None
        ep = item.get('episode') or ''
        if not record and rule and rule.get('sequel_parent') and not item.get('_fallback') and numbers(ep):
            waiting = state.get('fallback_waiting', {}).get(rule['id'] + '|' + ep)
            if (waiting and waiting.get('signature') == fallback_wait.signature(rule)
                    and at >= datetime.fromisoformat(waiting['first_seen']) + timedelta(days=wait_days(rule))):
                fallback_sent(state, rule, waiting['candidate']['btih'], ep)
                tracked = state.get('sequel_group_state', {})
                record = tracking(state, rule)
        if not record or record['approved'] or item.get('_fallback'):
            output.append(item)
            continue
        covered = numbers(ep)
        first = numbers(record.get('first_fallback_episode')) or {1}
        if not covered or max(covered) < min(first):
            output.append(item)
            continue
        if any(key.startswith(rule['id'] + '|') and not receipt.get('fallback')
               and item['btih'] in [receipt.get('btih'), *receipt.get('btih_history', [])]
               for key, receipt in state.get('deliveries', {}).items()):
            continue
        held = record['held']
        if not dry_run and (ep not in held or fallback_wait.rank(item) < fallback_wait.rank(fallback_wait.thaw(held[ep], rule))):
            held[ep] = fallback_wait.freeze(item)
            if len(held) > 30:
                held.pop(next(iter(held)))
    for rid, record in list(tracked.items()):
        rule = active.get(rid)
        if not rule:
            continue
        if record['approved']:
            mapping = state.get('episode_maps', {}).get(rid, {})
            for frozen in record['held'].values():
                item = fallback_wait.thaw(frozen, rule)
                item['_season_evidence'] = season_evidence(item, rule, mapping)
                covered = numbers(item.get('episode', ''))
                if match_rule(item, rule) and (not covered or max(covered) >= effective_floor(rule, mapping)):
                    output.append(item)
        elif (record['held'] and not record['notified'] and not dry_run
              and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository or '')):
            title = TITLE_PREFIX + rid + ' ' + record['generation']
            url = f'https://github.com/{repository}/issues/new?' + urlencode({
                'title': title, 'body': f'恢复原字幕组：{display_name(rule)}\n\n- [ ] {CONFIRM}'})
            groups = ' / '.join(rule['group'])
            body = f'原字幕组 {groups} 已有发布。要恢复原组优先吗？登录 GitHub 后勾选并提交：\n{url}'
            key = enqueue(state, rid, '【原字幕组已更新】' + display_name(rule), body)
            state['pending_notifications'][key]['group_return_notice'] = record['generation']
    return output


def finish(state):
    for record in state.get('sequel_group_state', {}).values():
        if record['approved']:
            record['held'].clear()


def premature(state, rule, message, at):
    if not rule.get('sequel_parent') or not (message.get('delivery') or {}).get('fallback'):
        return False
    item = message.get('source') or {}
    first_seen = item.get('_fallback_first_seen')
    return bool(first_seen and not abandonment(state, rule, at)
                and at < datetime.fromisoformat(first_seen) + timedelta(days=wait_days(rule)))


def confirm_return(event, event_name, api):
    if event_name != 'issues' or event.get('action', 'opened') != 'opened':
        return {'ok': True, 'step': 'done', 'text': '只在提交恢复原字幕组 Issue 时处理。'}
    parts = event['issue']['title'].removeprefix(TITLE_PREFIX).rsplit(' ', 1)
    if len(parts) != 2 or not re.search(r'(?m)^\s*- \[[xX]\] ' + re.escape(CONFIRM) + r'\s*$', event['issue'].get('body') or ''):
        raise ValueError('请使用飞书里的确认入口，勾选后提交')
    rid, generation = parts
    aw = api.ar.aw
    rule = next((r for r in aw.load_config()['rules'] if r['id'] == rid), None)
    state = aw.load_state()
    record = tracking(state, rule) if rule else None
    if not record or record['generation'] != generation or not record['held']:
        raise ValueError('该确认已失效，或现有订阅不再对应原字幕组')
    record['approved'] = True
    aw.save_state(state)
    return {'ok': True, 'step': 'done', 'text': '已确认恢复原字幕组，下一轮监听会补发符合条件的原组资源。'}
