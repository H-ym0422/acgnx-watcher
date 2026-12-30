import unittest
from unittest.mock import patch
from watcher_core import telegram_sync as sync


class SyncTest(unittest.TestCase):
    @patch.dict("os.environ", HYM_SYNC="1", GITHUB_REPOSITORY="H-ym0422/acgnx-watcher")
    @patch.object(sync, "exchange", return_value=True)
    def test_mirror(self, exchange):
        sync.mirror("新番", "第3集")
        sync.mirror("新番", "第3集")
        self.assertEqual(exchange.call_args_list[0], exchange.call_args_list[1])
        self.assertEqual(exchange.call_args.kwargs["text"], "新番\n第3集")

    @patch.object(sync, "exchange", return_value={"id": 11, "title": "帮我追测试"})
    def test_no_group(self, exchange):
        sync.process()
        self.assertIn("注明字幕组", exchange.call_args.kwargs["text"])

    @patch("watcher_core.remote_checkpoint.publish")
    @patch("watcher_core.issue_natural.handle", return_value={"ok": True})
    @patch.object(sync, "exchange", return_value={"id": 12, "title": "帮我暂停测试"})
    def test_pause(self, exchange, handle, publish):
        sync.process()
        self.assertEqual(handle.call_args.args[0].mode, "pause")
        publish.assert_called_once()
        self.assertEqual(exchange.call_args.args[0], "finish")

    def test_readable_add_receipt(self):
        from watcher_core.natural_language import parse
        request = parse("帮我追冰之城墙，字幕组为桜都字幕组")
        msg = sync.reply(request, {"text": "调试输出"})
        self.assertIn("【已追番】冰之城墙", msg)
        self.assertIn("字幕组：桜都字幕组", msg)
        self.assertNotIn("调试输出", msg)
        self.assertNotIn("all", msg)

    def test_search_keeps_whole_links(self):
        from watcher_core.natural_language import parse
        request = parse("给我找冰之城墙第三集的资源")
        link = "magnet:?xt=urn:btih:" + "a" * 40
        blocks = ["03 · 桜都字幕组 · 简繁内封\n" + link, "04\nhttps://example.org/" + "a" * 2800]
        msg = sync.reply(request, {"text": request.summary(), "telegram_blocks": blocks})
        self.assertEqual(msg.count("冰之城墙"), 1)
        self.assertIn(link, msg)
        self.assertNotIn("example.org", msg)
        self.assertIn("指定集数", msg)

    @patch.dict("os.environ", HYM_SYNC="1", GITHUB_REPOSITORY="H-ym0422/acgnx-watcher")
    @patch.object(sync, "exchange", return_value=True)
    def test_notice_does_not_repeat_heading(self, exchange):
        sync.mirror("【运行提醒】", "【运行提醒】\n\n已恢复")
        self.assertEqual(exchange.call_args.kwargs["text"], "【运行提醒】\n\n已恢复")
