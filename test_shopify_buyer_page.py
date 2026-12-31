import unittest
from datetime import datetime
from shopify_buyer_page import (JST, Observation, advance_delist, classify_snapshot,
                                classify_row, launch_date, reconcile_skus, exact_route,
                                state_targets, advance_delist_record)

NOW = datetime(2026,12,31,22,10,tzinfo=JST)
def row(label,text,actions):
    return {"label":label,"text":text,"actions":[{"label":s,"enabled":e} for s,e in actions]}
def snap(rows, dates=()):
    return {"rows":rows,"dates":list(dates)}

class BuyerStockTests(unittest.TestCase):
    def test_pium_actual_bag_controls(self):
        r=snap([row("ピンク / Free","ピンク Free 残りわずか",[("カートに入れる",True)]),
                row("ブラウン / Free","ブラウン Free",[("カートに入れる",True)]),
                row("ブラック / Free","ブラック Free SOLD OUT",[("再入荷リクエスト",True)])])
        self.assertEqual(classify_snapshot(r,now=NOW),{"ピンク / Free":"BUYABLE","ブラウン / Free":"BUYABLE","ブラック / Free":"SOLD_OUT"})
    def test_pium_future_no_year_rollover(self):
        r=snap([row("チャコール / Free","チャコール Free",[("Coming Soon",False)])],["1/2 20:00 販売開始"])
        self.assertEqual(classify_snapshot(r,now=NOW)["チャコール / Free"],"PREORDER")
    def test_bubbles_bs72468_all_six_preorder(self):
        rows=[row(f"{c} / {s}",f"{s} coming soon",[("coming soon",False)]) for c in ["gray","beige","pink"] for s in ["S","M"]]
        state=classify_snapshot(snap(rows,["2027/1/2 12：00(土) 発売開始"]),now=NOW)
        self.assertEqual(set(state.values()),{"PREORDER"}); self.assertEqual(len(state),6)
    def test_andmary_am2224_preorder(self):
        rows=[row(f"{c} / F","F COMING SOON",[("COMING SOON",False)]) for c in ["white","black"]]
        state=classify_snapshot(snap(rows,["販売開始日時 2027年01月02日 20：00"]),now=NOW)
        self.assertEqual(set(state.values()),{"PREORDER"})
    def test_darich_modal_controls(self):
        rows=[row("L-BEG / FREE","FREE 完売しました 再入荷リクエスト",[("再入荷リクエスト",True)]),
              row("BEG / FREE","FREE 在庫あり",[("ADD TO BAG",True)]),
              row("BLK / FREE","FREE 在庫残りわずか",[("ADD TO BAG",True)])]
        self.assertEqual(classify_snapshot(snap(rows),now=NOW),{"L-BEG / FREE":"SOLD_OUT","BEG / FREE":"BUYABLE","BLK / FREE":"BUYABLE"})
    def test_darich_real_dated_prelaunch_and_conflicting_or_past_unknown(self):
        rows=[row("IVO / FREE","FREE お気に入り受付中 1/1 21:00～",[("1/1 21:00～",False)])]
        actual=["1/1 （金） 21:00 発売開始"]
        self.assertEqual(classify_snapshot(snap(rows,actual),now=NOW)["IVO / FREE"],"PREORDER")
        self.assertEqual(classify_snapshot(snap(rows,["1/2 21:00 発売開始"]),now=NOW)["IVO / FREE"],"UNKNOWN")
        past=datetime(2027,1,2,20,0,tzinfo=JST)
        self.assertEqual(classify_snapshot(snap(rows,actual),now=past)["IVO / FREE"],"UNKNOWN")
        hidden_direction=[row("IVO / FREE","FREE お気に入り受付中 1/1 21:00～ Sold Out",[("1/1 21:00～",False)])]
        self.assertEqual(classify_snapshot(snap(hidden_direction,actual),now=NOW)["IVO / FREE"],"UNKNOWN")
    def test_chalmiere_real_order_made_enabled_purchase(self):
        actual=row("赤 / M","M 受注生産 受付中",[("受注生産 受付中",True)])
        disabled=row("赤 / M","M 受注生産 受付中",[("受注生産 受付中",False)])
        self.assertEqual(classify_row(actual,None),"BUYABLE")
        self.assertEqual(classify_row(disabled,None),"UNKNOWN")
    def test_chalmiere_buyable_and_soldout(self):
        rows=[row("赤 / F","F 在庫あり",[("カートに入れる",True)]),row("イエロー / F","F SOLD OUT 入荷メール でお知らせ",[("入荷メール",True)])]
        self.assertEqual(classify_snapshot(snap(rows),now=NOW),{"赤 / F":"BUYABLE","イエロー / F":"SOLD_OUT"})
    def test_never_count_disabled_cart_or_wishlist(self):
        for r in [row("X / S","在庫あり",[("ADD TO BAG",False)]),
                  row("X / S","在庫あり",[("Add to Wishlist",True)]),
                  row("X / S","Sold out",[("ADD TO BAG",True)])]:
            self.assertEqual(classify_row(r,None),"UNKNOWN")
    def test_stale_coming_soon_and_conflict(self):
        r=snap([row("A / F","Coming Soon",[("Coming Soon",False)])],["2026/10/1 21:00 販売開始"])
        self.assertEqual(classify_snapshot(r,now=NOW)["A / F"],"UNKNOWN")
        r=snap([row("A / F","Sold Out",[("Coming Soon",False)])],["2027/1/2 20:00 販売開始"])
        self.assertEqual(classify_snapshot(r,now=NOW)["A / F"],"UNKNOWN")
    def test_unrelated_date_and_multiple_dates_not_preorder(self):
        self.assertIsNone(launch_date(["2027/1/2 20:00 配送開始"],NOW))
        self.assertIsNone(launch_date(["2027/1/2 20:00 販売開始","2027/1/3 20:00 販売開始"],NOW))
    def test_missing_and_duplicate_rows_unknown(self):
        r=snap([row("blue / S","",[("ADD TO BAG",True)]),row("blue / S","Sold out",[])])
        self.assertEqual(classify_snapshot(r,["blue / S","blue / M"],now=NOW),{"blue / S":"UNKNOWN","blue / M":"UNKNOWN"})
    def test_actual_extra_sku_not_lost_if_catalogue_labels_stale(self):
        r=snap([row("blue / S","",[("ADD TO BAG",True)]),row("pink / M","Sold out",[("再入荷通知",True)])])
        self.assertEqual(classify_snapshot(r,["blue / S"],now=NOW),{"blue / S":"BUYABLE","pink / M":"SOLD_OUT"})
    def test_old_sku_unknown_preserve_and_preorder_no_false_soldout(self):
        old={"pink / S":False,"pink / M":False,"black / F":True}
        obs=Observation("x","LIVE",{"pink / S":"PREORDER","pink / M":"UNKNOWN","black / F":"PREORDER"})
        new,events=reconcile_skus(old,obs,buyable=False)
        self.assertEqual(new,{"pink / S":False,"pink / M":False,"black / F":False})
        self.assertEqual(events,{"black / F":"PREORDER"})
    def test_preorder_to_actual_soldout_after_launch_changes(self):
        obs=Observation("x","LIVE",{"a / F":"SOLD_OUT"})
        self.assertEqual(reconcile_skus({"a / F":True},obs),({"a / F":False},{"a / F":"SOLD_OUT"}))
    def test_unknown_page_no_stock_writes(self):
        self.assertEqual(reconcile_skus({"a":True},Observation("x","UNKNOWN",{"a":"SOLD_OUT"})),({"a":True},{}))
    def test_three_rounds_delist_and_reset(self):
        old=0; aliases=["a","b"]; o={x:Observation(x,"DELISTED",{}) for x in aliases}
        for n in (1,2,3):
            old,confirmed=advance_delist(old,o,aliases,catalog_complete=True)
            self.assertEqual(old,n); self.assertEqual(confirmed,n==3)
        o["b"]=Observation("b","UNKNOWN",{})
        self.assertEqual(advance_delist(old,o,aliases,catalog_complete=True),(0,False))
        o["b"]=Observation("b","LIVE",{})
        self.assertEqual(advance_delist(2,o,aliases,catalog_complete=True),(0,False))
        self.assertEqual(advance_delist(2,o,aliases,catalog_complete=False),(0,False))
    def test_distinct_round_ids_and_no_repeat_notification(self):
        o={"a":Observation("a","DELISTED",{})}
        r,yes=advance_delist_record({},o,["a"],catalog_complete=True,round_id="run1")
        self.assertEqual(r["count"],1); self.assertFalse(yes)
        r,yes=advance_delist_record(r,o,["a"],catalog_complete=True,round_id="run1")
        self.assertEqual(r["count"],1); self.assertFalse(yes)
        r,yes=advance_delist_record(r,o,["a"],catalog_complete=True,round_id="run2")
        self.assertFalse(yes)
        r,yes=advance_delist_record(r,o,["a"],catalog_complete=True,round_id="run3")
        self.assertTrue(yes)
        r,yes=advance_delist_record(r,o,["a"],catalog_complete=True,round_id="run4")
        self.assertFalse(yes)
    def test_historical_job_identity_and_andmary_bookings_excluded(self):
        data={"am010227":{"name":"来店予約","skus":{"A / B":True}},
              "am2224":{"name":"Agnes knit tops","skus":{"white / F":False}}}
        self.assertEqual(state_targets("andmary",data),{"https://andmary.co.jp/products/am2224":{"white / F":False}})
        c={"_japan_online_v1":{"products":{"ABC":{"url":"https://shop.axesfemme.com/p","variants":{"x":{"label":"赤 / F","buyable":True}}}}}}
        self.assertEqual(state_targets("chalmiere",c),{"https://shop.axesfemme.com/p":{"赤 / F":True}})
    def test_exact_route(self):
        self.assertTrue(exact_route("pium","https://piumofficial.com/products/test","https://piumofficial.com/products/test"))
        self.assertFalse(exact_route("pium","https://piumofficial.com/products/test","https://piumofficial.com/collections/all"))
        self.assertFalse(exact_route("pium","https://piumofficial.com/products/test","https://example.com/products/test"))

if __name__=="__main__":
    unittest.main()
