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

class VariantAbsenceTest(unittest.TestCase):
    from pal_buyer_evidence import BuyerRows
    def setUp(self):
        self.old={'SID-OLD':{'variant':'グレー','size':'FREE','state':'OK'},
                  '1':{'variant':'ピンク','size':'FREE','state':'OK'}}
        self.current=self.BuyerRows({'1':self.old['1']})
        self.current.absence_complete=True
    def check(self, prior, run, old=None, current=None, verified=True, whole=False):
        from pal_buyer_evidence import reconcile_variant_absence
        return reconcile_variant_absence(self.old if old is None else old,
             self.current if current is None else current, prior, run,
             catalog_verified=verified,whole_delisted=whole)
    def test_three_distinct_complete_rounds_event_once_and_reappearance(self):
        _,c,e=self.check({},'run1');self.assertEqual(c['SID-OLD']['streak'],1);self.assertFalse(e)
        _,c,e=self.check(c,'run1');self.assertEqual(c['SID-OLD']['streak'],1);self.assertFalse(e)
        _,c,e=self.check(c,'run2');self.assertFalse(e)
        _,c,e=self.check(c,'run1');self.assertEqual(c['SID-OLD']['streak'],2);self.assertFalse(e)
        merged,c,e=self.check(c,'run3');self.assertEqual(e['SID-OLD']['state'],'OUT')
        self.assertEqual(merged['SID-OLD']['variant'],'グレー')
        self.assertEqual(merged['SID-OLD']['evidence'],'THREE_COMPLETE_OPTION_ABSENCES')
        self.assertEqual(merged['SID-OLD']['absence_runs'],['run1','run2','run3'])
        self.assertTrue(merged['SID-OLD']['missing'])
        merged,c,e=self.check(c,'run4',old=merged);self.assertFalse(e);self.assertEqual(merged['SID-OLD']['state'],'OUT')
        current=self.BuyerRows(self.old);current.absence_complete=True
        merged,c,e=self.check(c,'run5',old=merged,current=current);self.assertFalse(c);self.assertFalse(e)
        self.assertEqual(merged['SID-OLD']['state'],'OK');self.assertNotIn('missing',merged['SID-OLD'])
    def test_scan_round_id_uses_workflow_sequence_not_attempt(self):
        from pal_buyer_evidence import scan_round_id
        with patch.dict('os.environ',{'GITHUB_RUN_ID':'912345','GITHUB_RUN_NUMBER':'111','GITHUB_RUN_ATTEMPT':'2'}):
            self.assertEqual(scan_round_id(),'github:111:912345')
        with patch.dict('os.environ',{'GITHUB_RUN_ID':'912345','GITHUB_RUN_NUMBER':''}):
            self.assertIsNone(scan_round_id())
    def test_unsaved_failed_github_run_breaks_streak(self):
        _,c,e=self.check({},'github:110:1001')
        _,c,e=self.check(c,'github:111:1009')
        self.assertEqual(c['SID-OLD']['streak'],2)
        # 112 never saved state. 113 is only a new first round.
        _,c,e=self.check(c,'github:113:1030')
        self.assertFalse(e);self.assertEqual(c['SID-OLD']['streak'],1)
        _,c,e=self.check(c,'github:112:1020') # stale rerun cannot increment
        self.assertFalse(e);self.assertEqual(c['SID-OLD']['streak'],1)
        _,c,e=self.check(c,'github:114:1050')
        self.assertFalse(e);self.assertEqual(c['SID-OLD']['streak'],2)
        _,c,e=self.check(c,'github:115:1100')
        self.assertEqual(e['SID-OLD']['absence_runs'],['github:113:1030','github:114:1050','github:115:1100'])
    def test_partial_or_unknown_resets(self):
        _,c,_=self.check({},'run1')
        _,c,_=self.check(c,'run2')
        after,c,e=self.check(c,'run3',verified=False);self.assertFalse(c);self.assertFalse(e);self.assertEqual(after['SID-OLD']['state'],'OK')
        _,c,e=self.check(c,'run4');self.assertEqual(c['SID-OLD']['streak'],1);self.assertFalse(e)
        _,c,e=self.check(c,'run5',current=dict(self.current));self.assertFalse(c);self.assertFalse(e)
        unknown=self.BuyerRows({'1':dict(self.old['1'],state='UNKNOWN')});unknown.absence_complete=True
        _,c,e=self.check({'SID-OLD':{'streak':2,'last_run':'run5'}},'run6',current=unknown)
        self.assertFalse(c);self.assertFalse(e)
    def test_replacement_conflicts_do_not_count(self):
        from pal_buyer_evidence import ambiguous_variant_identity
        current=self.BuyerRows({**self.current,'NEW':{'variant':'グレー','size':'ＦＲＥＥ','state':'OK'}});current.absence_complete=True
        self.assertTrue(ambiguous_variant_identity(self.old,current))
        _,c,e=self.check({'SID-OLD':{'streak':2,'last_run':'run2'}},'run3',current=current)
        self.assertFalse(c);self.assertFalse(e)
        self.assertTrue(ambiguous_variant_identity(self.old,{'1':dict(self.old['1'],variant='黒')}))
        self.assertTrue(ambiguous_variant_identity({'old':{'variant':'グレー','size':'M'}}, {'new':{'variant':'グレー','size':'1'}}))
        self.assertFalse(ambiguous_variant_identity({'old':{'variant':'グレー','size':'M'}}, {'new':{'variant':'グレー','size':'S'}}))
    def test_whole_delist_does_not_duplicate(self):
        merged,c,e=self.check({},'run1',whole=True);self.assertFalse(e);self.assertFalse(c)
        self.assertEqual(merged['SID-OLD']['state'],'OUT')
    def test_reset_all_unconfirmed_counters(self):
        result=[]
        reset_round({'_variant_absence':{'g':{'s':{'streak':2}}},'_pending_events':[1]},result.append)
        self.assertEqual(result,[{'_variant_absence':{},'_unavailable_count':{},'_pending_events':[1]}])

