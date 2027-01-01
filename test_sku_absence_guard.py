"""Offline, deterministic SKU withdrawal tests. All network/store/email mocked."""
import copy
import logging
import unittest
from unittest.mock import patch
from sku_absence_guard import WorkflowRun, formal_workflow_run, advance_variant_absence
from shopify_buyer_page import Observation, monitor_render_round, confirmed_skus, deliver_verified_pending, notification_key, probe, complete_actual_row_set
import pium_monitor, bubbles_monitor, andmary_monitor, darich_monitor, chalmiere_monitor
import amerge_pm_monitor as amerge

A="Pink / S"; B="Pink / M"
def run(n, ident=None):return WorkflowRun("repo/.github/workflows/example.yml@refs/heads/main",n,str(ident or 100+n))
def sample(rows,health=True):return {"healthy":health,"present":rows}
def env(n,ident=None):return {"GITHUB_WORKFLOW_REF":"repo/.github/workflows/example.yml@refs/heads/main","GITHUB_RUN_NUMBER":str(n),"GITHUB_RUN_ID":str(ident or 100+n)}
def obs(url,rows,complete=True):
    return Observation(url,"LIVE",{k:"BUYABLE" for k in rows},identities=rows,heading="product",actual_rows=rows,complete_rows=complete)
def transition(state,n,present,healthy=True,alias=None,identity=None):
    groups={"u":["u"],"v":["v"]} if alias is None else {"u":["u","v"],"v":["u","v"]}
    ss={"u":sample(present,healthy)}
    if alias is not None: ss["v"]=sample(alias)
    return advance_variant_absence(state,ss,groups,{"u":{A,B},"v":{A,B}},run(n,identity))

class RawEvidenceTests(unittest.TestCase):
    def row(self,label,vid):
        return {"label":label,"id":vid,"text":"", "actions":[{"label":"ADD TO BAG","enabled":True}]}
    def snapshot(self):
        return {"rows":[self.row(A,"111"),self.row(B,"112")],"heading":"product","dates":[],"completeRowSet":True}
    def test_complete_raw_rows_no_hidden_or_malformed_or_conflicting(self):
        a=self.snapshot()
        self.assertEqual(complete_actual_row_set(a,copy.deepcopy(a)),({A:"111",B:"112"},True))
        for mut in (
            lambda x:x.update(completeRowSet=False),
            lambda x:x["rows"][0].update(id=""),
            lambda x:x["rows"][0].update(label=""),
            lambda x:x["rows"][0].update(id="112"),
            lambda x:x["rows"][0].update(label=B),
            lambda x:x["rows"][0].update(actions=[]),
        ):
            b=copy.deepcopy(a);mut(b)
            self.assertEqual(complete_actual_row_set(b,copy.deepcopy(b)),({},False))
        b=copy.deepcopy(a);b["rows"].pop()
        self.assertEqual(complete_actual_row_set(a,b),({},False))
    def test_real_probe_wires_visible_absence_separately_from_unknown(self):
        from types import SimpleNamespace
        url="https://piumofficial.com/products/test"
        s=self.snapshot();s["rows"].pop(0)
        class Loc:
            @property
            def first(self):return self
            def wait_for(self,**kw):pass
            def inner_text(self,**kw):return "ordinary product"
        class Page:
            def goto(self,u,**kw):self.url=u;return SimpleNamespace(status=200)
            def locator(self,_):return Loc()
            def title(self):return "product"
            def wait_for_timeout(self,_):pass
            def evaluate(self,*_):return copy.deepcopy(s)
        got=probe(Page(),"pium",url,[A,B])
        self.assertEqual(got.page,"LIVE")
        self.assertEqual(got.skus,{A:"UNKNOWN",B:"BUYABLE"})
        self.assertEqual(got.actual_rows,{B:"112"})
        self.assertTrue(got.complete_rows)
        self.assertFalse(got.confirmed_absences)

