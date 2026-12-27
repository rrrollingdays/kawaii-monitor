"""Offline entrypoint regressions for Japanese HTML monitor delist integrations."""
import unittest
from unittest.mock import patch
import copy
import sys
from contextlib import ExitStack
import amerge_pm_monitor as amerge
import evelyn_monitor as evelyn
import grl_monitor as grl
import lizlisa_monitor as liz
from delist_html_evidence import evidence_kind


ERRORS = {
    "amerge": (404, "<title>｜PMbox P&amp;M OFFICIAL ONLINE STORE</title><p>ご指定の商品は販売終了か、ただ今お取扱いできない商品です。</p>"),
    "evelyn": (200, "<title>Not Found｜evelyn（エブリン）公式通販サイト</title><p>ご指定の商品が見つかりませんでした。</p><p>URLのご指定に誤りがあるか、更新等に伴い削除されてしまった可能性があります。</p>"),
    "grl": (404, "<title>エラー | レディースファッション通販のグレイル(GRL)【公式】</title><h1>商品が存在しません</h1><p>申し訳ございませんが、お探しの商品は存在しません。</p><li>・商品の取り扱いが終了している</li>"),
    "lizlisa": (404, "<title>PageNotFound</title><h1>PageNotFound</h1><p>ページが見つかりません。</p>"),
}


class HtmlDelistTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(sys, "argv", ["monitor"]))
        self.stack.enter_context(patch("time.sleep", lambda _: None))

    def test_exact_official_marker_only(self):
        url = "https://example.jp/item/a"
        for brand, (status, body) in ERRORS.items():
            with self.subTest(brand=brand):
                self.assertEqual(evidence_kind(brand, url, status, url, body), "DELISTED")
                self.assertEqual(evidence_kind(brand, url, 429, url, body), "UNKNOWN")
                self.assertEqual(evidence_kind(brand, url, status, url + "/redirect", body), "UNKNOWN")
                self.assertEqual(evidence_kind(brand, url, 404, url, "<title>Not found</title>"), "UNKNOWN")

    def main_harness(self, monitor, state, discover_name, discover, details=None):
        out = {"state": state, "mail": [], "events": [], "probe": [], "result": True, "status": "DELISTED"}
        def save(value):
            out["state"] = copy.deepcopy(value)
        def mail(subject, body):
            out["mail"].append((subject, body))
            return out["result"]
        def probe(candidate):
            out["probe"].append(candidate)
            return out["status"]
        for name, value in {
            "load_state": lambda: copy.deepcopy(out["state"]),
            "save_state": save, "send_email": mail,
            "notify_events": lambda events: out["events"].extend(events),
            "probe_delisted": probe, discover_name: discover,
        }.items():
            self.stack.enter_context(patch.object(monitor, name, value))
        if details:
            name, callback = details
            self.stack.enter_context(patch.object(monitor, name, callback))
        return out

    def test_amerge_same_style_sibling_protects_and_revives(self):
        code, live = "240620000001", "240620000002"
        gid = "g" + code + "0902"
        sibling = "g" + code + "2302"
        livegid = "g" + live + "0902"
        state = {gid: {"hinban": code, "name": "old", "stocks": {"M_GRAY": True},
                       "variation": "GRAY", "price": 1000, "image": ""},
                 livegid: {"hinban": live, "name": "live", "stocks": {"M_BLACK": True},
                           "variation": "BLACK", "price": 1000, "image": ""}}
        info = {"name": "live", "variation": "BLACK", "price": 1000, "image": ""}
        listing = {livegid: info, sibling: info}
        out = self.main_harness(amerge, state, "discover_gids", lambda: listing,
            ("parse_detail", lambda key: ((live if key == livegid else code), {"M_BLACK": True})))
        # Same-style sibling even if old GID absent cannot trigger whole delist.
        amerge.main()
        self.assertFalse(out["probe"])
        del listing[sibling]
        for _ in range(3):
            amerge.main()
        self.assertEqual(len(out["mail"]), 1)
        self.assertIn(code, out["mail"][0][1])
        listing[sibling] = info
        out["events"].clear()
        amerge.main()
        changes = [e for e in out["events"] if e.get("code") == code]
        self.assertEqual([e["type"] for e in changes], ["RESTOCK"])

    def test_amerge_probe_requires_all_routes_and_search(self):
        code = "240620000001"
        urls = [amerge.DETAIL_URL.format(gid="g" + code + suffix) for suffix in ("0902", "2302")]
        c = {"code": code, "urls": urls}
        status, body = ERRORS["amerge"]
        search = ('block-search-goods--header block-goods-list--sale-items block_list_personalize '
                  '<a href="/shop/g/g2406200000014502/" class="js-enhanced-ecommerce-image">')
        def fake(url, *_):
            if url in urls:
                return status, url, body
            return 200, url, search
        with patch.object(amerge, "fetch_evidence", fake):
            self.assertEqual(amerge.probe_delisted(c), "LIVE")

    def test_evelyn_old_unknown_locator_never_guessed(self):
        code, legacy, live = "EVE-101", "EVE-102", "EVE-103"
        def old(k, url=None):
            row = {"name": k, "hinban": k, "stocks": {"色02-F": True}, "price": 1000}
            if url:
                row["official_url"] = url
            return row
        stored = evelyn.DETAIL_URL.format(gid="1_1_" + code + "_2")
        state = {code: old(code, stored), legacy: old(legacy), live: old(live)}
        live_info = {"name": live, "detail": "1_1_" + live + "_1", "url": "https://evelyn.tokyo.jp/item/detail/1_1_" + live + "_1", "price": 1000, "image": ""}
        listing = {live: live_info}
        out = self.main_harness(evelyn, state, "discover_cards", lambda: listing,
            ("parse_detail", lambda gid: ((live if live in gid else code), {"色02-F": True})))
        for _ in range(3):
            evelyn.main()
        self.assertEqual({row["code"] for row in out["probe"]}, {code})
        self.assertEqual(len(out["mail"]), 1)
        self.assertEqual(out["state"][live]["official_url"], live_info["url"])
        self.assertNotIn("official_url", out["state"][legacy])
        listing[code] = dict(live_info, name=code, detail="1_1_" + code + "_3")
        out["events"].clear()
        evelyn.main()
        self.assertEqual([e["type"] for e in out["events"] if e.get("code") == code], ["RESTOCK"])

    def test_grl_partial_pages_and_legacy_rate_limit(self):
        def it(style, soldout=0):
            return {"name": style, "price": 1000, "soldout": soldout,
                    "image": "https://cdn.grail.bz/images/goods/l/" + style + "/" + style + "_v12.jpg"}
        state = {style + "1119": it(style) for style in ["aa101", "aa102", "aa103", "bb201", "cc001"]}
        listing = {"cc0011119": it("cc001")}
        state["_grl_delist_catalog"] = ["bb201", "cc001"]
        out = self.main_harness(grl, state, "discover_products", lambda: listing)
        with patch.object(grl, "CATALOG_COMPLETE", False):
            grl.main()
        self.assertFalse(out["probe"])
        with patch.object(grl, "CATALOG_COMPLETE", True):
            for _ in range(3):
                grl.main()
        hist = [p for p in out["probe"] if p["code"].startswith("aa")]
        self.assertEqual(len(hist), 3)
        self.assertEqual(len({p["code"] for p in hist}), 1)
        self.assertEqual(len(out["mail"]), 1)
        self.assertIn("bb201", out["mail"][0][1])
        self.assertIn("历史商品页ID", out["mail"][0][1])

    def test_grl_delivered_recent_tombstones_do_not_starve_legacy(self):
        def it(style):
            return {"name": style, "price": 1000, "soldout": 0,
                    "image": "https://cdn.grail.bz/images/goods/l/" + style + "/" + style + "_v12.jpg"}
        recent = [f"rr{i:03}" for i in range(12)]
        state = {style + "1119": it(style) for style in recent + ["aa101", "aa102", "cc001"]}
        state["_grl_delist_recent"] = recent
        state["_grl_delist_catalog"] = ["cc001"]
        state["_delist"] = {"round": 4, "records": {
            key: {"confirmed": True, "pending": False, "streak": 3}
            for key in recent + ["aa101"]}}
        out = self.main_harness(grl, state, "discover_products", lambda: {"cc0011119": it("cc001")})
        with patch.object(grl, "CATALOG_COMPLETE", True):
            grl.main()
        self.assertEqual([p["code"] for p in out["probe"]], ["aa102"])

    def test_grl_catalog_count_requires_complete(self):
        pages = {1: "Total:3件(PAGE1/2)", 2: "Total:3件(PAGE2/2)"}
        batches = {1: [{"code": "a"}, {"code": "b"}], 2: [{"code": "c"}]}
        with patch.object(grl, "fetch_html", lambda url: pages[int(url.rsplit("=", 1)[-1])]), \
             patch.object(grl, "parse_page", lambda text: batches[1 if "PAGE1" in text else 2]):
            self.assertEqual(len(grl.discover_products()), 3)
            self.assertTrue(grl.CATALOG_COMPLETE)
            batches[2] = [{"code": "b"}]
            self.assertEqual(len(grl.discover_products()), 2)
            self.assertFalse(grl.CATALOG_COMPLETE)

    def test_liz_verified_only_and_failed_mail_retries(self):
        code, legacy, live = "151-1234-0", "151-1235-0", "151-1236-0"
        oldurl, legacyurl, liveurl = map(liz.PRODUCT_URL_TEMPLATE.format, (code, legacy, live))
        def item(verified=True):
            row = {"name": "x", "skus": {"ピンク(110)": False}}
            if verified:
                row["purchase_controls_v2"] = ["ピンク(110)"]
            return row
        state = {oldurl: item(), legacyurl: item(False), liveurl: item()}
        listing = [liveurl]
        def detail(url):
            return url, {"number": url.rsplit("/", 1)[-1], "name": "x",
                         "skus": [{"name": "ピンク(110)", "colour": "ピンク", "sold_out": False}]}
        out = self.main_harness(liz, state, "discover_product_urls", lambda: listing,
                                ("check_product", detail))
        out["result"] = False
        for _ in range(3):
            liz.main()
        self.assertEqual({p["code"] for p in out["probe"]}, {code})
        self.assertEqual(len(out["mail"]), 1)
        out["result"] = True
        liz.main()
        self.assertEqual(len(out["mail"]), 2)
        liz.main()
        self.assertEqual(len(out["mail"]), 2)
        listing.append(oldurl)
        out["events"].clear()
        liz.main()
        self.assertEqual([e["type"] for e in out["events"] if e["url"] == oldurl], ["RESTOCK"])

    def test_unknown_does_not_bridge_streak(self):
        oldurl, liveurl = map(liz.PRODUCT_URL_TEMPLATE.format, ("151-1234-0", "151-1236-0"))
        row = {"name": "x", "skus": {"pink": False}, "purchase_controls_v2": ["pink"]}
        state = {oldurl: copy.deepcopy(row), liveurl: copy.deepcopy(row)}
        def detail(url):
            return url, {"name": "x", "number": "151-1236-0",
                         "skus": [{"name": "pink", "colour": "pink", "sold_out": False}]}
        out = self.main_harness(liz, state, "discover_product_urls", lambda: [liveurl],
                                ("check_product", detail))
        for status in ["DELISTED", "DELISTED", "UNKNOWN", "DELISTED", "DELISTED"]:
            out["status"] = status
            liz.main()
        self.assertFalse(out["mail"])


if __name__ == "__main__":
    unittest.main()
