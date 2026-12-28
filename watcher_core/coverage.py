"""Compare recognized episode ranges within one subscription."""
import re
from .parsing import group_eq, _seen_pair
from .release_identity import numbers


def parts(ep):
    match = re.fullmatch(r'(OVA|OAD|特别篇|总集篇)?(\d{1,4}(?:-\d{1,4})?)', str(ep))
    if not match:
        return set()
    return {(match[1] or '') + f'{n:02d}' for n in numbers(match[2]) or ()}


def medium(item):
    title = item.get('title', '')
    if re.search(r'\b(?:blu[ -]?ray|bd(?:rip|remux|mv)?)\b', title, re.I):
        return 'bd'
    if re.search(r'\bweb[ .-]?(?:dl|rip)\b', title, re.I):
        return 'web'
    return ''


def compare(state, rule, item, key, *, sent_only=False):
    rid, ep, *group = key.split('|', 2)
    wanted = parts(ep)
    if not wanted:
        return None, False, ''
    history = state.get('deliveries', {})
    records = {} if sent_only else state.get('episodes', {})
    versions = {}
    sources = {}
    for old in records.keys() | history.keys():
        fields = old.split('|', 2)
        if len(fields) < 2 or fields[0] != rid:
            continue
        receipt = history.get(old, {})
        if receipt.get('fallback') and not item.get('_fallback'):
            continue
        if len(fields) == 3 and rule.get('group') and not item.get('_fallback'):
            if not group or not group_eq(fields[2], group[0]):
                continue
        pair = _seen_pair(records.get(old)) or _seen_pair(receipt.get('version'))
        if not pair:
            continue
        for n in wanted & parts(fields[1]):
            tier, rev = versions.get(n, pair)
            versions[n] = min(tier, pair[0]), max(rev, pair[1])
            sources.setdefault(n, set()).add(receipt.get('medium'))
    missing = wanted - versions.keys()
    if missing:
        label = '、'.join(sorted(missing, key=lambda v: int(v.lstrip('OVAD特别篇总集')))) if versions else ''
        return None, False, label
    prior = max(t for t, _ in versions.values()), min(r for _, r in versions.values())
    upgrade = medium(item) == 'bd' and any('web' in s and 'bd' not in s for s in sources.values())
    return prior, upgrade, ''