class CompletenessWitnessTest(PublicBuyerControlTest):
    def real(self):
        return self.fixture('在庫あり',self.cart())
    def doc(self, real, *, color='ピンク', extra=''):
        return ('<html><body><article id="item"><div id="details_right"><div class="cbk_sku_wrapper">'
                f'<p class="cart_pic__desc__color">カラー：{color}</p>{real}</div>{extra}'
                '</div></article><div id="commonCartBox"><div id="cbk_sku_wrapper_base" class="cbk_sku_wrapper">'
                '<dl id="skuEvent"><input name="shopSkuCd" value=""></dl></div></div></body>')
    def test_complete_main_table_ignores_explicit_dummy_template(self):
        rows,status=parse_public_purchase_controls(self.doc(self.real()),'G1','olivedesolive')
        self.assertEqual(status,'LIVE');self.assertTrue(rows.absence_complete);self.assertEqual(set(rows),{'1'})
    def test_missing_real_id_is_unknown_not_absence(self):
        incomplete=self.real().replace('name="shopSkuCd" value="1"','name="shopSkuCd" value=""')
        rows,status=parse_public_purchase_controls(self.doc(self.real()+incomplete),'G1','olivedesolive')
        self.assertIsNone(rows);self.assertEqual(status,'MISSING_REAL_ROW_ID')
        rows,status=parse_public_purchase_controls(self.doc(self.real()+'<dl class="cart_inbox">'),'G1','olivedesolive')
        self.assertIsNone(rows)
    def test_unclosed_body_wrong_color_empty_wrapper_not_complete(self):
        for source in [self.doc(self.real()).replace('</body>',''),
                       self.doc(self.real(),color='黒'),
                       self.doc(self.real(),extra='<div class="cbk_sku_wrapper"><p class="cart_pic__desc__color">カラー：黒</p></div>'),
                       self.real()]:
            rows,status=parse_public_purchase_controls(source,'G1','olivedesolive')
            self.assertEqual(status,'LIVE');self.assertFalse(rows.absence_complete)
    def test_duplicate_real_rows_not_complete(self):
        rows,status=parse_public_purchase_controls(self.doc(self.real()+self.real()),'G1','olivedesolive')
        self.assertIsNone(rows);self.assertEqual(status,'DUPLICATE_REAL_ROW')

