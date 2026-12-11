from datetime import date
import hashlib
import re
from urllib.parse import urlencode

from .parsing import extract_season, norm
from .rules import append, base_name, display_name, normalized

SEASON = re.compile(r'第\s*([0-9一二三四五六七八九十]{1,3})\s*[期季]|(?<![A-Za-z])season\s*([0-9]{1,3})(?!\d)', re.I)
CONFIRMED = re.compile(r'制作(?:が|の)?\s*決定|製作決定|制作確定|确定制作|製作確定|正式官宣|放送(?:開始)?(?:日|時期|日時)?(?:も|が)?(?:決定|解禁)|放送開始|開播|开播|(?:announced|renewed)', re.I)
SEASONAL_SCHEDULE = re.compile(r'放送開始日|放送日時|开播日期|開播日期', re.I)
TITLE_PREFIX = '确认追续季 '
CONFIRM = '我确认添加这条续季订阅'


def title_hint(value):
    return bool(SEASON.search(value) and (CONFIRMED.search(value) or SEASONAL_SCHEDULE.search(value)))


def unseasoned(value):
    return SEASON.sub('', value).strip(' \t-–—:：()（）')


def rule_season(rule):
    return rule.get('season') or extract_season(base_name(rule)) or 1


def parse(text, url, aliases, current, at, source_identity=''):
    from . import broadcast_news as news
    aliases = [unseasoned(a) for a in aliases if unseasoned(a)]
    if not any(norm(a) in norm(text + ' ' + source_identity) for a in aliases):
        return None
    raw_date = news.FULL_DATE.search(text)
    try:
        published = date(*map(int, raw_date.groups())) if raw_date else None
    except ValueError:
        return None
    if published and published > at.astimezone(news.JST).date():
        return None
    matching = [m for m in SEASON.finditer(text)
                if news.episode_number(m[1] or m[2]) == current + 1]
    for m in matching:
        clause = re.split(r'[。！？!?]', text[m.end():m.end() + 155], maxsplit=1)[0]
        following = SEASON.search(clause)
        if following:
            clause = clause[:following.start()]
        prefix = text[max(0, m.start() - 38):m.start()]
        if (not (CONFIRMED.search(clause) or SEASONAL_SCHEDULE.search(clause)) or re.search(r'未発表|未确认|未官宣|噂|うわさ|传闻|传言|希望|予想|是否|のか|可能性|中止|キャンセル', clause + prefix)
                or (re.search(r'待定|未定', clause) and not re.search(r'制作(?:が|の)?決定|製作決定|正式官宣|确定制作', clause))
                or re.search(r'Blu-ray|DVD|上映会|上映イベント|再放送|劇場版|舞台化|コミックス|档期预测', clause, re.I)):
            continue
        launch = None
        for plan in matching:
            segment = re.split(r'[。！？!?]', text[plan.end():plan.end() + 155], maxsplit=1)[0]
            if not re.search(r'放送開始|播出|開播|开播|premiere', segment, re.I) or re.search(r'予定変更|延期|再放送|上映|未定|第\s*\d+\s*[話话集]', segment):
                continue
            slot = news.MONTH_DAY.search(segment)
            if not slot or not (slot[1] or published):
                continue
            year = int(slot[1]) if slot[1] else published.year + (int(slot[2]) < published.month - 6)
            try:
                launch = date(year, int(slot[2]), int(slot[3])).isoformat()
            except ValueError:
                continue
        return {'season': current + 1, 'source': url, 'published_on': published.isoformat() if published else '',
                'premiere': launch}
    return None


def merge(records):
    records = [record for record in records if record]
    recent = max(records, key=lambda r: (r['published_on'], bool(r.get('premiere'))), default=None)
    if recent and not recent.get('premiere'):
        dated = max((r for r in records if r.get('premiere')), key=lambda r: r['published_on'], default=None)
        if dated:
            recent = dict(recent, premiere=dated['premiere'], date_source=dated['source'])
    return recent


def current(state, rule):
    from . import broadcast_news as news, season_status
    rid = rule['id']
    if not season_status.confirmed(state, rid, rule):
        return None
    evidence = state.get('broadcast_news', {}).get(rid, {}).get('sequel')
    if (evidence and evidence.get('season') == rule_season(rule) + 1
            and news.safe_url(evidence.get('source'))):
        return evidence
    return None


def work_names(rule):
    return {normalized(norm(unseasoned(a))) for a in [base_name(rule), *rule.get('broadcast_aliases', [])] if unseasoned(a)}


def existing(rules, parent, season):
    names = work_names(parent)
    return next((r for r in rules if r.get('season') == season and
                 (r.get('sequel_parent') == parent['id'] or names & work_names(r))), None)


