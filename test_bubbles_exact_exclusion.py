import copy, logging, unittest
from unittest.mock import Mock
from urllib.parse import quote
from shopify_buyer_page import (excluded_test_route, state_targets, collect_catalog_targets, select_render_targets, append_live_history, reconcile_rendered_delists, deliver_verified_pending, notification_key, Observation, probe)
BASE="https://bubblesclothing.jp/products/"
TEST=BASE+"test_sale確認用"
ENC=BASE+quote("test_sale確認用")
REAL=BASE+"bs72468"
SKU="white / S"
class ExactTestExclusion(unittest.TestCase):
    def test_literal_encoded_exact_brand_path_only(self):
        for u in (TEST,ENC,TEST+"/"):
            self.assertTrue(excluded_test_route("bubbles",u))
        for u in (BASE+"test_sale確認用-1",BASE+"test",BASE+"contest",REAL,"https://piumofficial.com/products/test_sale確認用"):
            self.assertFalse(excluded_test_route("bubbles",u))
        for brand in ("pium","darich","andmary","chalmiere"):
            self.assertFalse(excluded_test_route(brand,TEST))
    def test_historical_and_catalog_out_but_real_unchanged(self):
        prev={TEST:{"name":"test_sale確認用","skus":{SKU:True}},REAL:{"name":"real","skus":{SKU:False}}}
        org=copy.deepcopy(prev)
        products=[{"handle":"test_sale確認用","variants":[{"title":SKU}]},{"handle":"bs72468","variants":[{"title":SKU}]}]
        self.assertEqual(set(state_targets("bubbles",prev)),{REAL})
        self.assertEqual(set(collect_catalog_targets("bubbles",products)),{REAL})
        self.assertEqual(select_render_targets("bubbles",prev,{ENC:[SKU],REAL:[SKU]}),[(REAL,[SKU])])
        self.assertEqual(append_live_history("bubbles",products,prev,{}),[products[1]])
        self.assertEqual(prev,org)
        page=Mock()
        self.assertEqual(probe(page,"bubbles",ENC).page,"UNKNOWN")
        page.goto.assert_not_called()
    def test_no_test_delist_even_after_three_rounds_real_still_notifies(self):
        state={TEST:{"name":"test","skus":{SKU:True}},REAL:{"name":"real","skus":{SKU:False}}}
        mail=Mock(return_value=True)
        for i in range(3):
            final=copy.deepcopy(state)
            reconcile_rendered_delists(state,final,{TEST:Observation(TEST,"DELISTED",{}),REAL:Observation(REAL,"DELISTED",{})},brand="bubbles",catalog_complete=True,logger=logging.getLogger("test"),send_email=mail)
            state=final
        self.assertEqual(set(state["_buyer_rendered_delist"]["records"]),{"bs72468"})
        mail.assert_called_once()
        self.assertNotIn("test_sale",str(mail.call_args))
        self.assertEqual(state[TEST]["skus"],{SKU:True})
    def test_existing_history_and_pending_preserved_no_test_mail(self):
        event={"type":"SALE","url":ENC,"sku":SKU,"new_price":100}
        key=notification_key(event)
        hist={"streak":3,"confirmed":True,"pending":False,"last_round":3,"meta":{"url":TEST,"code":"test_sale確認用","name":"test","skus":[SKU]}}
        prev={TEST:{"name":"test","skus":{SKU:True}},"_buyer_pending":{key:event},"_buyer_rendered_delist":{"version":1,"round":3,"records":{"test_sale確認用":hist}}}
        final=copy.deepcopy(prev); notify=Mock()
        reconcile_rendered_delists(prev,final,{TEST:Observation(TEST,"LIVE",{SKU:"BUYABLE"})},brand="bubbles",catalog_complete=True,logger=logging.getLogger("test"),send_email=notify)
        deliver_verified_pending(prev,final,[event],{},notify,brand="bubbles",logger=logging.getLogger("test"),price_matches=lambda e:True)
        notify.assert_not_called()
        self.assertEqual(final["_buyer_pending"],prev["_buyer_pending"])
        self.assertEqual(final["_buyer_rendered_delist"]["records"]["test_sale確認用"],hist)
    def test_bubbles_main_ignores_exact_test_even_with_price_change(self):
        import bubbles_monitor as m
        from unittest.mock import patch
        prev={TEST:{"name":"test","skus":{SKU:False}},REAL:{"name":"real","skus":{SKU:False}},"_prices":{TEST:{SKU:{"price":999,"compare":0}},REAL:{SKU:{"price":5000,"compare":0}}},"_seen_urls":[TEST,REAL]}
        products=[{"handle":"test_sale確認用","title":"test","variants":[{"title":SKU,"price":"100"}],"images":[]},{"handle":"bs72468","title":"real","variants":[{"title":SKU,"price":"5000"}],"images":[]}]
        writes=[];events=[]
        obs={REAL:Observation(REAL,"LIVE",{SKU:"SOLD_OUT"}),TEST:Observation(TEST,"LIVE",{SKU:"SOLD_OUT"})}
        with patch.object(m,"load_state",return_value=prev),patch.object(m,"fetch_all_products",return_value=products),patch.object(m,"monitor_render_round",return_value=(obs,{"round":1})),patch.object(m,"save_state",side_effect=writes.append),patch.object(m,"notify_events",side_effect=events.extend),patch.object(m,"send_email",side_effect=AssertionError("no mail")):
            m.main()
        self.assertEqual(writes[0][TEST],prev[TEST])
        self.assertEqual(writes[0]["_prices"][TEST],prev["_prices"][TEST])
        self.assertEqual([(e["url"],e["type"]) for e in events],[(REAL,"SOLD_OUT")])
if __name__=="__main__": unittest.main()
