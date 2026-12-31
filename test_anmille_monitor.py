import json, unittest
from datetime import datetime
from unittest.mock import patch
import anmille_monitor as a

def product(code,state="OK",price=1000,key="02-04"):
    return {"code":code,"name":code,"image":"","url":a.BASE+"/item/detail/1_2_"+code+"_1?menu_store_id=3",
            "skus":{key:{"label":"オフホワイト(02) / F","color":"02","size":"F","state":state,"qty":1,
                         "price":price,"original":1000,"opens_at_jst":"","shipping":""}}}

from mycolor_evelyn_anmille_rendered_probe import classify, RenderUnknown, self_test as control_self_test

def fixture(state="OUT", code="ANC-1", color="02", wrong_brand=False, stock=999):
    key="カートに入れる"
    def ctrl(visible,disabled,text):return [{"visible":visible,"disabled":disabled,"text":text}]
    notice=["1月1日(金)0:00より販売開始"] if state=="UPCOMING" else []
    route=a.BASE+"/item/detail/1_2_"+code+"_1?menu_store_id=3"
    raw={"url":route,"identity":[code],"brand":["evelyn" if wrong_brand else "An MILLE"],"modal":True,
       "notice":notice,"rows":[{"cc":color,"cn":"テスト","sc":"04","sn":"F","stock":"在庫あり" if state=="OK" else "在庫なし",
       "ordinary":ctrl(state=="OK",state!="OK",key),"restock":ctrl(state=="OUT",state!="OUT","再入荷リクエスト"),
       "request":ctrl(state=="UPCOMING",state!="UPCOMING","入荷リクエスト"),"soldout":ctrl(False,True,"SOLD OUT")}]}
    obj={"colors":[{"color_code":color,"color_name":"テスト","sizes":[{"goods_id":"7","size_code":"04","size_name":"F",
           "stock":stock,"size_proper":"1,000","size_sale":"","is_selling":"1","is_selling_end":"1"}]}]}
    now=datetime(2026,12,30,22,0,tzinfo=a.JST)
    result=classify(raw,"An MILLE",code,now)
    result["metadata_html"]="const item_stock = "+json.dumps(obj)+";"
    return result

def rendered(code="ANC-1",state="OUT",stock=999):
    info={"code":code,"name":"test","image":""}
    return a.rendered_anmille_product(info,[fixture(state,code,stock=stock)])

class TestAnMille(unittest.TestCase):
    def test_buyer_zero_overrides_placeholder(self):
        self.assertEqual(rendered(state="OUT",stock=999)["skus"]["02-04"]["state"],"OUT")
    def test_buyer_buyable_overrides_zero_static(self):
        self.assertEqual(rendered(state="OK",stock=0)["skus"]["02-04"]["state"],"OK")
    def test_coming_soon_not_sold_out(self):
        self.assertEqual(rendered(state="UPCOMING",stock=0)["skus"]["02-04"]["state"],"UPCOMING")
    def test_wrong_brand_rejected(self):
        with self.assertRaises(RenderUnknown):fixture(wrong_brand=True)
    def test_missing_stock_unknown(self):
        x=fixture(); x["rows"]["02-04"]["state"]="UNKNOWN"
        with self.assertRaises(RenderUnknown): a.rendered_anmille_product({"code":"ANC-1","name":"test","image":""},[x])
    def test_price_metadata_must_match_real_sku(self):
        x=fixture();x["metadata_html"]='const item_stock = {"colors":[{"color_code":"99","sizes":[]} ]};'
        with self.assertRaises(RenderUnknown): a.rendered_anmille_product({"code":"ANC-1","name":"test","image":""},[x])
    def test_shared_visible_controls(self):
        control_self_test()
    def test_launch_and_sold_out(self):
        for old,new,want in [("UPCOMING","OK","OPEN"),("UPCOMING","OUT","SOLD_OUT"),("OK","OUT","SOLD_OUT"),("OUT","OK","RESTOCK"),("OUT","UPCOMING","UPCOMING")]:
            self.assertEqual(a.changes(product("A",old),product("A",new))[0]["type"],want)
    def test_new_color_and_price(self):
        p=product("A");q=product("A",price=800);q["skus"]["18-04"]=dict(q["skus"]["02-04"])
        self.assertEqual({e["type"] for e in a.changes(p,q)},{"NEW_SKU","SALE"})
        self.assertEqual(a.changes(None,q)[0]["type"],"NEW_PRODUCT")
    def test_disjoint_routes_merge(self):
        info={"code":"ANB-010","name":"bag","image":""}
        one=fixture("OK","ANB-010","02");two=fixture("OUT","ANB-010","18")
        two["url"]=a.BASE+"/item/detail/1_2_ANB-010_90?menu_store_id=3"
        result=a.rendered_anmille_product(info,[one,two])
        self.assertEqual(set(result["skus"]),{"02-04","18-04"});self.assertEqual(len(result["urls"]),2)
    def test_conflicting_route_rejected(self):
        info={"code":"ANB-010","name":"bag","image":""}
        with self.assertRaises(RenderUnknown):a.rendered_anmille_product(info,[fixture("OK","ANB-010","02"),fixture("OUT","ANB-010","02")])
    def test_first_run_silent_and_three_round_delist(self):
        catalog={str(i):{} for i in range(11)};current={i:product(i) for i in catalog}
        state,_,events=a.reconcile({},catalog,current,{})
        self.assertFalse(events)
        cat=dict(catalog);cur=dict(current);cat.pop("0");cur.pop("0")
        for i in range(3):
            state,_,events=a.reconcile(state,cat,cur,{},absent=lambda p:True)
            self.assertEqual(bool(events),i==2)
        self.assertEqual(events[0]["type"],"DELISTED")
        state,_,events=a.reconcile(state,cat,cur,{},absent=lambda p:True)
        self.assertEqual(len(events),1) # undelivered alert persists
        state["pending"]=[]
        _,_,events=a.reconcile(state,cat,cur,{},absent=lambda p:True)
        self.assertFalse(events)
    def test_transient_breaks_streak(self):
        catalog={str(i):{} for i in range(11)};current={i:product(i) for i in catalog}
        state,_,_=a.reconcile({},catalog,current,{})
        cat=dict(catalog);cur=dict(current);cat.pop("0");cur.pop("0")
        for verdict in (True,True,False,True,True):
            state,_,events=a.reconcile(state,cat,cur,{},absent=lambda p:verdict)
            self.assertFalse(events)
    def test_bad_catalog_coverage_aborts(self):
        with self.assertRaises(ValueError): a.reconcile({},{"1":{}},{},{})
    def test_failed_mail_pending_and_subject(self):
        event=a.changes(product("A"),product("A","OUT"))[0]
        with patch.object(a,"send_email",return_value=False) as s,patch.object(a,"send_bark") as b:
            self.assertEqual(a.notify([event]),[event]);self.assertIn("[an mille]",s.call_args[0][0]);b.assert_not_called()
    def test_stale_alert_dropped(self):
        e=a.changes(product("A"),product("A","OUT"))[0]
        self.assertFalse(a.valid_pending(e,{"A":product("A","OK")},set()))
        self.assertIsNone(a.valid_pending(e,{},set()))
        self.assertIsNone(a.valid_pending(e,{"A":product("A","OK",key="18-04")},set()))
if __name__=="__main__": unittest.main()
