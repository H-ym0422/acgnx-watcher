"""Mirror successful notifications and run confirmed Telegram commands."""
import hashlib
import json
import logging
import os
import urllib.parse
import urllib.request

ENDPOINT = "https://hym-private-bot-0422.yimingh283.workers.dev/sync"


def exchange(action, **data):
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"audience": ENDPOINT})
    auth = {"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
    with urllib.request.urlopen(urllib.request.Request(url, headers=auth), timeout=6) as r:
        token = json.load(r)["value"]
    req = urllib.request.Request(ENDPOINT, data=json.dumps(dict(action=action, **data)).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "User-Agent": "ACGNX-Watcher/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def mirror(title, body):
    if os.getenv("HYM_SYNC") != "1" or os.getenv("GITHUB_REPOSITORY") != "H-ym0422/acgnx-watcher":
        return
    text = title + "\n" + body
    key = hashlib.sha256(text.encode()).hexdigest()
    if title.startswith("【"):
        lines = [line.strip() for line in body.splitlines() if line.strip() and line.strip() != title.strip()]
        text = title.strip() + ("\n\n" + "\n".join(lines) if lines else "")
    try:
        if not exchange("notify", id=key, text=text):
            raise RuntimeError()
    except Exception as exc:
        logging.warning("Telegram 镜像投递失败，不影响主渠道：%s", type(exc).__name__)


def reply(request, result):
    labels = {"add": "已追番", "del": "已删除", "pause": "已暂停", "resume": "已恢复",
              "edit": "已修改", "search": "资源查询", "history": "推送历史",
              "reset": "已重置", "resend": "已补发"}
    name = request.term + (f" 第{request.season}季" if request.season else "")
    lines = [f"【{labels[request.mode]}】{name}"]
    if request.published:
        lines.append(f"发布日期：{request.published}")
    if request.floor:
        end = request.end
        scope = f"第{request.floor}集"
        if end and end != request.floor:
            scope += f"至第{end}集"
        elif not end and request.mode in ("search", "add", "edit"):
            scope += "起"
        lines.append(scope)
    if request.groups or request.any_group:
        lines.append("字幕组：" + ("任意" if request.any_group else "、".join(request.groups)))
    if request.mode == "add":
        lines.append("历史资源：" + {"none": "不回溯", "latest": "仅最新一集"}.get(request.backfill, "全部回溯"))
        lines.append("仅收指定组" if request.strict_group else "其他组：逐集等待 7 天")
    if request.mode in ("search", "history", "resend", "reset"):
        body = result["text"].removeprefix(request.summary() + "\n\n").strip()
        if request.mode == "history" and body.startswith(name + " · 推送历史\n"):
            body = body.split("\n", 1)[1]
        if request.mode == "search":
            blocks = result.get("telegram_blocks", [body])
        else:
            blocks = body.splitlines()
        lines.append("")
        for block in blocks:
            if len("\n".join(lines + [block])) > 2800:
                lines.append("内容较多，请指定集数继续查询。")
                break
            lines.append(block)
    return "\n".join(lines)


def process():
    import issue_commands as api
    from watcher_core.remote_checkpoint import publish
    from watcher_core.natural_language import parse
    from watcher_core.issue_natural import handle
    task = exchange("poll")
    print("Telegram sync connected")
    if not task:
        return
    try:
        title = task["title"]
        if title.startswith(("给我找 推送历史", "给我找 补发", "给我找 重置")):
            title = title[4:].strip()
        request = parse(title)
        if not request or request.mode not in ("add", "del", "pause", "resume", "edit", "search", "history", "resend", "reset"):
            raise ValueError("没有识别出追番指令，请写完整番名和操作。")
        if request.mode == "add" and not (request.groups or request.any_group):
            raise ValueError("请重新发送完整指令，并注明字幕组为某组或字幕组为任意。")
        if request.term.startswith("-"):
            raise ValueError("番名不能以短横线开头。")
        event = {"issue": {"title": title, "body": ""}, "repository": {"owner": {"login": "telegram-owner"}},
                 "sender": {"login": "telegram-owner"}}
        result = handle(request, event, "issues", api)
        if result["ok"]:
            if request.mode not in ("history", "resend", "search"):
                publish()
            msg = reply(request, result)
        else:
            msg = "执行未成功，请查看追番清单和工作流。"
    except ValueError as exc:
        msg = "指令未完成：" + str(exc)[:400]
    except Exception:
        msg = "执行或保存失败，请先核对清单再决定是否重试。"
    exchange("finish", id=task["id"], text=msg)
