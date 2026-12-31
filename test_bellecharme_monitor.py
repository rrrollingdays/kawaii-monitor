import copy
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import bellecharme_monitor as m

CODE="1162120010"
OTHER = {str(1160000000+i):{"name":"Other","url":f"{m.BASE_URL}/display/item/{1160000000+i}/?b={m.BRAND}"} for i in range(10)}
INFO={"name":"Crystal Ribbon Chain Bag","url":f"{m.BASE_URL}/display/item/{CODE}/?b={m.BRAND}","image":""}
CATALOG={**OTHER,CODE:INFO}
SKU={"123":{"variant":"オフホワイト","size":"FREE","state":"OK","price":9900},
     "456":{"variant":"ブラック","size":"FREE","state":"OUT","price":9900}}
EXPLICIT="<p>この商品は売り切れなどの理由により表示しておりません。</p>"

def fixture(rows, gid=CODE, brand="Belle Charme"):
    out="<p>店舗お取寄せについて</p>"
    last=None
    for color,sid,size,hint,price in rows:
        if last!=color:
            out+=f'<p class="cart_pic__desc__color">カラー：{color}</p>'
            last=color
        out+=(f'<dl class="cart_inbox clearfix f_wrap targetCoupon"><dt>{size}/{hint}</dt><dd>'
              f'<a data-item_brand="{brand}">カートに入れる</a>'
              f'<input name="shopSkuCd" value="{sid}"><input name="parteGoodsId" value="{gid}">'
              f'<input name="parteGoodsSalePrice" value="{price}"></dd></dl>')
    return out