def issue_title(rule, evidence):
    return f"{TITLE_PREFIX}{rule['id']} 第{evidence['season']}季"


def target_name(rule, evidence):
    return display_name({'name': unseasoned(base_name(rule)), 'season': evidence['season']})


def confirm_url(rule, evidence, repository):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository or ''):
        return ''
    body = f"确认追番：{target_name(rule, evidence)}\n\n- [ ] {CONFIRM}"
    return f"https://github.com/{repository}/issues/new?" + urlencode({'title': issue_title(rule, evidence), 'body': body})


def notice_id(rule, evidence):
    return rule['id'] + '|' + str(evidence['season'])


def enqueue_notices(cfg, state, enqueue, repository):
    if not cfg['settings'].get('broadcast_news_enabled'):
        return
    for rule in cfg['rules']:
        if not rule.get('enabled', True):
            continue
        evidence = current(state, rule)
        if not evidence or existing(cfg['rules'], rule, evidence['season']):
            continue
        ident = notice_id(rule, evidence)
        url = confirm_url(rule, evidence, repository)
        if not url or ident in state.get('sequel_notifications', {}):
            continue
        groups = ' / '.join(rule.get('group') or []) or '任意字幕组'
        start = date.fromisoformat(evidence['premiere']) if evidence.get('premiere') else None
        premiere = f'{start.year}年{start.month}月{start.day}日' if start else '待定'
        body = (f"开播日期：{premiere}\n首选字幕组：{groups}\n官方消息：{evidence['source']}\n\n"
                f'要追这一季吗？登录 GitHub 后勾选并提交：\n{url}')
        if evidence.get('date_source') and evidence['date_source'] != evidence['source']:
            body += '\n开播日期出处：' + evidence['date_source']
        key = enqueue(state, rule['id'], '【续季消息】' + target_name(rule, evidence), body)
        state['pending_notifications'][key]['sequel_notice'] = ident


def notice_allowed(message, state, rule, rules=()):
    if not rule or not rule.get('enabled', True):
        return False
    evidence = current(state, rule)
    ident = message['sequel_notice']
    return bool(evidence and ident == notice_id(rule, evidence) and
                ident not in state.get('sequel_notifications', {}) and not existing(rules, rule, evidence['season']))


def follow(event, event_name, api):
    if event_name != 'issues' or event.get('action', 'opened') != 'opened':
        return {'ok': True, 'step': 'done', 'text': '只在提交确认续季 Issue 时处理。'}
    match = re.fullmatch(re.escape(TITLE_PREFIX) + r'(.+) 第(\d{1,3})季', event['issue']['title'])
    if not match or not re.search(r'(?m)^\s*- \[[xX]\] ' + re.escape(CONFIRM) + r'\s*$', event['issue'].get('body') or ''):
        raise ValueError('请使用飞书或追番清单的确认入口，勾选后提交')
    aw = api.ar.aw
    cfg, state = aw.load_config(), aw.load_state()
    parent = next((r for r in cfg['rules'] if r['id'] == match[1]), None)
    evidence = current(state, parent) if parent else None
    if not evidence or evidence['season'] != int(match[2]):
        raise ValueError('旧订阅已删除或续季尚未核实，请重新检查追番清单')
    name = target_name(parent, evidence)
    if existing(cfg['rules'], parent, evidence['season']):
        return {'ok': True, 'step': 'done', 'text': name + ' 已有订阅，无需重复添加。'}
    groups = list(parent.get('group') or [])
    terms = list(dict.fromkeys([unseasoned(base_name(parent)), *(unseasoned(k) for k in parent.get('keywords', []))]))
    aliases = list(dict.fromkeys([terms[0], *(unseasoned(a) for a in parent.get('include_any', [])),
                                  *(unseasoned(a) for a in parent.get('broadcast_aliases', []))]))
    rule = {'id': 'r-sequel-' + hashlib.sha256(notice_id(parent, evidence).encode()).hexdigest()[:20],
            'name': terms[0], 'season': evidence['season'], 'enabled': True, 'keywords': [k for k in terms if k],
            'include_any': [a for a in aliases if a], 'group': groups, 'fallback_any_group': True,
            'variant_prefer': list(parent.get('variant_prefer') or []), 'sequel_parent': parent['id']}
    if parent.get('group_notice_sources'):
        rule['group_notice_sources'] = parent['group_notice_sources']
    if not append(aw.CONFIG_PATH, rule):
        return {'ok': True, 'step': 'done', 'text': name + ' 已有订阅，无需重复添加。'}
    api.ar.write_watchlist()
    return {'ok': True, 'step': 'done', 'text': f'已添加 {name}，优先使用{" / ".join(groups) or "任意字幕组"}；其他字幕组需经你确认后切换。'}
