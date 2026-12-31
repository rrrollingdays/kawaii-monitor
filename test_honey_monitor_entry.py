"""Production entrypoint regression, all services mocked; no email or files."""
import json, sys, copy
import honeymew_monitor as m
from unittest.mock import patch
root="a7379e98-d75a-4919-9b17-e6317c715ca1"
rid="e06ab780-8b55-4954-9ca7-b508a91eb2f4"
oldroot="02921921-1fec-4282-80d5-76b61e735501"
oldrid="6e25c310-5e3c-48d9-b5c0-bf3711232107"
code="TEST-CODE"
labels=["ブラック / XSサイズ","ブラック / フリーサイズ","ブラック / Sサイズ","ブラック / Mサイズ"]
p={"shortid":rid,"color_japanese":"ブラック","root_product_number":code,
   "product_name":"mock product", "belonging_to":[{"shortid":root,"product_number":code}],
   "sku":json.dumps([{"tags":[{"label":x.split(" / ")[1]}],"web_stock_quantity":998,"sell_price":100} for x in labels])}
assert set(m.parse_record(p)["skus"].values())=={None}
state={rid:{"name":"mock product","style_code":code,"root_id":root,"root_url":m.BASE_URL+"/item/"+root,
            "skus":dict(zip(labels,[False,True,True,False]))},
       oldrid:{"name":"old mock","style_code":"OLD","root_id":oldroot,"root_url":m.BASE_URL+"/item/"+oldroot,
               "skus":{"ホワイト / フリーサイズ":False}},
       "_seen_ids":[rid,oldrid]}
save=[]
mail=[]
notices=[]
expected_rows=dict(zip(labels,["SOLD_OUT","BUYABLE","UPCOMING","UNKNOWN"]))
def render(specs,**kw):
    assert specs[root]["code"]==code and specs[oldroot]["code"]=="OLD"
    return {root:{"code":code,"page_state":"LIVE","rows":expected_rows},
            oldroot:{"code":"OLD","page_state":"DELISTED","rows":{}}}
with patch.object(m,"fetch_all_products",return_value=[p]),patch.object(m,"scan_rendered",side_effect=render),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(m,"save_state",side_effect=lambda s:save.append(copy.deepcopy(s))),patch.object(m,"notify_events",side_effect=lambda e:(notices.extend(e) or {"SOLD_OUT":True,"RESTOCK":True})),patch.object(m,"send_email",side_effect=lambda subject,body:mail.append(subject) or True),patch.object(sys,"argv",["honeymew_monitor.py"]):
    m.main()
    assert [(e["type"],e["sku"]) for e in notices]==[("SOLD_OUT",labels[0]),("RESTOCK",labels[1]),("RESTOCK",labels[2])]
    assert save[-1][rid]["skus"]==dict(zip(labels,[True,False,False,False]))
    assert not mail
    state=save[-1]; notices.clear()
    m.main()
    assert not notices and not mail
    state=save[-1]
    m.main()
    assert not notices and len(mail)==1
    state=save[-1]
# UNKNOWN and wrong-product evidence must not change any inventory.
with patch.object(m,"fetch_all_products",return_value=[p]),patch.object(m,"scan_rendered",return_value={root:{"code":code,"page_state":"UNKNOWN","rows":{k:"SOLD_OUT" for k in labels}}}),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(m,"save_state",side_effect=lambda s:save.append(copy.deepcopy(s))),patch.object(m,"notify_events",side_effect=lambda e:(notices.extend(e) or {"SOLD_OUT":True,"RESTOCK":True})),patch.object(m,"send_email",side_effect=lambda subject,body:mail.append(subject) or True),patch.object(sys,"argv",["honeymew_monitor.py"]):
    m.main()
    assert save[-1][rid]["skus"]==state[rid]["skus"]
    assert not notices and len(mail)==1
assert m.rendered_delist_probe({"code":"OLD","roots":[oldroot]}, {oldroot:{"code":"OLD","page_state":"LIVE"}})=="LIVE"
assert m.rendered_delist_probe({"code":"OLD","roots":[oldroot]}, {oldroot:{"code":"NO","page_state":"DELISTED"}})=="UNKNOWN"
# Failed email must retain only affected stock state, not silently consume it.
state[rid]["skus"][labels[0]]=False
state[rid]["skus"][labels[1]]=True
state[rid]["skus"][labels[2]]=True
with patch.object(m,"fetch_all_products",return_value=[p]),patch.object(m,"scan_rendered",return_value={root:{"code":code,"page_state":"LIVE","rows":expected_rows}}),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(m,"save_state",side_effect=lambda s:save.append(copy.deepcopy(s))),patch.object(m,"notify_events",return_value={"SOLD_OUT":False,"RESTOCK":True}),patch.object(m,"send_email",return_value=False),patch.object(sys,"argv",["honeymew_monitor.py"]):
    m.main()
    assert save[-1][rid]["skus"][labels[0]] is False
    assert save[-1][rid]["skus"][labels[1]] is False
    assert save[-1][rid]["skus"][labels[2]] is False
    state=save[-1]
    assert state[rid]["skus"][labels[0]] is False
with patch.object(m,"fetch_all_products",return_value=[p]),patch.object(m,"scan_rendered",return_value={root:{"code":code,"page_state":"LIVE","rows":expected_rows}}),patch.object(m,"load_state",side_effect=lambda:copy.deepcopy(state)),patch.object(m,"save_state",side_effect=lambda s:save.append(copy.deepcopy(s))),patch.object(m,"notify_events",side_effect=lambda e:(notices.extend(e) or {"SOLD_OUT":True})),patch.object(m,"send_email",return_value=True),patch.object(sys,"argv",["honeymew_monitor.py"]):
    notices.clear()
    m.main()
    assert [(e["type"],e["sku"]) for e in notices]==[("SOLD_OUT",labels[0])]
    assert save[-1][rid]["skus"][labels[0]] is True
print("MONITOR_ENTRYPOINT_REGRESSION_PASS (including failed stock mail retry)")