class BelleTests(unittest.TestCase):
    def setUp(self):
        self.state={}
        self.events=[]
        self.delivery_fails=False

    def run_round(self,catalog=CATALOG,skus=None,status=m.ITEM_OK):
        def fetch(gid):
            if gid==CODE:
                if status!=m.ITEM_OK:
                    return None,0,status
                data=copy.deepcopy(skus or SKU)
            else:
                data=copy.deepcopy(SKU)
            return data,next(iter(data.values()))["price"],m.ITEM_OK
        def notify(events):
            self.events.extend(copy.deepcopy(events))
            return list(events) if self.delivery_fails else []
        with patch.object(m,"fetch_list_goods",return_value=catalog), patch.object(m,"fetch_item_state",side_effect=fetch), patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(self.state)), patch.object(m,"save_state",side_effect=lambda s:setattr(self,"state",copy.deepcopy(s))), patch.object(m,"notify_events",side_effect=notify), patch.object(m.time,"sleep"):
            m.main()

    def test_baseline_silent_and_no_repeat(self):
        self.run_round()
        self.assertEqual(len(self.state["_goods"]),11)
        self.assertEqual(self.state["_last_coverage"]["current_catalog_skus"],22)
        self.run_round()
        self.assertEqual([],self.events)

    def test_first_baseline_temporary_failure_not_new(self):
        self.run_round(status=m.ITEM_TRANSIENT)
        self.assertIn(CODE,self.state["_seen_goods"])
        self.run_round()
        self.assertEqual([],self.events)

    def test_new_product_distinct_from_new_sku(self):
        self.run_round(catalog=OTHER)
        self.run_round()
        self.assertEqual(["NEW_PRODUCT"],[e["type"] for e in self.events])
        current={**SKU,"789":{"variant":"ピンク","size":"FREE","state":"OK","price":9900}}
        self.run_round(skus=current)
        self.assertEqual(["NEW_PRODUCT","NEW_SKU"],[e["type"] for e in self.events])
        self.run_round(skus=current)
        self.assertEqual(2,len(self.events))

    def test_exact_stock_and_sku_price_transitions(self):
        self.run_round()
        current=copy.deepcopy(SKU)
        current["123"].update(state="OUT",price=7920)
        current["456"].update(state="OK")
        self.run_round(skus=current)
        self.assertCountEqual(["SOLD_OUT","RESTOCK","SALE"],[e["type"] for e in self.events])
        price=next(e for e in self.events if e["type"]=="SALE")
        self.assertEqual((price["old_price"],price["new_price"],price["sku"]),(9900,7920,"オフホワイト / FREE"))
        current["123"]["price"]=9900
        self.run_round(skus=current)
        self.assertEqual("PRICE_UP",self.events[-1]["type"])

    def test_opening_is_not_restock_or_sellout(self):
        prev=copy.deepcopy(SKU); prev["123"]["state"]="UPCOMING"
        self.run_round(skus=prev)
        self.run_round()
        self.assertEqual(["OPEN"],[e["type"] for e in self.events])

    def test_partial_rows_preserve_history(self):
        self.run_round()
        self.run_round(skus={"123":SKU["123"]})
        self.assertTrue(self.state["_goods"][CODE]["skus"]["456"]["missing"])
        self.run_round()
        self.assertEqual([],self.events)

    def test_transient_does_not_delist_and_explicit_alert_once(self):
        self.run_round()
        for _ in range(5):
            self.run_round(status=m.ITEM_TRANSIENT)
        self.assertEqual([],self.events)
        for _ in range(2):
            self.run_round(catalog=OTHER,status=m.ITEM_UNAVAILABLE)
        self.assertEqual([],self.events)
        self.run_round(status=m.ITEM_TRANSIENT)
        for _ in range(3):
            self.run_round(catalog=OTHER,status=m.ITEM_UNAVAILABLE)
        self.assertEqual(["DELISTED"],[e["type"] for e in self.events])
        self.run_round(catalog=OTHER,status=m.ITEM_UNAVAILABLE)
        self.assertEqual(1,len(self.events))
        self.run_round()
        self.assertEqual(["DELISTED","RESTOCK"],[e["type"] for e in self.events])

    def test_mail_failures_retry_state(self):
        self.run_round()
        cur=copy.deepcopy(SKU);cur["123"]["state"]="OUT"
        self.delivery_fails=True
        self.run_round(skus=cur)
        self.assertEqual(1,len(self.state["_pending_events"]))
        self.delivery_fails=False
        self.run_round(skus=cur)
        self.assertEqual([],self.state["_pending_events"])
        self.assertEqual(["SOLD_OUT","SOLD_OUT"],[e["type"] for e in self.events])

    def test_mass_failure_aborts_no_new_state(self):
        self.run_round()
        old=copy.deepcopy(self.state)
        with patch.object(m,"fetch_list_goods",return_value=CATALOG),patch.object(m,"fetch_item_state",return_value=(None,0,m.ITEM_TRANSIENT)),patch.object(m,"load_state",return_value=old),patch.object(m,"save_state") as save,patch.object(m,"notify_events") as notify,patch.object(m.time,"sleep"):
            with self.assertRaises(RuntimeError):
                m.main()
            save.assert_called_once_with({**old,"_unavailable_count":{}});notify.assert_not_called()

    def test_strict_per_sku_store_order_preorder_and_unrecognized(self):
        rows=[("オフ","111","S","在庫あり",9900),
              ("オフ","112","M","店舗 <span>お取り寄せ</span>",9900),
              ("ピンク","113","S",'在庫あり <span class="deliveryplan">1月中旬出荷予定</span>',8800),
              ("ピンク","114","M","在庫なし",8800),
              ("赤","115","M","予約受付前",8800)]
        skus,price=m.parse_item_page(fixture(rows),CODE)
        self.assertEqual(price,9900)
        self.assertEqual([v["state"] for v in skus.values()],["OK","OUT","OK","OUT","UPCOMING"])
        self.assertEqual(skus["113"]["shipping"],"1月中旬出荷予定")
        self.assertEqual({},m.parse_item_page(fixture([("赤","115","M","予期しない状態",8800)]),CODE)[0])
        self.assertEqual({},m.parse_item_page(fixture(rows,brand="OLIVE des OLIVE"),CODE)[0])
        self.assertEqual({},m.parse_item_page(fixture(rows,gid="000"),CODE)[0])

    def test_rendered_adapter_is_production_entrypoint(self):
        for evidence, expected in [("UNKNOWN",m.ITEM_TRANSIENT),("DELISTED",m.ITEM_UNAVAILABLE)]:
            with patch.object(m,"read_buyer_page",return_value=({},0,evidence)):
                self.assertEqual(m.fetch_item_state(CODE),(None,0,expected))
        with patch.object(m,"read_buyer_page",return_value=(SKU,9900,"LIVE")):
            self.assertEqual(m.fetch_item_state(CODE),(SKU,9900,m.ITEM_OK))
        self.assertFalse(m.explicit_unavailable("<script>"+EXPLICIT+"</script>"))

    def test_upcoming_soldout(self):
        prev=copy.deepcopy(SKU); prev["123"]["state"]="UPCOMING"
        self.run_round(skus=prev)
        prev["123"]["state"]="OUT"
        self.run_round(skus=prev)
        self.assertEqual(["SOLD_OUT"],[e["type"] for e in self.events])

    def test_title_categories_and_delivery_failure_retry(self):
        events=[m.make_event(kind,CODE,INFO,"FREE",old_price=9900,new_price=7920,discount="-20") for kind in m.TYPE_LABEL]
        with patch.object(m,"send_email",return_value=True) as send,patch.object(m,"send_wechat"),patch.object(m,"send_bark"):
            self.assertEqual([],m.notify_events(events))
            subjects=[a.args[0] for a in send.call_args_list]
            for name in m.TYPE_LABEL.values():
                self.assertTrue(any(name in x for x in subjects),name)
        with patch.object(m,"send_email",return_value=False),patch.object(m,"send_wechat") as wx,patch.object(m,"send_bark") as bark:
            self.assertEqual(events,m.notify_events(events))
            wx.assert_not_called();bark.assert_not_called()

if __name__=="__main__":
    unittest.main()
