"""Render rule health, listening status and delivery history."""
from __future__ import annotations
from .rules import display_name
from .release_identity import canonical_episode
from .broadcast_news import note as broadcast_note, _signature as finale_signature
from .delete_confirmation import delete_url
from . import season_status, sequel, finale


def last_delivery(deliveries, rid):
    found = max(((k, v) for k, v in deliveries.items() if k.startswith(rid + '|') and not v.get('excluded_non_animation')),
                key=lambda entry: entry[1]['time'], default=None)
    if found is None:
        return '暂无记录'
    key, receipt = found
    episode = key.split('|', 2)[1]
    if not receipt.get('episode_known'):
        label = '集数待确认'
    elif episode == '合集':
        label = episode
    elif '-' in episode:
        label = f'第 {episode} 集（合集）'
    else:
        label = f'第 {episode} 集'
    variant = receipt.get('variant') or ('字幕形式未标注' if 'variant' in receipt else '字幕形式未记录')
    fields = [receipt['time'], label, receipt.get('group') or '字幕组未识别', variant]
    if receipt.get('fallback'):
        fields.append('兜底')
    return ' · '.join(fields)


def render_watchlist(*, api) -> str:
    """把当前在追的番渲染成一份 Markdown 清单。返回正文。"""
    cfg = api.aw.load_config()
    st = api.aw.load_state()
    rules = cfg['rules']
    repository = api.os.environ.get('GITHUB_REPOSITORY', '')
    eps_map = st.get('episodes', {})
    out = ['# 我的追番列表', '', f"**已配置 {len({display_name(r) for r in rules})} 部番，共 {len(rules)} 条规则，其中 {sum((r.get('enabled', True) for r in rules))} 条监听中。**", '', f"兜底等待：{sum((not e.get('ready', False) for e in st.get('fallback_waiting', {}).values()))} 个集号", f"最近检查：{st.get('health', {}).get('last_check', '尚无记录')}", f"抓取状态：{st.get('health', {}).get('status', '待检查')}；连续失败：{st.get('health', {}).get('failures', 0)} 次", f"最近成功推送：{st.get('health', {}).get('last_delivery', '尚无记录')}；待重试：{len(st.get('pending_notifications', {}))} 条", '', '| 番剧 | 状态 | 字幕组 | 正片进度 | 集号数 | 最近推送 | 说明 |', '|---|---|---|---|---|---|---|']
    for r in rules:
        rid = r.get('id') or ''
        eps: set[str] = set()
        for k in eps_map:
            if not k.startswith(rid + '|'):
                continue
            parts = k.split('|')
            for cand in (parts[1], parts[2] if len(parts) > 2 else ''):
                if cand and api.re.fullmatch('\\d{1,3}(?:-\\d{1,3})?', cand):
                    eps.add(cand)
                    break
        eps = sorted(eps, key=api.ep_sort_key)
        if eps:
            latest = f'第 {eps[-1]} 集' + ('（合集）' if '-' in eps[-1] else '')
        else:
            latest = '暂时没有'
        grp = ' / '.join(r.get('group') or []) or '任意字幕组'
        name = display_name(r)
        notes = []
        completed = season_status.confirmed(st, rid, r)
        info = st.get('broadcast_news', {}).get(rid, {})
        profile = info.get('profile', {}) if info.get('signature') == finale_signature(r) else {}
        part = finale.part_for(st, r)
        total = season_status.final_episode(st, rid, r, completed) if completed else profile.get('total')
        if part and total and total <= part['episode']:
            total = None
        if not completed and info.get('decision') == 'conflict':
            total = None
            notes.append('集数来源冲突，待核实')
        if profile or completed or part:
            current = max((int(canonical_episode({'episode': ep.split('-')[-1]}, r, st.get('episode_maps', {}).get(rid, {}))) for ep in eps), default=0)
            latest = f"{current}/{total or '待定'}"
            if total and not completed:
                notes.append('总集数为预计值')
        schedule_note = season_status.note(st, r) if completed else broadcast_note(st, rid)
        if schedule_note:
            notes.append(schedule_note)
        next_season = sequel.current(st, r)
        if next_season:
            text = f"已官宣第{next_season['season']}季"
            notes.append(f"[{text}]({next_season['source']})")
            url = sequel.confirm_url(r, next_season, repository)
            if sequel.existing(rules, r, next_season['season']):
                notes.append('续季已订阅')
            elif url:
                notes.append(f'[确认追续季]({url})')
        rule_status = st.get('rule_health', {}).get(rid, {})
        notes.append('抓取：' + rule_status.get('status', '待检查'))
        if rule_status.get('ambiguous_episodes'):
            notes.append('需确认季度：' + ','.join(rule_status['ambiguous_episodes'][:5]))
        if r.get('season'):
            notes.append(f"只收第 {r['season']} 季")
        if r.get('note'):
            notes.append(r['note'][:24])
        delivery_text = last_delivery(st.get('deliveries', {}), rid)
        safe = lambda value: str(value).replace('|', '\\|').replace('\n', ' ')
        url = delete_url(r, repository)
        label = name + (f' · [删除]({url})' if url else '')
        status = '本季已完结·继续补档' if completed else '监听中'
        if part and not completed and finale.delivered(st, r, part['episode']):
            if st.get('broadcast_news', {}).get(rid, {}).get('observed_max', 0) <= part['episode']:
                status = '阶段完结·等待续播'
                notes.append(f"[{finale.part_text(part)}]({part['source']})")
        if not r.get('enabled', True):
            status = '已暂停（本季已完结）' if completed else '已暂停'
        out.append('| ' + ' | '.join(map(safe, [label, status, grp, latest, str(len(eps)), delivery_text, '、'.join(notes) or '—'])) + ' |')
    out += ['', '去重基线不等于全部消息已经送达；集号数不是全季总集数。', '',
            '## 管理追番', '',
            '- 删除：点击对应行的“删除”，核对番名、季度和字幕组，勾选后提交。',
            '- 删除成功后该行自动移除；已配置有效所有者令牌时永久清理本次删除 Issue，否则静默关闭。其他已完成操作关闭归档。',
            '- 暂停或恢复：新建 Issue 写“帮我暂停番名”或“帮我恢复番名”。',
            '- 添加追番：新建 Issue 写“帮我追番名”，按清单选择字幕组。',
            '- 同一番剧可配置多个字幕组规则，每行只管理对应字幕组。',
            '', '详细说明见 [使用说明](docs/usage.md)。', '']
    return '\n'.join(out) + '\n'


def write_watchlist(*, api) -> str:
    """写出「我的番剧.md」，返回文件路径。内容没变就不重写。"""
    text = api.render_watchlist()
    path = api.os.path.join(api.os.path.dirname(api.os.path.abspath(api.aw.CONFIG_PATH)), api.WATCHLIST_NAME)
    old = ''
    if api.os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                old = f.read()
        except Exception:
            old = ''
    if old != text:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path
    return path
