import json, unittest
from datetime import datetime
from unittest.mock import patch
import anmille_monitor as a

def product(code,state="OK",price=1000,key="02-04"):
    return {"code":code,"name":code,"image":"","url":a.BASE+"/item/detail/1_2_"+code+"_1?menu_store_id=3",
            "skus":{key:{"label":"オフホワイト(02) / F","color":"02","size":"F","state":state,"qty":1,
                         "price":price,"original":1000,"opens_at_jst":"","shipping":""}}}

def fixture(selling="1",end="1",word="",detail_stock=999,real_stock=0):
    obj={"colors":[{"color_code":"02","color_name":"オフホワイト","sizes":[{"goods_id":"7","size_code":"04","size_name":"F",
         "stock":detail_stock,"size_proper":"1,000","size_sale":"","is_selling":selling,"is_selling_end":end,
         "arrival_request_wording":word}]}]}
    h="var store_id = '1';<th>品番</th><td>ANC-1</td>const item_stock = "+json.dumps(obj)+";"
    api={"status":"success","list":[{"goods_id":7,"goods_store_stocks":{"1":{"1":{"stock":real_stock}}}}]}
    return h,json.dumps(api)

class TestAnMille(unittest.TestCase):
    def test_real_zero_overrides_placeholder(self):
        h,j=fixture()
        self.assertEqual(a.parse_detail(h,"ANC-1","1_2_ANC-1_1",lambda u:j)["02-04"]["state"],"OUT")
    def test_real_stock_and_sale_flag(self):
        h,j=fixture(real_stock=3)
        self.assertEqual(a.parse_detail(h,"ANC-1","1_2_ANC-1_1",lambda u:j)["02-04"]["state"],"OK")
    def test_coming_soon_not_sold_out(self):
        h,j=fixture(selling="",word="1月1日(金)0:00より販売開始",real_stock=7)
        now=datetime(2026,12,30,22,0,tzinfo=a.JST)
        self.assertEqual(a.parse_detail(h,"ANC-1","1_2_ANC-1_1",lambda u:j,now)["02-04"]["state"],"UPCOMING")
    def test_wrong_brand_rejected(self):
        h,j=fixture(real_stock=3)
        with self.assertRaises(ValueError): a.parse_detail(h,"ANC-1","1_1_ANC-1_1",lambda u:j)
    def test_missing_stock_unknown(self):
        h,j=fixture()
        with self.assertRaises(ValueError): a.parse_detail(h,"ANC-1","1_2_ANC-1_1",lambda u:'{"status":"success","list":[]}')
    def test_launch_and_sold_out(self):
        for old,new,want in [("UPCOMING","OK","OPEN"),("UPCOMING","OUT","SOLD_OUT"),("OK","OUT","SOLD_OUT"),("OUT","OK","RESTOCK"),("OUT","UPCOMING","UPCOMING")]:
            self.assertEqual(a.changes(product("A",old),product("A",new))[0]["type"],want)
    def test_new_color_and_price(self):
        p=product("A");q=product("A",price=800);q["skus"]["18-04"]=dict(q["skus"]["02-04"])
        self.assertEqual({e["type"] for e in a.changes(p,q)},{"NEW_SKU","SALE"})
        self.assertEqual(a.changes(None,q)[0]["type"],"NEW_PRODUCT")
    def test_disjoint_routes_merge(self):
        info={"code":"ANB-010","name":"bag","image":"","routes":{"1_2_ANB-010_1":["02"],"1_2_ANB-010_90":["18"]}}
        one=product("ANB-010")["skus"]; two={"18-04":dict(one["02-04"],color="18",label="ブラック(18) / F")}
        with patch.object(a,"parse_detail",side_effect=[one,two]):
            result=a.read_product(info,lambda u:"fixture")
        self.assertEqual(set(result["skus"]),{"02-04","18-04"});self.assertEqual(len(result["urls"]),2)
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
if __name__=="__main__": unittest.main()
