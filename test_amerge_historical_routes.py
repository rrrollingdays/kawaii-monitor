"""Historical Amerge coverage: exact public routes without synthetic events."""
import copy
import unittest
from unittest.mock import patch
import amerge_pm_monitor as monitor
from delist_guard import reconcile

PIN = "g2506207890082002"
CODE = PIN[1:13]
OTHER = "g2606247890220602"
OTHER_CODE = OTHER[1:13]

def card(gid):
    return {"gid": gid, "name": "existing", "variation": "", "price": 100, "image": ""}

def item(gid, available=True):
    return dict(card(gid), hinban=gid[1:13], stocks={"M_IVORY": available})

def body_for(gid, available):
    code, variant = gid[1:13], gid[1:]
    action = ('<button class="block-variation-add-cart--btn" id="variation_cart_button_'+variant+'">カートに入れる</button>'
              if available else '<a class="block-goods-variation-arrival-notice--btn" href="/shop/customer/backorder.aspx?goods='+variant+'">再入荷リクエスト</a>')
    return ('<h1 class="block-goods-name--text">Exact public title</h1>'
            '<dd id="spec_goods">：'+code+'</dd><dd id="spec_brand">：amerge.</dd>'
            '<div class="block-color-size-with-cart--item-box">'
            '<div class="block-color-size-with-cart--color-line">'
            '<div class="block-goods-variation-color--name">IVORY</div>'
            '<div class="block-color-size-with-cart--size-item-term">M ／ '
            + ("在庫あり" if available else "在庫なし") + '</div>' + action +
            '</div></div><input type="hidden" id="v_stock_msg_M_IVORY" value="在庫あり">')

class HistoricalRouteTests(unittest.TestCase):
    def setUp(self):
        monitor.ACCESS_RESTRICTED = False

    def test_exact_nine_routes_and_discovery_separation(self):
        self.assertEqual(len(monitor.HISTORICAL_ROUTES), 9)
        self.assertEqual({gid[1:13] for gid in monitor.HISTORICAL_ROUTES},
                         {"250639103001", "250620789010", "250642789002",
                          "250620789008", "250620789009", "250620103003",
                          "250620789006", "250629789005", "250620789001"})
        for gid, url in monitor.HISTORICAL_ROUTES.items():
            self.assertEqual(url, "https://onlinestore.pandm.co.jp/shop/amerge/g/"+gid+"/")
        catalogue = {OTHER: card(OTHER)}
        previous = {PIN: item(PIN)}
        expanded = monitor.include_historical_routes(catalogue, previous)
        self.assertEqual(set(expanded), {OTHER, *monitor.HISTORICAL_ROUTES})
        self.assertEqual(set(catalogue), {OTHER})
        self.assertEqual(expanded[PIN]["price"], 100)
        self.assertEqual(expanded[next(gid for gid in monitor.HISTORICAL_ROUTES if gid != PIN)]["price"], 0)
        # An appended historical route isn't a positive catalogue observation.
        candidates = monitor.candidate_styles(previous, catalogue)
        self.assertEqual(candidates[CODE]["urls"], [monitor.HISTORICAL_ROUTES[PIN]])
        self.assertEqual(candidates[CODE]["skus"], ["M_IVORY"])
        self.assertEqual(monitor.candidate_styles(previous, {PIN: card(PIN)}), {})

    def test_exact_public_control_and_name_from_buyer_page(self):
        info = {"name": ""}
        with patch.object(monitor, "fetch_html", return_value=body_for(PIN, False)) as fetch:
            code, stocks = monitor.parse_detail(PIN, info)
        fetch.assert_called_once_with(monitor.HISTORICAL_ROUTES[PIN])
        self.assertEqual(code, CODE)
        self.assertEqual(stocks, {"M_IVORY": False})
        self.assertEqual(info["name"], "Exact public title")

    def test_historical_baseline_no_new_event_then_real_change(self):
        state = {OTHER: item(OTHER), "_seen": [OTHER]}
        snapshots = []
        def save(s):
            snapshots.append(copy.deepcopy(s))
        def detail(gid, info):
            return gid[1:13], {"M_IVORY": gid != PIN}
        with patch.object(monitor, "HISTORICAL_ROUTES", {PIN: monitor.HISTORICAL_ROUTES[PIN]}), \
             patch.object(monitor, "discover_gids", return_value={OTHER: card(OTHER)}), \
             patch.object(monitor, "load_state", side_effect=lambda: copy.deepcopy(state)), \
             patch.object(monitor, "save_state", side_effect=save), \
             patch.object(monitor, "time") as clock, \
             patch.object(monitor, "flush_buyer_outbox"), \
             patch.object(monitor, "parse_detail", side_effect=detail), \
             patch.object(monitor, "send_email") as mail:
            monitor.main()
            self.assertEqual(snapshots[-1]["_event_outbox"], [])
            self.assertEqual(snapshots[-1][PIN]["stocks"], {"M_IVORY": False})
            self.assertIn(PIN, snapshots[-1]["_seen"])
            self.assertEqual(snapshots[-1][PIN]["buyer_verified_skus"], ["M_IVORY"])
            mail.assert_not_called()
            state = snapshots[-1]
            with patch.object(monitor, "parse_detail", side_effect=lambda gid,info:(gid[1:13], {"M_IVORY": True})):
                monitor.main()
            events = snapshots[-1]["_event_outbox"]
            self.assertEqual([(e["code"],e["sku"],e["type"],e["url"]) for e in events],
                             [(CODE, "M_IVORY", "RESTOCK", monitor.HISTORICAL_ROUTES[PIN])])
            mail.assert_not_called()

    def test_exact_branded_search_sibling_protects_delist(self):
        url = monitor.HISTORICAL_ROUTES[PIN]
        detail_error = "<title>PMbox</title>ご指定の商品は販売終了か、ただ今お取扱いできない商品です。"
        search_page = ('block-search-goods--header block-goods-list--sale-items block_list_personalize '
                       '<a href="/shop/amerge/g/g'+CODE+'0902/">item</a>')
        def fetch(u, headers):
            return (404, u, detail_error) if u == url else (200, u, search_page)
        candidate = {"code": CODE, "url": url, "urls": [url], "skus": ["M_IVORY"]}
        with patch.object(monitor, "fetch_evidence", side_effect=fetch):
            self.assertEqual(monitor.probe_delisted(candidate), "LIVE")

    def test_unknown_preserves_and_actual_absence_requires_three_rounds(self):
        state = {PIN: item(PIN)}
        candidate = monitor.candidate_styles(state, {})
        self.assertIn(CODE, candidate)
        with patch.object(monitor, "fetch_evidence", return_value=(403, "", "")):
            self.assertEqual(monitor.probe_delisted(candidate[CODE]), "UNKNOWN")
        monitor.ACCESS_RESTRICTED = False
        results = []
        def send(*args):
            results.append(args)
            return True
        for n in range(3):
            final = copy.deepcopy(state)
            reconcile(state, final, live_keys=set(), candidates=candidate,
                      probe=lambda _: "DELISTED", send_email=send,
                      brand="amerge", logger=monitor.logger)
            state = final
            self.assertEqual(len(results), int(n == 2))
        self.assertTrue(state["_delist"]["records"][CODE]["confirmed"])
        self.assertEqual(state[PIN]["stocks"], {"M_IVORY": True})

if __name__ == "__main__":
    unittest.main()
