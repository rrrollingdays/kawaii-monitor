"""Regression tests for five Shopify monitors' real main() entrypoints."""
import copy
import importlib
import json
import logging
import unittest
from unittest.mock import Mock, patch

from delist_guard import confirmed_keys
import shopify_delist as sd

BRANDS = ("andmary", "darich", "wego_whinny", "pium", "bubbles")


def product(handle, available=True):
    return {"handle": handle, "title": handle, "variants": [
        {"id": 1, "title": "pink / F", "available": available,
         "price": "1200", "compare_at_price": None}], "images": []}


class ShopifyEvidenceTests(unittest.TestCase):
    def test_site_specific_double_404(self):
        for domain, (marker,) in sd.NOT_FOUND.items():
            with self.subTest(domain=domain), patch.object(sd.time, "sleep"):
                url = "https://" + domain + "/products/old001"
                html = ("<title>404 Not Found</title><h1>" + marker + "</h1>").encode()
                with patch.object(sd, "_read", side_effect=[
                    (404, "text/javascript; charset=utf-8", b""),
                    (404, "text/html; charset=utf-8", html),
                ]) as read:
                    self.assertEqual(sd.probe_product({"url": url}), "DELISTED")
                    self.assertEqual([c.args[0] for c in read.call_args_list], [url + ".js", url])

    def test_unknown_transient_or_generic_404(self):
        url = "https://andmary.co.jp/products/old001"
        for bad in (None, (429, "application/json", b'{}'), (500, "text/html", b''),
                    (403, "text/html", b''), (404, "text/html", b'not found'),
                    (404, "text/javascript", b'{"errors":"unknown"}'),
                    (200, "text/html", b"<html>captcha</html>")):
            with self.subTest(bad=bad), patch.object(sd, "_read", return_value=bad) as read:
                self.assertEqual(sd.probe_product({"url": url}), "UNKNOWN")
                self.assertEqual(read.call_count, 1)
        with patch.object(sd.time, "sleep"), patch.object(sd, "_read", side_effect=[
                (404, "text/javascript", b""), (404, "text/html", b"<title>404 Not Found</title>")]):
            self.assertEqual(sd.probe_product({"url": url}), "UNKNOWN")

    def test_live_is_real_handle_and_variants(self):
        url = "https://andmary.co.jp/products/old001"
        js = json.dumps({"id": 1, "handle": "old001", "variants": [{"id": 1}]}).encode()
        with patch.object(sd, "_read", return_value=(200, "text/javascript", js)):
            self.assertEqual(sd.probe_product({"url": url}), "LIVE")
        with patch.object(sd, "_read", return_value=(200, "text/javascript", b'{"id":1,"handle":"other001","variants":[1]}')):
            self.assertEqual(sd.probe_product({"url": url}), "UNKNOWN")

    def test_alias_may_be_live(self):
        a = "https://piumofficial.com/products/old001"
        b = "https://piumofficial.com/products/old001-copy"
        with patch.object(sd.time, "sleep"), patch.object(sd, "_probe_url", side_effect=["DELISTED", "LIVE"]):
            self.assertEqual(sd.probe_product({"url": a, "urls": [a,b]}), "LIVE")

    def test_catalog_validation(self):
        self.assertTrue(sd.is_catalog_complete([product("a"), product("b")]))
        self.assertFalse(sd.is_catalog_complete([product("a"), product("a")]))
        self.assertFalse(sd.is_catalog_complete([product("a"), {}]))

    def test_catalog_alias_not_whole_style_missing(self):
        p = "https://piumofficial.com/products/"
        previous = {p + "old001": {"name": "old", "skus": {"pink/F": False}}}
        with patch.object(sd, "probe_product") as probe:
            final = copy.deepcopy(previous)
            sd.reconcile_shopify(previous, final, current={p + "old001-copy": {}},
                                 catalog_keys=[p + "old001-copy"], catalog_complete=True,
                                 key_to_url=lambda key:key, collapse_suffix=True, buyable=False,
                                 brand="pium", logger=logging.getLogger("test"), send_email=Mock())
            probe.assert_not_called()


class EntryPointTests(unittest.TestCase):
    def check_brand(self, name):
        m = importlib.import_module(name + "_monitor")
        by_url = name in {"pium", "bubbles"}
        prefix = m.BASE_URL + "/products/" if by_url else ""
        oldkey, livekey = prefix + "old001", prefix + "live001"
        flag = not by_url
        state = {
            oldkey: {"name": "old product", "skus": {"pink / F": flag}, "price": 1200},
            livekey: {"name": "live product", "skus": {"pink / F": flag}, "price": 1200},
            "_seen_urls" if by_url else "_seen": [oldkey, livekey],
        }
        fetch_name = "fetch_all_products" if by_url else "discover_products"
        original = m.load_state
        notify = Mock()
        email = Mock(return_value=False)
        data = [product("live001")]
        def load():
            return copy.deepcopy(state)
        def save(value):
            state.clear()
            state.update(copy.deepcopy(value))
        with (
            patch.object(m, "load_state", side_effect=load),
            patch.object(m, "save_state", side_effect=save),
            patch.object(m, fetch_name, side_effect=lambda: data),
            patch.object(m, "notify_events", notify),
            patch.object(m, "send_email", email),
            patch.object(m, "_delist_catalog_complete", False),
            patch("sys.argv", ["monitor.py"]),
            patch.object(sd, "probe_product", return_value="DELISTED") as probe,
        ):
            # Partial pagination/failed catalog: no evidence request or alert.
            m.main()
            probe.assert_not_called()
            email.assert_not_called()
            m._delist_catalog_complete = True
            # Three temporary failures cannot produce withdrawal alerts.
            probe.return_value = "UNKNOWN"
            for _ in range(3):
                m.main()
            email.assert_not_called()
            self.assertNotIn("old001", confirmed_keys(state))
            # A full catalog loss breaks even two previous explicit observations.
            probe.return_value = "DELISTED"
            m.main(); m.main()
            email.assert_not_called()
            data.clear()
            m.main()
            email.assert_not_called()
            data.append(product("live001"))
            # Confirm three new independent healthy runs; email failure retained.
            m.main(); m.main()
            email.assert_not_called()
            m.main()
            email.assert_called_once()
            self.assertIn("old001", confirmed_keys(state))
            self.assertTrue(state["_delist"]["records"]["old001"]["pending"])
            self.assertIn(oldkey, state)
            self.assertIn("old001", email.call_args.args[1])
            self.assertIn("pink / F", email.call_args.args[1])
            # Retry the failed email; once delivered never repeat while absent.
            email.return_value = True
            m.main()
            self.assertEqual(email.call_count, 2)
            self.assertFalse(state["_delist"]["records"]["old001"]["pending"])
            m.main()
            self.assertEqual(email.call_count, 2)
            notify.reset_mock()
            # Reappearance resumes ordinary inventory and is not an arrival.
            data.append(product("old001"))
            m.main()
            self.assertNotIn("old001", confirmed_keys(state))
            notify.assert_called_once()
            events = notify.call_args.args[0]
            self.assertIn("RESTOCK", [event["type"] for event in events])
            self.assertNotIn("NEW", [event["type"] for event in events])
            self.assertEqual(state[oldkey]["skus"]["pink / F"], flag)

    def test_andmary(self): self.check_brand("andmary")
    def test_darich(self): self.check_brand("darich")
    def test_wego_whinny(self): self.check_brand("wego_whinny")
    def test_pium(self): self.check_brand("pium")
    def test_bubbles(self): self.check_brand("bubbles")


if __name__ == "__main__":
    unittest.main()
