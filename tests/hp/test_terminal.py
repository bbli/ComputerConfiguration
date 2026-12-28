"""Origin keyboard adaptation preserves framing, paste and modern mappings."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".local/share/hp"))
from hp_lib.terminal import InputDecoder, KEYBOARD_QUERY


class TestOriginKeyboard(unittest.TestCase):
    def test_legacy_da_converts_alt_enter_after_response_settles(self):
        decoder = InputDecoder()
        with patch("hp_lib.terminal.time.monotonic", return_value=10.0):
            self.assertEqual(decoder.feed(b"\x1b[?1;2c"), [])
            self.assertEqual(decoder.feed(b"\x1b\r"), [("input", b"\x1b\r")])
        with patch("hp_lib.terminal.time.monotonic", return_value=10.2):
            self.assertEqual(decoder.feed(b"\x1b\r"), [("input", b"\x1b[13;3u")])

    def test_zero_flags_convert_fragmented_alt_enter(self):
        decoder = InputDecoder()
        self.assertEqual(decoder.feed(b"\x1b[?"), [])
        self.assertEqual(decoder.feed(b"0u\x1b"), [])
        self.assertEqual(decoder.feed(b"\r"), [("input", b"\x1b[13;3u")])

    def test_kitty_reply_wins_over_da_in_either_order(self):
        for reply in (b"\x1b[?1;2c\x1b[?7u", b"\x1b[?7u\x1b[?1;2c"):
            decoder = InputDecoder()
            with patch("hp_lib.terminal.time.monotonic", return_value=10.0):
                self.assertEqual(decoder.feed(reply), [])
            with patch("hp_lib.terminal.time.monotonic", return_value=11.0):
                self.assertEqual(decoder.feed(b"\x1b\r"), [("input", b"\x1b\r")])
                self.assertEqual(decoder.feed(b"\x1b[13;3u"), [("input", b"\x1b[13;3u")])

    def test_unknown_origin_and_unrelated_replies_do_not_convert(self):
        decoder = InputDecoder()
        self.assertEqual(decoder.feed(b"\x1b[1;2R\x1b]10;rgb:0000/0000/0000\x07"), [])
        self.assertEqual(decoder.feed(b"\x1b\r"), [("input", b"\x1b\r")])

    def test_paste_is_opaque_and_cannot_change_keyboard_evidence(self):
        decoder = InputDecoder()
        decoder.feed(b"\x1b[?0u")
        paste = b"\x1b[200~hello\x1b\r\x1b[?7u\x1b[201~"
        actions = decoder.feed(paste)
        self.assertEqual(b"".join(payload for _, payload in actions), paste)
        self.assertEqual(decoder.keyboard_flags, 0)
        self.assertEqual(decoder.feed(b"\x1b\r"), [("input", b"\x1b[13;3u")])

    def test_new_attachment_does_not_reuse_origin_evidence(self):
        first = InputDecoder()
        first.feed(b"\x1b[?0u")
        second = InputDecoder()
        self.assertEqual(second.feed(b"\x1b\r"), [("input", b"\x1b\r")])
        self.assertEqual(KEYBOARD_QUERY, b"\x1b[?u\x1b[c")

    def test_other_keys_and_incomplete_escape_are_unchanged(self):
        decoder = InputDecoder()
        decoder.feed(b"\x1b[?0u")
        raw = b"abc\x03\x04\r\n\x1b[13;2u"
        self.assertEqual(b"".join(payload for _, payload in decoder.feed(raw)), raw)
        self.assertEqual(decoder.feed(b"\x1b["), [])
        self.assertEqual(decoder.flush_escape(), [("input", b"\x1b[")])


if __name__ == "__main__":
    unittest.main()
