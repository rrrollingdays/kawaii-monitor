"""No-network regression for exact Amerge public purchase controls."""
import unittest
from amerge_purchase_page import parse_amerge_purchase_page

CODE="260624789022"
GID="g"+CODE+"0602"
HEAD='<dl><dt>品番</dt><dd id="spec_goods">：'+CODE+'</dd></dl><dl><dd id="spec_brand">：amerge.</dd></dl>'
def buy(vid):
    return '<button class="block-variation-add-cart--btn" id="variation_cart_button_'+vid+'">カートに入れる</button>'
def notice(vid):
    return '<a class="block-goods-variation-arrival-notice--btn" href="/shop/customer/backorder.aspx?goods='+vid+'">再入荷リクエスト</a>'
def term(size,label,action):
    return '<div class="block-color-size-with-cart--size-item-term">'+size+' ／ '+label+'</div>'+action
def item(colour,first,extra=''):
    return '<div class="block-color-size-with-cart--item-box"><div class="block-color-size-with-cart--color-line"><div class="block-goods-variation-color--name">'+colour+'</div>'+first+'</div>'+extra+'</div>'

class AmergeBuyerTests(unittest.TestCase):
    def test_exact_controls_override_hidden_legacy_default(self):
        body=HEAD+item("GRAY",term("M","残り 2 個",buy(CODE+"0602")))+item("IVORY",term("M","在庫なし",notice(CODE+"2002"))+'<input type="hidden" id="v_stock_msg_M_IVORY" value="在庫あり">')
        code,rows=parse_amerge_purchase_page(body,GID)
        self.assertEqual(code,CODE)
        self.assertEqual({r["name"]:r["buyable"] for r in rows},{"M_GRAY":True,"M_IVORY":False})
    def test_nested_size_lines_and_unknown(self):
        extra='<div class="block-color-size-with-cart--size-line">'+term("L","在庫あり",buy(CODE+"0603"))+'</div>'
        body=HEAD+item("GRAY",term("M","在庫あり",buy(CODE+"0602")),extra)+item("BLACK",term("M","",'<input type="hidden" id="v_stock_msg_M_BLACK" value="在庫あり">'))
        _,rows=parse_amerge_purchase_page(body,GID)
        self.assertEqual({r["name"]:r["buyable"] for r in rows},{"M_GRAY":True,"L_GRAY":True,"M_BLACK":None})
    def test_conflicts_and_wrong_identity_unknown(self):
        body=HEAD+item("GRAY",term("M","在庫なし",buy(CODE+"0602")+notice(CODE+"0602")))
        self.assertIsNone(parse_amerge_purchase_page(body,GID)[1][0]["buyable"])
        self.assertEqual(parse_amerge_purchase_page(body,"g2706201950030602"),("",[]))
if __name__=="__main__":unittest.main()
