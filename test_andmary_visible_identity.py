"""Offline ANDMARY purchase-row identity regressions; no merchant requests."""
import unittest
from datetime import datetime
from shopify_buyer_page import ROWS_JS, complete_actual_row_set, classify_snapshot, JST

SOLD = '''<h1>Public fixture</h1><div class="variant">
<p class="variant-option-color">brown</p><div class="variant-option">
<div class="variant-option-sub"><span class="variant-option-size">F</span>
<span class="variant-option-available">SOLD OUT</span></div>
<div class="variant-action"><button type="button">再入荷通知</button>
<wishlist-button-product data-product-handle="amtest" data-variant-id="123">
<button aria-label="Add to Wishlist">♡</button></wishlist-button-product></div></div></div>
<div class="variant"><p class="variant-option-color">beige</p><div class="variant-option">
<div class="variant-option-sub"><span class="variant-option-size">F</span>
<span class="variant-option-available">SOLD OUT</span></div>
<div class="variant-action"><button type="button">再入荷通知</button>
<wishlist-button-product data-product-handle="amtest" data-variant-id="456">
<button aria-label="Add to Wishlist">♡</button></wishlist-button-product></div></div></div>'''
CSS = '<style>wishlist-button-product{display:block}[hidden]{display:none!important}button{min-width:20px;min-height:20px}</style>'
SOON = SOLD.replace('SOLD OUT','').replace('再入荷通知','COMING SOON') + '<p>販売開始日時 <time>2099年01月02日 20:00</time></p>'
# Fixed date and two distinct public variant identities; not real inventory.
SNAP = {"heading":"Public fixture","dates":[],"completeRowSet":True,"rows":[
    {"label":"brown / F","id":"123","text":"F SOLD OUT 再入荷通知","actions":[]},
    {"label":"beige / F","id":"456","text":"F SOLD OUT 再入荷通知","actions":[]}]}
class Stability(unittest.TestCase):
    def test_actual_stable_then_identity_conflict_or_partial_preserves_unknown(self):
        import copy
        self.assertEqual(complete_actual_row_set(SNAP,SNAP),({"brown / F":"123","beige / F":"456"},True))
        for change in ("id","text","actions","label"):
            fresh=copy.deepcopy(SNAP)
            fresh["rows"][0][change]=[] if change=="actions" else "changed"
            if change=="actions":fresh["rows"][0][change]=[{"label":"COMING SOON","enabled":True}]
            self.assertEqual(complete_actual_row_set(SNAP,fresh),({},False))
        fresh=copy.deepcopy(SNAP);fresh["completeRowSet"]=False
        self.assertEqual(complete_actual_row_set(fresh,fresh),({},False))
class RenderedIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright not installed; run browser fixture in monitor test environment")
        cls.pw=sync_playwright().start()
        try:cls.browser=cls.pw.chromium.launch(headless=True)
        except Exception:
            cls.pw.stop()
            raise unittest.SkipTest("Chromium not installed")
    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.pw.stop()
    def sample(self,body):
        page=self.browser.new_page()
        try:
            page.route("**/*",lambda r:r.fulfill(status=200,content_type="text/html",body=CSS+body)
                       if r.request.url=="https://offline.invalid/products/amtest" else r.abort())
            page.goto("https://offline.invalid/products/amtest")
            a=page.evaluate(ROWS_JS,"andmary");b=page.evaluate(ROWS_JS,"andmary")
            return complete_actual_row_set(a,b),classify_snapshot(b)
        finally:page.close()
    def test_soldout_preorder_and_inert_template(self):
        for body,expected in [(SOLD,"SOLD_OUT"),(SOON,"PREORDER"),(SOLD+"<template>"+SOLD+"</template>","SOLD_OUT")]:
            with self.subTest(expected=expected):
                self.assertEqual(self.sample(body),(({"brown / F":"123","beige / F":"456"},True),
                    {"brown / F":expected,"beige / F":expected}))
    def test_hidden_missing_conflicting_duplicate_and_wrong_handle(self):
        for body in (
            SOLD.replace('<div class="variant-option">','<div class="variant-option" hidden>',1),
            SOLD.replace('data-variant-id="123"','',1),
            SOLD.replace('data-product-handle="amtest"','data-product-handle="other"',1),
            SOLD.replace('<div class="variant-option">','<div class="variant-option" data-variant-id="789">',1),
            SOLD.replace('data-variant-id="456"','data-variant-id="123"',1),
            SOLD.replace('<wishlist-button-product','<wishlist-button-product hidden',1),
            SOLD+SOLD,
        ):
            with self.subTest(body=body[:100]):
                self.assertEqual(self.sample(body)[0],({},False))
    def test_consistent_existing_cart_id(self):
        body=SOLD.replace('<div class="variant-option">','<div class="variant-option" data-variant-id="123">',1)
        self.assertTrue(self.sample(body)[0][1])
if __name__=="__main__":unittest.main()
