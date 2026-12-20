import unittest
from chalmiere_monitor import parse_japan_product, product_events, reconcile_japan, deliver_japan_pending

CODE = "BL645X04C"
URL = "https://shop.axesfemme.com/brandproduct/chalmiere/0/BL645X04C/"
PINK = CODE + "2830001654067"
DARK = CODE + "2830001933476"

def row(variant, color, status, cart=False, size="F"):
    button = ('<a id="ctl00_ContentPlaceHolder1_rAddCartVariationList_ctl02_lbCartAddVariationList" '
              'href="javascript:__doPostBack(\'cart\',\'\')">カートに入れる</a>') if cart else ""
    return (f'<li class="multiVariation__inner" id="{variant}"><p class="variationName">{color}</p>'
            f'<p class="_valText">{size}</p><p class="_stockText"><span>{status}</span></p>'
            f'{button}<input type="hidden" id="x_hfProductId" value="{CODE}"/>'
            f'<input type="hidden" id="x_hfVariationId" value="{variant}"/></li>')

def parse(*rows):
    return parse_japan_product(CODE, URL, '<h3 class="productName">キラキラリボンリング</h3>' + ''.join(rows))

class JapanStockTest(unittest.TestCase):
    def setUp(self):
        self.pink = row(PINK, "ピンク", "在庫あり", True)
        self.absent = parse(self.pink)
        self.out = parse(self.pink, row(DARK, "濃ピンク", "SOLD OUT"))
        self.in_stock = parse(self.pink, row(DARK, "濃ピンク", "在庫あり", True))

    def types(self, a, b):
        return [x["type"] for x in product_events(CODE, a, b)]

    def test_early_new_sku_and_later_refill(self):
        events = product_events(CODE, self.absent, self.out)
        self.assertEqual([(e["type"], e["sku"], e["note"]) for e in events],
                         [("NEW_SKU", "濃ピンク / F", "售罄")])
        self.assertEqual(self.types(self.out, self.out), [])
        self.assertEqual(self.types(self.out, self.in_stock), ["RESTOCK"])

    def test_new_buyable_is_not_a_refill(self):
        self.assertEqual(self.types(self.absent, self.in_stock), ["NEW_SKU"])
        self.assertEqual(self.types(self.in_stock, self.out), ["SOLD_OUT"])

    def test_no_cart_or_conflicting_markup_does_not_clear(self):
        for stock, cart in [("在庫あり", False), ("SOLD OUT", True), ("販売開始前", False)]:
            status = parse(self.pink, row(DARK, "濃ピンク", stock, cart))
            self.assertIsNone(status["variants"][DARK]["buyable"])
            self.assertEqual(self.types(self.in_stock, status), [])

    def test_sizes_dont_bleed(self):
        opts = parse(row(PINK, "ピンク", "在庫あり", True, "M"),
                     row(DARK, "ピンク", "SOLD OUT", False, "L"))
        self.assertEqual([(v["label"], v["buyable"]) for v in opts["variants"].values()],
                         [("ピンク / M", True), ("ピンク / L", False)])

    def test_baseline_silent_and_unreadable_variant_not_erased(self):
        initial = reconcile_japan(None, {CODE: self.in_stock}, catalog_codes=[CODE, "OTHER"])
        self.assertEqual(initial["pending"], {})
        self.assertEqual(initial["baseline_unparsed"], ["OTHER"])
        next_state = reconcile_japan(initial, {CODE: self.absent})
        self.assertEqual(next_state["pending"], {})
        self.assertTrue(next_state["products"][CODE]["variants"][DARK]["buyable"])
        self.assertEqual(reconcile_japan(next_state, {CODE: self.out})["pending"][CODE+":"+DARK+":stock"]["type"], "SOLD_OUT")

    def test_refill_never_overtakes_failed_new_sku_notice(self):
        first = reconcile_japan(None, {CODE: self.absent})
        second = reconcile_japan(first, {CODE: self.out})
        third = reconcile_japan(second, {CODE: self.in_stock})
        sent = []
        def fail_new(kind, events):
            sent.append((kind, events[0].get("note")))
            return kind != "NEW_SKU"
        deliver_japan_pending(third["pending"], {CODE: self.in_stock}, fail_new)
        self.assertEqual(sent, [("NEW_SKU", "可购")])
        sent.clear()
        deliver_japan_pending(third["pending"], {CODE: self.in_stock},
                              lambda kind, events: not sent.append(kind))
        self.assertEqual(sent, ["NEW_SKU", "RESTOCK"])
        self.assertEqual(third["pending"], {})

    def test_invalid_pages_rejected(self):
        for html in ("<html>404</html>", '<h3 class="productName">x</h3>'+row(PINK, "", "在庫あり", True)):
            with self.assertRaises(ValueError):
                parse_japan_product(CODE, URL, html)
        with self.assertRaises(ValueError):
            parse_japan_product(CODE, "https://axesfemme-kawaii.com/", self.pink)

    def test_real_fixtures_when_present(self):
        from pathlib import Path
        for f, code, expected in [
            ("ring.html", CODE, {"ピンク / F": True, "濃ピンク / F": True, "イエロー / F": False}),
            ("boots.html", "TL623X02C", {"茶 / M": True, "茶 / L": True}),
            ("cross.html", "BL645X10C", {"黒 / F": True}),
        ]:
            if not Path(f).exists():
                continue
            product = parse_japan_product(code, URL.replace(CODE, code), Path(f).read_text())
            got = {v["label"]:v["buyable"] for v in product["variants"].values()}
            self.assertEqual({k:got[k] for k in expected}, expected)

if __name__ == "__main__":
    unittest.main()
