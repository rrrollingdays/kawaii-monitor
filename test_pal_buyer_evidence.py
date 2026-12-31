import unittest
from pal_buyer_evidence import classify, validated_rows, merge_history, reset_round, ScanBlocked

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

if __name__=='__main__':
    unittest.main()
