"""Read HoneymeW's rendered Japanese customer purchase controls.
No action adds an item to a cart, purchases, authenticates, or uses a stock API.
Catalog data is permitted only for stable product/SKU identity.
"""
import asyncio
import logging
import re
import time
import unicodedata
from urllib.parse import urlsplit

LOG = logging.getLogger("honeymew-rendered")
ROOT_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
CONTROL_ID = re.compile(r"apparel-add-to-cart-(?:color|size)-\d+-[A-Za-z0-9-]+\Z")
POSITIVE_BUTTON = re.compile(r"(?:カートへ入れる|カートに入れる|予約する|予約購入する|予約注文する|予約商品をカートへ入れる)\Z")
LOW_STOCK = re.compile(r"残り(?:わずか|\s*\d+\s*点)\Z")
MISSING_TITLE = "指定の商品が見つかりません"
BASE = "https://mycolor.jp/honeymew/item/"
UNKNOWN = "UNKNOWN"

# All fields are derived from the live visible DOM. No page globals, API
# responses, hidden stock fields, quantity inference, or synthetic purchases.
SNAPSHOT = r"""() => {
  const visible=e=>!!e && e.getClientRects().length>0 &&
    getComputedStyle(e).visibility!=='hidden' && getComputedStyle(e).display!=='none';
  const clean=s=>String(s||'').normalize('NFKC').replace(/\s+/g,' ').trim();
  const visibleAll=(sel,scope=document)=>[...scope.querySelectorAll(sel)].filter(visible);
  const codes=visibleAll('.p-item_detail--product_number').map(e=>clean(e.innerText));
  const areas=visibleAll('.apparel-add-to-cart-area');
  const missing=visibleAll('article img[src]').some(i=>
     /\/assets\/images\/honeymew\/banner-item-soldout\.[a-f0-9]+\.jpg(?:$|\?)/i.test(i.src));
  if(areas.length!==1)return {codes,missing,areaCount:areas.length,colors:[],sizes:[],actions:[]};
  const a=areas[0];
  const opts=(query,kind)=>visibleAll(query,a).map(l=>{
    const i=document.getElementById(l.htmlFor);
    const size=l.querySelector('.size');
    const name=kind==='color' ? clean(l.querySelector('.color-label')?.innerText) :
      clean([...(size?.childNodes||[])].filter(n=>n.nodeType===3).map(n=>n.textContent).join(''));
    const se=l.querySelector(kind==='color'?'.status-label':'.status');
    return {id:i?.id||'',name,status:visible(se)?clean(se.innerText):'',
      checked:!!i?.checked,disabled:!!i?.disabled};
  });
  return {codes,missing,areaCount:1,colors:opts('.color-list label.choice-label','color'),
    sizes:opts('.size-list label.choice-label','size'),
    actions:visibleAll('.action-button button',a).map(b=>({text:clean(b.innerText),
      disabled:b.disabled||b.getAttribute('aria-disabled')==='true'})),
    purchaseText:clean(a.innerText)};
}"""

def norm(value):
    return " ".join(unicodedata.normalize("NFKC",str(value or "")).split())

def exact_page(url, root):
    try:
        a=urlsplit(url)
        return a.scheme=="https" and a.netloc=="mycolor.jp" and a.path==f"/honeymew/item/{root}"
    except (TypeError,ValueError):
        return False

def classify(snapshot, color, size):
    """Return state only if exact variant and visible purchase evidence agree."""
    if not color or not size or not color.get("checked"):
        return UNKNOWN
    ss,cs=norm(size.get("status")),norm(color.get("status"))
    actions=snapshot.get("actions",[])
    enabled=[norm(a["text"]) for a in actions if not a.get("disabled")]
    buy=[x for x in enabled if POSITIVE_BUTTON.fullmatch(x)]
    # Sold-out is a positive rendered label, not an absent add-to-cart.
    # Never infer a size from the color summary alone.
    if ss.upper()=="SOLD OUT":
        if size.get("checked") and buy:
            return UNKNOWN
        return "SOLD_OUT"
    if cs.upper()=="SOLD OUT":  # conflicts with size's explicit absence of out
        return UNKNOWN
    if ss=="新作リクエスト":
        return "UPCOMING" if any("新作をお知らせ" in a for a in enabled) else UNKNOWN
    if not size.get("checked") or size.get("disabled"):
        return UNKNOWN
    if ss and not LOW_STOCK.fullmatch(ss) and not ss.startswith("予約"):
        return UNKNOWN
    if len(buy)!=1:
        return UNKNOWN
    return "PREORDER" if ("予約" in buy[0] or ss.startswith("予約") or
        re.search(r"予約販売|予約商品",snapshot.get("purchaseText",""))) else "BUYABLE"

