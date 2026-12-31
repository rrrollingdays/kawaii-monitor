import unittest
from pal_buyer_evidence import classify, validated_rows, merge_history, reset_round, ScanBlocked, parse_public_purchase_controls, read_buyer_page, parse_catalog_cards
from unittest.mock import patch

class RenderedEvidenceTest(unittest.TestCase):
    def row(self, hint='在庫あり', actions=(), **extra):
        return dict(sid='1',gid='G1',color='ピンク',size='FREE',hint=hint,actions=list(actions),**extra)
    def test_live_control_is_required(self):
        self.assertEqual(classify(self.row('在庫あり', [{'text':'カートに入れる','enabled':False}])), 'UNKNOWN')
        self.assertEqual(classify(self.row('在庫あり', [{'text':'カートに入れる','enabled':True}])), 'OK')
        self.assertEqual(classify(self.row('在庫なし')), 'UNKNOWN')
        self.assertEqual(classify(self.row('在庫あり', [{'text':'入荷通知','enabled':True}])), 'OUT')
    def test_store_transfer_override(self):
        self.assertEqual(classify(self.row('店舗お取寄せ', [{'text':'カートに入れる','enabled':True}])), 'OUT')
    def test_upcoming_requires_opening(self):
        self.assertEqual(classify(self.row('予約受付前')), 'UNKNOWN')
        self.assertEqual(classify(self.row('予約受付前',opens_at='1/2 20:00')), 'UPCOMING')
    def test_conflict(self):
        self.assertEqual(classify(self.row('在庫なし',[{'text':'入荷通知','enabled':True},{'text':'カートに入れる','enabled':True}])), 'UNKNOWN')
    def test_validate(self):
        url='https://www.palcloset.jp/display/item/G1/'
        row=self.row('在庫あり',[{'text':'カートに入れる','enabled':True}])
        snap={'url':url,'stable':True,'rows':[row],'body':''}
        self.assertEqual(validated_rows(snap,'G1',url)[2],'LIVE')
        self.assertEqual(validated_rows({**snap,'stable':False},'G1',url)[2],'UNKNOWN')
        self.assertEqual(validated_rows({**snap,'url':url.replace('G1','G2')},'G1',url)[2],'UNKNOWN')
        self.assertEqual(validated_rows({**snap,'rows':[dict(row,gid='WRONG')]},'G1',url)[2],'UNKNOWN')
        self.assertEqual(validated_rows({**snap,'rows':[row,dict(row,hint='店舗お取寄せ')]},'G1',url)[2],'UNKNOWN')
        self.assertEqual(validated_rows({**snap,'rows':[],'body':'この商品は売り切れなどの理由により表示しておりません。'},'G1',url)[2],'DELISTED')
        with self.assertRaises(ScanBlocked): validated_rows({**snap,'body':'Complete the security check'},'G1',url)
    def test_missing_history_and_reset(self):
        self.assertEqual(merge_history({'x':{'state':'OK'}},{'y':{'state':'OUT'}}),{'x':{'state':'OK','missing':True},'y':{'state':'OUT'}})
        states=[]
        reset_round({'_unavailable_count':{'g':2},'_pending_events':[1],'_delisted':['x']},states.append)
        self.assertEqual(states,[{'_unavailable_count':{},'_pending_events':[1],'_delisted':['x']}])


class PublicBuyerControlTest(unittest.TestCase):
    def fixture(self, hint, control, gid='G1', sid='1', color='ピンク', brand='OLIVE des OLIVE'):
        return (f'<dl class="cart_inbox clearfix f_wrap"><dt>FREE/{hint}</dt><dd class="btnArea">'
                f'<a class="evt-add-favorite" data-sku-cd="{sid}" data-item_variant="{color}" data-item_brand="{brand}"></a>'
                f'{control}</dd><input name="shopSkuCd" value="{sid}"><input name="parteGoodsId" value="{gid}">'
                '<input name="parteGoodsSalePrice" value="5000"></dl>')
    def cart(self, kind='cart', hidden=''):
        return (f'<div class="buy_push" {hidden}><a role="button" class="cart_Push evt-add-{kind}" '
                'data-sku-cd="1" data-item_variant="ピンク" data-item_brand="OLIVE des OLIVE">'
                'カートに入れる</a></div>')
    def notice(self, arrival=False):
        field='arrival="2"' if arrival else 'restock="1"'
        return (f'<div class="mail_Push" data-color-nm="ピンク" data-size-name="FREE" '
                f'data-shop-sku-cd="1" data-request-tp-{field}><a>入荷通知</a></div>')
    def test_real_buy_controls_not_stock_label(self):
        for hint,control,expected in [
            ('在庫あり',self.cart(),'OK'),
            ('在庫あり',self.notice(),'OUT'),
            ('在庫あり',self.cart('reserve'),'OK'),
            ('店舗お取寄せ',self.cart(),'OUT'),
            ('予約受付前',self.notice(True)+'<div class="sales_before">COMING SOON 2027/01/01 12:00～</div>','UPCOMING'),
            ('販売前',self.notice(True)+'<div class="sales_before">COMING SOON</div>','UPCOMING'),
            ('在庫あり','','UNKNOWN'),
            ('在庫あり',self.cart(hidden='style="display:none"'),'UNKNOWN'),
            ('在庫あり',self.cart(hidden='aria-disabled="true"'),'UNKNOWN'),
            ('在庫なし',self.cart()+self.notice(),'UNKNOWN'),
            ('在庫なし',self.notice(),'OUT')]:
            with self.subTest(hint=hint,expected=expected):
                rows,status=parse_public_purchase_controls(self.fixture(hint,control),'G1','olivedesolive')
                self.assertEqual(status,'LIVE');self.assertEqual(rows['1']['state'],expected)
    def test_exact_identity_and_no_hidden_template(self):
        rows,status=parse_public_purchase_controls(self.fixture('在庫あり',self.cart(),gid='WRONG'),'G1','olivedesolive')
        self.assertIsNone(rows)
        rows,status=parse_public_purchase_controls(self.fixture('在庫あり',self.cart(),brand='different'),'G1','olivedesolive')
        self.assertIsNone(rows)
        rows,status=parse_public_purchase_controls('<dl id="skuEvent"><input name="shopSkuCd" value=""></dl>','G1','olivedesolive')
        self.assertIsNone(rows)
    def test_production_entrypoint_uses_controls(self):
        url='https://www.palcloset.jp/display/item/G1/?b=olivedesolive'
        for source,expected in [(self.fixture('在庫あり',self.notice()),'OUT'),(self.fixture('在庫あり',self.cart()),'OK')]:
            with patch('pal_buyer_evidence.fetch_public_html',return_value=source):
                rows,price,status=read_buyer_page(url,'G1')
                self.assertEqual((rows['1']['state'],price,status),(expected,5000,'LIVE'))
        with patch('pal_buyer_evidence.fetch_public_html',return_value=self.fixture('在庫あり','')):
            self.assertEqual(read_buyer_page(url,'G1'),({},0,'UNKNOWN'))
        with patch('pal_buyer_evidence.fetch_public_html',side_effect=ScanBlocked('challenge')):
            with self.assertRaises(ScanBlocked):read_buyer_page(url,'G1')

if __name__=='__main__':
    unittest.main()
