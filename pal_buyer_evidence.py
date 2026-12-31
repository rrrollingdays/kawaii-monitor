"""PAL buyer-facing rendered stock evidence. DRAFT: verify selectors against live buyer pages before deploying. No stock APIs, initial labels or challenge bypass."""
import re
from urllib.parse import urlsplit
ROW_SELECTOR = 'dl.cart_inbox, dl#skuEvent'
UNAVAILABLE = 'この商品は売り切れなどの理由により表示しておりません。'
STORE = ('店舗お取寄せ', '店舗お取り寄せ', '店舗取寄せ')
OUT = ('在庫なし', '売り切れ', '完売', 'SOLDOUT', 'SOLD OUT', '残り0点')
UPCOMING = ('販売前','販売開始前','販売予定','COMINGSOON','COMING SOON','予約受付前','予約開始前')
BUY = ('カートに入れる','カートへ入れる','予約する','予約購入する','予約注文する','予約カートに入れる')
CHALLENGE = ("Let's confirm you are human",'Complete the security check','Verify you are human','Access Denied')
class ScanBlocked(RuntimeError):
    pass
def same_item(requested, final):
    a,b=urlsplit(requested),urlsplit(final)
    return (a.scheme == b.scheme == 'https' and a.hostname == b.hostname == 'www.palcloset.jp'
            and a.path.startswith('/display/item/') and a.path.rstrip('/') == b.path.rstrip('/'))
def clean(text):
    return re.sub(r'\s+', '', text or '').upper()
def classify(row):
    hint = clean(row.get('hint'))
    actions = row.get('actions') or []
    enabled_buy = any(a.get('enabled') and clean(a.get('text')) in tuple(map(clean,BUY)) for a in actions)
    if any(clean(t) in hint for t in STORE):
        return 'OUT'
    scheduled = any(clean(t) in hint for t in UPCOMING) and bool(row.get('opens_at'))
    restock_notice = any(clean(a.get('text')) == clean('入荷通知') for a in actions)
    if restock_notice and enabled_buy:
        return 'UNKNOWN'
    # The live AX snapshot showed sold-out rows expose only 入荷通知, not the cart.
    # A stock label alone, with no final purchase/notification control, is not enough.
    if scheduled and not enabled_buy:
        return 'UPCOMING'
    if restock_notice and not enabled_buy:
        return 'OUT'
    if enabled_buy:
        return 'OK'
    return 'UNKNOWN'
def validated_rows(snapshot, gid, requested):
    if not same_item(requested, snapshot.get('url','')) or not snapshot.get('stable'):
        return {},0,'UNKNOWN'
    body = snapshot.get('body','')
    if any(t.lower() in body.lower() for t in CHALLENGE):
        raise ScanBlocked('official buyer page blocked')
    catalog_rows = snapshot.get('rows', [])
    if UNAVAILABLE in body and not catalog_rows:
        return {},0,'DELISTED'
    result = {}
    for row in catalog_rows:
        if row.get('gid') != gid or not row.get('sid') or not row.get('color') or not row.get('size'):
            return {},0,'UNKNOWN'
        state=classify(row)
        if state=='UNKNOWN':
            return {},0,'UNKNOWN'
        record={'variant':row['color'],'size':row['size'],'state':state,
                'stock_hint':row.get('hint',''),'price':row.get('price',0),
                'shipping':row.get('shipping',''),'opens_at_jst':row.get('opens_at','')}
        sid=row['sid']
        if sid in result and result[sid]!=record:
            return {},0,'UNKNOWN'
        result[sid]=record
    if not result:
        return {},0,'UNKNOWN'
    return result,next((r['price'] for r in result.values() if r['price']),0),'LIVE'
def merge_history(old, current):
    return {**{sid:dict(s,missing=True) for sid,s in old.items() if sid not in current},
            **{sid:dict(s) for sid,s in current.items()}}
def reset_round(state, save):
    save({**state, '_unavailable_count':{}})
_browser = _manager = _page = None
_blocked = False
def browser_page():
    global _browser,_manager,_page
    if _blocked:
        raise ScanBlocked('scan already blocked')
    if _page is None:
        from playwright.sync_api import sync_playwright
        _manager=sync_playwright().start()
        _browser=_manager.chromium.launch()
        _page=_browser.new_page(locale='ja-JP')
    return _page
def close_browser():
    global _browser,_manager,_page
    if _browser: _browser.close()
    if _manager: _manager.stop()
    _browser=_manager=_page=None

SNAPSHOT_JS = "() => {\n  const visible = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';\n  const text = el => el && visible(el) ? (el.innerText || '').trim() : '';\n  const rows = [];\n  let color = '';\n  for (const el of document.querySelectorAll('.cart_pic__desc__color, dl.cart_inbox, dl#skuEvent')) {\n    if (!visible(el)) continue;\n    if (el.matches('.cart_pic__desc__color')) { color = text(el).replace(/^カラー[：:]\\s*/, '').trim(); continue; }\n    const sid = el.querySelector('input[name=\"shopSkuCd\"]')?.value;\n    if (!sid) continue;\n    const gid = el.querySelector('input[name=\"parteGoodsId\"]')?.value || '';\n    const dt = text(el.querySelector('dt'));\n    const i = dt.indexOf('/');\n    const actions = [...el.querySelectorAll('button,a,input[type=\"submit\"],[role=\"button\"]')].filter(visible).map(a=>({text:text(a) || a.value || a.getAttribute('aria-label') || '', enabled:!a.disabled && !a.closest('[inert],[aria-disabled=\"true\"],[disabled]') && !/disabled/i.test(a.className || '') && getComputedStyle(a).pointerEvents !== 'none'}));\n    const price = Number(el.querySelector('input[name=\"parteGoodsSalePrice\"]')?.value || 0);\n    rows.push({sid,gid,color,size:i<0?'':dt.slice(0,i).trim(),hint:i<0?'':dt.slice(i+1).trim(),actions,price,shipping:text(el.querySelector('.deliveryplan')),opens_at:text(el.querySelector('.sales_before'))});\n  }\n  return {url:location.href,body:document.body?.innerText||'',rows};\n}"

def read_buyer_page(requested, gid):
    global _blocked
    try:
        page=browser_page()
    except Exception as e:
        raise ScanBlocked('ordinary browser unavailable') from e
    try:
        response=page.goto(requested,wait_until='load',timeout=30000)
        if response and response.status in (401,403,429,503):
            _blocked=True
            raise ScanBlocked('official buyer site access unavailable')
        previous=None
        for _ in range(4):
            page.wait_for_timeout(1500)
            snapshot=page.evaluate(SNAPSHOT_JS)
            if any(t.lower() in snapshot['body'].lower() for t in CHALLENGE):
                _blocked=True
                raise ScanBlocked('official buyer page verification required')
            comparable=(snapshot['url'],snapshot['rows'])
            if comparable==previous and (snapshot['rows'] or UNAVAILABLE in snapshot['body']):
                snapshot['stable']=True
                return validated_rows(snapshot,gid,requested)
            previous=comparable
        return {},0,'UNKNOWN'
    except ScanBlocked:
        raise
    except Exception:
        return {},0,'UNKNOWN'