class GuardTests(unittest.TestCase):
    def test_three_distinct_runs_same_size_not_colour_erasure(self):
        state,_=transition({},1,{A:"111",B:"112"})
        for n in (2,3,4):
            state,out=transition(state,n,{B:"112"})
            self.assertEqual(out,{"u":{A:"111"}} if n==4 else {})
        self.assertEqual(state["records"]["u"][A]["count"],3)
        o=obs("u",{B:"112"})
        o.confirmed_absences=out["u"]
        self.assertEqual(confirmed_skus(o,buyable=True),{A:False,B:True})
        self.assertEqual(confirmed_skus(o,buyable=False),{A:True,B:False})
        self.assertNotIn(A,o.skus) # no false claim of actual visible control

    def test_rerun_gap_unknown_and_reappearance(self):
        s,_=transition({},1,{A:"111",B:"112"})
        s,_=transition(s,2,{B:"112"})
        s,out=transition(s,2,{B:"112"})
        self.assertEqual(s["records"]["u"][A]["count"],1);self.assertFalse(out)
        s,_=transition(s,4,{B:"112"})
        self.assertEqual(s["records"]["u"][A]["count"],1)
        s,_=transition(s,5,{B:"112"},False)
        self.assertFalse(s["records"])
        s,_=transition(s,6,{B:"112"})
        s,_=transition(s,7,{A:"111",B:"112"})
        self.assertFalse(s["records"])
        s,_=transition(s,8,{B:"112"})
        self.assertEqual(s["records"]["u"][A]["count"],1)

    def test_legacy_unconfirmed_no_seed_and_no_formal_run(self):
        s,_=transition({},2,{B:"112"})
        for n in (3,4,5):
            s,out=transition(s,n,{B:"112"});self.assertFalse(out)
        unchanged,out=advance_variant_absence(s,{}, {}, {},None)
        self.assertEqual(unchanged,s);self.assertFalse(out)
        self.assertIsNone(formal_workflow_run({"GITHUB_RUN_NUMBER":"9"}))

    def test_alias_same_row_present_and_identity_rename_protects(self):
        s,_=transition({},1,{A:"111",B:"112"})
        for n in (2,3,4):
            s,out=transition(s,n,{B:"112"},alias={"new label / S":"111",B:"112"})
            self.assertFalse(out)
        self.assertNotIn(A,s["records"].get("u",{}))
        s,out=transition(s,5,{A:"999",B:"112"})
        self.assertFalse(out);self.assertNotIn(A,s["identities"]["u"])
    
    def test_same_id_rename_no_duplicate_historical_absence(self):
        s,_=transition({},1,{A:"111",B:"112"})
        s,out=transition(s,2,{"renamed / S":"111",B:"112"})
        self.assertFalse(out); self.assertNotIn(A,s["identities"]["u"])
        self.assertNotIn("renamed / S",s["identities"]["u"])
        for n in (3,4,5):
            s,out=transition(s,n,{B:"112"});self.assertFalse(out)

    def test_failed_mail_retries_only_fresh_confirmation(self):
        e={"type":"SOLD_OUT","url":"https://piumofficial.com/products/test","sku":A,"product_name":"x"}
        u=e["url"];o=obs(u,{B:"112"});o.confirmed_absences={A:"111"}
        f={};sent=[]
        deliver_verified_pending({},f,[e],{u:o},lambda es:sent.extend(es),brand="pium",logger=logging.getLogger("test"))
        self.assertIn(notification_key(e),f["_buyer_pending"]);self.assertEqual(len(sent),1)
        f2={};sent.clear()
        deliver_verified_pending(f,f2,[],{u:obs(u,{B:"112"})},lambda es:sent.extend(es),brand="pium",logger=logging.getLogger("test"))
        self.assertFalse(sent);self.assertIn(notification_key(e),f2["_buyer_pending"])
        f3={}
        deliver_verified_pending(f2,f3,[],{u:o},lambda es:{notification_key(x) for x in es},brand="pium",logger=logging.getLogger("test"))
        self.assertFalse(f3["_buyer_pending"])
        f4={}
        deliver_verified_pending(f2,f4,[],{u:obs(u,{A:"111",B:"112"})},lambda _:self.fail("old OUT sent on BUYABLE"),brand="pium",logger=logging.getLogger("test"))
        self.assertFalse(f4["_buyer_pending"])

