import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lizlisa_monitor as monitor

CODE = "461-7401-0"
URL = monitor.PRODUCT_URL_TEMPLATE.format(CODE)
WHITE, BLACK, PINK = "ホワイト(101)", "ブラック(104)", "ピンク(110)"


def buy(i, *, extra=""):
    return (f'<input type="image" name="varno_{i}" src="/btn/AdditionalImageInCartButton.gif" '
            f'alt="カートに入れる" {extra}>')


def reminder(i, *, code=CODE):
    return (f'<a href="/fs/lizlisaadmin/ArrivalInformationEntry.html?goods={code}&amp;variation={i}">'
            '<img alt="入荷お知らせメール"></a>')


def page(*rows, code=CODE):
    return (f'<h1 class="itemTitle">Coat</h1><p>商品番号　{code}</p>'
            '<input type="hidden" name="goodsId" value="3901">'
            '<table class="FS2_additional_image_tableVariation_table">'
            + "".join(f'<tr><th scope="row">{size}</th><td>{colour}</td><td>{control}</td></tr>'
                      for size, colour, control in rows)
            + '</table>')


MIXED = page(("Free", WHITE, reminder("1_1")), ("", BLACK, buy("2_1")),
             ("", PINK, reminder("3_1")))


class PurchaseRows(unittest.TestCase):
    def observed(self, markup):
        return monitor.observed_skus(monitor.parse_product(markup))

    def test_461_7401_0_mixed(self):
        self.assertEqual(self.observed(MIXED), {WHITE: True, BLACK: False, PINK: True})

    def test_all_reminders(self):
        self.assertEqual(self.observed(page(("Free", WHITE, reminder("1_1")),
                                            ("", BLACK, reminder("2_1")),
                                            ("", PINK, reminder("3_1")))),
                         {WHITE: True, BLACK: True, PINK: True})

    def test_same_colour_different_sizes(self):
        self.assertEqual(self.observed(page(("M", WHITE, buy("1_1")), ("L", WHITE, reminder("1_2")))),
                         {f"{WHITE} / M": False, f"{WHITE} / L": True})

    def test_literal_sold_out(self):
        self.assertEqual(self.observed(page(("Free", WHITE + "<span> / SOLD OUT</span>", ""))),
                         {WHITE: True})

    def test_malformed_hidden_conflicting_or_wrong_product_controls(self):
        self.assertEqual(self.observed(page(
            ("Free", WHITE, buy("1_1", extra="disabled")),
            ("", BLACK, buy("2_1") + reminder("2_1")),
            ("", PINK, reminder("3_1", code="461-7402-0")),
        )), {})
        self.assertEqual(self.observed(page(("Free", WHITE, "<input type='hidden' name='cnt'>"))), {})
        self.assertEqual(self.observed("<title>PageNotFound</title>"), {})
        self.assertEqual(self.observed(page(("Free", WHITE, buy("1_1")),
                                            ("", WHITE, reminder("1_1")))), {})

    def test_wrong_product_is_not_a_success(self):
        with patch.object(monitor, "fetch_page_with_retry", return_value=page(("Free", WHITE, buy("1_1")),
                                                                            code="461-7402-0")):
            self.assertEqual(monitor.check_product(URL), (URL, None))


class Workflow(unittest.TestCase):
    def test_first_observation_unknown_and_subsequent_changes(self):
        with tempfile.TemporaryDirectory() as td:
            current = [MIXED]
            with patch.object(monitor, "STATE_FILE", str(Path(td) / "state.json")), \
                 patch.object(monitor.sys, "argv", ["lizlisa_monitor.py", "--once"]), \
                 patch.object(monitor, "discover_product_urls", return_value=[URL]), \
                 patch.object(monitor, "fetch_page_with_retry", side_effect=lambda _: current[0]), \
                 patch.object(monitor, "notify_events") as notify:
                monitor.save_state({URL: {"name": "Coat", "skus": {WHITE: False, BLACK: False, PINK: False}},
                                    "_seen_urls": [URL]})
                monitor.main()
                notify.assert_not_called()
                self.assertEqual(monitor.load_state()[URL]["skus"], {WHITE: True, BLACK: False, PINK: True})
                current[0] = page(("Free", WHITE, ""), ("", BLACK, buy("2_1")))
                monitor.main()
                notify.assert_not_called()
                self.assertEqual(monitor.load_state()[URL]["skus"], {WHITE: True, BLACK: False, PINK: True})
                current[0] = page(("Free", WHITE, buy("1_1")), ("", BLACK, reminder("2_1")))
                monitor.main()
                events = notify.call_args.args[0]
                self.assertEqual([(e["type"], e["sku"]) for e in events],
                                 [("RESTOCK", WHITE), ("SOLD_OUT", BLACK)])
                notify.reset_mock()
                monitor.main()
                notify.assert_not_called()
                current[0] = "<title>PageNotFound</title>"
                monitor.main()
                notify.assert_not_called()
                self.assertEqual(monitor.load_state()[URL]["skus"], {WHITE: False, BLACK: True, PINK: True})


if __name__ == "__main__":
    unittest.main()
