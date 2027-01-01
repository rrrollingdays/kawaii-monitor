import unittest,copy,json,asyncio
from unittest.mock import patch
import variant_removal_guard as g
import liz_purchase_page as lp
import lizlisa_monitor as lm
import honeymew_monitor as hm
import honeymew_rendered as hr
RUN=lambda n:(n,str(900+n))
ROOT="11111111-1111-1111-1111-111111111111"
A="22222222-2222-2222-2222-222222222222"
B="33333333-3333-3333-3333-333333333333"
CODE="TEST1"
LURL="https://www.tokyokawaiilife.jp/fs/lizlisaadmin/111-2222-0"
LCODE="111-2222-0"
PINK="ピンク(110) / S"
BLACK="ブラック(104) / S"
H1="ピンク / S"
H2="ブラック / S"
K1=g.honey_id("ピンク","S")
K2=g.honey_id("ブラック","S")
def hproduct(rid,color,ean,root=ROOT):
    return {"shortid":rid,"root_product_number":CODE,"product_name":CODE,
            "belonging_to":[{"shortid":root,"product_number":CODE}],
            "color_japanese":color,"sku":json.dumps([{"tags":[{"label":"S"}],"ean":ean}])}
def hpage(rows,complete=True,root=ROOT,code=CODE,issue=None):
    return {"root":root,"code":code,"page_state":"LIVE","absence_complete":complete,
            "actual_rows":rows,"issue":issue}
def hstate():
    return {A:{"name":"item","skus":{H1:False},"style_code":CODE,"root_id":ROOT,"root_url":"url"},
            B:{"name":"item","skus":{H2:False},"style_code":CODE,"root_id":ROOT,"root_url":"url"}}
def hstep(prev,products,actual,n):
    state=copy.deepcopy(prev)
    events=hm.reconcile_removed_variants(prev,state,products,{ROOT:actual},
                                  round_id=RUN(n),confirmed_styles=set())
    return state,events
HP=[hproduct(A,"ピンク","id1"),hproduct(B,"ブラック","id2")]
def lpage(names,complete=True):
    return {"name":"item","number":LCODE,"image":"","absence_complete":complete,
            "skus":[{"name":name,"sold_out":v} for name,v in names.items()]}
def lstep(prev,info,n,healthy=True):
    state=copy.deepcopy(prev)
    events=lm.reconcile_removed_variants(prev,state,{LURL:info},{LURL},set(),
                                           healthy=healthy,round_id=RUN(n))
    return state,events
def lizhtml(rows,tail=True,code=LCODE):
    html='<html><body><table><tr><td>品番</td><td>'+code+'</td></tr></table><table class="FS2_additional_image_tableVariation_table">'
    for i,(color,kind) in enumerate(rows):
        label=color
        if kind=="buy":control='<input type="image" name="varno_1_'+str(i+1)+'" src="AdditionalImageInCartButton.gif" alt="カートに入れる">'
        elif kind=="sold":control='<a href="/fs/lizlisaadmin/ArrivalInformationEntry.html?goods='+code+'&variation=1_'+str(i+1)+'">入荷お知らせメール</a>'
        elif kind=="both":
            label+=" / SOLD OUT"
            control='<input type="image" name="varno_1_'+str(i+1)+'" src="AdditionalImageInCartButton.gif" alt="カートに入れる">'
        else:control=''
        html+='<tr><th>S</th><td>'+label+'</td><td>'+control+'</td></tr>'
    return html+('</table></body></html>' if tail else '')
class GuardTests(unittest.TestCase):
    def test_three(self):
        counts={}
        for n in (1,2,3):
            counts,e=g.absent_rows({"a":"A"},{"A":False},{"b":False},counts,RUN(n),healthy=True)
            self.assertEqual(len(e),n==3)
    def test_gap_rerun_unknown(self):
        c,_=g.absent_rows({"a":"A"},{"A":False},{"b":False},{},RUN(1),healthy=True)
        r,_=g.absent_rows({"a":"A"},{"A":False},{"b":False},c,RUN(1),healthy=True)
        self.assertEqual(r,c)
        r,_=g.absent_rows({"a":"A"},{"A":False},{"b":False},r,RUN(3),healthy=True)
        self.assertEqual(len(r["a"]),1)
        self.assertEqual(g.absent_rows({"a":"A"},{"A":False},{"b":None},r,RUN(4),healthy=True),({},[]))
        self.assertEqual(g.absent_rows({"a":"A"},{"A":False},{"b":False},r,None,healthy=True),({},[]))
    def test_present_out_old(self):
        self.assertEqual(g.absent_rows({"a":"A"},{"A":False},{"a":True}, {},RUN(1),healthy=True),({},[]))
        self.assertEqual(g.absent_rows({"a":"A"},{"A":True},{"b":True}, {},RUN(1),healthy=True),({},[]))
        self.assertEqual(g.absent_rows({},{"A":False},{"b":True},{},RUN(1),healthy=True),({},[]))
