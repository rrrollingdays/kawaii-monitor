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
            return [] if self.delisted_delivery_success else list(events)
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
        self.assertEqual(self.state["_unavailable_count"], {})
        self.run_round(UNAVAILABLE)
        self.assertEqual(len(self.events), 0)
        self.run_round(UNAVAILABLE)
        self.run_round(UNAVAILABLE)
        self.assertEqual(len(self.events), 1)

    def test_failed_delisting_email_is_not_silently_marked_sent(self):
        self.delisted_delivery_success = False
        for _ in range(3):
            self.run_round(UNAVAILABLE)
        self.assertIn(GID, self.state["_delisted"])
        self.assertEqual(len(self.state["_pending_events"]), 1)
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
        self.assertEqual(self.state, {**old, "_unavailable_count":{}})

    def test_rendered_adapter_is_production_entrypoint(self):
        for evidence, expected in [("UNKNOWN", TEMP),("DELISTED",UNAVAILABLE)]:
            with patch.object(m,"read_buyer_page",return_value=({},0,evidence)):
                self.assertEqual(m.fetch_item_state(GID),(None,0,expected))
        with patch.object(m,"read_buyer_page",return_value=(SKU,11000,"LIVE")):
            self.assertEqual(m.fetch_item_state(GID),(SKU,11000,OK))
        self.assertFalse(m.explicit_unavailable("<script>" + EXPLICIT + "</script>"))

    def test_missing_sku_and_upcoming_sellout(self):
        skus=copy.deepcopy(SKU); skus["123"]["state"]="UPCOMING"
        self.run_round(OK, skus=skus)
        self.run_round(OK, skus={"456": SKU["456"]})
        self.assertTrue(self.state["_goods"][GID]["skus"]["123"]["missing"])
        skus["123"]["state"]="OUT"
        self.run_round(OK,skus=skus)
        self.assertEqual([e["type"] for e in self.events],["SOLD_OUT"])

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

class HistoricalRemovedSeedTest(unittest.TestCase):
    from pal_buyer_evidence import BuyerRows
    GID="0162050160"
    def current(self,*extra):
        rows=self.BuyerRows({"01620501601":{"variant":"ベージュ","size":"FREE","state":"OK"},
                             "01620501604":{"variant":"ブラック","size":"FREE","state":"OK"}})
        rows.update(extra)
        rows.absence_complete=True
        return rows
    def test_seed_exact_public_ids_without_old_stock_or_events(self):
        current=self.current()
        result=m.restore_verified_removed_history(self.GID,dict(current),current)
        self.assertEqual(set(result)-set(current),{"01620501603","01620501602"})
        for sid in ("01620501603","01620501602"):
            self.assertEqual(result[sid]["state"],"OUT")
            self.assertTrue(result[sid]["missing"])
            self.assertEqual(result[sid]["evidence"],"ARCHIVED_ID_AND_THREE_COMPLETE_OPTION_ABSENCES")
        self.assertEqual(m.restore_verified_removed_history(self.GID,result,current),result)
        result["01620501602"]["state"]="OK" # known later state must not be overwritten
        self.assertEqual(m.restore_verified_removed_history(self.GID,result,current)["01620501602"]["state"],"OK")
    def test_uncertainty_and_ambiguous_replacement_preserves(self):
        current=self.current()
        self.assertEqual(m.restore_verified_removed_history(self.GID,dict(current),dict(current)),dict(current))
        self.assertEqual(m.restore_verified_removed_history("UNRELATED",{},current),{})
        current=self.current(("new",{"variant":"ピンク","size":"FREE","state":"OK"}))
        result=m.restore_verified_removed_history(self.GID,dict(current),current)
        self.assertNotIn("01620501602",result)
        current=self.current(("01620501602",{"variant":"黒","size":"FREE","state":"OK"}))
        result=m.restore_verified_removed_history(self.GID,{},current)
        self.assertNotIn("01620501602",result)
    def test_monitor_idempotent_seed_silent_then_reappearance_restock(self):
        original=self.current()
        catalog={self.GID:{"name":"test","url":f"{m.BASE_URL}/display/item/{self.GID}/?b={m.BRAND}","image":""}}
        for i in range(10):catalog[f"OTHER{i}"]={"name":"other","image":"","url":f"{m.BASE_URL}/display/item/OTHER{i}/"}
        state={"_goods":{gid:{**info,"skus":dict(original)} for gid,info in catalog.items()},"_seen_goods":list(catalog),"_prices":{gid:1000 for gid in catalog}}
        events=[]
        def save(s):state.clear();state.update(copy.deepcopy(s))
        def notify(e):events.extend(copy.deepcopy(e));return []
        def run(rows):
            def fetch(gid):return (copy.deepcopy(rows if gid==self.GID else original),1000,m.ITEM_OK)
            with patch.object(m,"fetch_list_goods",return_value=catalog),patch.object(m,"fetch_item_state",side_effect=fetch),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(m,"save_state",side_effect=save),patch.object(m,"notify_events",side_effect=notify),patch.object(m.time,"sleep"),patch.object(m.sys,"argv",["niceclaup_monitor.py"]):
                m.main()
        run(original);self.assertEqual(events,[])
        self.assertEqual(state["_goods"][self.GID]["skus"]["01620501603"]["state"],"OUT")
        run(original);self.assertEqual(events,[])
        appeared=self.current(("01620501603",{"variant":"ブラウン","size":"FREE","state":"OK"}))
        run(appeared);self.assertEqual([e["type"] for e in events],["RESTOCK"])
        self.assertEqual(state["_goods"][self.GID]["skus"]["01620501603"]["state"],"OK")
        run(appeared);self.assertEqual(len(events),1)

if __name__ == "__main__":
    unittest.main()
