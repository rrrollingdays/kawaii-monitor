import copy
import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import niceclaup_monitor as m

GID = "OAA1062405A0381"
URL = f"{m.BASE_URL}/display/item/{GID}/?b=niceclaup"
SKU = {"123": {"variant": "ベージュ", "size": "F", "state": "OK"},
       "456": {"variant": "サックス", "size": "F", "state": "OUT"}}
ITEM = {"name": "カーディガン", "image": "", "url": URL, "skus": SKU}
EXPLICIT = "<p>大変申し訳ございません。 この商品は売り切れなどの理由により表示しておりません。</p>"
OK, TEMP, UNAVAILABLE = m.ITEM_OK, m.ITEM_TRANSIENT, m.ITEM_UNAVAILABLE

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.state = {"_goods": {GID: copy.deepcopy(ITEM)}, "_seen_goods": [GID], "_prices": {GID: 11000}}
        self.other = {f"OTHER{i}": {"name": "別商品", "url": f"{m.BASE_URL}/display/item/OTHER{i}/"} for i in range(10)}
        self.state["_goods"].update({g: dict(info, skus=copy.deepcopy(SKU)) for g, info in self.other.items()})
        self.state["_seen_goods"].extend(self.other)
        self.events = []
        self.delisted_delivery_success = True

    def run_round(self, status, listed=False, skus=None, all_transient=False):
        goods = self.other | ({GID: ITEM} if listed else {})
        def fetch(gid):
            if all_transient:
                return None, 0, TEMP
            if gid == GID:
                return (copy.deepcopy(skus or SKU), 11000, OK) if status == OK else (None, 0, status)
            return copy.deepcopy(SKU), 0, OK
        def notify(events):
            self.events.extend(copy.deepcopy(events))
            return self.delisted_delivery_success
        with patch.object(m, "fetch_list_goods", return_value=goods), patch.object(m, "fetch_item_state", side_effect=fetch), patch.object(m, "load_state", return_value=copy.deepcopy(self.state)), patch.object(m, "save_state", side_effect=lambda s: setattr(self, "state", copy.deepcopy(s))), patch.object(m, "notify_events", side_effect=notify), patch.object(m.time, "sleep"), patch.object(m.sys, "argv", ["niceclaup_monitor.py"]):
            m.main()

    def test_temporary_failures_preserve_identity_and_price(self):
        for _ in range(4):
            self.run_round(TEMP)
        self.assertEqual(self.state["_goods"][GID], ITEM)
        self.assertEqual(self.state["_prices"][GID], 11000)
        self.assertIn(GID, self.state["_seen_goods"])
        self.assertEqual(self.events, [])
        self.run_round(OK)
        self.assertEqual(self.events, [])

    def test_explicit_alert_once_with_exact_rows_and_recovery(self):
        for _ in range(2):
            self.run_round(UNAVAILABLE)
        self.assertEqual(self.events, [])
        self.run_round(UNAVAILABLE)
        self.assertEqual([e["type"] for e in self.events], ["DELISTED"])
        event = self.events[0]
        self.assertEqual(event["number"], GID)
        self.assertEqual(event["url"], URL)
        self.assertIn("ベージュ / F (SKU 123)", event["sku"])
        self.assertIn("サックス / F (SKU 456)", event["sku"])
        self.assertEqual(self.state["_goods"][GID], ITEM)
        self.run_round(UNAVAILABLE)
        self.run_round(TEMP)
        self.run_round(UNAVAILABLE)
        self.assertEqual(len(self.events), 1)
        self.run_round(OK)
        self.assertNotIn(GID, self.state["_delisted"])
        self.assertEqual([e["type"] for e in self.events], ["DELISTED", "RESTOCK"])
        self.run_round(OK)
        self.assertEqual(len(self.events), 2)

    def test_interruption_resets_counter_and_mass_failure_rolls_back(self):
        self.run_round(UNAVAILABLE)
        self.run_round(UNAVAILABLE)
        self.run_round(TEMP)
        self.run_round(UNAVAILABLE)
        self.run_round(UNAVAILABLE)
        self.assertEqual(self.events, [])
        self.run_round(TEMP, all_transient=True)
        self.assertEqual(self.state["_unavailable_count"][GID], 2)
        self.run_round(UNAVAILABLE)
        self.assertEqual(len(self.events), 1)

    def test_failed_delisting_email_is_not_silently_marked_sent(self):
        self.delisted_delivery_success = False
        for _ in range(3):
            self.run_round(UNAVAILABLE)
        self.assertNotIn(GID, self.state["_delisted"])
        self.assertEqual(len(self.events), 1)
        self.delisted_delivery_success = True
        self.run_round(UNAVAILABLE)
        self.assertIn(GID, self.state["_delisted"])
        self.assertEqual(len(self.events), 2)
        self.run_round(UNAVAILABLE)
        self.assertEqual(len(self.events), 2)

    def test_mass_explicit_unavailable_preserves_state(self):
        old = copy.deepcopy(self.state)
        with patch.object(m, "fetch_list_goods", return_value=self.other), patch.object(m, "fetch_item_state", return_value=(None,0,UNAVAILABLE)), patch.object(m, "load_state", return_value=copy.deepcopy(self.state)), patch.object(m, "save_state", side_effect=lambda s: setattr(self,"state",s)), patch.object(m,"notify_events") as notify, patch.object(m.time,"sleep"), patch.object(m.sys,"argv",["niceclaup_monitor.py"]):
            m.main()
            notify.assert_not_called()
        self.assertEqual(self.state, old)

    def test_empty_generic_error_and_official_message_are_distinct(self):
        with patch.object(m, "fetch_url_with_retry", return_value="<html>title only</html>"), patch.object(m.time,"sleep"):
            self.assertEqual(m.fetch_item_state(GID), (None, 0, TEMP))
        with patch.object(m, "fetch_url_with_retry", side_effect=HTTPError(URL,404,"404",None,None)):
            self.assertEqual(m.fetch_item_state(GID), (None, 0, TEMP))
        with patch.object(m, "fetch_url_with_retry", return_value=EXPLICIT):
            self.assertEqual(m.fetch_item_state(GID), (None, 0, UNAVAILABLE))
        self.assertFalse(m.explicit_unavailable("<script>" + EXPLICIT + "</script>"))

    def test_actual_404_body_vs_generic_404(self):
        def error(body):
            return HTTPError(URL,404,"404",None,io.BytesIO(body.encode()))
        with patch.object(m,"HAS_CURL_CFFI", False), patch.object(m,"urlopen",side_effect=error(EXPLICIT)):
            self.assertEqual(m.fetch_item_state(GID), (None,0,UNAVAILABLE))
        with patch.object(m,"HAS_CURL_CFFI", False), patch.object(m,"urlopen",side_effect=error("generic missing")):
            self.assertEqual(m.fetch_item_state(GID), (None,0,TEMP))

    def test_legacy_known_identity_not_new_and_true_new_detected(self):
        del self.state["_goods"][GID]
        self.run_round(OK, listed=True)
        self.assertEqual(self.events, [])
        del self.state["_goods"][GID]
        self.state["_seen_goods"].remove(GID)
        self.run_round(OK, listed=True)
        self.assertEqual([e["type"] for e in self.events], ["NEW"])

    def test_delisting_routes_as_separate_notification(self):
        e = {"type": "DELISTED", "product_name": ITEM["name"], "number": GID, "sku": "ベージュ / F", "url": URL, "image": ""}
        with patch.object(m,"send_email") as email, patch.object(m,"send_wechat"), patch.object(m,"send_bark"):
            m.notify_events([e])
            self.assertIn("下架", email.call_args.args[0])
            self.assertIn(GID, email.call_args.args[1])
            self.assertIn("待复核", email.call_args.args[0])

if __name__ == "__main__":
    unittest.main()