class LizTests(unittest.TestCase):
    def test_parse_healthy(self):
        p=lp.parse_liz_purchase_page(lizhtml([("ピンク(110)","sold"),("ブラック(104)","buy")]),LCODE)
        self.assertTrue(p.absence_complete)
        self.assertEqual([x["sold_out"] for x in p],[True,False])
    def test_parse_partial_unknown_conflict(self):
        for html in (lizhtml([("ブラック(104)","buy")],False),
                     lizhtml([("ブラック(104)","unknown")]),
                     lizhtml([("ブラック(104)","both")]),
                     lizhtml([("ブラック(104)","buy"),("ブラック(104)","buy")]),
                     lizhtml([("ブラック(104)","buy")],code="999-9999-0")):
            self.assertFalse(getattr(lp.parse_liz_purchase_page(html,LCODE),"absence_complete",False))
    def test_three_and_return(self):
        state={LURL:{"name":"item","skus":{PINK:False,BLACK:False}}}
        state,e=lstep(state,lpage({PINK:False,BLACK:False}),1)
        self.assertFalse(e)
        for n in (2,3,4):
            state,e=lstep(state,lpage({BLACK:False}),n)
            self.assertEqual(len(e),n==4)
        self.assertTrue(state[LURL]["skus"][PINK])
        state,e=lstep(state,lpage({BLACK:False}),5)
        self.assertFalse(e)
        _,change=lm.merge_observations(state[LURL],{PINK:False,BLACK:False},"x")
        self.assertEqual(change,[(PINK,"RESTOCK")])
    def test_no_old_seed_wrong_or_partial(self):
        state={LURL:{"name":"item","skus":{PINK:False,BLACK:False},"purchase_controls_v3":[PINK]}}
        for n in (1,2,3):
            state,e=lstep(state,lpage({BLACK:False}),n)
            self.assertFalse(e)
        self.assertFalse(state[LURL]["skus"][PINK])
        self.assertNotIn(g.liz_id(PINK),state[LURL]["variant_proof"])
        state,e=lstep(state,lpage({PINK:False,BLACK:False}),4)
        state,e=lstep(state,lpage({BLACK:False}),5)
        state,e=lstep(state,lpage({BLACK:False},False),6)
        self.assertEqual(state["_variant_absence"],{})
        state,e=lstep(state,lpage({BLACK:False}),7,healthy=False)
        self.assertEqual(state["_variant_absence"],{})
    def test_alias_present(self):
        state={LURL:{"name":"item","skus":{PINK:False,BLACK:False}}}
        state,e=lstep(state,lpage({PINK:False,BLACK:False}),1)
        alias="サクラ(110) / S"
        for n in (2,3,4):
            state,e=lstep(state,lpage({alias:False,BLACK:False}),n)
            self.assertFalse(e)
        self.assertFalse(state["_variant_absence"])
    def test_size_alias_and_real_removal(self):
        state={LURL:{"name":"item","skus":{PINK:False,BLACK:False}}}
        state,e=lstep(state,lpage({PINK:False,BLACK:False}),1)
        for n in (2,3,4):
            state,e=lstep(state,lpage({"ピンク(110) / Sサイズ":False,BLACK:False}),n)
            self.assertFalse(e)
        self.assertFalse(state["_variant_absence"])
        # Historical same-colour size is only absent if another concrete size remains.
        state={LURL:{"name":"item","skus":{PINK:False,"ピンク(110) / M":False}}}
        state,e=lstep(state,lpage({PINK:False,"ピンク(110) / M":False}),5)
        for n in (6,7,8):
            state,e=lstep(state,lpage({"ピンク(110) / M":False}),n)
        self.assertEqual(e[0]["sku"],PINK)
    def test_notification_retry(self):
        state={"_event_outbox":[{"type":"SOLD_OUT"}]}
        with patch.object(lm,"notify_events",return_value=set()),patch.object(lm,"save_state") as save:
            lm.flush_outbox(state)
            self.assertEqual(len(state["_event_outbox"]),1)
        with patch.object(lm,"notify_events",return_value={"SOLD_OUT"}),patch.object(lm,"save_state") as save:
            lm.flush_outbox(state)
            self.assertEqual(state["_event_outbox"],[])
