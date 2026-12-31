"""Rendered Japanese buyer controls for Evelyn / AN MILLE (read-only audit prototype).
No stock endpoint, no cart submission, no notification, no repository state writes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import re
import json
import sys

JST = timezone(timedelta(hours=9))
BRANDS = {"evelyn": "1", "An MILLE": "2"}

# These are the exact visible controls observed in the official buyer modal.
# Do not read the initial item_stock JS quantity, API response or hidden inputs.
READ_DOM = r"""() => {
  const visible = e => !!e && !!e.getClientRects().length
   && getComputedStyle(e).display !== 'none'
   && getComputedStyle(e).visibility !== 'hidden';
  const identity = key => [...document.querySelectorAll('th')]
   .filter(x => x.innerText.trim() === key)
   .map(x => x.nextElementSibling?.innerText.trim());
  const controls = (r, selector) => [...r.querySelectorAll(selector)]
   .map(b => ({visible:!!visible(b),disabled:!!b.disabled || b.getAttribute('aria-disabled')==='true',
               text:b.innerText.trim()}));
  const box = document.querySelector('#cart-box.show');
  return {url:location.href,title:document.title,identity:identity('品番'),
   brand:identity('ブランド'),
   notice:[...document.querySelectorAll('.arrival_request_wording')].filter(visible).map(x=>x.innerText.trim()),
   modal:visible(box),
   rows:box ? [...box.querySelectorAll('.color_box_list')].flatMap(c =>
    [...c.querySelectorAll('.size_box_list')].map(r => ({
     cc:c.dataset.color_code,cn:c.querySelector('.color-box__name')?.innerText.trim(),
     sc:r.dataset.size_code,sn:r.querySelector('.color-box__size__val')?.innerText.trim(),
     stock:r.querySelector('.color-box__size__stock')?.innerText.trim(),
     ordinary:controls(r,'.add_cart_btn:not(.cart_btn_ship_anywhere)'),
     restock:controls(r,'.restock_request_btn'),
     request:controls(r,'.stock_request_btn'),
     soldout:controls(r,'.soldout_btn')
    }))) : []};
}"""

READY = r"""() => {
  const box=document.querySelector('#cart-box.show');
  if(!box || !box.getClientRects().length) return false;
  const rows=[...box.querySelectorAll('.size_box_list')];
  const visible=e=>!!e.getClientRects().length&&getComputedStyle(e).display!=='none'&&getComputedStyle(e).visibility!=='hidden';
  const sel='.add_cart_btn:not(.cart_btn_ship_anywhere),.restock_request_btn,.stock_request_btn,.soldout_btn';
  return rows.length>0 && rows.every(r=>r.querySelector('.color-box__size__stock')?.innerText.trim() &&
    [...r.querySelectorAll(sel)].filter(visible).length===1);
}"""

IN_STOCK = re.compile(r"(?:在庫あり|在庫わずか|在庫残りわずか|残りわずか|残り\s*\d+\s*(?:点|個)?|in stock|only\s+\d+\s+left(?:\s+in stock)?)", re.I)
OUT_STOCK = {"在庫なし", "在庫切れ", "在庫無し", "out of stock", "sold out", "soldout"}
CART_TEXT = {"カートに入れる", "Add to Cart", "Add to cart"}
RESTOCK_TEXT = {"再入荷リクエスト", "Restock request", "Request restock"}
REQUEST_TEXT = {"入荷リクエスト", "Arrival request", "Request arrival"}
SOLDOUT_TEXT = {"SOLD OUT", "Sold Out", "Sold out"}

class RenderUnknown(RuntimeError):
    pass

class RateLimited(RenderUnknown):
    pass

def opening_date(label: str, now: datetime | None = None) -> datetime | None:
    """Only a specific visible start announcement, verified Japanese weekday and future instant."""
    now = now or datetime.now(JST)
    m = re.fullmatch(r"\s*(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日[（(]([月火水木金土日])[）)]\s*(\d{1,2}):(\d{2})\s*より販売開始\s*",label)
    if m:
        year = int(m[1]) if m[1] else None
        month,day,hour,minute = map(int,(m[2],m[3],m[5],m[6]))
        weekday = "月火水木金土日".index(m[4])
    else:
        m = re.fullmatch(r"Sales begin on (January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2})(?:st|nd|rd|th)(?:,? (\d{4}))? \((Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\) at (\d{1,2}):(\d{2})\.?",label.strip(),re.I)
        if not m: return None
        year = int(m[3]) if m[3] else None
        month = "January February March April May June July August September October November December".lower().split().index(m[1].lower())+1
        day,hour,minute = map(int,(m[2],m[5],m[6]))
        weekday = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".lower().split().index(m[4].lower())
    years = (year,) if year else ((now.year,now.year+1) if now.month>=11 and month<=2 else (now.year,))
    for yr in years:
        try:
            d=datetime(yr,month,day,hour,minute,tzinfo=JST)
            if d.weekday()==weekday and timedelta(0)<d-now<=timedelta(days=100): return d
        except ValueError: pass
    return None

def decide(row: dict, starts: datetime | None) -> str:
    """Fail closed on contradictory/missing controls, not on hidden/zero stock fields."""
    names=("ordinary","restock","request","soldout")
    if any(not isinstance(row.get(k),list) or len(row[k]) != 1 for k in names): return "UNKNOWN"
    ordinary,restock,request,sold=(row[k][0] for k in names)
    all_controls=(ordinary,restock,request,sold)
    if any(type(x.get("visible")) is not bool or type(x.get("disabled")) is not bool for x in all_controls): return "UNKNOWN"
    if sum(x["visible"] for x in all_controls)!=1: return "UNKNOWN"
    stock=(row.get("stock") or "").strip()
    if ordinary["visible"] and not ordinary["disabled"] and ordinary.get("text") in CART_TEXT and IN_STOCK.fullmatch(stock):
        return "OK"
    if ordinary["visible"] or not ordinary["disabled"] or stock.lower() not in OUT_STOCK:
        return "UNKNOWN"
    if request["visible"] and not request["disabled"] and request.get("text") in REQUEST_TEXT:
        return "UPCOMING" if starts else "UNKNOWN"
    if restock["visible"] and not restock["disabled"] and restock.get("text") in RESTOCK_TEXT:
        return "OUT"
    if sold["visible"] and sold["disabled"] and sold.get("text") in SOLDOUT_TEXT:
        return "OUT"
    return "UNKNOWN"

def exact_route(url: str, brand: str, code: str) -> bool:
    if brand not in BRANDS or not re.fullmatch(r"[A-Za-z0-9-]+",code):return False
    u=urlsplit(url)
    return u.scheme=="https" and u.netloc=="evelyn.tokyo.jp" and bool(re.fullmatch(
        rf"/item/detail/1_{BRANDS[brand]}_{re.escape(code)}_\d+(?:/[\w-]+)?/?",u.path))

def classify(doc: dict,brand: str,code: str, now:datetime|None=None) -> dict:
    if not exact_route(doc.get("url",""),brand,code) or doc.get("identity")!=[code] or doc.get("brand")!=[brand] or doc.get("modal") is not True:
        raise RenderUnknown("exact product, brand, or buyer modal not verified")
    notices=doc.get("notice",[])
    opens={opening_date(x,now) for x in notices if x}
    opens.discard(None)
    starts=next(iter(opens)) if len(opens)==1 else None
    rows={}
    for r in doc.get("rows",[]):
        cc,sc,cn,sn=(r.get(k) for k in ("cc","sc","cn","sn"))
        if not all(isinstance(x,str) and x.strip() for x in (cc,sc,cn,sn)):raise RenderUnknown("incomplete color/size identity")
        if not re.fullmatch(r"[A-Za-z0-9-]+",cc) or not re.fullmatch(r"[A-Za-z0-9-]+",sc):raise RenderUnknown("unexpected color or size identity")
        k=f"{cc}-{sc}"
        if k in rows:raise RenderUnknown("duplicate rendered SKU")
        verdict=decide(r,starts)
        rows[k]={"color_code":cc,"color_name":cn,"size_code":sc,"size_name":sn,"state":verdict,
                 "opens_at_jst":starts.isoformat() if verdict=="UPCOMING" else "", "stock_label":r.get("stock")}
    if not rows:raise RenderUnknown("no rendered SKU rows")
    return {"brand":brand,"code":code,"url":doc["url"],"notice":notices,"rows":rows,
            "complete":all(x["state"]!="UNKNOWN" for x in rows.values())}

async def read_rendered(page, url: str, brand: str, code: str) -> dict:
    """Navigate known official route and read rendered buyer modal; never press purchase."""
    if not exact_route(url,brand,code):raise RenderUnknown("unexpected route")
    response=await page.goto(url,wait_until="load",timeout=25000)
    if not response:raise RenderUnknown("no document response")
    if response.status==429:raise RateLimited("official site HTTP 429")
    if response.status!=200:raise RenderUnknown(f"official document HTTP {response.status}")
    if not exact_route(page.url,brand,code):raise RenderUnknown("unexpected official redirect")
    # This independent test browser has no buyer credentials. If a Cookie panel
    # obscures the page, use the site's privacy settings only where available.
    settings=page.locator("#zigzag-test__cookie-banner-settings")
    if await settings.is_visible():
        await settings.click(timeout=5000)
        save=page.locator("#zigzag-test__cookie-settings-save")
        await save.wait_for(state="visible",timeout=5000)
        await save.click(timeout=5000)
    opener=page.locator("#cart-box--show")
    await opener.wait_for(state="visible",timeout=10000)
    await opener.click(timeout=10000)
    try:
        await page.locator("#cart-box.show").wait_for(state="visible",timeout=5000)
    except Exception:
        # One retry only when the opener is still present and the modal never opened;
        # a blocked/redirected site is not retried or bypassed.
        if not exact_route(page.url,brand,code) or not await opener.is_visible():raise RenderUnknown("buyer modal did not open")
        await opener.click(timeout=5000)
        await page.locator("#cart-box.show").wait_for(state="visible",timeout=5000)
    await page.wait_for_function(READY,timeout=12000)
    # Require a second, independently read snapshot without navigation or click.
    first=await page.evaluate(READ_DOM)
    second=await page.evaluate(READ_DOM)
    first_v=classify(first,brand,code)
    second_v=classify(second,brand,code)
    if first_v["rows"]!=second_v["rows"]:raise RenderUnknown("buyer controls changed during read")
    return second_v

def self_test():
    # Reduced fixtures keyed to the observed real buyer control patterns.
    now=datetime(2026,12,31,13,tzinfo=JST)
    def row(state,cc="92",sc="04"):
        def btn(vis,disabled,text):return {"visible":vis,"disabled":disabled,"text":text}
        return {"cc":cc,"cn":"Test color","sc":sc,"sn":"F","stock":"在庫あり" if state=="OK" else "Out of stock",
            "ordinary":[btn(state=="OK",state!="OK","カートに入れる")],
            "restock":[btn(state=="OUT",state!="OUT","再入荷リクエスト")],
            "request":[btn(state=="UPCOMING",state!="UPCOMING","入荷リクエスト")],
            "soldout":[btn(False,True,"SOLD OUT")]}
    begins=opening_date("1月1日(金)0:00より販売開始",now)
    assert begins==datetime(2027,1,1,tzinfo=JST)
    assert opening_date("Sales begin on January 1st (Friday) at 0:00.",now)==begins
    assert opening_date("12月30日(水)0:00より販売開始",now) is None
    assert opening_date("1月1日(月)0:00より販売開始",now) is None
    for state in ("OK","OUT","UPCOMING"):assert decide(row(state),begins)==state
    assert decide(row("UPCOMING"),None)=="UNKNOWN"
    c=row("OK");c["restock"][0]["visible"]=True;assert decide(c,None)=="UNKNOWN"
    c=row("OK");c["ordinary"][0]["disabled"]=True;assert decide(c,None)=="UNKNOWN"
    c=row("OK");c["stock"]="Out of stock";assert decide(c,None)=="UNKNOWN"
    c=row("OUT");c["ordinary"][0]["disabled"]=False;assert decide(c,None)=="UNKNOWN"
    c=row("OUT");c["ordinary"]=[];assert decide(c,None)=="UNKNOWN"
    assert exact_route("https://evelyn.tokyo.jp/item/detail/1_1_EVE-450_1","evelyn","EVE-450")
    assert not exact_route("https://evelyn.tokyo.jp/item/detail/1_2_EVE-450_1","evelyn","EVE-450")
    assert not exact_route("https://evelyn.tokyo.jp.example/item/detail/1_1_EVE-450_1","evelyn","EVE-450")
    doc={"url":"https://evelyn.tokyo.jp/item/detail/1_1_EVE-450_1","identity":["EVE-450"],"brand":["evelyn"],"modal":True,"rows":[row("OUT"),row("OK","274"),row("OUT","276")],"notice":[]}
    assert classify(doc,"evelyn","EVE-450",now)["complete"]
    doc["rows"].append(row("OUT"))
    try:classify(doc,"evelyn","EVE-450",now)
    except RenderUnknown:pass
    else:raise AssertionError("duplicate allowed")
    print("rendered-control self-test passed (synthetic guard fixtures; not a live scan)")

async def smoke():
    """No user/store data: six known public official product pages, bounded sequential test."""
    import asyncio
    from playwright.async_api import async_playwright
    products=[
      ("evelyn","EVE-450","1_1_EVE-450_1",3),
      ("evelyn","EVM-829","1_1_EVM-829_1",4),
      ("evelyn","EVM-836","1_1_EVM-836_1",3),
      ("An MILLE","ANB-008","1_2_ANB-008_2",5),
      ("An MILLE","ANC-1788A","1_2_ANC-1788A_1",2),
      ("An MILLE","ANG-116","1_2_ANG-116_1",3),
      ("evelyn","EVM-846","1_1_EVM-846_1",3),
    ]
    found=0
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        context=await browser.new_context(locale="ja-JP",timezone_id="Asia/Tokyo")
        page=await context.new_page()
        try:
            for brand,code,route,expected in products:
                url="https://evelyn.tokyo.jp/item/detail/"+route+("?menu_store_id=3" if brand=="An MILLE" else "")
                t0=datetime.now(JST)
                try:
                    result=await read_rendered(page,url,brand,code)
                    print("ACTUAL_PUBLIC_BUYER_PAGE",json.dumps(result,ensure_ascii=False),flush=True)
                    print("elapsed_seconds",round((datetime.now(JST)-t0).total_seconds(),2),flush=True)
                    if not result["complete"] or len(result["rows"])!=expected:raise RenderUnknown("incomplete or changed SKU count")
                    found+=1
                except Exception as e:
                    print("UNKNOWN",code,str(e),flush=True)
                    # Do not retry a rate/access failure or bypass a site safeguard.
                    break
                await asyncio.sleep(2)
        finally:
            await context.close()
            await browser.close()
    print(f"complete_live_products={found}/{len(products)}")
    if found!=len(products):raise SystemExit(1)

if __name__=="__main__":
    self_test()
    if "--smoke" in sys.argv:
        import asyncio
        asyncio.run(smoke())
