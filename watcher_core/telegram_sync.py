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
    try:
        if not exchange("notify", id=key, text=text):
            raise RuntimeError()
    except Exception as exc:
        logging.warning("Telegram 镜像投递失败，不影响主渠道：%s", type(exc).__name__)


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
            if request.mode not in ("history", "resend"):
                publish()
            msg = "已执行\n" + request.summary()
            if request.mode in ("search", "history", "resend", "reset"):
                msg += "\n" + result["text"][:3000]
        else:
            msg = "执行未成功，请查看追番清单和工作流。"
    except ValueError as exc:
        msg = "指令未完成：" + str(exc)[:400]
    except Exception:
        msg = "执行或保存失败，请先核对清单再决定是否重试。"
    exchange("finish", id=task["id"], text=msg)