class HoneyTests(unittest.TestCase):
    def setUp(self):
        hm.CATALOG_ACCESS_RESTRICTED=False
    def test_three_and_return(self):
        state,e=hstep(hstate(),HP,hpage({K1:"BUYABLE",K2:"BUYABLE"}),1)
        self.assertFalse(e)
        for n in (2,3,4):
            state,e=hstep(state,[HP[1]],hpage({K2:"BUYABLE"}),n)
            self.assertEqual(len(e),n==4)
        self.assertTrue(state[A]["skus"][H1])
        self.assertEqual(e[0]["sku"],H1)
        state,e=hstep(state,[HP[1]],hpage({K2:"BUYABLE"}),5)
        self.assertFalse(e)
        # Ordinary existing comparison on exact reappearance treats true->false as RESTOCK.
        verified=hm.confirmed_stock(hm.parse_record(HP[0]),{"page_state":"LIVE","code":CODE,"rows":{H1:"BUYABLE"}})
        self.assertTrue(state[A]["skus"][H1] and verified[H1] is False)
    def test_history_proof_not_old_bool(self):
        state=hstate()
        for n in (1,2,3):
            state,e=hstep(state,[HP[1]],hpage({K2:"BUYABLE"}),n)
            self.assertFalse(e)
        self.assertFalse(state[A]["skus"][H1])
        self.assertNotIn("variant_proof",state[A])
    def test_partial_gap_restricted_identity(self):
        state,e=hstep(hstate(),HP,hpage({K1:"BUYABLE",K2:"BUYABLE"}),1)
        state,e=hstep(state,[HP[1]],hpage({K2:"BUYABLE"}),2)
        self.assertTrue(state["_variant_absence"])
        for page in (hpage({K2:"BUYABLE"},False),
                     hpage({K2:"UNKNOWN"},True),
                     hpage({K2:"BUYABLE"},code="OTHER"),
                     hpage({K2:"BUYABLE"},issue="HTTP 429")):
            checked,e=hstep(state,[HP[1]],page,3)
            self.assertFalse(e);self.assertFalse(checked["_variant_absence"])
        checked,e=hstep(state,[HP[1]],hpage({K2:"BUYABLE"}),4)
        self.assertEqual(len(checked["_variant_absence"][A][K1]),1)
    def test_alias_same_ean(self):
        state,e=hstep(hstate(),HP,hpage({K1:"BUYABLE",K2:"BUYABLE"}),1)
        alias=hproduct(A,"サクラ","id1")
        ak=g.honey_id("サクラ","S")
        for n in (2,3,4,5):
            state,e=hstep(state,[alias,HP[1]],hpage({ak:"BUYABLE",K2:"BUYABLE"}),n)
            self.assertFalse(e)
        self.assertIn(K1,state[A]["variant_alias_conflicts"])
        self.assertFalse(state[A]["skus"][H1])
    def test_one_size_disappears_same_color(self):
        product=hproduct(A,"ピンク","id1")
        product["sku"]=json.dumps([{"tags":[{"label":"S"}],"ean":"id1"},{"tags":[{"label":"M"}],"ean":"id3"}])
        km=g.honey_id("ピンク","M")
        state=hstate()
        state[A]["skus"]["ピンク / M"]=False
        state,e=hstep(state,[product,HP[1]],hpage({K1:"BUYABLE",km:"BUYABLE",K2:"BUYABLE"}),1)
        for n in (2,3,4):
            state,e=hstep(state,[product,HP[1]],hpage({km:"BUYABLE",K2:"BUYABLE"}),n)
        self.assertEqual(e[0]["sku"],H1)
        self.assertFalse(state[A]["skus"]["ピンク / M"])
    def test_notification_retry(self):
        state={"_variant_absence_outbox":[{"type":"SOLD_OUT"}]}
        with patch.object(hm,"notify_events",return_value={"SOLD_OUT":False}),patch.object(hm,"save_state"):
            hm.flush_removed_outbox(state)
            self.assertEqual(len(state["_variant_absence_outbox"]),1)
        with patch.object(hm,"notify_events",return_value={"SOLD_OUT":True}),patch.object(hm,"save_state"):
            hm.flush_removed_outbox(state)
            self.assertEqual(state["_variant_absence_outbox"],[])
class FakePage:
    def __init__(self,unknown=False,duplicate=False):
        self.url="";self.checked=0;self.unknown=unknown;self.duplicate=duplicate
    async def goto(self,url,**kwargs):
        self.url=url
        return type("Response",(),{"status":200})()
    async def title(self):return CODE
    def locator(self,*args):return self
    async def count(self):return 0
    def dom(self):
        colors=[{"id":"apparel-add-to-cart-color-1-a","name":"ブラック","checked":True,"status":""}]
        if self.duplicate:colors+=colors
        return {"codes":[CODE],"areaCount":1,"colors":colors,
                "sizes":[{"id":"apparel-add-to-cart-size-1-a","name":"S","checked":True,"status":"","disabled":False}],
                "actions":[{"text":"カートへ入れる","disabled":self.unknown}],"purchaseText":""}
class RenderTests(unittest.TestCase):
    def test_actual_enumeration_not_catalogue(self):
        async def wait(page,*args,**kwargs):return page.dom()
        async def snap(page):return page.dom()
        async def noop(*args,**kwargs):pass
        async def test():
            for unknown,duplicate,expect in ((False,False,True),(True,False,False),(False,True,False)):
                page=FakePage(unknown,duplicate)
                with patch.object(hr,"wait_state",wait),patch.object(hr,"snapshot",snap),patch.object(hr,"dismiss_optional_cookie_dialog",noop),patch.object(hr.asyncio,"sleep",noop):
                    result=await hr.inspect(page,ROOT,{"code":CODE,"colors":{"ピンク":["S"],"ブラック":["S"]}},asyncio.Event())
                self.assertEqual(result["absence_complete"],expect)
                self.assertEqual(result["rows"][H1],"UNKNOWN")
                if expect:self.assertEqual(result["actual_rows"],{K2:"BUYABLE"})
        asyncio.run(test())
