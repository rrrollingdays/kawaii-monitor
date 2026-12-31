"""No SMTP, state writes, private shop data, or purchases in this test."""
import json, time
from collections import Counter
from honeymew_rendered import scan_catalog, classify, UNKNOWN

def mock(stock="", *, cstatus="", action="カートへ入れる", disabled=False, checked=True):
    d={"actions":[{"text":action,"disabled":disabled}],"purchaseText":""}
    c={"checked":True,"status":cstatus}
    s={"checked":checked,"status":stock,"disabled":False}
    return classify(d,c,s)
assert mock("SOLD OUT",action="SOLD OUT",disabled=True)=="SOLD_OUT"
assert mock("SOLD OUT",action="カートへ入れる",disabled=False)==UNKNOWN
assert mock("",cstatus="SOLD OUT",action="SOLD OUT",disabled=True)==UNKNOWN
assert mock("新作リクエスト",action="メールで新作をお知らせ")=="UPCOMING"
assert mock("新作リクエスト",action="SOLD OUT",disabled=True)==UNKNOWN
assert mock("残りわずか")=="BUYABLE"
assert mock("残り5点")=="BUYABLE"
assert mock("",disabled=True)==UNKNOWN
assert mock("",action="予約する")=="PREORDER"
assert mock("",checked=False)==UNKNOWN
assert mock("",action="レビューを投稿する")==UNKNOWN
print("PURE_RULES_PASS: 11")

def row(code, colors):
    return {"code":code,"colors":{c:["XSサイズ","フリーサイズ"] for c in colors}}

specs={
 "a7379e98-d75a-4919-9b17-e6317c715ca1":row("NJJ0055C", ["シェルピンク","ブラック"]),
 "b535300e-06b2-4aaf-bbfc-5581e3b1cec6":row("NJJ0036C", ["シェルピンク","ブラック"]),
 "1df6f89a-0b15-43e3-960b-94b8e058f3cb":row("NMD0001", ["ピンク","グレー"]),
 "cc3af96b-a0d8-4e7d-a4c7-13baed7f1f39":row("NJJ0052C", ["シェルピンク","ブラック"]),
 "6218a604-bd44-4bb5-b0de-810119c6b4b8":row("NFP0021C", ["シュガーピンク","ホワイト","ブラック"]),
 "a28f6e30-b80e-4b9e-b497-028ed5ff3ef4":row("NJJ0115C", ["シェルピンク","ブラック"]),
 "0626391e-8f3a-48f4-b540-bf6167f0f6be":row("NCI0008", ["アイボリー","ブラック"]),
 "02921921-1fec-4282-80d5-76b61e735501":row("NFP0018C", []),
}
start=time.monotonic()
r=scan_catalog(specs,workers=4,budget=180)
out={v["code"]:v for v in r.values()}
for v in out.values():
    print("PUBLIC_CONTROL",v["code"],v["page_state"], dict(Counter(v["rows"].values())),
          (v["issue"] or "ok"), flush=True)
print("ELAPSED",round(time.monotonic()-start,2), flush=True)
assert out["NFP0018C"]["page_state"]=="DELISTED"
for c in ["NJJ0055C","NJJ0036C","NCI0008"]:
    assert set(out[c]["rows"].values())=={"SOLD_OUT"}, c
assert out["NMD0001"]["rows"]["ピンク / XSサイズ"]=="SOLD_OUT"
assert out["NMD0001"]["rows"]["ピンク / フリーサイズ"]=="SOLD_OUT"
assert out["NMD0001"]["rows"]["グレー / XSサイズ"]=="BUYABLE"
assert out["NJJ0052C"]["rows"]["シェルピンク / XSサイズ"]=="BUYABLE"
assert out["NFP0021C"]["rows"]["シュガーピンク / XSサイズ"]=="BUYABLE"
assert out["NFP0021C"]["rows"]["シュガーピンク / フリーサイズ"]=="BUYABLE"
assert set(out["NJJ0115C"]["rows"].values())=={"UPCOMING"}
print("LIVE_RENDERED_CONTROL_PASS")
