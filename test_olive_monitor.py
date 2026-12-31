import copy
import unittest
from unittest.mock import patch
import olive_monitor as m

class OliveCatalogSafetyTest(unittest.TestCase):
    def setUp(self):
        self.ids=[f"P{i:02}" for i in range(10)]
        self.items={g:{"name":g,"image":"","url":f"https://www.palcloset.jp/display/item/{g}/","skus":{"S1":{"variant":"ピンク","size":"F","state":"OK"}}} for g in self.ids}
        self.state={"_goods":copy.deepcopy(self.items),"_seen_goods":self.ids+["NOT_A_BASELINE"],"_prices":{g:1000 for g in self.ids},
                     "_delist":{"version":1,"round":2,"records":{"P01":{"streak":2,"confirmed":False}}}}
        self.events=[]; self.delist_mails=[]; self.checked=[]
    def run_round(self, catalog, details):
        def fetch(gid):
            self.checked.append(gid)
            return details(gid)
        def notify(events):
            self.events.extend(copy.deepcopy(events))
            return []
        def catalog_fetch():
            if isinstance(catalog,Exception):raise catalog
            return catalog
        with patch.object(m,"fetch_list_goods",side_effect=catalog_fetch),patch.object(m,"fetch_item_state",side_effect=fetch),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(self.state)),patch.object(m,"save_state",side_effect=lambda s:setattr(self,"state",copy.deepcopy(s))),patch.object(m,"notify_events",side_effect=notify),patch.object(m,"send_email",side_effect=lambda *a:self.delist_mails.append(a)),patch.object(m.time,"sleep"),patch.object(m.sys,"argv",["olive_monitor.py"]),patch.dict(m.os.environ,{"OLIVE_STOCK_UPDATES_CSV":"","OLIVE_BRAND_CHANGES_CSV":""}):
            m.main()
    def known(self,g):
        return copy.deepcopy(self.items[g]["skus"]),1000,True
    def test_bad_catalog_only_known_stock(self):
        def details(g):
            if g=="P00":
                return {"S1":{"variant":"ピンク","size":"F","state":"OUT"},"S2":{"variant":"黒","size":"F","state":"OK"}},1000,True
            if g=="P01":
                return None,0,"DELISTED"
            return self.known(g)
        self.run_round(m.CatalogIncomplete("目录分页/总数发生波动"),details)
        self.assertEqual(set(self.checked),set(self.ids))
        self.assertEqual([e["type"] for e in self.events],["SOLD_OUT"])
        self.assertFalse(self.delist_mails)
        self.assertEqual(self.state["_delist"]["records"]["P01"]["streak"],0)
        self.assertEqual(self.state["_goods"]["P00"]["skus"]["S1"]["state"],"OUT")
        self.assertNotIn("S2",self.state["_goods"]["P00"]["skus"])
        self.assertEqual(self.state["_goods"]["P01"],self.items["P01"])
        self.assertFalse(self.state["_last_coverage"]["catalog_complete"])
        self.assertEqual(self.state["_last_coverage"]["unknown_products"],1)
        self.assertEqual(self.state["_last_coverage"]["live_products"],9)
    def test_blocked_catalog_stops_not_fallback(self):
        self.run_round(m.ScanBlocked("access blocked"),self.known)
        self.assertFalse(self.checked)
        self.assertFalse(self.events)
        self.assertFalse(self.delist_mails)
        self.assertEqual(self.state["_goods"],self.items)
        self.assertEqual(self.state["_delist"]["records"]["P01"]["streak"],0)
    def test_wrong_route_catalog_access_stops(self):
        self.run_round(ValueError("official buyer page redirected"),self.known)
        self.assertFalse(self.checked)
        self.assertFalse(self.events)
        self.assertEqual(self.state["_goods"],self.items)
    def test_bad_catalog_without_baseline_aborts(self):
        self.state={}
        self.run_round(m.CatalogIncomplete("invalid catalog"),self.known)
        self.assertFalse(self.checked)
        self.assertFalse(self.events)
    def test_bad_catalog_mass_unknown_aborts(self):
        self.run_round(m.CatalogIncomplete("invalid catalog"),lambda g:(None,0,False))
        self.assertEqual(self.state["_goods"],self.items)
        self.assertFalse(self.events)
        self.assertFalse(self.delist_mails)
    def test_healthy_catalog_new_sku_remains_enabled(self):
        self.state["_seen_goods"]=self.ids
        catalog={g:{k:v for k,v in x.items() if k!="skus"} for g,x in self.items.items()}
        def details(g):
            data,price,status=self.known(g)
            if g=="P00":data["S2"]={"variant":"黒","size":"F","state":"UPCOMING"}
            return data,price,status
        self.run_round(catalog,details)
        self.assertEqual([e["type"] for e in self.events],["NEW"])
        self.assertIn("S2",self.state["_goods"]["P00"]["skus"])
        self.assertTrue(self.state["_last_coverage"]["catalog_complete"])

if __name__=="__main__":
    unittest.main()
