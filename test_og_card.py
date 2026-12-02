"""Offline coverage for the daily share image."""
from datetime import datetime
from unittest import TestCase, main
from unittest.mock import patch

import og_card


class ShareCardTest(TestCase):
    def test_edition_share_uses_no_endpoint_or_proxy_figures(self):
        with (patch("urllib.request.urlopen", side_effect=AssertionError("network")),
              patch.object(og_card, "render_share", return_value=True) as render):
            self.assertTrue(og_card.render_edition_share("docs/share.png", datetime(2026, 12, 2)))
        render.assert_called_once_with("docs/share.png", None, None, None, None,
                                       "Edition · 02 Dec 2026")

    @patch("PIL.ImageDraw.Draw")
    @patch("PIL.Image.new")
    def test_figures_unavailable_is_not_a_zero_trade_claim(self, new_image, draw):
        self.assertTrue(og_card.render_edition_share("docs/share.png", datetime(2026, 12, 2)))
        text = [call.args[1] for call in draw.return_value.text.call_args_list]
        self.assertIn("PERFORMANCE FIGURES UNAVAILABLE", text)
        self.assertNotIn("no closed trades in this window", text)
        self.assertNotIn("CLOSED TRADES", text)
        self.assertNotIn("WIN RATE", text)
        self.assertNotIn("MAX DRAWDOWN", text)
        new_image.assert_called_once_with("RGB", (1200, 630), og_card.BG)
        new_image.return_value.save.assert_called_once_with("docs/share.png", "PNG", optimize=True)

    @patch("PIL.ImageDraw.Draw")
    @patch("PIL.Image.new")
    def test_known_empty_window_can_still_say_there_are_no_closed_trades(self, _new, draw):
        self.assertTrue(og_card.render_share("docs/share.png", None, 0, None, None))
        text = [call.args[1] for call in draw.return_value.text.call_args_list]
        self.assertIn("no closed trades in this window", text)
        self.assertIn("CLOSED TRADES", text)
        self.assertNotIn("PERFORMANCE FIGURES UNAVAILABLE", text)


if __name__ == "__main__":
    main()
