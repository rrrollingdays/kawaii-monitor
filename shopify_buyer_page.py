"""Read-only rendered buyer-page stock verification for Pium, Bubbles, Darich, ANDMARY, Chalmiere.

No inventory API quantities or raw available flags; only rendered purchase row evidence.
No cart submission, notification or state write. CLI outputs JSON to stdout.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
import json
import re
import time
from urllib.parse import urlsplit, unquote
import unicodedata

JST = timezone(timedelta(hours=9))
HOSTS = {"pium": "piumofficial.com", "bubbles": "bubblesclothing.jp",
         "darich": "www.darich.shop", "andmary": "andmary.co.jp",
         "chalmiere": "shop.axesfemme.com"}
NOT_FOUND = {"pium": ("404 Error",), "bubbles": ("お探しのページが見つかりませんでした",),
             "darich": ("ページが見つかりません",), "andmary": ("お探しのページが見つかりませんでした",),
             "chalmiere": ("商品が見つかりません", "該当する商品がありません")}
PRODUCT_PATH = re.compile(r"/products/[^/]+/?$")
STATUS = {"BUYABLE", "PREORDER", "SOLD_OUT", "UNKNOWN"}
BUY_LABEL = re.compile(r"^(?:ADD TO BAG|ADD TO CART|カートに入れる|予約する|予約購入する)$", re.I)
SOON_LABEL = re.compile(r"^(?:COMING SOON|販売開始前|販売開始通知|販売開始通知メール|予約受付前)$", re.I)
SOLD_LABEL = re.compile(r"(?:\bSOLD\s*OUT\b|完売しました|在庫なし|在庫切れ|販売終了|再入荷リクエスト|再入荷通知|入荷メール)", re.I)
DATE = re.compile(r"(?:(\d{4})[年/.-])?(\d{1,2})[月/.-](\d{1,2})(?:日)?[^\d\n]{0,20}(\d{1,2})\s*[:：時]\s*(\d{2})")
SALE_WORDS = re.compile(r"販売開始|発売開始|発売日時|販売日時|予約開始|予約受付開始", re.I)
ROWS_JS = r"""
(brand) => {
  const norm = s => String(s || '').replace(/\s+/g,' ').trim();
  const vis = e => {
    if (!e || !e.getClientRects().length || e.getBoundingClientRect().width <= 1 || e.getBoundingClientRect().height <= 1) return false;
    for (let x=e; x; x=x.parentElement) {
      const s=getComputedStyle(x);
      if (x.hidden || x.getAttribute('aria-hidden') === 'true' || s.display==='none' ||
          s.visibility==='hidden' || s.visibility==='collapse' || Number(s.opacity)===0) return false;
    }
    return true;
  };
  const text = e => vis(e) ? norm(e.innerText) : '';
  const control = (e) => ({label:text(e), enabled:vis(e)&&!e.disabled&&e.getAttribute('aria-disabled')!=='true'
       &&getComputedStyle(e).pointerEvents !== 'none' && !e.closest('[inert]')});
  const controls = (e, q) => [...e.querySelectorAll(q)].filter(vis).map(control);
  const rows = [];
  const dateScopes = [];
  if (brand==='pium') {
    document.querySelectorAll('[id^="ProductInfo-"] wl-variant-list-selector form[action="/cart/add"]').forEach(e => {
      if (!vis(e)) return;
      const title=e.querySelector('.title'), img=e.querySelector('img');
      const parts=(title?.innerText||'').split('\n').map(norm).filter(Boolean);
      const match=(img?.alt||'').match(/^(.+?)\s*\/\s*(.+)$/);
      // Image alt and the visible row title must agree, not a cross-color image.
      const label=match && parts[0]===norm(match[1]) && parts[1]?.replace(/\s*\/$/,'')===norm(match[2]) ? norm(match[1])+' / '+norm(match[2]) : '';
      rows.push({label,id:e.querySelector('input[name="id"]')?.value||'',text:text(title),
                 actions:controls(e,'button,a.BIS_trigger,span.button--comingsoon')});
    });
    document.querySelectorAll('[id^="ProductInfo-"]').forEach(e=>{if(vis(e)) dateScopes.push(e.innerText.slice(0,3500));});
  } else if (brand==='bubbles'||brand==='andmary') {
    document.querySelectorAll('.variant > .variant-option, .variant-option[data-variant-id]').forEach(e=>{
      if(!vis(e)) return;
      const parent=e.closest('.variant')||e.parentElement.parentElement;
      let color=norm(parent.innerText.split('\n')[0]), size=norm(e.querySelector('.variant-option-size')?.innerText||e.innerText.split('\n')[0]);
      if (!color || !size || parent===e) return;
      rows.push({label:color+' / '+size,id:e.dataset.variantId||e.querySelector('button[data-id]')?.dataset.id||e.querySelector('input[name="id"]')?.value||'',
                 text:text(e),actions:controls(e,'.variant-action button, .variant-action a, .variant-action-comingsoon button')});
    });
    document.querySelectorAll('time,[class*="metafield-date_time"]').forEach(e=>{
      if(!vis(e)) return;
      // ANDMARY's visibly rendered prefix comes from CSS ::before, not innerText.
      const before=getComputedStyle(e,'::before').content.replace(/^["']|["']$/g,'');
      dateScopes.push((before==='販売開始日時'?before+' '+e.innerText:e.parentElement.innerText).slice(0,300));
    });
  } else if (brand==='darich') {
    document.querySelectorAll('.product-variants .variant-row[data-variant-id]').forEach(e=>{
      if(!vis(e)) return;
      const p=e.closest('.variant-color-block');
      const color=norm(p?.innerText.split('\n')[0]),size=text(e.querySelector('.variant-size'));
      rows.push({label:color&&size?color+' / '+size:'',id:e.dataset.variantId||'',text:text(e.querySelector('.select-area')),
                 actions:controls(e,'.variant-button button,.variant-button a')});
    });
    document.querySelectorAll('time, .product-variants').forEach(e=>{if(vis(e)) dateScopes.push(e.innerText.slice(0,3500));});
  } else if (brand==='chalmiere') {
    document.querySelectorAll('.cartBox_Right').forEach(e=>{
      if(!vis(e)) return;
      const box=e.closest('.cartBox_flexBox');
      const colorNode=box?.closest('.multiVariation__inner')?.querySelector('.variationName');
      const sizeNode=box?.querySelector('._valText');
      const color=text(colorNode),size=text(sizeNode);
      rows.push({label:color&&size?color+' / '+size:'',id:e.querySelector('input[id$="hfVariationId"]')?.value||'',
                 text:text(box),actions:controls(e,'a[id$="lbCartAddVariationList"],a,button')});
    });
    document.querySelectorAll('time').forEach(e=>{if(vis(e)) dateScopes.push(e.parentElement.innerText.slice(0,300));});
  }
  const heading=[...document.querySelectorAll(brand==='chalmiere'?'h3.productName':'h1')].find(e=>vis(e)&&text(e));
  return {rows, heading:text(heading), dates:dateScopes, body:document.body.innerText.slice(0,15000), title:document.title};
}
"""
def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).strip().split()).casefold()

def normalized_label(value):
    return " / ".join(normalize(x) for x in str(value).split("/"))

def launch_date(texts, now):
    """Use only visible sale-labelled date; ambiguous/expired values are unknown."""
    values=set()
    for raw in texts:
        for line in str(raw).splitlines():
            # Date and word may span adjacent lines; reject unrelated page dates.
            if not SALE_WORDS.search(line):
                continue
            for m in DATE.finditer(line):
                year,month,day,hour,minute=m.groups()
                try:
                    date=datetime(int(year or now.year),int(month),int(day),int(hour),int(minute),tzinfo=JST)
                    if not year and date < now - timedelta(days=180):
                        date=date.replace(year=date.year+1)
                except ValueError:
                    continue
                if now < date <= now+timedelta(days=365):
                    values.add(date)
    return next(iter(values)) if len(values)==1 else None

def classify_row(row, date):
    """Conflicting or missing evidence => UNKNOWN. Text labels alone never buyable."""
    text = str(row.get("text") or "")
    actions=row.get("actions") or []
    labels=[str(a.get("label") or "").strip() for a in actions]
    buy = any(bool(a.get("enabled")) and BUY_LABEL.fullmatch(str(a.get("label") or "").strip()) for a in actions)
    soon = any(SOON_LABEL.fullmatch(label) for label in labels)
    sold = bool(SOLD_LABEL.search(text) or any(SOLD_LABEL.search(label) for label in labels))
    if soon:
        # Some templates show hidden Sold Out markup while coming soon; rendered conflicts stay unknown.
        return "PREORDER" if date and not buy and not sold else "UNKNOWN"
    if buy and not sold:
        return "BUYABLE"
    if sold and not buy:
        return "SOLD_OUT"
    return "UNKNOWN"

def classify_snapshot(snapshot, expected_labels=None, *, now=None):
    now=now or datetime.now(JST)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    now=now.astimezone(JST)
    date=launch_date(snapshot.get("dates", []),now)
    expected = {normalized_label(x): x for x in (expected_labels or [])}
    observed={}
    duplicate=set()
    for row in snapshot.get("rows",[]):
        label=str(row.get("label") or "").strip()
        key=normalized_label(label)
        if not label or not key or " / " not in key:
            continue
        if expected and key not in expected:
            continue
        if key in observed:
            duplicate.add(key)
            continue
        observed[key]=classify_row(row,date)
    for k in duplicate:
        observed[k]="UNKNOWN"
    if expected:
        return {name:observed.get(k,"UNKNOWN") for k,name in expected.items()}
    return {r["label"]: observed.get(normalized_label(r.get("label")),"UNKNOWN")
            for r in snapshot.get("rows",[]) if r.get("label") and normalized_label(r["label"]) in observed}

@dataclass
class Observation:
    url: str
    page: str
    skus: dict
    reason: str = ""

def exact_route(brand,url,final):
    a,b=urlsplit(url),urlsplit(final)
    if a.scheme!='https' or b.scheme!='https' or a.hostname != HOSTS[brand] or b.hostname!=a.hostname:
        return False
    return unquote(a.path).rstrip('/')==unquote(b.path).rstrip('/') and a.query==b.query

def probe(page, brand, url, expected_labels=None):
    """Open only the exact public buyer page. Darich only opens its selector modal."""
    if brand not in HOSTS or not exact_route(brand,url,url):
        return Observation(url,"UNKNOWN",{},"invalid official host")
    p=urlsplit(url)
    if (brand!="chalmiere" and not PRODUCT_PATH.fullmatch(p.path)) or (brand=="chalmiere" and "/brandproduct/chalmiere/" not in p.path):
        return Observation(url,"UNKNOWN",{},"not an exact product route")
    try:
        response=page.goto(url,wait_until="domcontentloaded",timeout=25000)
        if response is None or not exact_route(brand,url,page.url):
            return Observation(url,"UNKNOWN",{},"redirect/no response")
        if response.status in (401,403,429,503):
            return Observation(url,"UNKNOWN",{},f"HTTP {response.status}; stop brand run")
        if response.status==404:
            body=page.locator("body").inner_text(timeout=5000)
            title=page.title()
            if re.search(r"404|not found|見つかりません",title,re.I) and any(x in body for x in NOT_FOUND[brand]):
                return Observation(url,"DELISTED",{},"explicit official buyer-page 404")
            return Observation(url,"UNKNOWN",{},"unverified 404")
        if response.status!=200:
            return Observation(url,"UNKNOWN",{},f"HTTP {response.status}")
        body=page.locator("body").inner_text(timeout=5000)
        if re.search(r"captcha|verify you are human|確認してください.*ロボット|access denied|too many requests",page.title()+" "+body[:1000],re.I):
            return Observation(url,"UNKNOWN",{},"access challenge; stop brand run")
        if brand=="darich":
            trigger=page.locator("button.js-open-buy-buttons-variant:visible")
            trigger.first.wait_for(state="visible",timeout=12000)
            if trigger.count()!=1:
                return Observation(url,"UNKNOWN",{},"ambiguous selector trigger")
            trigger.click(timeout=5000)
            page.locator(".product-variants .variant-row:visible").first.wait_for(timeout=12000)
        else:
            selector={"pium":'[id^="ProductInfo-"] wl-variant-list-selector form[action="/cart/add"]:visible',
                      "bubbles":".variant-option:visible","andmary":".variant-option:visible","chalmiere":".cartBox_Right:visible"}[brand]
            page.locator(selector).first.wait_for(timeout=12000)
        # Two independently evaluated rendered snapshots must agree; never interpret transient initial text.
        page.wait_for_timeout(1800)
        a=page.evaluate(ROWS_JS,brand)
        page.wait_for_timeout(1800)
        b=page.evaluate(ROWS_JS,brand)
        if not a.get("heading") or a["heading"]!=b.get("heading") or a["rows"]!=b["rows"] or launch_date(a["dates"],datetime.now(JST))!=launch_date(b["dates"],datetime.now(JST)):
            return Observation(url,"UNKNOWN",{},"unsettled or ambiguous purchase UI")
        skus=classify_snapshot(b,expected_labels)
        if not skus or all(s=="UNKNOWN" for s in skus.values()):
            return Observation(url,"UNKNOWN",skus,"no confirmed visible purchase control")
        return Observation(url,"LIVE",skus,"stable rendered purchase controls")
    except Exception as exc:
        return Observation(url,"UNKNOWN",{},f"{type(exc).__name__}: {str(exc)[:150]}")

def reconcile_skus(old, observation, *, buyable=True):
    """Return merged SKU state and positively evidenced changes, without writing or notifying."""
    result=dict(old or {})
    changes={}
    if observation.page!="LIVE":
        return result,changes
    for sku, status in observation.skus.items():
        if status not in ("BUYABLE","PREORDER","SOLD_OUT"):
            continue
        new=buyable if status in ("BUYABLE","PREORDER") else not buyable
        old_value=result.get(sku)
        if old_value is not None and type(old_value) is bool and old_value!=new:
            changes[sku]=status
        result[sku]=new
    return result,changes

def advance_delist(previous, observations, aliases, *, catalog_complete):
    """Only 3 consecutive distinct rounds of explicit official page delist for every alias.
    Unknown/missing => reset; live alias always resets. No API availability used.
    Caller must persist counters only once per distinct scan and provide every known alias.
    """
    if not catalog_complete or not aliases:
        return 0,False
    if any(url not in observations or observations[url].page!="DELISTED" for url in aliases):
        return 0,False
    count=min(3,max(0,int(previous or 0))+1)
    return count,count==3

def advance_delist_record(previous, observations, aliases, *, catalog_complete, round_id):
    """Prevent rerun of one scan from counting as an additional independent confirmation."""
    if not isinstance(round_id,str) or not round_id.strip():
        raise ValueError("distinct round id required")
    previous=previous or {}
    if previous.get("round_id")==round_id:
        return dict(previous),False
    count,confirmed=advance_delist(previous.get("count",0),observations,aliases,catalog_complete=catalog_complete)
    return {"count":count,"round_id":round_id},bool(confirmed and previous.get("count",0)<3)


def state_targets(brand, state):
    """Enumerate historical products without using the legacy stock values as evidence."""
    targets={}
    if brand=="chalmiere":
        products=state.get("_japan_online_v1",{}).get("products",{})
        for code, data in products.items():
            url=data.get("url")
            if not url:
                continue
            labels={v.get("label"):v.get("buyable") for v in data.get("variants",{}).values()
                    if v.get("label")}
            if labels:
                targets[url]=labels
    else:
        for key, data in state.items():
            if key.startswith("_") or not isinstance(data,dict):
                continue
            if brand=="andmary" and ("来店予約" in data.get("name","") or key in {"am010227","am120426"}):
                continue
            url=key if brand in {"pium","bubbles"} else f"https://{HOSTS[brand]}/products/{key}"
            skus=data.get("skus",{})
            if skus:
                targets[url]=skus
    return targets


def cli():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brand",choices=HOSTS)
    parser.add_argument("url",nargs="*")
    parser.add_argument("--state-file",help="Read historical snapshot for exact expected labels; never write it")
    parser.add_argument("--offset",type=int,default=0,help="Historical target starting index")
    parser.add_argument("--limit",type=int,default=20,help="Maximum historical targets this run")
    parser.add_argument("--expected",action="append",default=[],help="Exact color / size labels for single URL")
    parser.add_argument("--executable-path",default=None)
    args=parser.parse_args()
    if args.expected and len(args.url)!=1:
        parser.error("--expected supports one exact product URL")
    if not args.url and not args.state_file:
        parser.error("provide exact URL(s) or a historical state file")
    if args.offset<0 or not 1<=args.limit<=100:
        parser.error("offset must be nonnegative; limit must be between 1 and 100")
    old={}
    if args.state_file:
        with open(args.state_file,encoding="utf-8") as f:
            old=state_targets(args.brand,json.load(f))
    urls=args.url or list(old)[args.offset:args.offset+args.limit]
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=args.executable_path)
        context=browser.new_context(locale="ja-JP",timezone_id="Asia/Tokyo")
        page=context.new_page()
        try:
            for i,url in enumerate(urls):
                if i: time.sleep(2)
                expected=args.expected or list(old.get(url,{})) or None
                result=probe(page,args.brand,url,expected)
                report=asdict(result)
                report["desired_reservation"]={sku:(5 if status in ("BUYABLE","PREORDER") else 0)
                      for sku,status in result.skus.items() if result.page=="LIVE" and status in ("BUYABLE","PREORDER","SOLD_OUT")}
                if url in old:
                    report["legacy_discrepancies"]=reconcile_skus(old[url],result,buyable=args.brand not in ("pium","bubbles"))[1]
                print(json.dumps(report,ensure_ascii=False),flush=True)
                if "stop brand run" in result.reason:
                    break
        finally:
            context.close()
            browser.close()

if __name__=="__main__":
    cli()