class EntryTests(unittest.TestCase):
    def test_all_four_shopify_production_entries(self):
        for mod,brand,host,polarity,discover in (
            (pium_monitor,"pium","piumofficial.com",False,"fetch_all_products"),
            (bubbles_monitor,"bubbles","bubblesclothing.jp",False,"fetch_all_products"),
            (andmary_monitor,"andmary","andmary.co.jp",True,"discover_products"),
            (darich_monitor,"darich","www.darich.shop",True,"discover_products")):
            with self.subTest(brand=brand):
                url="https://"+host+"/products/test"; key="test" if polarity else url
                state={key:{"name":"product","skus":{A:polarity,B:polarity},"price":5000,"compare":0,"image":""},
                       "_seen" if polarity else "_seen_urls":[key]}
                writes=[];sent=[]
                for n in range(1,7):
                    labels={A:"111",B:"112"} if n in (1,6) else {B:"112"}
                    product={"handle":"test","title":"product","variants":[{"title":l,"available":False,"price":"5000"} for l in labels],"images":[]}
                    observation=obs(url,labels)
                    def real_probe(b,p,c,**kwargs):
                        with patch("shopify_buyer_page.time.sleep"):
                            return monitor_render_round(b,p,{url:c[url]},probe_page=lambda _u,_l:copy.deepcopy(observation),**kwargs)
                    def notify(rows):sent.extend((e["type"],e.get("sku")) for e in rows);return {notification_key(e) for e in rows}
                    with patch.dict("os.environ",env(n),clear=False), patch.object(mod,"load_state",return_value=copy.deepcopy(state)),patch.object(mod,discover,return_value=[product]),patch.object(mod,"monitor_render_round",side_effect=real_probe),patch.object(mod,"save_state",side_effect=lambda s:writes.append(copy.deepcopy(s))),patch.object(mod,"notify_events",side_effect=notify),patch.object(mod,"send_email",side_effect=AssertionError("live mail forbidden")):
                        mod.main()
                    state=writes[-1]
                    if n<4:self.assertEqual(sent,[])
                    if n in (4,5):self.assertEqual(sent,[("SOLD_OUT",A)])
                    self.assertEqual(state[key]["skus"][B],polarity)
                self.assertEqual(sent,[("SOLD_OUT",A),("RESTOCK",A)])

    def test_shopify_current_catalogue_stale_or_partial_never_count(self):
        url="https://piumofficial.com/products/test"; state={url:{"skus":{A:False,B:False}}}
        for n in range(1,6):
            labels={A:"111",B:"112"} if n==1 else {B:"112"}
            cat={url:[A,B]} if n in (1,2,3) else {url:[B]}
            o=obs(url,labels,complete=n!=4)
            with patch.dict("os.environ",env(n),clear=False):
                result,sched=monitor_render_round("pium",state,cat,probe_page=lambda _u,_l:o)
            state["_buyer_page_schedule"]=sched
            self.assertFalse(result[url].confirmed_absences)
        self.assertEqual(sched["sku_absence"]["records"][url][A]["count"],1)

    def test_chalmiere_exact_historical_id_bridge(self):
        m=chalmiere_monitor;code="BL645X04C";url="https://shop.axesfemme.com/brandproduct/chalmiere/0/"+code+"/"
        vid=code+"001";other=code+"002"
        previous={"products":{code:{"name":"x","url":url,"variants":{vid:{"label":A,"buyable":True,"image":""},other:{"label":B,"buyable":True,"image":""}},"price":0,"compare":0}},"pending":{},"baseline_unparsed":[]}
        o=obs(url,{B:other});o.confirmed_absences={A:vid}
        meta=copy.deepcopy(previous["products"][code])
        with patch.object(m,"parse_japan_product",return_value=meta):
            current=m.load_japan_snapshot({code:url},{url:o},previous,fetch=lambda _:"",workers=1)
        self.assertFalse(current[code]["variants"][vid]["buyable"]);self.assertTrue(current[code]["variants"][other]["buyable"])
        result=m.reconcile_japan(previous,current)
        sent=[]
        m.deliver_japan_pending(result["pending"],current,notify=lambda kind,events:sent.extend(events) or True)
        self.assertEqual([(e["type"],e["variant"]) for e in sent],[("SOLD_OUT",vid)])

    def test_amerge_exact_same_code_matrix_and_outbox(self):
        code="250620789008";gid="g"+code+"2002";gid2="g"+code+"0902";a="M_IVORY";b="M_BLACK"
        def card(g):return {"gid":g,"name":"x","variation":"","image":"","price":100}
        state={g:{**card(g),"hinban":code,"stocks":{a:True,b:True}} for g in (gid,gid2)}
        state["_seen"]=[gid,gid2]
        writes=[];sent=[]
        for n in range(1,7):
            rows={a:code+"2002",b:code+"0902"} if n in (1,6) else {b:code+"0902"}
            def discover():
                amerge.SKU_ABSENCE_CATALOGUE_COMPLETE=True
                return {g:card(g) for g in (gid,gid2)}
            def detail(g,info):
                info["_actual_sku_rows"]={"healthy":True,"present":rows,"observed":rows}
                return code,{x:True for x in rows}
            def notify(events):sent.extend((e["type"],e["sku"]) for e in events);return {e["type"] for e in events}
            with patch.dict("os.environ",env(n),clear=False),patch.object(amerge,"HISTORICAL_ROUTES",{}),patch.object(amerge,"load_state",return_value=copy.deepcopy(state)),patch.object(amerge,"discover_gids",side_effect=discover),patch.object(amerge,"parse_detail",side_effect=detail),patch.object(amerge,"save_state",side_effect=lambda s:writes.append(copy.deepcopy(s))),patch.object(amerge,"time"),patch.object(amerge,"notify_events",side_effect=notify),patch.object(amerge,"send_email",side_effect=AssertionError("live mail forbidden")):
                amerge.main()
            state=writes[-1]
            if n<4:self.assertEqual(sent,[])
            if n in (4,5):self.assertEqual(sent,[("SOLD_OUT",a)])
            self.assertTrue(state[gid]["stocks"][b]);self.assertTrue(state[gid2]["stocks"][b])
        self.assertEqual(sent,[("SOLD_OUT",a),("RESTOCK",a)])

if __name__=="__main__":unittest.main()
