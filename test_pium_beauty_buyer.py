import unittest
from copy import deepcopy
from shopify_buyer_page import (
    PIUM_BEAUTY_LABEL, PIUM_BEAUTY_ROUTES, Observation, append_pium_beauty_live,
    classify_row, classify_snapshot, normalize_pium_beauty_snapshot, pium_beauty_targets,
    pium_beauty_initial_baseline, select_render_targets, reconcile_skus,
)

class PiumBeautyBuyerTests(unittest.TestCase):
    def setUp(self):
        self.url,self.title=next(iter(PIUM_BEAUTY_ROUTES.items()))
        self.snap={"heading":self.title, "dates":[], "rows":[{
            "label":"","id":"53428011860331","singleTitle":"Free","singleAlt":"Free",
            "text":"Free カートに入れる","actions":[{"label":"カートに入れる","enabled":True}]
        }]}

    def test_exact_single_free_visible_identity(self):
        self.assertTrue(normalize_pium_beauty_snapshot(self.snap,self.url))
        self.assertEqual(classify_snapshot(self.snap,[PIUM_BEAUTY_LABEL]),{PIUM_BEAUTY_LABEL:"BUYABLE"})
        # A confirmed replacement variant ID on the same exact official route/title is still Free.
        self.snap["rows"][0].update(id="54616503877995", singleTitle="free", singleAlt="free")
        self.assertTrue(normalize_pium_beauty_snapshot(self.snap,self.url))

    def test_reject_unpinned_wrong_title_missing_alt_and_multiple_rows(self):
        for change in (
            lambda s:s.update(heading="other title"),
            lambda s:s["rows"][0].update(singleAlt=""),
            lambda s:s["rows"][0].update(singleTitle="S"),
            lambda s:s["rows"][0].update(id=""),
            lambda s:s["rows"].append(deepcopy(s["rows"][0])),
        ):
            x=deepcopy(self.snap);change(x)
            self.assertFalse(normalize_pium_beauty_snapshot(x,self.url))
        self.assertFalse(normalize_pium_beauty_snapshot(deepcopy(self.snap),"https://piumofficial.com/products/not-pinned"))

    def test_enabled_reservation_not_disabled_or_conflicting(self):
        for enabled,sold,expected in [(True,False,"PREORDER"),(False,False,"UNKNOWN"),(True,True,"UNKNOWN")]:
            x={"label":"ピンク / Free","text":"Sold Out" if sold else "",
               "actions":[{"label":"予約注文","enabled":enabled}]}
            self.assertEqual(classify_row(x,None),expected)

    def test_pinned_free_soldout_and_unknown_preservation(self):
        x=deepcopy(self.snap)
        x["rows"][0].update(text="Free Sold Out",actions=[{"label":"再入荷リクエスト","enabled":True}])
        self.assertTrue(normalize_pium_beauty_snapshot(x,self.url))
        self.assertEqual(classify_snapshot(x,[PIUM_BEAUTY_LABEL]),{PIUM_BEAUTY_LABEL:"SOLD_OUT"})
        old={PIUM_BEAUTY_LABEL:False}
        self.assertEqual(reconcile_skus(old,Observation(self.url,"UNKNOWN",{}),buyable=False),(old,{}))

    def test_12_pinned_routes_join_normal_rotation_without_synthetic_state(self):
        ordinary={"https://piumofficial.com/products/ordinary":["pink / Free"]}
        targets=pium_beauty_targets(ordinary)
        self.assertEqual(len(PIUM_BEAUTY_ROUTES),12)
        self.assertEqual(len(targets),13)
        self.assertEqual(ordinary,{"https://piumofficial.com/products/ordinary":["pink / Free"]})
        self.assertTrue(set(PIUM_BEAUTY_ROUTES).issubset(dict(select_render_targets("pium",{},targets))))
        # Catalog's single raw "Free" cannot create a competing inventory label.
        self.assertEqual(pium_beauty_targets({self.url:["Free"]})[self.url],[PIUM_BEAUTY_LABEL])

    def test_only_live_buyer_evidence_creates_record_and_baselines_without_new_event(self):
        unknown=Observation(self.url,"UNKNOWN",{PIUM_BEAUTY_LABEL:"UNKNOWN"},heading=self.title)
        self.assertEqual(append_pium_beauty_live([],{self.url:unknown}),[])
        good=Observation(self.url,"LIVE",{PIUM_BEAUTY_LABEL:"BUYABLE"},heading=self.title)
        records=append_pium_beauty_live([],{self.url:good})
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]["title"],self.title)
        self.assertNotIn("price",records[0]["variants"][0])
        self.assertTrue(pium_beauty_initial_baseline(self.url,{}))
        self.assertFalse(pium_beauty_initial_baseline(self.url,{self.url:{"skus":{PIUM_BEAUTY_LABEL:False}}}))
        self.assertFalse(pium_beauty_initial_baseline("https://piumofficial.com/products/ordinary",{}))

if __name__=="__main__":
    unittest.main()
