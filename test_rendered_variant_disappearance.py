import copy,os,unittest
from unittest.mock import patch
import rendered_variant_guard as g
import buyer_headless_adapters as a
import buyer_page_evidence as e
import grl_monitor as grl
import rosemuse_monitor as rose
class NoBrowser:
 def __enter__(self):return self
 def __exit__(self,*_):pass
def obs(labels,complete=True,owner="style"):
 return {"owner":owner,"complete":complete,"visible":list(labels),"variants":{k:{"id":k+"-id","status":v} for k,v in labels.items() if v in g.KNOWN}}
class GuardTests(unittest.TestCase):
 def test_three_retry_and_reversal(self):
  h={}
  h,ev=g.advance(h,{"r":obs({"a":"BUYABLE","b":"PREORDER"})},1,healthy=True,unique_routes={"r"})
  for n in [2,3]:
   h,ev=g.advance(h,{"r":obs({"b":"PREORDER"})},n,healthy=True,unique_routes={"r"});self.assertFalse(ev)
  h,ev=g.advance(h,{"r":obs({"b":"PREORDER"})},4,healthy=True,unique_routes={"r"});self.assertEqual(ev,[("r","a","a-id")])
  same,dupe=g.advance(h,{"r":obs({"b":"PREORDER"})},4,healthy=True,unique_routes={"r"});self.assertFalse(dupe);self.assertEqual(same,h)
  h,ev=g.advance(h,{"r":obs({"b":"PREORDER"})},5,healthy=True,unique_routes={"r"});self.assertEqual(len(ev),1)
  self.assertTrue(g.mark_delivered(h,"r","a","a-id",5))
  h,ev=g.advance(h,{"r":obs({"b":"PREORDER"})},6,healthy=True,unique_routes={"r"});self.assertFalse(ev)
  h,ev=g.advance(h,{"r":obs({"a":"BUYABLE","b":"PREORDER"})},7,healthy=True,unique_routes={"r"});self.assertFalse(ev);self.assertFalse(h["routes"]["r"]["missing"])
 def test_gap_unknown_alias_partial(self):
  for blocker in ["gap","unknown","alias","unobserved","no_control","rerun"]:
   h,_=g.advance({},{"r":obs({"a":"BUYABLE","b":"BUYABLE"})},1,healthy=True,unique_routes={"r"})
   for n in [2,3]:h,_=g.advance(h,{"r":obs({"b":"BUYABLE"})},n,healthy=True,unique_routes={"r"})
   if blocker=="gap": h,ev=g.advance(h,{"r":obs({"b":"BUYABLE"})},5,healthy=True,unique_routes={"r"});self.assertFalse(ev);continue
   if blocker=="rerun": h,ev=g.advance(h,{"r":obs({"b":"BUYABLE"})},3,healthy=True,unique_routes={"r"});self.assertFalse(ev);continue
   x={"r":obs({"b":"BUYABLE"})}
   if blocker=="no_control":x={"r":obs({"a":"UNKNOWN","b":"BUYABLE"})}
   if blocker=="unobserved":x={}
   h,ev=g.advance(h,x,4,healthy=blocker!="unknown",unique_routes=set() if blocker=="alias" else {"r"});self.assertFalse(ev)
   h,ev=g.advance(h,{"r":obs({"b":"BUYABLE"})},5,healthy=True,unique_routes={"r"});self.assertFalse(ev)
 def test_no_legacy_boolean_baseline(self):
  h={}
  for n in range(1,7):h,ev=g.advance(h,{"r":obs({"b":"BUYABLE"})},n,healthy=True,unique_routes={"r"});self.assertFalse(ev)
 def test_different_owner_identity_no_false_removal(self):
  h,_=g.advance({},{"r":obs({"a":"BUYABLE"},owner="X")},1,healthy=True,unique_routes={"r"})
  for n in range(2,6):h,ev=g.advance(h,{"r":obs({"b":"BUYABLE"},owner="Y")},n,healthy=True,unique_routes={"r"});self.assertFalse(ev)
 def test_batch_budget_and_priority(self):
  p=g.batch_plan(["a","b","c","d","e"],0,4,["e","d"])
  self.assertEqual(p,[("e",0),("d",0),("a",1),("b",2)])
 def test_grl_complete_identity(self):
  x={"ready":"complete","cards":[{"colour":"pink","selector_name":"n","options":[{"label":"S/x","value":"1"},{"label":"M/x","value":"2"}]}]}
  self.assertEqual(a.grl_identity_set(x),{"pink / S":"n|1","pink / M":"n|2"})
  self.assertIsNone(a.grl_identity_set(x|{"ready":"loading"}))
  self.assertIsNone(a.grl_identity_set(x|{"cards":x["cards"]*2}))
 def test_rose_scope_exact_and_partial(self):
  rows=[["pink","S",e.BUYABLE,"actual","SKU1","1"],["pink","M",e.SOLD_OUT,"actual","SKU2","2"]]
  self.assertTrue(a.rose_variant_scope(rows,True)["complete"])
  self.assertFalse(a.rose_variant_scope(rows+[["pink","L",e.UNKNOWN,"no button","",""]],True)["complete"])
  self.assertFalse(a.rose_variant_scope(rows+[["black","S",e.SOLD_OUT,"same swatch",""]],True)["complete"])
  self.assertFalse(a.rose_variant_scope(rows+rows,True)["complete"])
