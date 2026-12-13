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
