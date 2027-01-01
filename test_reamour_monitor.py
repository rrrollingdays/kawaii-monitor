"""Offline regressions only: archived buyer labels + synthetic visibility flags.
Not a current website or selector validation. No network, email or state writes.
"""
import copy, datetime, json, unittest, sys, types
from pathlib import Path
from unittest.mock import patch
import reamour_monitor as m

def row(label,text,action,enabled=True):
    return {"identity":label,"text":text,"actions":[{"label":action,"visible":True,"enabled":enabled}]}
def product(labels=("ブラック","ピンク")):
    return {"title":"デニムフリルジャケット","url":"https://reamour.jp/products/1000001200040","variants":{k:{"id":str(i+1),"sku":str(i+1)} for i,k in enumerate(labels)}}
def state():
    return {"identity":product(),"stock":{"ブラック":"BUYABLE","ピンク":"SOLD_OUT"},"absence":0,"missing":{},"last_attempt":0,"baseline":True}
def obs(rows,complete=True):
    return {"page":"LIVE","rows":rows,"complete_controls":complete,"visible_labels":list(rows)}
class ReAmourTest(unittest.TestCase):
    def test_archived_real_labels(self):
        # Actual archived visible buyer text; enabled flags are synthetic fixtures.
        self.assertEqual(m.classify(row("ピンク","ピンク 残り3点 カートに追加","カートに追加")),"BUYABLE")
        self.assertEqual(m.classify(row("ブラック","ブラック SOLD OUT 再入荷通知を受け取る","再入荷通知を受け取る")),"SOLD_OUT")
        self.assertEqual(m.classify(row("ブラウン / L","L 在庫あり カートに追加","カートに追加")),"BUYABLE")
    def test_unreliable_text(self):
        self.assertEqual(m.classify(row("ピンク","在庫あり","カートに追加",False)),"UNKNOWN")
        self.assertEqual(m.classify({"identity":"ピンク","text":"在庫あり","actions":[]}),"UNKNOWN")
        self.assertEqual(m.classify(row("ピンク","SOLD OUT","カートに追加")),"UNKNOWN")
        self.assertEqual(m.classify(row("ピンク","残り1点 SOLD OUT","再入荷通知を受け取る")),"UNKNOWN")
        self.assertEqual(m.classify(row("ピンク","SOLD OUT","再入荷通知を受け取る",False)),"SOLD_OUT")
    def test_unknown_or_conflict(self):
        self.assertEqual(m.classify({"identity":"ピンク","conflict":True}),"UNKNOWN")
        self.assertEqual(m.classify({"identity":"ピンク","text":"在庫あり","actions":[{"label":"カートに追加","visible":False,"enabled":True}]}),"UNKNOWN")
        self.assertEqual(m.classify({"text":"在庫あり","actions":[{"label":"カートに追加","visible":True,"enabled":True}]}),"UNKNOWN")
    def test_explicit_future_only(self):
        date=datetime.datetime(2027,1,4,tzinfo=m.JST)
        self.assertEqual(m.classify(row("ピンク","販売開始前","販売開始前",False),date),"UNKNOWN")
        self.assertEqual(m.classify(row("ピンク","販売開始前","販売開始前",False)),"UNKNOWN")
        # Synthetic fixture checks the guarded future branch only, not a
        # real positive control; deployment must keep the gate False.
        with patch.object(m,"PREORDER_RENDERED_VERIFIED",True):
            self.assertEqual(m.classify(row("ピンク","販売開始前","販売開始前",False),date),"PREORDER")
            self.assertEqual(m.classify(row("ピンク","販売開始前","販売開始前",False)),"UNKNOWN")
    def test_first_baseline_no_alert(self):
        r=state();r["stock"]={}
        r, e=m.reconcile(r,product(),obs({"ブラック":"SOLD_OUT","ピンク":"BUYABLE"}),True,1)
        self.assertEqual(e,[]);self.assertTrue(r["announce_new"])
    def test_change_known_only(self):
        r,e=m.reconcile(state(),product(),obs({"ブラック":"SOLD_OUT","ピンク":"UNKNOWN"}),True,1)
        self.assertEqual(r["stock"]["ピンク"],"SOLD_OUT");self.assertEqual(e[0][:2],("ブラック","SOLD_OUT"))
    def test_three_explicit_404_and_unknown_reset(self):
        r=state(); d={"page":"DELISTED","rows":{}}
        r,e=m.reconcile(r,None,d,True,1);self.assertFalse(e)
        r,e=m.reconcile(r,None,d,True,2);self.assertFalse(e)
        r,e=m.reconcile(r,None,m.unknown("429",True),True,3);self.assertEqual(r["absence"],0)
        for i in (4,5):r,e=m.reconcile(r,None,d,True,i);self.assertFalse(e)
        r,e=m.reconcile(r,None,d,True,6);self.assertEqual(e[0][:2],("ブラック","SOLD_OUT"))
        r,e=m.reconcile(r,None,d,True,6);self.assertFalse(e)
    def test_catalog_present_404_never_clear(self):
        r=state()
        for i in range(1,5):r,e=m.reconcile(r,product(),{"page":"DELISTED","rows":{}},True,i)
        self.assertEqual(r["stock"]["ブラック"],"BUYABLE");self.assertFalse(e)
    def test_spec_absence_requires_all_actual_controls(self):
        r=state();cur=product(("ピンク",))
        for i in range(1,6):r,e=m.reconcile(r,cur,obs({"ピンク":"BUYABLE"},False),True,i)
        self.assertEqual(r["stock"]["ブラック"],"BUYABLE")
        for i in (6,7):r,e=m.reconcile(r,cur,obs({"ピンク":"BUYABLE"}),True,i);self.assertEqual(r["stock"]["ブラック"],"BUYABLE")
        r,e=m.reconcile(r,cur,obs({"ピンク":"BUYABLE"}),True,8)
        self.assertIn(("ブラック","SOLD_OUT","three full buyer-page observations with absent spec"),e)
    def test_real_historical_visible_beats_missing_catalog(self):
        r=state();cur=product(("ピンク",))
        for i in range(1,6):r,e=m.reconcile(r,cur,obs({"ピンク":"BUYABLE","ブラック":"BUYABLE"}),True,i)
        self.assertEqual(r["stock"]["ブラック"],"BUYABLE");self.assertFalse(e)
    def test_new_variant_report(self):
        r=state();r["announce_new"]=True;cur=product(("ブラック","ピンク","ブルー"))
        r,e=m.reconcile(r,cur,obs({"ブラック":"BUYABLE","ピンク":"SOLD_OUT","ブルー":"SOLD_OUT"}),True,1)
        self.assertIn(("ブルー","NEW","first verified newly discovered spec"),e)
    def test_public_catalog_identity_only(self):
        fake={"products":[{"handle":"t1000001200897","title":"ワンショルレースロゴ刺繍T","variants":[{"id":1,"option1":"ホワイト","sku":"1000001200897","available":True,"inventory_quantity":999}]}]}
        cur=m.catalog(lambda url:fake)
        self.assertEqual(cur["t1000001200897"]["variants"]["ホワイト"],{"id":"1","sku":"1000001200897"})
    def test_seed_has_public_identity_only(self):
        x=json.loads(m.SEED.read_text())
        self.assertEqual(len(x),120);self.assertEqual(sum(len(v["variants"]) for v in x.values()),329)
        self.assertIn("t1000001200897",x)
        self.assertEqual(set(x["t1000001200897"]["variants"]["ホワイト"]),{"id","sku"})

    def test_release_guard_stops_before_any_io(self):
        with patch.dict(m.os.environ,{"REAMOUR_RENDERED_RELEASE":"0"}),patch.object(m,"catalog",side_effect=AssertionError("catalog must not run")):
            with self.assertRaisesRegex(SystemExit,"Live disabled"):
                m.main(["--live"])

    def test_failed_whole_round_breaks_streaks_without_stock_or_pending_change(self):
        x=state();x["absence"]=2;x["missing"]={"ブラック":2}
        s={"round":5,"products":{"h":x},"pending":{"h|ブラック":{"status":"SOLD_OUT"}},
           "_buyer_page_schedule":{"round":5,"latest_evidence":{"old":{"page":"LIVE"}}}}
        stock=copy.deepcopy(x["stock"]);pending=copy.deepcopy(s["pending"])
        m.failed_source_round(s,"catalog unavailable")
        self.assertEqual(s["round"],6)
        self.assertEqual(s["products"]["h"]["absence"],0)
        self.assertEqual(s["products"]["h"]["missing"],{})
        self.assertEqual(s["products"]["h"]["stock"],stock)
        self.assertEqual(s["pending"],pending)
        self.assertEqual(s["_buyer_page_schedule"]["latest_evidence"],{})
        self.assertFalse(s["_buyer_page_schedule"]["coverage"]["catalogue_available"])
        self.assertEqual(s["_buyer_page_schedule"]["coverage"]["attempted"],0)

    def test_pending_removed_sku_revalidated_on_fresh_complete_controls(self):
        r=state();cur=product(("ピンク",));current=obs({"ピンク":"BUYABLE"})
        for i in range(1,4):r,events=m.reconcile(r,cur,current,True,i)
        self.assertIn(("ブラック","SOLD_OUT","three full buyer-page observations with absent spec"),events)
        # The same round may stop before sending. An UNKNOWN whole round
        # resets streak; pending may send only after three new complete proofs.
        pending={"label":"ブラック","status":"SOLD_OUT"}
        wrapper={"products":{"h":r}};m.reset_absence_streaks(wrapper)
        self.assertFalse(m.pending_conclusive(pending,current,r,cur))
        for i in (4,5):
            r,events=m.reconcile(r,cur,current,True,i)
            self.assertFalse(m.pending_conclusive(pending,current,r,cur))
        r,events=m.reconcile(r,cur,current,True,6)
        self.assertFalse(events)  # stock was already confirmed sold out
        self.assertTrue(m.pending_conclusive(pending,current,r,cur))
        self.assertFalse(m.pending_conclusive(pending,obs({"ピンク":"BUYABLE"},False),r,cur))
        self.assertFalse(m.pending_conclusive(pending,m.unknown("429",True),r,cur))
        self.assertFalse(m.pending_conclusive(pending,obs({"ピンク":"BUYABLE","ブラック":"UNKNOWN"}),r,product()))

    def test_pending_existing_controls_still_follow_original_event_flow(self):
        r=state()
        self.assertTrue(m.pending_conclusive({"label":"ブラック","status":"SOLD_OUT"},obs({"ブラック":"SOLD_OUT"}),r,product()))
        self.assertTrue(m.pending_conclusive({"label":"ピンク","status":"NEW"},obs({"ピンク":"BUYABLE"}),r,product()))
        self.assertFalse(m.pending_conclusive({"label":"ピンク","status":"NEW"},obs({"ピンク":"UNKNOWN"}),r,product()))
        self.assertFalse(m.pending_conclusive({"label":"ブラック","status":"SOLD_OUT"},m.unknown("transport"),r,None))

    def test_public_buyer_evidence_current_round_only_and_whitelisted(self):
        p=product();p["private_store_id"]="do not persist"
        actual=obs({"ブラック":"BUYABLE","ピンク":"UNKNOWN"})
        actual["control_evidence"]={"ブラック":{"identity":"ブラック","text":"ブラック 在庫あり カートに追加",
                 "actions":[{"label":"カートに追加","visible":True,"enabled":True,"secret":"drop"}],"secret":"drop"},
                 "unrelated":{"text":"drop"}}
        actual["private_store_id"]="drop"
        evidence=m.public_observation("h",p,actual)
        self.assertEqual(evidence["rows"],{"ブラック":"BUYABLE","ピンク":"UNKNOWN"})
        self.assertEqual(set(evidence["control_evidence"]),{"ブラック"})
        self.assertNotIn("secret",json.dumps(evidence))
        self.assertNotIn("private_store_id",json.dumps(evidence))
        s={"_buyer_page_schedule":{"round":8,"latest_evidence":{"old":{}}}}
        m.record_buyer_round(s,9,{p["url"]:evidence},{"catalogue_available":True,"batch_requested":24})
        a=s["_buyer_page_schedule"]
        self.assertEqual(list(a["latest_evidence"]),[p["url"]])
        self.assertEqual(a["round"],9)
        self.assertEqual(a["coverage"]["confirmed_skus"],1)
        self.assertEqual(a["coverage"]["unknown_skus"],1)


    def test_renderer_start_failure_is_unknown_round_without_notice(self):
        initial={"version":1,"round":4,"catalog_initialized":True,"last_catalog_count":1,
                 "products":{"h":state()},"pending":{"h|ブラック":{"status":"SOLD_OUT"}}}
        initial["products"]["h"]["absence"]=2;initial["products"]["h"]["missing"]={"ブラック":2}
        fake=types.ModuleType("playwright.sync_api")
        def unavailable():raise RuntimeError("local renderer startup failed")
        fake.sync_playwright=unavailable
        saved=[]
        with patch.dict(sys.modules,{"playwright.sync_api":fake}),patch.dict(m.os.environ,{"REAMOUR_RENDERED_RELEASE":"1"}),patch.object(m.Path,"exists",return_value=True),patch.object(m.Path,"read_text",return_value=json.dumps(initial)),patch.object(m,"catalog",return_value={"h":product()}),patch.object(m,"save_verified_state",side_effect=lambda p,s:saved.append(copy.deepcopy(s))):
            m.main(["--live","--state","offline.json","--limit","1"])
        self.assertEqual(len(saved),1)
        got=saved[0]
        self.assertEqual(got["round"],5)
        self.assertEqual(got["products"]["h"]["stock"],initial["products"]["h"]["stock"])
        self.assertEqual(got["products"]["h"]["absence"],0)
        self.assertEqual(got["products"]["h"]["missing"],{})
        self.assertEqual(got["pending"],initial["pending"])
        self.assertEqual(got["_buyer_page_schedule"]["latest_evidence"],{})
        self.assertTrue(got["_buyer_page_schedule"]["coverage"]["stopped"])

if __name__=="__main__":unittest.main()