def expected_rows(spec):
    return {(str(c),str(s)) for c,ss in spec["colors"].items() for s in ss}

def result(spec, root, issue=None):
    return {"root":root,"code":spec["code"],"page_state":UNKNOWN,"issue":issue,
            "rows":{f"{c} / {s}":UNKNOWN for c,s in expected_rows(spec)}}

def ready(d, code):
    return d.get("codes")==[code] and d.get("areaCount")==1 and len(d.get("colors",[]))>0 and \
        len(d.get("sizes",[]))>0 and len(d.get("actions",[]))>0 and \
        len([x for x in d["colors"] if x.get("checked")])==1 and \
        len([x for x in d["sizes"] if x.get("checked")])==1

async def select_control(page, control_id):
    # Only an existing exact color/size input may be selected.
    if not CONTROL_ID.fullmatch(control_id or ""):
        raise ValueError("unexpected selector")
    await page.locator(f'label[for="{control_id}"]').click(timeout=5000)

async def snapshot(page):
    return await page.evaluate(SNAPSHOT)

async def wait_state(page, code, colorid=None, sizeid=None, previous_sizeids=None, timeout=10):
    """Wait until rendered controls are ready, selected and stable across reads."""
    start=time.monotonic()
    previous=None
    while time.monotonic()-start<timeout:
        d=await snapshot(page)
        if ready(d,code):
            selected_color=next(x for x in d["colors"] if x["checked"])
            selected_size=next(x for x in d["sizes"] if x["checked"])
            actual_sizeids=tuple(x["id"] for x in d["sizes"])
            if ((colorid is None or selected_color["id"]==colorid) and
                (sizeid is None or selected_size["id"]==sizeid) and
                (previous_sizeids is None or actual_sizeids!=previous_sizeids)):
                if previous==d:
                    return d
                previous=d
            else:
                previous=None
        else:
            previous=None
        await asyncio.sleep(0.15)
    raise TimeoutError("visible purchase controls not ready/selection not confirmed")

async def dismiss_optional_cookie_dialog(page):
    # Choose necessary cookies only if the public marketing notice is present.
    # Do not submit sign-in, CAPTCHA, marketing opt-in, or shipping forms.
    try:
        c=page.get_by_role("button",name="Cookies Settings",exact=True)
        if await c.count()==1 and await c.is_visible():
            await c.click(timeout=2500)
            confirm=page.get_by_role("button",name="Confirm My Choices",exact=True)
            if await confirm.count()==1 and await confirm.is_visible():
                await confirm.click(timeout=2500)
    except Exception:
        pass

