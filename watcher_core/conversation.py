"""Normalize common chat phrasing without inferring a target from past tasks."""
from datetime import date, datetime, timedelta, timezone
import re

CHINA = timezone(timedelta(hours=8))
DAY = r'今天|昨天|前天|\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{1,2}-\d{1,2}'


def wording(text):
    if re.search('删|取消订阅|移除|退订|补发|重置', text) and re.search('吗|能不能|可以|是否|[?？]|随便|任意一个|其中一个|不确定|不要|先别|暂不', text):
        raise ValueError('请确认后单独发送操作和完整番名或唯一规则 ID。')
    text = re.sub(r'^(?:麻烦你?|请你|能不能|可以)(?:帮我)?', '帮我', text)
    text = re.sub(r'(?:可以吗|好吗|吧|谢谢)[？?。！!]*$', '', text.rstrip('，。'))
    if re.search(r'不要删|别删|先不追|不要追|别追|不想追|不再追|先不加|不加番|不需要追|不订阅|别加|不要加|不删除|别取消|不要取消|不要暂停|别暂停|别改|不要改|不执行|先不删', text):
        raise ValueError('已保留原订阅。需要操作时请写明番名和要求。')
    match = re.fullmatch(r'(?:请)?(?:帮我|给我)?把(.+?)(加入追番列表|加入追番|加到追番列表|加到追番里|删掉|删除|移除|取消订阅|暂停追番|恢复追番)', text)
    if match:
        action = match[2]
        prefix = ('帮我追' if action.startswith('加') else '帮我暂停' if action.startswith('暂停')
                  else '帮我恢复' if action.startswith('恢复') else '帮我删除')
        return prefix + match[1]
    return text


def conditions(text, request):
    dates = list(re.finditer(r'(?:^|[，, ]|(?<=》))(' + DAY + r')(?:发布|更新)?(?:的)?', text))
    if dates:
        if request.mode != 'search' or len(dates) != 1:
            raise ValueError('日期仅用于查一天发布的资源，请写完整日期。')
        match = dates[0]
        value = match[1]
        if value in ('今天', '昨天', '前天'):
            request.published = datetime.now(CHINA).date() - timedelta(days=('今天', '昨天', '前天').index(value))
        else:
            try:
                request.published = date(*map(int, re.findall(r'\d+', value)))
            except ValueError:
                raise ValueError('请检查发布日期。') from None
        text = text[:match.start()] + text[match.end():]
    if re.search(r'今天|昨天|前天|明天|下周|\d+月\d+日|\d{4}[-/]\d+[-/]\d+', text):
        raise ValueError('请用「查昨天的《番名》」或「查2026年12月30日的《番名》」。')
    text = re.sub(r'(?<![A-Za-z0-9])S(\d{1,2})(?:E(?:P)?(\d+))?(?![A-Za-z0-9])',
                  lambda m: f'第{m[1]}季' + (f'第{m[2]}集' if m[2] else ''), text, flags=re.I)
    text = re.sub(r'(?<![A-Za-z0-9])EP(\d+)(?![A-Za-z0-9])', r'第\1集', text, flags=re.I)
    text = re.sub(r'从(\d+)(集|话)(起|开始)', r'从第\1\2\3', text)
    text = re.sub(r'[，,]\s*(?:只追最新的|只要最新的)', '，只看最新', text)
    text = re.sub(r'[，,]\s*(?:不补历史|不用补旧集|只看新集)', '，不回溯', text)
    text = re.sub(r'[，,]\s*(?:字幕组不限|字幕组任意|哪个组都行)', '，字幕组为任意', text)
    text = re.sub(r'[，,]\s*(优先用|优先|用|只要|只收|只看|只用)([^，,]+?)(?:的资源|的版本)?(?=[，,]|$)',
                  lambda m: m[0] if m[2] in ('最新', '新集') or '最新一集' in m[2] or '最新集' in m[2]
                  else ('，不兜底' if m[1].startswith('只') else '') + '，字幕组为' + m[2], text)
    wait = r'[，,]\s*(?:逐集|每集)?等(?:待)?\s*(?:7\s*天|七天|一周)(?:后)?(?:再)?(?:用其他组)?(?:兜底)?(?=[，,]|$)'
    if re.search(wait, text):
        if request.mode != 'add' or re.search('不兜底|不要其他组|不接受其他组', text):
            raise ValueError('逐集等七天后兜底仅用于普通加番，不能同时限定只收一组。')
        text = re.sub(wait, '', text)
    if re.search(r'等.{0,8}[天周日]|(?<!不)兜底|不要用|不要(?!历史|其他组)|别用|不要选|排除|不要推|不想要|字幕组为(?:不要|不选|别)', text):
        raise ValueError('请明确想收的组。普通加番可写「优先桜都字幕组，等七天」或「只收桜都字幕组」。')
    if len(re.findall(r'字幕组\s*(?:改为|换成|为|是|用|选|优先|[:：])', text)) > 1:
        raise ValueError('请一次写清字幕组，多组用顿号隔开。')
    return text
