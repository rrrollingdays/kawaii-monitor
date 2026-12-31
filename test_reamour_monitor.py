"""Offline regressions only: archived buyer labels + synthetic visibility flags.
Not a current website or selector validation. No network, email or state writes.
"""
import copy, datetime, json, unittest
from pathlib import Path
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
if __name__=="__main__":unittest.main()