async def inspect(page, root, spec, halted):
    """One exact public root, every discovered SKU. Missing is separate from stock."""
    out=result(spec,root)
    if halted.is_set():
        out["issue"]="source throttled or challenge; no further requests"
        return out
    if not ROOT_UUID.fullmatch(root):
        out["issue"]="invalid catalog root"
        return out
    try:
        resp=await page.goto(BASE+root,wait_until="domcontentloaded",timeout=25000)
        if not resp or not exact_page(page.url,root):
            out["issue"]="no response or unexpected redirect"
            return out
        if resp.status in (403,429):
            halted.set()
            out["issue"]=f"site response HTTP {resp.status}; pending clear evidence"
            return out
        if resp.status not in (200,404):
            out["issue"]=f"unexpected HTTP {resp.status}"
            return out
        # Explicit, rendered, exact missing-item page; generic errors unknown.
        title=(await page.title()).split("|",1)[0].strip()
        if title==MISSING_TITLE:
            await page.locator('article img[src*="banner-item-soldout."]').wait_for(state="visible",timeout=5000)
            d=await snapshot(page)
            if d.get("missing") and not d.get("codes") and d.get("areaCount")==0:
                out["page_state"]="DELISTED"
                return out
            out["issue"]="missing-page signals conflict"
            return out
        if resp.status!=200:
            out["issue"]="HTTP 404 without explicit customer missing-item page"
            return out
        # Page title alone, unloaded root or visible body alone is never inventory.
        if await page.locator('iframe[src*="captcha"]').count():
            halted.set()
            out["issue"]="captcha/challenge; automatic scanner stopped"
            return out
        if not spec.get("colors"):
            # Historical absent code probing: live page identity + purchase region,
            # no stock modifications from it, only contradicts delist.
            await wait_state(page,spec["code"],timeout=15)
            out["page_state"]="LIVE"
            return out
        await dismiss_optional_cookie_dialog(page)
        d=await wait_state(page,spec["code"],timeout=18)
        out["page_state"]="LIVE"
        for color_name, sizes in spec["colors"].items():
            try:
                color_matches=[z for z in d["colors"] if z["name"]==norm(color_name)]
                if len(color_matches)!=1: continue
                c=color_matches[0]
                if not c.get("checked"):
                    prior=tuple(s["id"] for s in d["sizes"])
                    await select_control(page,c["id"])
                    d=await wait_state(page,spec["code"],colorid=c["id"],previous_sizeids=prior)
                c=next(z for z in d["colors"] if z["id"]==c["id"] and z["checked"])
                for size_name in sizes:
                    label=f"{color_name} / {size_name}"
                    candidates=[z for z in d["sizes"] if z["name"]==norm(size_name)]
                    if len(candidates)!=1: continue
                    size=candidates[0]
                    # An explicit sold-out label is already positive evidence for
                    # this exact displayed size. Other sizes must be actively
                    # selected to verify the actual enabled purchase button.
                    if not size.get("checked") and norm(size.get("status")).upper()!="SOLD OUT":
                        try:
                            await select_control(page,size["id"])
                            d=await wait_state(page,spec["code"],colorid=c["id"],sizeid=size["id"])
                            size=next(x for x in d["sizes"] if x["id"]==size["id"])
                            c=next(x for x in d["colors"] if x["id"]==c["id"] and x["checked"])
                        except Exception as exc:
                            LOG.warning("Size selection unconfirmed: %s", type(exc).__name__)
                            continue
                    out["rows"][label]=classify(d,c,size)
            except Exception as exc:
                LOG.warning("Color selection unconfirmed: %s", type(exc).__name__)
                # A partial or ambiguous color never overwrites its previous
                # stock. Recover the next color only from fresh rendered data.
                try:
                    d=await wait_state(page,spec["code"],timeout=3)
                except Exception:
                    break
        return out
    except Exception as exc:
        out["issue"]=f"{type(exc).__name__}: {str(exc)[:120]}"
        return out

async def scan_catalog_async(specs, *, workers=4, budget=720):
    """Scan exact roots on a bounded independent browser; UNKNOWN on any failure."""
    from playwright.async_api import async_playwright
    results={root:result(spec,root,"not reached") for root,spec in specs.items()}
    queue=asyncio.Queue()
    for root,spec in specs.items():
        queue.put_nowait((root,spec))
    halted=asyncio.Event()
    end=time.monotonic()+budget
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        context=await browser.new_context(locale="ja-JP",viewport={"width":1440,"height":1000},
                                          accept_downloads=False)
        async def worker():
            page=await context.new_page()
            try:
                while not halted.is_set() and time.monotonic()<end:
                    try: root,spec=queue.get_nowait()
                    except asyncio.QueueEmpty: break
                    left=max(0.1,min(75,end-time.monotonic()))
                    try:
                        v=await asyncio.wait_for(inspect(page,root,spec,halted),timeout=left)
                        results[root]=v
                        LOG.info("Rendered %s %s: %s/%s confirmed",spec["code"],v["page_state"],
                            sum(x!=UNKNOWN for x in v["rows"].values()),len(v["rows"]))
                    except Exception as exc:
                        results[root]=result(spec,root,f"probe failed: {type(exc).__name__}")
                    finally:
                        queue.task_done()
            finally:
                await page.close()
        try:
            await asyncio.gather(*(worker() for _ in range(min(max(1,workers),len(specs) or 1))))
        finally:
            await context.close()
            await browser.close()
    return results

def scan_catalog(specs,*,workers=4,budget=720):
    if not specs:return {}
    return asyncio.run(scan_catalog_async(specs,workers=workers,budget=budget))
