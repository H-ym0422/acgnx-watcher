"""Validate configuration before any network call or file mutation."""
import json
from pathlib import Path
import shutil


class ConfigError(ValueError):
    pass


def validate_config(cfg):
    if not isinstance(cfg, dict):
        raise ConfigError('config: 必须是对象')
    settings = cfg.get('settings', {})
    rules = cfg.get('rules', [])
    if not isinstance(settings, dict) or not isinstance(rules, list):
        raise ConfigError('settings 必须是对象，rules 必须是数组')
    ranges = {'interval_minutes': (1, 1440), 'request_timeout': (1, 300), 'retry': (1, 10),
              'push_min_interval_seconds': (0, 3600), 'poll_jitter_seconds': (0, 3600),
              'failure_alert_after': (1, 100), 'max_pushes_per_cycle': (1, 12),
              'send_budget_seconds': (120, 240), 'broadcast_news_check_hours': (1, 72)}
    for field, (lo, hi) in ranges.items():
        if field in settings and (type(settings[field]) is not int or not lo <= settings[field] <= hi):
            raise ConfigError(f'settings.{field}: 必须是 {lo}..{hi} 的整数')
    for field in ['resources_feishu_only', 'watch_global_feed', 'skip_traditional_only', 'broadcast_news_enabled', 'season_profiles']:
        if field in settings and type(settings[field]) is not bool:
            raise ConfigError(f'settings.{field}: 必须是布尔值')
    for field in ['proxy', 'title_prefix', 'webhook_url', 'pushplus_token', 'serverchan_sendkey',
                  'dingtalk_secret', 'feishu_secret', 'feishu_app_id', 'feishu_app_secret', 'feishu_chat_id']:
        if field in settings and not isinstance(settings[field], str):
            raise ConfigError(f'settings.{field}: 必须是字符串')
    sites = settings.get('extra_rss_sites', [])
    if not isinstance(sites, list) or any(x not in ('nyaa', 'mikan', 'anibt') for x in sites) or len(set(sites)) != len(sites):
        raise ConfigError('extra_rss_sites 仅允许 nyaa、mikan、anibt 且不能重复')
    if settings.get('first_run_mode', 'latest') not in ('latest', 'all', 'silent'):
        raise ConfigError('settings.first_run_mode: 仅支持 latest/all/silent')
    if settings.get('push_channel', 'auto') not in ('auto', 'webhook', 'pushplus', 'serverchan', 'feishu_app'):
        raise ConfigError('settings.push_channel: 不支持的推送渠道')
    ids = set()
    for i, rule in enumerate(rules):
        prefix = f'rules[{i}]'
        if not isinstance(rule, dict):
            raise ConfigError(f'{prefix}: 必须是对象')
        rid = rule.get('id')
        if not isinstance(rid, str) or not rid.strip() or '|' in rid:
            raise ConfigError(f'{prefix}.id: 必须是非空字符串且不能包含 |')
        if rid in ids:
            raise ConfigError(f'{prefix}.id: 重复 ID {rid}')
        ids.add(rid)
        for field in ['name', 'note', 'sequel_parent']:
            if field in rule and not isinstance(rule[field], str):
                raise ConfigError(f'{prefix}.{field}: 必须是字符串')
        for field in ['keywords', 'include_any', 'exclude_any', 'group', 'variant_prefer', 'broadcast_sources', 'broadcast_aliases']:
            value = rule.get(field, [])
            if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
                raise ConfigError(f'{prefix}.{field}: 必须是非空字符串组成的数组')
            if field == 'group' and any('|' in x for x in value):
                raise ConfigError(f'{prefix}.group: 组名不能包含 |')
        from .broadcast_news import safe_url
        subject_ids = rule.get('subject_ids', {})
        if not isinstance(subject_ids, dict) or any(k not in ('bangumi', 'anilist') or type(v) is not int or v <= 0 for k, v in subject_ids.items()):
            raise ConfigError(f'{prefix}.subject_ids: bangumi 和 anilist 必须为正整数')
        if 'cour_break' in rule:
            from datetime import date
            part = rule['cour_break']
            try:
                if (type(part['episode']) is not int or not 1 <= part['episode'] <= 9999
                        or not isinstance(part['source'], str) or not safe_url(part['source'])
                        or date.fromisoformat(part['resume_month'] + '-01').isoformat()[:7] != part['resume_month']):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                raise ConfigError(f'{prefix}.cour_break: 请填写阶段末集、复播月份 YYYY-MM 与 HTTPS 出处')
        if 'verified_finale' in rule:
            from datetime import date
            record = rule['verified_finale']
            try:
                if (not isinstance(record, dict) or type(record['episode']) is not int
                        or not 1 <= record['episode'] <= 9999 or not isinstance(record['title'], str)
                        or not isinstance(record['source'], str) or not safe_url(record['source'])):
                    raise ValueError
                if date.fromisoformat(record.get('aired_on', record['confirmed_on'])) > date.fromisoformat(record['confirmed_on']):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise ConfigError(f'{prefix}.verified_finale: 请核对番名、集号、确认日期与 HTTPS 出处')
        if any(not safe_url(url) for url in rule.get('broadcast_sources', [])):
            raise ConfigError(f'{prefix}.broadcast_sources: 必须是公开 HTTPS 地址')
        channels = rule.get('group_notice_sources', {})
        if not isinstance(channels, dict) or any(
            not isinstance(name, str) or not name.strip() or not isinstance(url, str) or not safe_url(url)
            for name, url in channels.items()
        ):
            raise ConfigError(f'{prefix}.group_notice_sources: 请按字幕组填写公开 HTTPS 公告页')
        for field in ['season', 'from_episode', 'season_start_episode']:
            value = rule.get(field, 0)
            if type(value) is not int or not 0 <= value <= 9999:
                raise ConfigError(f'{prefix}.{field}: 必须是 0..9999 的整数')
        if rule.get('nyaa_only') and rule.get('anibt_only'):
            raise ConfigError(f'{prefix}: nyaa_only 和 anibt_only 不能同时启用')
        for field in ['nyaa_only', 'anibt_only', 'enabled', 'fallback_any_group', 'allow_unmarked_season']:
            if field in rule and type(rule[field]) is not bool:
                raise ConfigError(f'{prefix}.{field}: 必须是布尔值')
    return cfg


def write_config(path, cfg):
    validate_config(cfg)
    path = Path(path)
    if path.exists():
        shutil.copyfile(path, str(path) + '.bak')
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)
