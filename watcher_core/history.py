"""Owner-requested operations on saved delivery receipts."""
import re
from .coverage import parts
from .matching import match_rule
from .parsing import extract_season, extract_variant, is_traditional_only, get_variant_tier, get_revision
from .rules import select_rule, normalized, base_name, display_name


def handle(request, event, event_name, api):
    if event_name != 'issues':
        return dict(ok=True, step='done', text='只处理新指令，不重复执行。')
    aw = api.ar.aw
    cfg = aw.load_config()
    rule = select_rule(cfg['rules'], request.term, request.season)
    if request.term != rule['id'] and normalized(request.term) != normalized(base_name(rule)):
        raise ValueError('请使用完整番名或唯一规则 ID。')
    rid = rule['id']
    ep = f'{request.floor:02d}' if request.floor else ''
    state = aw.load_state()

    def matches(key):
        fields = key.split('|')
        return len(fields) >= 2 and fields[0] == rid and (not ep or ep in parts(fields[1]))

    rows = sorted(((k, v) for k, v in state.get('deliveries', {}).items() if matches(k)),
                  key=lambda row: row[1].get('time', ''), reverse=True)
    if request.mode == 'history':
        lines = [f"{k.split('|')[1]} · {v.get('group') or '未知组'} · {v.get('variant') or '未标注'} · {v.get('time', '未知时间')}"
                 for k, v in rows]
        return dict(ok=True, step='query', text=display_name(rule) + ' · 推送历史\n' + ('\n'.join(lines) or '没有已送达记录。'))
    if request.mode not in ('resend', 'reset'):
        raise ValueError('未知操作')
    if not ep or not rule.get('enabled', True):
        raise ValueError('请指定正在监听的单集。')
    if request.mode == 'resend':
        if not rows:
            raise ValueError('没有可补发的送达记录。')
        key, record = rows[0]
        digest = record.get('btih', '')
        recovered = False
        if not digest and record.get('group') and len(parts(key.split('|')[1])) == 1:
            filters = dict(rule, group=[record['group']])
            candidates = [item for item in api.ar.search(base_name(rule))
                          if parts(item.get('episode')) == {ep} and match_rule(item, filters)
                          and extract_season(item['title']) in (None, rule.get('season') or 1)
                          and not is_traditional_only(extract_variant(item['title']))
                          and re.fullmatch('[a-fA-F0-9]{40}', item.get('btih', ''))]
            if candidates:
                best = min(candidates, key=lambda x: (get_variant_tier(x['title'], rule.get('variant_prefer') or []),
                                                       -get_revision(x['title'])))
                digest = best['btih']
                record = dict(record, variant=extract_variant(best['title']))
                recovered = True
        if not re.fullmatch('[a-fA-F0-9]{40}|[a-zA-Z2-7]{32}', digest or ''):
            raise ValueError('旧记录缺少可核实的磁力哈希，请重新查找资源。')
        title = '【手动补发】' + display_name(rule) + '｜' + key.split('|')[1]
        body = f"字幕组：{record.get('group') or '未知'}\n字幕形式：{record.get('variant') or '未标注'}\n磁力：magnet:?xt=urn:btih:{digest}"
        if recovered:
            body = '旧记录未保存哈希，以下是重新检索的同组同集版本。\n' + body
        ok, _ = aw.send_notification(title, body, dict(cfg['settings'], feishu_only=True))
        if not ok:
            raise ValueError('飞书补发未确认成功，请先核对聊天记录。')
        return dict(ok=True, step='done', text='已补发至飞书，去重记录不变。')
    keys = [(bucket, key) for bucket in ('episodes', 'deliveries', 'primary_episodes', 'fallback_waiting')
            for key in state.get(bucket, {}) if matches(key)]
    if any(len(parts(key.split('|')[1])) != 1 for _, key in keys):
        raise ValueError('包含该集的合集有共享记录，未重置；可改用补发。')
    if any(m.get('rule_id') == rid and (m.get('summary_delivery') or matches((m.get('delivery') or {}).get('state_key', '')))
           for m in state.get('pending_notifications', {}).values()):
        raise ValueError('该集或历史汇总仍待发送，未重置。')
    if not keys:
        raise ValueError('没有可重置的单集记录。')
    for bucket, key in keys:
        del state[bucket][key]
    aw.save_state(state)
    return dict(ok=True, step='done', text='已重置该集，下轮按当前订阅重新筛选。')
