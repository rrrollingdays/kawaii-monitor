"""Offline fixtures based on actual rendered public buyer controls. No network or mail."""
from buyer_page_evidence import *

def run():
    code='463-9914-0'
    buy={'kind':'buy','label':'カートに入れる','variant':'1_1','visible':True,'disabled':False}
    notice={'kind':'notice','label':'入荷お知らせメール','visible':True,'disabled':False,'href':'https://www.tokyokawaiilife.jp/fs/lizlisaadmin/ArrivalInformationEntry.html?goods=463-9914-0&variation=1_1'}
    assert liz_row_status(code,{'controls':[buy]})==BUYABLE
    assert liz_row_status(code,{'controls':[notice]})==SOLD_OUT
    assert liz_row_status('463-9913-0',{'controls':[notice]})==UNKNOWN
    assert liz_row_status(code,{'controls':[buy|{'visible':False}]})==UNKNOWN
    assert liz_row_status(code,{'controls':[buy,notice]})==UNKNOWN
    assert liz_result(code, {'code':'x','rows':[{'colour':'pink','size':'Free','controls':[notice]}]})=={}
    grl_buy={'selected':'411027','expected':'411027','label':'F/在庫あり','links':[{'visible':True,'classes':['btn-buy','add-cart-button'],'text':'カートに入れる'}]}
    grl_out={'selected':'411028','expected':'411028','label':'F/在庫なし','links':[{'visible':True,'classes':['btn-buy','switch-restock-notice'],'text':'再入荷通知を受け取る','variant':'411028'}]}
    assert grl_selected_status(grl_buy)==BUYABLE
    assert grl_selected_status(grl_out)==SOLD_OUT
    assert grl_selected_status(grl_buy|{'expected':'wrong'})==UNKNOWN
    assert grl_selected_status(grl_out|{'links':[grl_out['links'][0]|{'variant':'wrong'}]})==UNKNOWN
    rose={'identity_confirmed':True,'expected_colour':'grey','selected_colour':'grey','expected_size':'S','selected_size':'S','cart':{'visible':True,'text':'マイバッグに入れる','classes':['single_add_to_cart_button','button','alt']}}
    assert rose_selected_status(rose)==BUYABLE
    assert rose_selected_status(rose|{'explicit_preorder':True})==PREORDER
    assert rose_selected_status(rose|{'onsite_only':True})==UNKNOWN
    assert rose_selected_status(rose|{'expected_size':'M'})==UNKNOWN
    assert rose_selected_status(rose|{'cart':rose['cart']|{'classes':['disabled','wc-variation-selection-needed']}})==UNKNOWN
    assert rose_selected_status(rose|{'size_sold_out':True,'cart':{'visible':False}})==SOLD_OUT
    assert rose_selected_status(rose|{'size_sold_out':True})==UNKNOWN
    assert whole_product_status([UNKNOWN,SOLD_OUT])==UNKNOWN
    assert whole_product_status([SOLD_OUT,SOLD_OUT])==SOLD_OUT
    assert whole_product_status([UNKNOWN,BUYABLE])==BUYABLE
    wp={'identity_confirmed':True,'exact_row':True,'visible':True,'stock_text':'在庫あり','button_text':'カートに入れる'}
    assert wego_positive_status(wp)==BUYABLE
    assert wego_positive_status(wp|{'visible':False})==UNKNOWN
    assert wego_positive_status(wp|{'stock_text':'在庫なし'})==UNKNOWN
    print("PASS")

if __name__ == '__main__':
    run()
