"""Build user-facing release titles and notification bodies."""
from __future__ import annotations
from .rules import display_name


def build_push_content(item: dict, rule: dict, prefix: str, update: str='', *, api) -> tuple[str, str]:
    """返回 (标题, 正文)。
    标题保证单行 —— Server酱 / PushPlus 的标题都不允许出现换行。"""
    name = display_name(rule, item['title'][:60])
    src = api.actual_group(item) or '未识别'
    ep = item.get('episode') or ''
    rev = item.get('_rev', 1)
    completed = item.get('_completed_backfill')
    if item.get('_cour_text'):
        prefix = '【阶段完结】'
    elif item.get('_finale'):
        prefix = '【最终话】'
    elif completed:
        prefix = '【资源补档】'
    elif item.get('_sequel_special_news'):
        prefix = '【新番速递】'
    elif update:
        prefix = '【资源更新】'
    tag = f'（{update}）' if update and not item.get('_sequel_special_news') else ''
    special = ep.startswith(('OVA', 'OAD', '特别篇', '总集篇'))
    episode = ' ' + ep if special else f' 第{ep}集' if ep and ep != '合集' else (' 合集' if ep else '')
    if completed and special:
        label = ep[:3] + (' ' + ep[3:] if ep[3:] else '')
        episode = f'｜{label}'
        name = name if name.startswith('《') and name.endswith('》') else f'《{name}》'
    title = ' '.join(f'{prefix}{tag}{name}{episode}（{src}）'.split())[:120]
    lines = [item['_cour_text']] if item.get('_cour_text') else []
    if completed and ep.startswith(('总集篇', '特别篇')):
        lines.append(f'本季已完结，本次补档为{ep[:3]}。')
    elif completed:
        lines.append('本季已完结，本次补档为动画特别篇。' if special else
                     f'状态：本季已完结（最终第{completed:02d}集）；本条为补档资源。')
    want_list = [g for g in rule.get('group') or [] if not g.endswith('*')]
    if item.get('_variant'):
        lines.append(f"字幕形式：{item['_variant']}")
    else:
        lines.append('字幕形式：未标注，请查看发布说明')
    if rev > 1:
        lines.append(f'版本：v{rev}')
    if not ep:
        lines.append('集数：合集（标题有合集标记，未识别范围）' if api.RE_BATCH_HINT.search(item['title']) else '集数：暂未识别，请查看发布标题')
    elif special:
        if not completed:
            lines.append(f'类型：{ep}' if ep.startswith(('特别篇', '总集篇')) else f'集数：{ep}（动画特别篇）')
    elif '-' in ep:
        lines.append(f'集数：第 {ep} 集（合集/整季）')
    elif ep == '合集':
        lines.append('集数：合集（标题里没写具体范围）')
    else:
        if item.get('_finale'):
            lines.append(f"集数：第{ep}集（全{item['_finale']}集）")
            if item.get('_season_finished'):
                lines.append('本季已完结，继续监听补档、修正版和特别篇。')
        else:
            lines.append(f'集数：第 {ep} 集')
    if item.get('_new_episodes'):
        lines.append('新增集数：' + item['_new_episodes'])
    if item.get('size'):
        lines.append(f"大小：{item['size']}")
    if item.get('pub_dt'):
        lines.append(f"发布：{item['pub_dt']:%Y-%m-%d %H:%M}")
    lines.append(f'推送：{api.datetime.now(api.TZ8):%Y-%m-%d %H:%M}（北京时间）')
    if item.get('_fallback') and want_list:
        days = item.get('_fallback_days') or api.fallback_wait.WAIT_DAYS
        if item.get('_group_abandonment'):
            lines += ['', '字幕组公告：原组已明确说明不制作或停止制作本季。', item['_group_abandonment']]
        elif completed:
            lines += ['', f"补档兜底：已等待 {days} 天，现提供其他组补档；不代表指定组停更。"]
        else:
            lines += ['', f"兜底资源：已等满 {days} 天，仍未检测到「{'、'.join(want_list)}」的对应版本；不代表指定组停更。"]
    lines += ['', f"发布标题：{item['title']}"]
    if item.get('link'):
        lines.append(f"详情：{item['link']}")
    if item.get('magnet'):
        lines.append('磁力：')
        lines.append(item['magnet'])
    else:
        lines.append('（本条 RSS 未附带磁力，请点详情页获取）')
    if rule.get('note'):
        lines.append(f"备注：{rule['note']}")
    return (title, '\n'.join(lines))
