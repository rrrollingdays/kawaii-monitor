"""Offline production-entrypoint regression: no browser, network, real mail or state file."""
import copy
import unittest
from unittest.mock import patch
import buyer_page_evidence as e
import grl_monitor as grl
import rosemuse_monitor as rose

class NoBrowser:
    def __enter__(self): return self
    def __exit__(self,*_): pass

class BuyerTests(unittest.TestCase):
    def test_grl_preorder_and_low_stock(self):
        p={"selected":"385758","expected":"385758","label":"F/予約販売《1月下旬入荷予定》",
           "links":[{"visible":True,"classes":["btn-buy","add-cart-button"],"text":"予約する"}]}
        self.assertEqual(e.grl_selected_status(p),e.PREORDER)
        self.assertEqual(e.grl_selected_status(p|{"label":"F/残りわずか《1月下旬入荷予定》"}),e.PREORDER)
        self.assertEqual(e.grl_selected_status(p|{"label":"F/残りわずか"}),e.BUYABLE)
        self.assertEqual(e.grl_selected_status(p|{"label":"F/在庫なし"}),e.UNKNOWN)
        self.assertEqual(e.grl_selected_status(p|{"selected":"different"}),e.UNKNOWN)
        self.assertEqual(e.grl_selected_status(p|{"links":[p["links"][0]|{"visible":False}]}),e.UNKNOWN)
    def test_grl_original_catalogue_entry(self):
        route="kz7911119"
        state={route:{"name":"test","image":"https://cdn.grail.bz/images/goods/l/kz791/x.jpg","soldout":0,"price":100,
          "buyer_skus":{"ブラック / F":False,"アイボリー / F":True,"キャメル / F":False}}}
        catalogue={route:{"name":"test","image":state[route]["image"],"soldout":1,"price":100}}
        obs={"style":"kz791","route":route,"rows":[["ブラック","F",e.SOLD_OUT,"411028"],["アイボリー","F",e.BUYABLE,"411027"],["キャメル","F",e.UNKNOWN,"411029"]]}
        events=[]
        def save(s): state.clear();state.update(copy.deepcopy(s))
        def notify(es):events.extend(es);return {x["type"] for x in es}
        with patch.object(grl,"PublicChrome",NoBrowser),patch.object(grl,"discover_products",return_value=catalogue),patch.object(grl,"CATALOG_COMPLETE",True),patch.object(grl,"grl_observe",return_value=obs),patch.object(grl,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(grl,"save_state",side_effect=save),patch.object(grl,"notify_events",side_effect=notify),patch.object(grl,"send_email",side_effect=AssertionError("no real mail")),patch.object(grl.time,"sleep"):
            grl.main()
        self.assertEqual([(x["type"],x["sku"]) for x in events],[("SOLD_OUT","ブラック / F"),("RESTOCK","アイボリー / F")])
        self.assertEqual(state[route]["soldout"],0)
        self.assertFalse(state[route]["buyer_skus"]["キャメル / F"])
        self.assertEqual(state["_event_outbox"],[])
    def test_rosemuse_original_catalogue_entry(self):
        pid="380409";code="RM264OP1260";simple="374229";simplecode="RM264TP1199WH"
        state={pid:{"name":"dress","sku":code,"in_stock":True,"price":100,"variants":{"1":{"label":"色: アイボリー, サイズ: S","sku":code+"IVS","in_stock":False},"2":{"label":"色: アイボリー, サイズ: M","sku":code+"IVM","in_stock":True},"3":{"label":"色: グレー, サイズ: S","sku":code+"GYS","in_stock":True}}},
         simple:{"name":"Lace tops","sku":simplecode,"in_stock":False,"price":100},"_seen":[pid,simple]}
        catalogue=[{"id":380409,"sku":code,"name":"dress","type":"variable","is_in_stock":True,"prices":{"price":"100","regular_price":"100"}},
                   {"id":374229,"sku":simplecode,"name":"Lace tops","type":"simple","is_in_stock":False,"prices":{"price":"100","regular_price":"100"}}]
        observed={pid:{"code":code,"pid":pid,"whole":e.BUYABLE,"rows":[["アイボリー","S",e.BUYABLE,"actual",code+"IVS","1"],["アイボリー","M",e.SOLD_OUT,"actual",code+"IVM","2"],["グレー","S",e.UNKNOWN,"ambiguous",code+"GYS","3"]]},
                  simple:{"code":simplecode,"pid":simple,"simple":True,"whole":e.BUYABLE,"rows":[["",None,e.BUYABLE,"actual simple",simplecode,simple]]}}
        events=[]
        def save(s): state.clear();state.update(copy.deepcopy(s))
        def notify(es):events.extend(es);return {x["type"] for x in es}
        with patch.object(rose,"discover_products",return_value=catalogue),patch.object(rose,"discover_variations",side_effect=AssertionError("no stock interface")),patch.object(rose,"scoped_buyer_observations",return_value=(observed,0,False)),patch.object(rose,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(rose,"save_state",side_effect=save),patch.object(rose,"notify_events",side_effect=notify),patch.object(rose,"send_email",side_effect=AssertionError("no real mail")):
            rose.main()
        self.assertEqual(len(events),3)
        self.assertTrue(state[simple]["in_stock"])
        self.assertFalse(state[simple]["variants"])
        self.assertFalse(state[pid]["variants"]["2"]["in_stock"])
        self.assertTrue(state[pid]["variants"]["3"]["in_stock"])
        self.assertEqual(rose.exact_product(pid,code),e.UNKNOWN)

if __name__=="__main__":
    unittest.main()