class BrandMonitorIntegrationTest(unittest.TestCase):
    def test_all_three_emit_once_after_three_fresh_complete_rounds(self):
        import copy
        import niceclaup_monitor as nice
        import olive_monitor as olive
        import bellecharme_monitor as belle
        from pal_buyer_evidence import BuyerRows
        target='P00'
        old={'A':{'variant':'ピンク','size':'F','state':'OK','price':1000},
             'B':{'variant':'グレー','size':'F','state':'OK','price':1000}}
        current=BuyerRows({'A':old['A']});current.absence_complete=True
        for monitor in (nice,olive,belle):
            with self.subTest(brand=monitor.BRAND):
                ids=[f'P{i:02}' for i in range(10)]
                catalog={gid:{'name':gid,'url':f'https://www.palcloset.jp/display/item/{gid}/?b={monitor.BRAND}','image':''} for gid in ids}
                if monitor is olive:
                    catalog=olive.CatalogRows(catalog);catalog.variant_catalog_complete=True
                state={'_goods':{gid:{**info,'skus':copy.deepcopy(old if gid==target else {'A':old['A']})} for gid,info in catalog.items()},'_seen_goods':ids,'_prices':{gid:1000 for gid in ids}}
                events=[]
                def save(new):state.clear();state.update(copy.deepcopy(new))
                def notify(new):events.extend(copy.deepcopy(new));return []
                def run(run_id, mode):
                    def fetch(gid):
                        if gid==target and mode=='blocked':raise ScanBlocked('test')
                        if gid==target and mode=='reappear':return copy.deepcopy(old),1000,(True if monitor is olive else monitor.ITEM_OK)
                        if gid==target:return copy.deepcopy(current),1000,(True if monitor is olive else monitor.ITEM_OK)
                        return {'A':copy.deepcopy(old['A'])},1000,(True if monitor is olive else monitor.ITEM_OK)
                    with patch.object(monitor,'fetch_list_goods',return_value=catalog),patch.object(monitor,'fetch_item_state',side_effect=fetch),patch.object(monitor,'load_state',side_effect=lambda:copy.deepcopy(state)),patch.object(monitor,'save_state',side_effect=save),patch.object(monitor,'notify_events',side_effect=notify),patch.object(monitor,'scan_round_id',return_value=run_id),patch.object(monitor.time,'sleep'),patch.object(monitor.sys,'argv',[monitor.__name__+'.py']),patch.dict(monitor.os.environ,{'OLIVE_STOCK_UPDATES_CSV':'','OLIVE_BRAND_CHANGES_CSV':''}):
                        monitor.main()
                if monitor is olive:
                    catalog.variant_catalog_complete=False;run('0','missing')
                    self.assertEqual(state['_variant_absence'],{})
                    catalog.variant_catalog_complete=True
                run('1','missing');run('1','missing');run('2','missing');self.assertEqual(events,[])
                self.assertEqual(state['_variant_absence'][target]['B']['streak'],2)
                run('3','blocked');self.assertEqual(state['_variant_absence'],{})
                self.assertEqual(state['_goods'][target]['skus']['B']['state'],'OK')
                run('4','missing');run('5','missing');self.assertEqual(events,[])
                run('6','missing');self.assertEqual([e['type'] for e in events],['SOLD_OUT'])
                self.assertEqual(events[0].get('source_sku_id',events[0].get('sku_id')),'B')
                self.assertEqual(events[0]['absence_runs'],['4','5','6'])
                from pal_buyer_evidence import variant_absence_note
                self.assertIn('官网SKU B',variant_absence_note(events));self.assertIn('4, 5, 6',variant_absence_note(events))
                self.assertEqual(variant_absence_note([{'stock_hint':'normal'}]),'')
                self.assertEqual(state['_goods'][target]['skus']['B']['state'],'OUT')
                run('7','missing');self.assertEqual(len(events),1)
                run('8','reappear');self.assertEqual([e['type'] for e in events],['SOLD_OUT','RESTOCK'])
                self.assertNotIn('missing',state['_goods'][target]['skus']['B'])

if __name__=='__main__':
    unittest.main()
