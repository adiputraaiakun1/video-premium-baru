import os
import tempfile
import unittest
from unittest import mock

import config
import handlers
import storage
import tokens


class TestPremiumBot(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_state_file = config.STATE_FILE
        config.STATE_FILE = os.path.join(self._tmpdir.name, "state_test.json")
        with storage.state_lock:
            storage.app_state["users"] = {}
            storage.app_state["last_batch"] = None
            storage.app_state["auto_process_seconds"] = 15
        with handlers.upload_lock:
            handlers.reset_draft_unlocked()
        handlers.set_bot_username("test_premium_bot")

    def tearDown(self):
        config.STATE_FILE = self._orig_state_file
        self._tmpdir.cleanup()

    def test_token_roundtrip_and_tamper(self):
        tok1 = tokens.encode_video_token(8658916296, 123, use_channel=False)
        tok2 = tokens.encode_video_token(8658916296, 123, use_channel=False)
        self.assertEqual(len(tok1), 36)
        self.assertNotEqual(tok1, tok2)
        self.assertEqual(tokens.decode_video_token(tok1), {"chat_id": 8658916296, "msg_id": 123, "use_channel": False})

        ch_tok = tokens.encode_video_token(-1001987654321, 99999, use_channel=True)
        self.assertEqual(tokens.decode_video_token(ch_tok), {"chat_id": -1001987654321, "msg_id": 99999, "use_channel": True})

        bad = tok1[:-1] + ("A" if tok1[-1] != "A" else "B")
        self.assertIsNone(tokens.decode_video_token(bad))
        self.assertIsNone(tokens.decode_video_token("video1"))

    def test_reject_wrong_role_token(self):
        orig_flag = config.ROLE_FLAG
        try:
            config.ROLE_FLAG = 0x00
            other = tokens.encode_video_token(8658916296, 55, use_channel=False)
        finally:
            config.ROLE_FLAG = orig_flag
        self.assertIsNone(tokens.decode_video_token(other))

    def test_batch_100_then_20_no_mix(self):
        sent_msgs = []
        sent_files = []
        orig_delay = config.BATCH_DELAY_SECONDS
        config.BATCH_DELAY_SECONDS = 0.0
        try:
            with mock.patch("tg_api.send_msg", side_effect=lambda cid, text, **kw: sent_msgs.append(text) or {"message_id": len(sent_msgs)}),                  mock.patch("tg_api.edit_msg", return_value={"message_id": 1}),                  mock.patch("tg_api.tg_send_file", side_effect=lambda cid, fn, fb, **kw: sent_files.append(fb.decode("utf-8"))):
                with handlers.upload_lock:
                    handlers.draft_upload["draft_id"] = "aaaa1111"
                    handlers.draft_upload["owner_chat_id"] = 8658916296
                    handlers.draft_upload["videos"] = [{"chat_id": 8658916296, "msg_id": 1000 + i} for i in range(100)]
                handlers.process_batch("aaaa1111", 8658916296, status_msg_id=10, trigger="manual")
                self.assertEqual(len(sent_msgs), 5)
                links = sent_files[0].splitlines()
                self.assertEqual(len(links), 100)
                self.assertEqual(len(set(links)), 100)

                sent_msgs.clear()
                sent_files.clear()
                with handlers.upload_lock:
                    handlers.draft_upload["draft_id"] = "bbbb2222"
                    handlers.draft_upload["videos"] = [{"chat_id": 8658916296, "msg_id": 2000 + i} for i in range(20)]
                handlers.process_batch("bbbb2222", 8658916296, status_msg_id=11, trigger="auto")
                self.assertEqual(len(sent_files[0].splitlines()), 20)
        finally:
            config.BATCH_DELAY_SECONDS = orig_delay

    def test_premium_delivery_caption_and_button(self):
        captured = []
        with mock.patch("tg_api.tg_api", side_effect=lambda m, p=None, **kw: captured.append((m, p)) or {"message_id": 77}):
            handlers.deliver_premium_video({"id": 123, "language_code": "id"}, {"chat_id": 8658916296, "msg_id": 9})
        self.assertEqual(captured[0][0], "copyMessage")
        params = captured[0][1]
        self.assertTrue(params["protect_content"])
        self.assertEqual(params["caption"], config.PREMIUM_CAPTION)
        kb = params["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(kb[0][0]["url"], "https://zonanyaman.web.id/filmku/premium.php?unlocked=1#katalogPremiumSection")


if __name__ == "__main__":
    unittest.main()
