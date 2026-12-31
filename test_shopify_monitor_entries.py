"""No network, no email, no state writes: execute all five patched production main paths."""
import unittest
from unittest.mock import patch
from shopify_buyer_page import (Observation, reconcile_rendered_delists, select_render_targets,
    deliver_verified_pending, notification_key, monitor_render_round)
import pium_monitor
import bubbles_monitor
import darich_monitor
import andmary_monitor
import chalmiere_monitor

def prod(handle):
    # These deliberately contradict the buyer UI. They must never determine stock.
    return {"handle":handle,"title":"product","variants":[
      {"title":"A / F","available":True,"price":"5000"},
      {"title":"B / F","available":False,"price":"5000"},
      {"title":"C / F","available":False,"price":"5000"},
      {"title":"D / F","available":False,"price":"5000"}],"images":[]}

class RealEntryTest(unittest.TestCase):
    def test_four_shopify_production_entries(self):
        cases=[(pium_monitor,"pium","https://piumofficial.com/products/test",False,"fetch_all_products"),
               (bubbles_monitor,"bubbles","https://bubblesclothing.jp/products/test",False,"fetch_all_products"),
               (darich_monitor,"darich","https://www.darich.shop/products/test",True,"discover_products"),
               (andmary_monitor,"andmary","https://andmary.co.jp/products/test",True,"discover_products")]
        for mod,brand,url,buyable,discovery in cases:
            with self.subTest(brand=brand):
                historical={"A / F":buyable,"B / F":not buyable,"C / F":buyable}
                k="test" if buyable else url
                state={k:{"name":"product","skus":historical,"price":5000,"compare":0,"image":""},
                       "_seen" if buyable else "_seen_urls":[k]}
                observed={url:Observation(url,"LIVE",{"A / F":"SOLD_OUT","B / F":"PREORDER","C / F":"UNKNOWN","D / F":"BUYABLE"})}
                writes=[];events=[]
                with patch.object(mod,"load_state",return_value=state),patch.object(mod,discovery,return_value=[prod("test")]),patch.object(mod,"monitor_render_round",return_value=(observed,{"round":1})),patch.object(mod,"save_state",side_effect=writes.append),patch.object(mod,"notify_events",side_effect=events.extend),patch.object(mod,"send_email",side_effect=AssertionError("no mail")):
                    mod.main()
                self.assertEqual(writes[-1][k]["skus"],{"A / F":not buyable,"B / F":buyable,"C / F":buyable,"D / F":buyable})
                self.assertEqual({(e["type"],e["sku"]) for e in events if e["type"] in ("RESTOCK","SOLD_OUT","NEW_SKU")},{("SOLD_OUT","A / F"),("RESTOCK","B / F"),("NEW_SKU","D / F")})
    def test_historical_live_not_in_catalog_still_changes(self):
        m=pium_monitor
        url="https://piumofficial.com/products/old"
        prev={url:{"name":"old","skus":{"A / F":False}},"_seen_urls":[url]}
        observed={url:Observation(url,"LIVE",{"A / F":"SOLD_OUT"})}
        writes=[];events=[]
        with patch.object(m,"load_state",return_value=prev),patch.object(m,"fetch_all_products",return_value=[]),patch.object(m,"monitor_render_round",return_value=(observed,{"round":1})),patch.object(m,"save_state",side_effect=writes.append),patch.object(m,"notify_events",side_effect=events.extend),patch.object(m,"send_email",side_effect=AssertionError("no mail")):
            m.main()
        self.assertTrue(writes[-1][url]["skus"]["A / F"])
        self.assertEqual(events[0]["type"],"SOLD_OUT")
    def test_chalmiere_metadata_stock_cannot_override_actual_ui(self):
        m=chalmiere_monitor; code="BL645X04C";url="https://shop.axesfemme.com/brandproduct/chalmiere/0/BL645X04C/"
        vid=code+"2830001654067"; label="ピンク / F"
        html='<h3 class="productName">品</h3><li class="multiVariation__inner"><p class="variationName">ピンク</p><p class="_valText">F</p><p class="_stockText">在庫あり</p><a id="x_lbCartAddVariationList" href="javascript:__doPostBack(\'cart\',\'\')">カートに入れる</a><input type="hidden" id="x_hfProductId" value="'+code+'"/><input type="hidden" id="x_hfVariationId" value="'+vid+'"/></li>'
        o=Observation(url,"LIVE",{label:"SOLD_OUT"},identities={label:vid},heading="品")
        parsed=m.load_japan_snapshot({code:url},{url:o},fetch=lambda _:html,workers=1)
        self.assertFalse(parsed[code]["variants"][vid]["buyable"])
        mismatch=Observation(url,"LIVE",{label:"BUYABLE"},identities={label:"wrong"},heading="品")
        self.assertEqual(m.load_japan_snapshot({code:url},{url:mismatch},fetch=lambda _:html,workers=1),{})
        previous={"products":{code:{"name":"品","url":url,"variants":{vid:{"label":label,"buyable":True,"image":""}},"price":0,"compare":0}},"pending":{},"baseline_unparsed":[]}
        state={m.JP_STATE_KEY:previous};writes=[];sent=[]
        with patch.object(m,"japan_catalog",return_value={code:url}),patch.object(m,"monitor_render_round",return_value=({url:o},{"round":1})),patch.object(m,"load_japan_snapshot",return_value=parsed),patch.object(m,"deliver_japan_pending",side_effect=lambda pending,current:sent.extend(pending.values())),patch.object(m,"save_state",side_effect=writes.append),patch.object(m,"send_email",side_effect=AssertionError("no mail")):
            m.check_japan_stock(state)
        self.assertFalse(writes[-1][m.JP_STATE_KEY]["products"][code]["variants"][vid]["buyable"])
        self.assertEqual(sent[0]["type"],"SOLD_OUT")
    def test_delist_api_stale_listing_does_not_prevent_actual_404_and_unknown_resets(self):
        from logging import getLogger
        url="https://piumofficial.com/products/test"
        state={url:{"name":"old","skus":{"A / F":False}}}; obs={url:Observation(url,"DELISTED",{})}
        sent=[]
        for idx in range(3):
            nxt=dict(state)
            reconcile_rendered_delists(state,nxt,obs,brand="pium",catalog_complete=True,catalog_targets={url:["A / F"]},logger=getLogger("test"),send_email=lambda *args:bool(sent.append(args) or True))
            state=nxt
            self.assertEqual(len(sent),1 if idx==2 else 0)
        self.assertTrue(state["_buyer_rendered_delist"]["records"]["test"]["confirmed"])
    def test_stock_mail_failure_keeps_pending_and_requires_fresh_page(self):
        from logging import getLogger
        u="https://piumofficial.com/products/test"; e={"type":"SOLD_OUT","url":u,"sku":"A / F","product_name":"a"}
        sold={u:Observation(u,"LIVE",{"A / F":"SOLD_OUT"})}
        p={}; f={}; calls=[]
        deliver_verified_pending(p,f,[e],sold,lambda rows:calls.extend(rows),brand="pium",logger=getLogger("test"))
        self.assertIn(notification_key(e),f["_buyer_pending"])
        f2={}; calls.clear()
        deliver_verified_pending(f,f2,[],{},lambda rows:calls.extend(rows),brand="pium",logger=getLogger("test"))
        self.assertEqual(calls,[]); self.assertIn(notification_key(e),f2["_buyer_pending"])
        f3={}
        deliver_verified_pending(f2,f3,[],sold,lambda rows:{notification_key(x) for x in rows},brand="pium",logger=getLogger("test"))
        self.assertEqual(f3["_buyer_pending"],{})
    def test_unsent_new_sku_cannot_be_overtaken_and_retries_current_status(self):
        from logging import getLogger
        u="https://andmary.co.jp/products/test";n={"type":"NEW_SKU","url":u,"sku":"A / F","product_name":"a","status":"SOLD_OUT"}
        r={"type":"RESTOCK","url":u,"sku":"A / F","product_name":"a"}
        observed={u:Observation(u,"LIVE",{"A / F":"PREORDER"})}; calls=[]; f={}
        def notify(rows):
            calls.extend(rows)
            return {notification_key(x) for x in rows}
        deliver_verified_pending({},f,[n,r],observed,notify,brand="andmary",logger=getLogger("test"))
        self.assertEqual([(e["type"],e.get("status")) for e in calls],[("NEW_SKU","PREORDER")])
        self.assertIn(notification_key(r),f["_buyer_pending"])
        calls.clear();f2={}
        deliver_verified_pending(f,f2,[],observed,notify,brand="andmary",logger=getLogger("test"))
        self.assertEqual([e["type"] for e in calls],["RESTOCK"])
        self.assertEqual(f2["_buyer_pending"],{})
    def test_stale_pending_stock_dropped_only_with_opposite_real_ui(self):
        from logging import getLogger
        u="https://piumofficial.com/products/test"; e={"type":"SOLD_OUT","url":u,"sku":"A / F","product_name":"a"}
        p={"_buyer_pending":{notification_key(e):e}};f={}
        deliver_verified_pending(p,f,[],{u:Observation(u,"LIVE",{"A / F":"PREORDER"})},
                                 lambda _:self.fail("stale alert sent"),brand="pium",logger=getLogger("test"))
        self.assertEqual(f["_buyer_pending"],{})
    def test_darich_exact_numeric_page_404_still_counts_when_catalog_unavailable(self):
        from logging import getLogger
        code="612633002";u="https://www.darich.shop/products/"+code
        state={code:{"name":"old","skus":{"A / F":True}}};obs={u:Observation(u,"DELISTED",{})};sent=[]
        for n in range(3):
            f=dict(state)
            reconcile_rendered_delists(state,f,obs,brand="darich",catalog_complete=False,logger=getLogger("test"),send_email=lambda *args:bool(sent.append(args) or True))
            state=f
            self.assertEqual(len(sent),1 if n==2 else 0)
        self.assertTrue(state["_buyer_rendered_delist"]["records"][code]["confirmed"])
    def test_known_aliases_are_never_split_by_normal_batch_boundary(self):
        urls=["https://piumofficial.com/products/aaa","https://piumofficial.com/products/test",
              "https://piumofficial.com/products/test-copy"]
        old={u:{"skus":{"A / F":False}} for u in urls}
        x=select_render_targets("pium",old,{},max_targets=2)
        old["_buyer_page_schedule"]={"round":1,"last_attempt":{url:1 for url,_ in x}}
        y=select_render_targets("pium",old,{},max_targets=2)
        self.assertEqual({u for u,_ in y},set(urls[1:]))
    def test_latest_round_evidence_keeps_real_preorder_date_and_unknown_reason(self):
        u="https://www.darich.shop/products/112711001"
        observed=Observation(u,"LIVE",{"IVO / FREE":"PREORDER"},launch_at="2027-01-01T21:00:00+09:00")
        _,schedule=monitor_render_round("darich",{}, {u:["IVO / FREE"]},max_targets=1,
                                      probe_page=lambda url,labels:observed)
        self.assertEqual(schedule["latest_evidence"][u]["skus"]["IVO / FREE"],"PREORDER")
        self.assertEqual(schedule["latest_evidence"][u]["launch_at"],observed.launch_at)
        self.assertEqual(schedule["coverage"]["confirmed_skus"],1)
    def test_recent_unknown_gets_early_retry_without_erasing_fair_rotation(self):
        urls=[f"https://www.darich.shop/products/{112711001+i}" for i in range(12)]
        old={u.rsplit("/",1)[-1]:{"skus":{"A / F":False}} for u in urls}
        catalog={u:["A / F"] for u in urls}
        old["_buyer_page_schedule"]={"round":1,"last_attempt":{urls[0]:1},"last_verified":{}}
        result=select_render_targets("darich",old,catalog,max_targets=6)
        self.assertEqual(result[0][0],urls[0])
        self.assertEqual(len(result),6)
        self.assertTrue(any(u!=urls[0] for u,_ in result))
    def test_rotation_and_urgent_confirmation(self):
        old={f"https://piumofficial.com/products/k{i}":{"skus":{"A / F":False}} for i in range(5)}
        x=select_render_targets("pium",old,{},max_targets=2)
        self.assertEqual(len(x),2)
        old["_buyer_page_schedule"]={"round":1,"last_attempt":{url:1 for url,_ in x}}
        y=select_render_targets("pium",old,{},max_targets=2)
        self.assertTrue(set(u for u,_ in x).isdisjoint(u for u,_ in y))

if __name__=="__main__":
    unittest.main()
