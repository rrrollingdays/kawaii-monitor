"""Read-only rendered buyer-page stock verification for Pium, Bubbles, Darich, ANDMARY, Chalmiere.

No inventory API quantities or raw available flags; only rendered purchase row evidence.
No cart submission, notification or state write. CLI outputs JSON to stdout.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass, asdict, field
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
# Exact historical public buyer routes, independently confirmed live on 2026-12-31.
# The beauty catalogue is separate from the apparel catalogue; no inventory is pinned.
PIUM_BEAUTY_ROUTES = {
    "https://piumofficial.com/products/beauty-1126s065030017": "Melty Bouquet ハンドクリーム×フリルリボンヘアクリップセット",
    "https://piumofficial.com/products/beauty-1126s065030016": "Baby Milk ハンドクリーム×フリルリボンヘアクリップセット",
    "https://piumofficial.com/products/beauty-1126s065030015": "Bitter Vanilla ハンドクリーム×フリルリボンヘアクリップセット",
    "https://piumofficial.com/products/beauty-1126s035030011": "Melty Bouquet SET BOX",
    "https://piumofficial.com/products/beauty-1126s035030012": "Baby Milk SET BOX",
    "https://piumofficial.com/products/beauty-1126s035030010": "Bitter Vanilla SET BOX",
    "https://piumofficial.com/products/beauty-1126s033860006": "Melty Bouquet ハンドクリーム",
    "https://piumofficial.com/products/beauty-1126s033860005": "Baby Milk ハンドクリーム",
    "https://piumofficial.com/products/beauty-1126s033860004": "Bitter Vanilla ハンドクリーム",
    "https://piumofficial.com/products/beauty-1126s034420003": "Melty Bouquet Perfume",
    "https://piumofficial.com/products/beauty-1126s034420002": "Baby Milk Perfume",
    "https://piumofficial.com/products/beauty-1126s034420001": "Bitter Vanilla Perfume",
}
PIUM_BEAUTY_LABEL = "その他 / Free"
PIUM_ENABLED_RESERVATION = re.compile(r"^予約注文$")
BUY_LABEL = re.compile(r"^(?:ADD TO BAG|ADD TO CART|カートに入れる|予約する|予約購入する|受注生産\s*受付中)$", re.I)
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
  const rowSelectors={
    pium:'[id^="ProductInfo-"] wl-variant-list-selector form[action="/cart/add"]',
    bubbles:'.variant > .variant-option, .variant-option[data-variant-id]',
    andmary:'.variant > .variant-option, .variant-option[data-variant-id]',
    darich:'.product-variants .variant-row[data-variant-id]',
    chalmiere:'.cartBox .multiVariation__inner .cartBox_flexBox'
  };
  const allPurchaseRows=[...document.querySelectorAll(rowSelectors[brand]||'.__no_rows')];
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
                 singleTitle:parts[0]||'',singleAlt:norm(img?.alt),
                 actions:controls(e,'button,a.BIS_trigger,span.button--comingsoon')});
    });
    document.querySelectorAll('[id^="ProductInfo-"]').forEach(e=>{if(vis(e)) dateScopes.push(e.innerText.slice(0,3500));});
  } else if (brand==='bubbles'||brand==='andmary') {
    document.querySelectorAll('.variant > .variant-option, .variant-option[data-variant-id]').forEach(e=>{
      if(!vis(e)) return;
      const parent=e.closest('.variant')||e.parentElement.parentElement;
      let color=norm(parent.innerText.split('\n')[0]), size=norm(e.querySelector('.variant-option-size')?.innerText||e.innerText.split('\n')[0]);
      if (!color || !size || parent===e) return;
      let id=e.dataset.variantId||e.querySelector('button[data-id]')?.dataset.id||e.querySelector('input[name="id"]')?.value||'';
      if (brand==='andmary') {
        // The same visible purchase row exposes a public wishlist variant identity
        // even when the cart button is replaced by COMING SOON or sold-out UI.
        // It is identity only; never use wishlist fields to infer availability.
        const handle=decodeURIComponent(location.pathname.match(/^\/products\/([^/]+)\/?$/)?.[1]||'');
        const direct=[e.dataset.variantId,...[...e.querySelectorAll('button[data-id]')].filter(vis).map(x=>x.dataset.id),
                      ...[...e.querySelectorAll('input[name="id"]')].map(x=>x.value)].filter(Boolean);
        const wish=[...e.querySelectorAll('wishlist-button-product')].filter(x=>vis(x)&&
          [...x.querySelectorAll('button')].some(vis));
        const wishIds=wish.map(x=>x.dataset.variantId||'');
        const candidates=[...direct,...wishIds];
        id=(handle&&wish.length<=1&&wish.every(x=>x.dataset.productHandle===handle)&&
            candidates.length>0&&candidates.every(x=>/^\d+$/.test(x))&&new Set(candidates).size===1)?candidates[0]:'';
      }
      rows.push({label:color+' / '+size,id,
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
    // Darich's actual visible launch trigger splits month/day, weekday, hour and 発売開始 over several lines.
    document.querySelectorAll('button.js-open-buy-buttons-variant').forEach(e=>{if(vis(e)) dateScopes.push(norm(e.innerText));});
    document.querySelectorAll('time, .product-variants').forEach(e=>{if(vis(e)) dateScopes.push(e.innerText.slice(0,3500));});
  } else if (brand==='chalmiere') {
    // A sold-out variation may have visible center stock text but an empty,
    // zero-size right column. Read the full public purchase row instead.
    const buyerRows=[...document.querySelectorAll('.cartBox .multiVariation__inner .cartBox_flexBox')].filter(vis);
    const visibleWords=e=>{
      if(!vis(e)) return '';
      const words=[];
      const walker=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);
      for(let node=walker.nextNode();node;node=walker.nextNode()){
        if(vis(node.parentElement)) words.push(node.nodeValue);
      }
      return norm(words.join(' '));
    };
    const productCode=location.pathname.match(/\/brandproduct\/chalmiere\/0\/([^/]+)\//i)?.[1]||'';
    const belongs=id=>Boolean(productCode&&id&&id.toUpperCase().startsWith(productCode.toUpperCase())&&/^\d+$/.test(id.slice(productCode.length)));
    const identityRows=buyerRows.map(box=>{
      const variant=box.closest('.multiVariation__inner');
      const outerId=variant?.id||'';
      // Different sizes can share a color container. Use the row's exact variation
      // identity (not inventory); the outer ID is a fallback only for one purchase row.
      const innerIds=[...box.querySelectorAll('input[id$="hfVariationId"]')].map(e=>e.value||'');
      const single=Boolean(variant&&variant.querySelectorAll('.cartBox_flexBox').length===1);
      const inner=innerIds.length===1?innerIds[0]:'';
      const conflicting=innerIds.length>1||(innerIds.length===1&&!inner)||Boolean(single&&outerId&&inner&&outerId!==inner);
      const id=conflicting?'':(inner||(single?outerId:''));
      return {box,variant,id:belongs(id)?id:''};
    });
    identityRows.forEach(({box,variant,id})=>{
      const color=visibleWords(variant?.querySelector('.variationName'));
      const size=visibleWords(box.querySelector('._valText'));
      const label=color&&size?color+' / '+size:'';
      // Duplicate, missing or disagreeing row identities never produce stock changes.
      const valid=Boolean(label&&id&&identityRows.filter(x=>x.id===id).length===1);
      const actionNodes=[...box.querySelectorAll('.cartBox_Right a,.cartBox_Right button')].filter(vis);
      rows.push({label,id:valid?id:'',text:valid?visibleWords(box.querySelector('._stockText')):'',
                 actions:valid?actionNodes.map(e=>({...control(e),label:visibleWords(e)})):[]});
    });
    document.querySelectorAll('time').forEach(e=>{if(vis(e)) dateScopes.push(e.parentElement.innerText.slice(0,300));});
  }
  const heading=[...document.querySelectorAll(brand==='chalmiere'?'h3.productName':'h1')].find(e=>vis(e)&&text(e));
  return {rows, heading:text(heading), dates:dateScopes, body:document.body.innerText.slice(0,15000), title:document.title,
    completeRowSet:allPurchaseRows.length>0 && allPurchaseRows.length===rows.length && allPurchaseRows.every(vis)};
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

def matches_visible_launch_button(label, date):
    """Darich prelaunch actions show a disabled exact date/time rather than 'Coming Soon'."""
    if date is None:
        return False
    m=DATE.match(label)
    if not m or label[m.end():].strip() not in ("","～","〜","~"):
        return False
    year,month,day,hour,minute=m.groups()
    return (not year or int(year)==date.year) and (int(month),int(day),int(hour),int(minute))==(date.month,date.day,date.hour,date.minute)


def classify_row(row, date):
    """Conflicting or missing evidence => UNKNOWN. Text labels alone never buyable."""
    text = str(row.get("text") or "")
    actions=row.get("actions") or []
    labels=[str(a.get("label") or "").strip() for a in actions]
    reservation = any(bool(a.get("enabled")) and PIUM_ENABLED_RESERVATION.fullmatch(str(a.get("label") or "").strip()) for a in actions)
    buy = reservation or any(bool(a.get("enabled")) and BUY_LABEL.fullmatch(str(a.get("label") or "").strip()) for a in actions)
    soon = any(SOON_LABEL.fullmatch(label) for label in labels)
    if date and "お気に入り受付中" in text and any(
        a.get("enabled") is False and matches_visible_launch_button(str(a.get("label") or "").strip(),date)
        for a in actions
    ):
        soon=True
    sold = bool(SOLD_LABEL.search(text) or any(SOLD_LABEL.search(label) for label in labels))
    if soon:
        # Some templates show hidden Sold Out markup while coming soon; rendered conflicts stay unknown.
        return "PREORDER" if date and not buy and not sold else "UNKNOWN"
    if buy and not sold:
        return "PREORDER" if reservation else "BUYABLE"
    if sold and not buy:
        return "SOLD_OUT"
    return "UNKNOWN"

def classify_snapshot(snapshot, expected_labels=None, *, now=None):
    now=now or datetime.now(JST)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    now=now.astimezone(JST)
    date=launch_date(snapshot.get("dates", []),now)
    expected={}
    duplicate_expected=set()
    for label in expected_labels or []:
        key=normalized_label(label)
        if key in expected and expected[key]!=label:
            duplicate_expected.add(key)
        expected[key]=label
    observed={}
    observed_labels={}
    duplicate=set()
    for row in snapshot.get("rows",[]):
        label=str(row.get("label") or "").strip()
        key=normalized_label(label)
        if not label or not key or " / " not in key:
            continue
        if key in observed:
            duplicate.add(key)
            continue
        observed[key]=classify_row(row,date)
        observed_labels[key]=label
    for k in duplicate:
        observed[k]="UNKNOWN"
    if expected:
        result={name:("UNKNOWN" if normalized_label(name) in duplicate_expected else observed.get(normalized_label(name),"UNKNOWN"))
                for name in expected_labels}
        # Actual extra visible SKU rows are not discarded merely because catalogue metadata is stale.
        result.update({observed_labels[k]:value for k,value in observed.items() if k not in expected and value!="UNKNOWN"})
        return result
    return {r["label"]: observed.get(normalized_label(r.get("label")),"UNKNOWN")
            for r in snapshot.get("rows",[]) if r.get("label") and normalized_label(r["label"]) in observed}

@dataclass
class Observation:
    url: str
    page: str
    skus: dict
    reason: str = ""
    identities: dict = field(default_factory=dict)
    heading: str = ""
    launch_at: str = ""
    actual_rows: dict = field(default_factory=dict)
    complete_rows: bool = False
    confirmed_absences: dict = field(default_factory=dict)

def exact_route(brand,url,final):
    a,b=urlsplit(url),urlsplit(final)
    if a.scheme!='https' or b.scheme!='https' or a.hostname != HOSTS[brand] or b.hostname!=a.hostname:
        return False
    return unquote(a.path).rstrip('/')==unquote(b.path).rstrip('/') and a.query==b.query

def normalize_pium_beauty_snapshot(snapshot, url):
    """Permit a sole rendered Free row only on the exact confirmed historical route.
    Do not infer a size or colour from hidden stock or API variant metadata.
    """
    expected_title=PIUM_BEAUTY_ROUTES.get(url)
    if not expected_title or normalize(snapshot.get("heading"))!=normalize(expected_title):
        return False
    rows=snapshot.get("rows", [])
    if len(rows)!=1:
        return False
    r=rows[0]
    if (not re.fullmatch(r"\d+",str(r.get("id") or ""))
            or normalize(r.get("singleTitle")).rstrip(" /")!="free"
            or normalize(r.get("singleAlt"))!="free"):
        return False
    r["label"]=PIUM_BEAUTY_LABEL
    return True


def complete_actual_row_set(a,b):
    """An absence claim requires all raw purchase rows, exact unique identities
    and classified actual controls, not just the subset that parsed successfully."""
    actual=classify_snapshot(b,None)
    raw_ids=[str(r.get("id") or "") for r in b["rows"]]
    raw_labels=[str(r.get("label") or "") for r in b["rows"]]
    complete=bool(a.get("completeRowSet") and b.get("completeRowSet") and raw_ids
                  and a.get("heading") and a.get("heading")==b.get("heading")
                  and a.get("rows")==b.get("rows")
                  and all(raw_ids) and all(raw_labels)
                  and len(set(raw_ids))==len(raw_ids)
                  and len(set(map(normalized_label,raw_labels)))==len(raw_labels)
                  and len(actual)==len(raw_labels)
                  and all(status in ("BUYABLE","PREORDER","SOLD_OUT") for status in actual.values()))
    return ({label:vid for label,vid in zip(raw_labels,raw_ids)} if complete else {},complete)

def probe(page, brand, url, expected_labels=None):
    """Open only the exact public buyer page. Darich only opens its selector modal."""
    if excluded_test_route(brand,url):
        return Observation(url,"UNKNOWN",{},"excluded known catalog test route")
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
        visible_launch_hint=""
        if brand=="darich":
            trigger=page.locator("button.js-open-buy-buttons-variant:visible")
            trigger.first.wait_for(state="visible",timeout=12000)
            if trigger.count()!=1:
                return Observation(url,"UNKNOWN",{},"ambiguous selector trigger")
            visible_launch_hint=" ".join(trigger.inner_text(timeout=3000).split())
            trigger.click(timeout=5000)
            page.locator(".product-variants .variant-row:visible").first.wait_for(timeout=12000)
        else:
            selector={"pium":'[id^="ProductInfo-"] wl-variant-list-selector form[action="/cart/add"]:visible',
                      "bubbles":".variant-option:visible","andmary":".variant-option:visible","chalmiere":".cartBox .multiVariation__inner .cartBox_flexBox:visible"}[brand]
            page.locator(selector).first.wait_for(timeout=12000)
        # Two independently evaluated rendered snapshots must agree; never interpret transient initial text.
        page.wait_for_timeout(1800)
        a=page.evaluate(ROWS_JS,brand)
        page.wait_for_timeout(1800)
        b=page.evaluate(ROWS_JS,brand)
        if visible_launch_hint and SALE_WORDS.search(visible_launch_hint):
            for snap in (a,b):
                snap["dates"].append(visible_launch_hint)
        if not a.get("heading") or a["heading"]!=b.get("heading") or a["rows"]!=b["rows"] or launch_date(a["dates"],datetime.now(JST))!=launch_date(b["dates"],datetime.now(JST)):
            return Observation(url,"UNKNOWN",{},"unsettled or ambiguous purchase UI")
        if brand=="pium" and url in PIUM_BEAUTY_ROUTES:
            if not normalize_pium_beauty_snapshot(a,url) or not normalize_pium_beauty_snapshot(b,url):
                return Observation(url,"UNKNOWN",{},"unconfirmed pinned beauty buyer identity")
            expected_labels=[PIUM_BEAUTY_LABEL]
        skus=classify_snapshot(b,expected_labels)
        if not skus or all(s=="UNKNOWN" for s in skus.values()):
            return Observation(url,"UNKNOWN",skus,"no confirmed visible purchase control")
        by_label={normalized_label(r.get("label")):str(r.get("id") or "") for r in b["rows"] if r.get("label")}
        ids={sku:by_label.get(normalized_label(sku),"") for sku,status in skus.items() if status!="UNKNOWN"}
        date=launch_date(b.get("dates",[]),datetime.now(JST))
        rows,complete=complete_actual_row_set(a,b)
        return Observation(url,"LIVE",skus,"stable rendered purchase controls",ids,b["heading"],
                           date.isoformat() if date else "",rows,complete)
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


# This exact Bubbles public route is catalog QA data, not sale merchandise.
# Keep its old state/receipt for history; never probe or notify it again.
def excluded_test_route(brand, url):
    if brand != "bubbles":
        return False
    parsed = urlsplit(str(url or ""))
    return (parsed.scheme == "https" and parsed.hostname == HOSTS[brand]
            and unquote(parsed.path.rstrip("/")).casefold() == "/products/test_sale確認用")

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
            if brand=="andmary" and ("来店予約" in str(data.get("name") or "") or key in {"am010227","am120426"}):
                continue
            url=key if brand in {"pium","bubbles"} else f"https://{HOSTS[brand]}/products/{key}"
            skus=data.get("skus",{})
            if skus and not excluded_test_route(brand, url):
                targets[url]=skus
    return targets


def catalog_url(brand,handle):
    from urllib.parse import quote
    return f"https://{HOSTS[brand]}/products/{quote(str(handle),safe='-%_')}"

def collect_catalog_targets(brand, products):
    """The product API supplies only URL and exact variant identity, never availability."""
    from urllib.parse import quote
    targets={}
    # Public catalogue timestamps only prioritize new material; never read availability flags.
    products=sorted(products,key=lambda p:str(p.get("published_at") or p.get("created_at") or ""),reverse=True)
    for p in products:
        handle=str(p.get("handle") or "").strip()
        if not handle or "/" in handle:
            continue
        if brand=="andmary" and ("来店予約" in str(p.get("title") or "") or handle in {"am010227","am120426"}):
            continue
        labels=[]
        for v in p.get("variants",[]):
            label=(v.get("title") or v.get("option1") or "").strip()
            if label:
                labels.append(label)
        url=catalog_url(brand,handle)
        if labels and not excluded_test_route(brand,url):
            targets[url]=labels
    return targets


def pium_beauty_targets(catalog):
    """Put the 12 historical routes into the normal bounded rotation.
    Keep the genuine catalog separately for the withdrawal guard.
    """
    out={url:[PIUM_BEAUTY_LABEL] for url in PIUM_BEAUTY_ROUTES}
    out.update({u:labels for u,labels in catalog.items() if u not in out})
    return out


def append_pium_beauty_live(products, observations):
    """A route outside apparel becomes a record only from its actual buyer page."""
    existing={catalog_url("pium",p.get("handle","")) for p in products}
    result=list(products)
    for url in PIUM_BEAUTY_ROUTES:
        o=observations.get(url)
        if (url not in existing and o and o.page=="LIVE"
                and normalize(o.heading)==normalize(PIUM_BEAUTY_ROUTES[url])
                and o.skus.get(PIUM_BEAUTY_LABEL) in STATUS-{"UNKNOWN"}):
            result.append({"handle":url.rsplit("/",1)[-1], "title":o.heading,
                           "variants":[{"title":PIUM_BEAUTY_LABEL}], "_historical_rendered":True})
    return result


def pium_beauty_initial_baseline(url, previous):
    """Existing historical products are not new products or new SKUs."""
    return url in PIUM_BEAUTY_ROUTES and not previous.get(url,{}).get("skus")


def select_render_targets(brand, previous, catalog, *, max_targets=48):
    """Fair rotation over all historical + current routes, including old API-listed ghosts.
    Fresh products and prior explicit 404 streaks are prioritized but never erase the rotation.
    """
    old=state_targets(brand,previous)
    catalog={u:labels for u,labels in catalog.items() if not excluded_test_route(brand,u)}
    targets={url:list(values) for url,values in old.items()}
    for url,labels in catalog.items():
        targets[url]=list(dict.fromkeys([*targets.get(url,[]),*labels]))
    schedule=previous.get("_buyer_page_schedule",{})
    attempts=schedule.get("last_attempt",{})
    streaks=(previous.get("_buyer_rendered_delist",{}) if brand!="chalmiere" else
             previous.get("_japan_online_v1",{}).get("_buyer_rendered_delist",{})).get("records",{})
    urgent=[]
    for rec in streaks.values():
        if rec.get("streak") and not rec.get("confirmed") or rec.get("pending"):
            meta=rec.get("meta",{})
            if meta.get("url") in targets:
                urgent.append(meta["url"])
    pending_events=list(previous.get("_buyer_pending",{}).values())
    if brand=="chalmiere":
        pending_events.extend(previous.get("_japan_online_v1",{}).get("pending",{}).values())
    for e in pending_events:
        if isinstance(e,dict) and e.get("type") in ("NEW","NEW_SKU","SOLD_OUT","RESTOCK") and e.get("url") in targets:
            urgent.append(e["url"])
    urgent=list(dict.fromkeys(urgent))
    urgent.sort(key=lambda u:(attempts.get(u,0),u))
    # Active per-SKU disappearance candidates share the existing bounded urgent slice.
    for url, records in schedule.get("sku_absence",{}).get("records",{}).items():
        if url in targets and any(0 < x.get("count",0) < 3 for x in records.values()):
            urgent.append(url)
    urgent=list(dict.fromkeys(urgent))
    urgent.sort(key=lambda u:(attempts.get(u,0),u))
    # Include every known URL alias with an active withdrawal streak.
    if brand in ("pium","bubbles"):
        from shopify_delist import product_code
        codes={product_code(u,True) for u in urgent}
        urgent=list(dict.fromkeys([*urgent,*[u for u in targets if product_code(u,True) in codes]]))
    rank={u:i for i,u in enumerate(catalog)}
    fresh=sorted((u for u in catalog if u not in old),key=lambda u:(attempts.get(u,0),rank[u]))
    recent=sorted(list(catalog)[:max(80,max_targets)],key=lambda u:(attempts.get(u,0),rank[u]))
    # Recently published routes that were UNKNOWN deserve an early retry after
    # template fixes, but still share the capped priority slice with new material.
    last_verified=schedule.get("last_verified",{})
    retry_recent=[u for u in recent if attempts.get(u,0)>last_verified.get(u,0)]
    priority=list(dict.fromkeys([*fresh,*retry_recent,*recent]))
    rotation=sorted(targets,key=lambda u:(attempts.get(u,0),u))
    head=list(dict.fromkeys([*urgent[:max_targets//3],*priority[:max_targets//3]]))
    risk=[]
    if brand=="darich":
        # Scheduling only: old public state is NOT present-day stock evidence.
        # Keep at least half of remaining slots for the original fair rotation.
        # A Shopify image asset version timestamp is a recency hint only, not a
        # product release date. Missing/invalid hints fall behind valid ones.
        def historical_risk_key(url):
            code=urlsplit(url).path.rstrip("/").rsplit("/",1)[-1]
            record=previous.get(code,{})
            skus=record.get("skus",{})
            positive=any(v is True for v in skus.values())
            m=re.search(r"[?&]v=(\d{10})(?:&|$)",str(record.get("image","")))
            recency=int(m.group(1)) if m else 0
            return (attempts.get(url,0),not positive,-recency,url)
        head_set=set(head)
        candidates=[u for u in rotation if u in old and u not in head_set
                    and u not in last_verified]
        candidates.sort(key=historical_risk_key)
        risk=candidates[:max(0,(max_targets-len(head))//2)]
    order=list(dict.fromkeys([*head,*risk,*rotation]))
    selected=[]
    if brand in ("pium","bubbles"):
        # Keep aliases together, otherwise a fixed batch boundary can prevent ever
        # obtaining consecutive explicit 404 evidence for every route of a style.
        from shopify_delist import product_code
        groups={}
        for url in targets:
            groups.setdefault(product_code(url,True),[]).append(url)
        for url in order:
            whole=[u for u in groups[product_code(url,True)] if u not in selected]
            if len(whole)>max_targets:
                whole=whole[:max_targets]  # a huge alias set remains conservatively unconfirmed
            if len(whole)<=max_targets-len(selected):
                selected.extend(whole)
            if len(selected)>=max_targets:
                break
    else:
        selected=order[:max_targets]
    return [(url,targets[url]) for url in selected]


def monitor_render_round(brand, previous, catalog, *, max_targets=48, budget_seconds=600, probe_page=None):
    """Probe a bounded serial slice in an ordinary browser; repeated runs cover all routes.
    Return observations and scheduling metadata. Never write state or email from here.
    """
    targets=select_render_targets(brand,previous,catalog,max_targets=max_targets)
    schedule=previous.get("_buyer_page_schedule",{})
    round_no=int(schedule.get("round",0))+1
    attempts=dict(schedule.get("last_attempt",{}))
    verified_at=dict(schedule.get("last_verified",{}))
    observations={}
    start=time.monotonic()
    def run(reader):
        for i,(url,labels) in enumerate(targets):
            if time.monotonic()-start>=budget_seconds:
                break
            if i:
                time.sleep(1.5)
            o=reader(url,labels)
            observations[url]=o
            attempts[url]=round_no
            if o.page=="UNKNOWN":
                import logging
                logging.getLogger("shopify-buyer-page").warning("真实页面未知（保留原库存） %s: %s",url,o.reason)
            elif o.page=="LIVE":
                partial=[sku for sku,status in o.skus.items() if status=="UNKNOWN"]
                if partial:
                    import logging
                    logging.getLogger("shopify-buyer-page").warning("规格未知（保留原库存） %s: %s",url,", ".join(partial))
            if o.page=="DELISTED" or (o.page=="LIVE" and o.skus and all(s!="UNKNOWN" for s in o.skus.values())):
                verified_at[url]=round_no
            if "stop brand run" in o.reason:
                break
    if probe_page is not None:
        run(probe_page)
    elif targets:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            context=browser.new_context(locale="ja-JP",timezone_id="Asia/Tokyo")
            page=context.new_page()
            try:
                run(lambda url, labels:probe(page,brand,url,None if brand=="chalmiere" else (labels or None)))
            finally:
                context.close()
                browser.close()
    # A missing row is not a visible SOLD_OUT button. Count it independently
    # only from complete actual row sets, in consecutive distinct formal runs.
    from sku_absence_guard import advance_variant_absence, formal_workflow_run
    from shopify_delist import product_code
    historical=state_targets(brand,previous)
    targets_all=set(historical)|set(catalog)
    targets_all={u for u in targets_all if not excluded_test_route(brand,u)}
    def code_of(u):
        if brand=="chalmiere":
            return u.rstrip("/").rsplit("/",1)[-1].upper()
        return product_code(u,brand in ("pium","bubbles"))
    grouped={}
    for u in targets_all:
        grouped.setdefault(code_of(u),[]).append(u)
    aliases={u:grouped[code_of(u)] for u in targets_all}
    samples={}
    for u,o in observations.items():
        # The catalogue corroborates current variant identity only, never stock.
        # A missing or stale catalogue row list is insufficient for Shopify's
        # full-set proof. Chalmiere has no catalogue labels, so uses its full
        # stable visible row set and a genuine exact product in the catalogue.
        names=catalog.get(u,[])
        complete=(u in catalog and o.page=="LIVE" and o.complete_rows and
                  (brand=="chalmiere" or bool(names) and
                   len(names)==len(o.actual_rows) and
                   {normalized_label(x) for x in names}=={normalized_label(x) for x in o.actual_rows}))
        # Map existing exact historical label spelling, if normalization is unique.
        pres={}
        for label,vid in o.actual_rows.items():
            matching=[old for old in historical.get(u,[]) if normalized_label(old)==normalized_label(label)]
            if len(matching)>1:
                complete=False
            pres[matching[0] if len(matching)==1 else label]=vid
        samples[u]={"healthy":bool(complete),"present":pres}
    sku_absence, absences=advance_variant_absence(schedule.get("sku_absence",{}),samples,aliases,historical,formal_workflow_run())
    for url,rows in absences.items():
        if url in observations:
            observations[url].confirmed_absences=rows
    total_urls=targets_all
    coverage={"total_known_routes":len(total_urls),"attempted":len(observations),
              "live":sum(o.page=="LIVE" for o in observations.values()),
              "delisted":sum(o.page=="DELISTED" for o in observations.values()),
              "unknown_pages":sum(o.page=="UNKNOWN" for o in observations.values()),
              "confirmed_skus":sum(s!="UNKNOWN" for o in observations.values() for s in o.skus.values()),
              "unknown_skus":sum(s=="UNKNOWN" for o in observations.values() for s in o.skus.values()),
              "never_fully_verified":len(total_urls-set(verified_at))}
    # Keep only this round's actual public evidence, not an ever-growing log.
    # This lets operators distinguish PREORDER from BUYABLE and inspect UNKNOWN without guessing from booleans.
    evidence={u:{"page":o.page,"skus":o.skus,"launch_at":o.launch_at,"reason":o.reason,
                 "actual_rows":o.actual_rows,"complete_rows":o.complete_rows,
                 "confirmed_absences":o.confirmed_absences}
              for u,o in observations.items()}
    return observations,{"round":round_no,"last_attempt":attempts,"last_verified":verified_at,
                         "coverage":coverage,"latest_evidence":evidence,"sku_absence":sku_absence}


def append_live_history(brand, products, previous, observations):
    """Append only positively verified historical buyer routes missing from the current catalog.
    Synthetic records contribute no new price or image; they use existing metadata.
    """
    handles={catalog_url(brand,p.get("handle","")) for p in products if p.get("handle")}
    out=[p for p in products if not excluded_test_route(brand,catalog_url(brand,p.get("handle","")))]
    for url,labels in state_targets(brand,previous).items():
        if url in handles or url not in observations or observations[url].page!="LIVE":
            continue
        handle=urlsplit(url).path.rstrip("/").rsplit("/",1)[-1]
        key=url if brand in ("pium","bubbles") else handle
        old=previous.get(key,{})
        out.append({"handle":handle,"title":old.get("name",handle),
                    "variants":[{"title":label} for label in labels],"_historical_rendered":True})
    return out


def notification_key(event):
    kind=event["type"]
    group=("stock" if kind in ("SOLD_OUT","RESTOCK") else "price" if kind in ("SALE","PRICE_UP") else kind)
    return json.dumps([event["url"], "" if kind=="NEW" else event.get("sku",""),group],ensure_ascii=False,separators=(",",":"))


def deliver_verified_pending(previous, final, events, observations, notify, *, brand, logger, price_matches=None):
    """Persistent at-least-once queue. Stock and SKU notifications retry only after current
    official buyer evidence; successful QQ delivery is required before removing an event."""
    pending=dict(previous.get("_buyer_pending",{}))
    for event in events:
        if not excluded_test_route(brand,event.get("url")):
            pending[notification_key(event)]=event
    ready=[]
    pending_new={e.get("url") for e in pending.values() if e.get("type")=="NEW"}
    pending_sku={(e.get("url"),e.get("sku")) for e in pending.values() if e.get("type")=="NEW_SKU"}
    from shopify_delist import product_code
    confirmed=confirmed_rendered_delists(final)
    for key,e in list(pending.items()):
        kind=e.get("type")
        url=e.get("url","")
        if excluded_test_route(brand,url):
            continue  # historical test pending remains unchanged, never delivered
        # Do not allow an unsent same-product NEW/NEW_SKU to be overtaken.
        if kind!="NEW" and url in pending_new:
            continue
        if kind in ("SOLD_OUT","RESTOCK") and (url,e.get("sku")) in pending_sku:
            continue
        if kind in ("NEW","NEW_SKU","SOLD_OUT","RESTOCK"):
            if product_code(url,brand in ("pium","bubbles")) in confirmed:
                del pending[key]
                continue
            o=observations.get(url)
            if o is None or o.page!="LIVE":
                continue
            sku=e.get("sku")
            status=o.skus.get(sku,"UNKNOWN")
            if kind=="SOLD_OUT" and sku in o.confirmed_absences:
                status="SOLD_OUT"
            if kind=="NEW":
                if status=="UNKNOWN":
                    sku=next((s for s,v in o.skus.items() if v!="UNKNOWN"),None)
                    if not sku:
                        continue
                    e={**e,"sku":sku}
            elif status=="UNKNOWN":
                continue
            if kind=="SOLD_OUT" and status!="SOLD_OUT" or kind=="RESTOCK" and status not in ("BUYABLE","PREORDER"):
                # Fresh, positively confirmed opposite state invalidates an unsent old change.
                del pending[key]
                continue
            if kind=="NEW_SKU":
                e={**e,"status":status}
        elif kind in ("SALE","PRICE_UP"):
            current=price_matches(e) if price_matches else None
            if current is False:
                del pending[key]
                continue
            if current is not True:
                continue
        else:
            continue
        ready.append(e)
    delivered=set()
    if ready:
        try:
            delivered=set(notify(ready) or [])
        except Exception:
            logger.exception("通知发送异常；保持待发送队列")
    for key in delivered:
        pending.pop(key,None)
    final["_buyer_pending"]=pending
    logger.info("当前真实库存待发送队列：%d，已确认发送：%d",len(pending),len(delivered))


def notify_new_skus(brand, events, send_email):
    """Distinct SKU-upgrade subject prevents existing-product variants from becoming duplicate listings."""
    from html import escape
    safe=lambda value:escape(str(value or ""),quote=True)
    rows=[]
    for e in events:
        code=e.get("code",e.get("number",""))
        status={"BUYABLE":"可购","PREORDER":"预售未开放（预约库存按规则有货）","SOLD_OUT":"明确售罄"}.get(e.get("status"),"未核实")
        rows.append("<tr><td>"+safe(code)+"</td><td>"+safe(e["product_name"])+"</td><td>"+safe(e["sku"])+"</td><td>"+safe(status)+'</td><td><a href="'+safe(e["url"])+'">官网</a></td></tr>')
    return send_email(f"🆕 [{brand}] {len(events)} 个 SKU 上新",
                      "<h2>已存在商品新增真实规格</h2><p>仅增加原商品缺少的规格，先核货号与官网实际购买页。</p><table>"+"".join(rows)+"</table>")


def confirmed_skus(observation, *, buyable):
    if observation is None or observation.page!="LIVE":
        return {}
    direct={sku:(buyable if status in ("BUYABLE","PREORDER") else not buyable)
            for sku,status in observation.skus.items() if status in ("BUYABLE","PREORDER","SOLD_OUT")}
    direct.update({sku:not buyable for sku in observation.confirmed_absences if sku not in direct})
    return direct


def confirmed_rendered_delists(state):
    from delist_guard import confirmed_keys
    return confirmed_keys({"_delist":state.get("_buyer_rendered_delist",{})})


def reconcile_rendered_delists(previous, final, observations, *, brand, catalog_complete, logger, send_email, catalog_targets=None):
    """Whole-style withdrawal evidence ONLY from rendered exact routes, including API ghosts.
    Maintain separate streaks from pre-render API-era tombstones.
    """
    from delist_guard import reconcile
    from shopify_delist import product_code
    if brand=="chalmiere":
        old=state_targets("chalmiere",{"_japan_online_v1":previous})
        names={v.get("url"):v.get("name",code) for code,v in previous.get("products",{}).items()}
        code_of=lambda url: re.search(r"/brandproduct/chalmiere/0/([^/]+)/",urlsplit(url).path,re.I).group(1).upper()
    else:
        old=state_targets(brand,previous)
        names={}
        for key,data in previous.items():
            if not key.startswith("_") and isinstance(data,dict):
                url=key if brand in ("pium","bubbles") else f"https://{HOSTS[brand]}/products/{key}"
                names[url]=data.get("name",key)
        code_of=lambda url:product_code(url,brand in ("pium","bubbles"))
    groups={}
    for url,skus in old.items():
        try:
            code=code_of(url)
        except Exception:
            continue
        groups.setdefault(code,[]).append((url,skus))
    # Include exact currently observed live aliases, even if not yet present in history.
    live=set()
    for url,o in observations.items():
        if o.page=="LIVE" and not excluded_test_route(brand,url):
            try: live.add(code_of(url))
            except Exception: pass
    candidates={}
    for code,rows in groups.items():
        # Darich's exact numeric buyer route is the stable product code. Three
        # explicit official 404s can confirm that route even while its catalog
        # endpoint is rate-limited; never infer from a missing catalog row.
        if not catalog_complete and not (brand=="darich" and re.fullmatch(r"\d{9,10}",code)):
            continue
        if code in live:
            continue
        urls=[u for u,_ in rows]
        # A current catalog alias may point to the same style. A single missing alias proves nothing.
        for url in (catalog_targets or {}):
            try:
                if code_of(url)==code and url not in urls:
                    urls.append(url)
            except Exception:
                pass
        if not all(u in observations and observations[u].page=="DELISTED" for u in urls):
            continue
        candidates[code]={"code":code,"name":names.get(urls[0],code),"url":urls[0],
                          "skus":list(dict.fromkeys(s for _,skus in rows for s in skus))}
    prior={"_delist":previous.get("_buyer_rendered_delist",{})}
    dest={}
    reconcile(prior,dest,live_keys=live,candidates=candidates,probe=lambda _: "DELISTED",
              send_email=send_email,brand=brand,logger=logger,max_probes=len(candidates))
    final["_buyer_rendered_delist"]=dest["_delist"]


def cli(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brand",choices=HOSTS)
    parser.add_argument("url",nargs="*")
    parser.add_argument("--state-file",help="Read historical snapshot for exact expected labels; never write it")
    parser.add_argument("--offset",type=int,default=0,help="Historical target starting index")
    parser.add_argument("--limit",type=int,default=20,help="Maximum historical targets this run")
    parser.add_argument("--expected",action="append",default=[],help="Exact color / size labels for single URL")
    parser.add_argument("--executable-path",default=None)
    args=parser.parse_args(argv)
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
