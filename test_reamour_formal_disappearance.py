import copy,unittest,types,sys,json
from unittest.mock import patch
import reamour_monitor as m
import test_reamour_monitor as t
class FormalReAmourTests(unittest.TestCase):
 def new_state(self):
  r=t.state();r["last_attempt"]=4;r["absence"]=2;r["missing"]={"ブラック":2}
  return {"round":4,"products":{"h":r},"_disappearance_formal_run":{"number":10,"id":"100"}}
 def test_duplicate_and_gap(self):
  s=self.new_state();orig=copy.deepcopy(s)
  self.assertFalse(m.prepare_formal_round(s,{"GITHUB_RUN_NUMBER":"10","GITHUB_RUN_ID":"100"},True));self.assertEqual(s,orig)
  self.assertTrue(m.prepare_formal_round(s,{"GITHUB_RUN_NUMBER":"12","GITHUB_RUN_ID":"102"},True))
  self.assertEqual(s["products"]["h"]["missing"],{});self.assertEqual(s["products"]["h"]["absence"],0)
 def test_consecutive_and_unobserved(self):
  s=self.new_state();s["products"]["not_seen"]=copy.deepcopy(s["products"]["h"]);s["products"]["not_seen"]["last_attempt"]=3
  self.assertTrue(m.prepare_formal_round(s,{"GITHUB_RUN_NUMBER":"11","GITHUB_RUN_ID":"101"},True))
  self.assertEqual(s["products"]["h"]["missing"],{"ブラック":2});self.assertEqual(s["products"]["not_seen"]["missing"],{})
 def test_no_formal_identity_preserves_stock(self):
  s=self.new_state();old=copy.deepcopy(s["products"]["h"]["stock"])
  self.assertTrue(m.prepare_formal_round(s,{},True));self.assertEqual(s["products"]["h"]["stock"],old);self.assertEqual(s["products"]["h"]["missing"],{})
 def test_priority_budget(self):
  s={"products":{str(i):{"last_attempt":i,"absence":0,"stock":{"x":"BUYABLE"},"missing":{"x":2} if i>=30 else {}} for i in range(50)}}
  selected=m.prioritize_formal_targets(s,24)
  self.assertEqual(len(selected),24);self.assertEqual(set(selected[:12]),set(str(i) for i in range(30,42)))
 def test_visible_no_control_blocks_disappearance(self):
  p=t.product()
  record=t.row("ピンク","ピンク 在庫あり カートに追加","カートに追加")
  snap={"heading":p["title"],"rows":{"ピンク":record},"dates":[],"actionCount":1,"visibleLabels":["ピンク","ブラック"]}
  class Page:
   url=p["url"]
   def goto(self,*a,**kw):return types.SimpleNamespace(status=200)
   def title(self):return "test"
   def locator(self,*a):return types.SimpleNamespace(inner_text=lambda **kw:"safe")
   def wait_for_timeout(self,*a):pass
   def evaluate(self,*a):return copy.deepcopy(snap)
  o=m.probe(Page(),p)
  self.assertEqual(o["page"],"LIVE");self.assertFalse(o["complete_controls"]);self.assertIn("ブラック",o["visible_labels"]);self.assertEqual(o["rows"]["ブラック"],"UNKNOWN")
  r=t.state()
  for n in range(1,6):r,ev=m.reconcile(r,t.product(("ピンク",)),o,True,n);self.assertFalse(any(e[0]=="ブラック" for e in ev))
  self.assertEqual(r["stock"]["ブラック"],"BUYABLE")

 def test_pending_failure_reappearance_no_false_restock(self):
  old=t.state();old["stock"]["ピンク"]="BUYABLE";old["last_attempt"]=1
  state={"version":1,"round":1,"catalog_initialized":True,"last_catalog_count":1,"products":{"h":old},"pending":{},"_disappearance_formal_run":{"number":1,"id":"101"}}
  delivered=[]
  class FakeContext:
   def new_page(self):return object()
   def close(self):pass
  class FakeBrowser:
   def new_context(self,**kw):return FakeContext()
   def close(self):pass
  class FakePlaywright:
   def __enter__(self):return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda **kw:FakeBrowser()))
   def __exit__(self,*_):pass
  fake=types.ModuleType("playwright.sync_api");fake.sync_playwright=FakePlaywright
  transport=types.ModuleType("darich_monitor")
  transport.send_email=lambda subject,detail:(delivered.append(subject) or False)
  transport.send_bark=lambda *a:None
  def save(p,s):state.clear();state.update(copy.deepcopy(s))
  def catalog():
   p=t.product()
   if m.os.environ["GITHUB_RUN_NUMBER"]!="5":p["variants"].pop("ブラック")
   return {"h":p}
  def probe(page,p):
   labels={"ピンク":"BUYABLE"}
   if m.os.environ["GITHUB_RUN_NUMBER"]=="5":labels["ブラック"]="BUYABLE"
   return t.obs(labels)
  with patch.dict(sys.modules,{"playwright.sync_api":fake,"darich_monitor":transport}),patch.object(m.Path,"exists",return_value=True),patch.object(m.Path,"read_text",side_effect=lambda *a:json.dumps(state)),patch.object(m,"catalog",side_effect=catalog),patch.object(m,"probe",side_effect=probe),patch.object(m,"save_verified_state",side_effect=save),patch.object(m.time,"sleep"):
   for n in (2,3,4):
    with patch.dict(m.os.environ,{"REAMOUR_RENDERED_RELEASE":"1","GITHUB_RUN_NUMBER":str(n),"GITHUB_RUN_ID":str(100+n)}):m.main(["--live","--state","offline.json","--limit","2"])
   self.assertEqual(delivered,["【ReAmour】卖空 1个SKU"]);self.assertEqual(state["products"]["h"]["stock"]["ブラック"],"BUYABLE")
   self.assertIn("h|ブラック",state["pending"])
   with patch.dict(m.os.environ,{"REAMOUR_RENDERED_RELEASE":"1","GITHUB_RUN_NUMBER":"5","GITHUB_RUN_ID":"105"}):m.main(["--live","--state","offline.json","--limit","2"])
   self.assertEqual(delivered,["【ReAmour】卖空 1个SKU"]);self.assertNotIn("h|ブラック",state["pending"]);self.assertEqual(state["products"]["h"]["stock"]["ブラック"],"BUYABLE")

 def test_alias_and_renamed_id_hold_absence(self):
  p=t.product();record=t.state()
  other=t.product();self.assertEqual(m.ambiguous_variant_handles({"products":{"h":record}},{"k":other}),{"h","k"})
  renamed=copy.deepcopy(p);renamed["variants"]["old-name-new-label"]=renamed["variants"].pop("ブラック")
  self.assertFalse(m.complete_identity_scope(record,renamed))
  ordinary=copy.deepcopy(p);ordinary["variants"].pop("ブラック")
  self.assertTrue(m.complete_identity_scope(record,ordinary))