class EntrypointTests(unittest.TestCase):
 def test_rose_three_actual_then_notify_once(self):
  pid="380409";code="RM264OP1260";A="色: pink, サイズ: S";B="色: pink, サイズ: M"
  state={pid:{"name":"dress","sku":code,"in_stock":True,"price":100,"variants":{"1":{"label":A,"sku":code+"S","in_stock":True},"2":{"label":B,"sku":code+"M","in_stock":True}}},"_seen":[pid]}
  catalogue=[{"id":380409,"sku":code,"name":"dress","type":"variable","is_in_stock":True,"prices":{"price":"100","regular_price":"100"}}];events=[];failed=[True]
  def save(s): state.clear();state.update(copy.deepcopy(s))
  def notify(es):
   events.extend(es)
   if failed[0] and any(x["type"]=="SOLD_OUT" for x in es):failed[0]=False;return set()
   return {x["type"] for x in es}
  def observe(*_):
   rows=[["pink","M",e.BUYABLE,"actual",code+"M","2"]]
   if os.environ["GITHUB_RUN_NUMBER"]=="1":rows.append(["pink","S",e.BUYABLE,"actual",code+"S","1"])
   return ({pid:{"code":code,"pid":pid,"whole":e.BUYABLE,"rows":rows,"variant_scope":a.rose_variant_scope(rows,True)}},0,False)
  with patch.object(rose,"discover_products",return_value=catalogue),patch.object(rose,"scoped_buyer_observations",side_effect=observe),patch.object(rose,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(rose,"save_state",side_effect=save),patch.object(rose,"notify_events",side_effect=notify),patch.object(rose,"send_email",side_effect=AssertionError("no real mail")):
   for n in [1,2,3]:
    with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":str(n),"GITHUB_RUN_ID":str(100+n)}):rose.main()
   self.assertFalse(events)
   with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":"4","GITHUB_RUN_ID":"104"}):rose.main()
   self.assertTrue(state[pid]["variants"]["1"]["in_stock"])
   with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":"5","GITHUB_RUN_ID":"105"}):rose.main()
   self.assertFalse(state[pid]["variants"]["1"]["in_stock"])
   with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":"6","GITHUB_RUN_ID":"106"}):rose.main()
   self.assertEqual(len(events),2)
 def test_grl_missing_positive_prevents_whole_alert(self):
  route="kz7911119";style="kz791";A="pink / S";B="pink / M"
  state={route:{"name":"test","image":"https://cdn.grail.bz/images/goods/l/kz791/x.jpg","soldout":0,"price":100,"buyer_skus":{A:False,B:True}}}
  cat={route:{"name":"test","image":state[route]["image"],"soldout":1,"price":100}};events=[]
  def save(s):state.clear();state.update(copy.deepcopy(s))
  def notify(es):events.extend(es);return {x["type"] for x in es}
  def observe(*_):
   labels={B:"SOLD_OUT"}
   if os.environ["GITHUB_RUN_NUMBER"]=="1":labels[A]="BUYABLE"
   return {"style":style,"route":route,"rows":[[k.split(" / ")[0],k.split(" / ")[1],v,k] for k,v in labels.items()],"variant_scope":obs(labels)}
  with patch.object(grl,"PublicChrome",NoBrowser),patch.object(grl,"discover_products",return_value=cat),patch.object(grl,"CATALOG_COMPLETE",True),patch.object(grl,"grl_observe",side_effect=observe),patch.object(grl,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(grl,"save_state",side_effect=save),patch.object(grl,"notify_events",side_effect=notify),patch.object(grl,"send_email",side_effect=AssertionError("no real mail")),patch.object(grl.time,"sleep"):
   for n in [1,2,3]:
    with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":str(n),"GITHUB_RUN_ID":str(100+n)}):grl.main()
   self.assertFalse(events);self.assertEqual(state[route]["soldout"],0)
   with patch.dict(os.environ,{"GITHUB_RUN_NUMBER":"4","GITHUB_RUN_ID":"104"}):grl.main()
   self.assertTrue(state[route]["buyer_skus"][A]);self.assertEqual([(e["type"],e.get("sku")) for e in events],[("SOLD_OUT",A)])
