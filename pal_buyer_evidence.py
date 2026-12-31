"""PAL real public buyer-page purchase controls. No stock API, initial in-stock text fallback, browser automation or CAPTCHA bypass."""
import re
import os
import uuid
import unicodedata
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
VARIANT_ABSENCE_KEY = '_variant_absence'
def clear_variant_absence(state):
    return {**state, VARIANT_ABSENCE_KEY:{}} if VARIANT_ABSENCE_KEY in state else dict(state)
def reset_round(state, save):
    save({**clear_variant_absence(state), '_unavailable_count':{}})

def scan_round_id():
    # Workflow RUN_NUMBER increases by one per workflow run, unlike global RUN_ID.
    # A retry has the same number and ID. A failed/cancelled run may never save
    # state; the next successful run can still detect that skipped round.
    identifier=os.environ.get('GITHUB_RUN_ID')
    number=os.environ.get('GITHUB_RUN_NUMBER','')
    if identifier:
        return f"github:{number}:{identifier}" if number.isdigit() and identifier.isdigit() else None
    return uuid.uuid4().hex

def next_absence_runs(runs, current):
    if not current:return []
    if current in runs:return list(runs)
    def run_number(value):
        m=re.fullmatch(r'github:(\d+):\d+',value)
        return int(m.group(1)) if m else None
    number=run_number(current)
    prior_numbers=[run_number(r) for r in runs]
    if runs and number is not None:
        if any(n is None for n in prior_numbers):return [current]
        if any(b!=a+1 for a,b in zip(prior_numbers,prior_numbers[1:])):return [current]
        if number<=prior_numbers[-1]:return list(runs)
        if number!=prior_numbers[-1]+1:return [current]
    if number is None and any(n is not None for n in prior_numbers):return [current]
    return list(runs)+[current]

def option_identity(row):
    def norm(value):
        return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).casefold()
    color, size = norm(row.get('variant')), norm(row.get('size'))
    return (color, size) if color and size else None

def ambiguous_variant_identity(old, current):
    # A known SID must not silently change meaning. A new SID with the same
    # color/size as an absent historical row may be a replacement, not a sellout.
    old_labels = {option_identity(row) for sid,row in old.items() if sid not in current}
    old_labels.discard(None)
    def format_kind(size):
        if re.match(r'^\d+(?:\.\d+)?(?:cm)?$',size):return 'numeric'
        if re.match(r'^(?:xs|s|m|l|xl|xxl|f|free|onesize)$',size):return 'letter'
        return 'other'
    # Same-color numeric-vs-letter size may be a naming convention change.
    for color,size in old_labels:
        if any((label:=option_identity(row)) and label[0]==color and
               {format_kind(size),format_kind(label[1])}=={'numeric','letter'}
               for row in current.values()):
            return True
    for sid,row in current.items():
        identity=option_identity(row)
        if sid in old:
            prior=option_identity(old[sid])
            if prior and identity and prior != identity:return True
        elif identity and identity in old_labels:
            return True
    return False

def reconcile_variant_absence(old, current, prior_counts, round_id, *,
                              catalog_verified, whole_delisted=False):
    """Only verified live option tables can establish absent historical variants.
    Returns (historical rows, next per-SID counts, newly confirmed OUT rows).
    Caller replaces counts each completed run, so unknown/unobserved rounds reset.
    """
    merged=merge_history(old,current)
    counts={}
    events={}
    if not round_id or not catalog_verified or not getattr(current,'absence_complete',False):
        return merged,counts,events
    if not current or ambiguous_variant_identity(old,current) or any(
            row.get('state') not in ('OK','OUT','UPCOMING') for row in current.values()):
        return merged,counts,events
    for sid,row in old.items():
        if sid in current or not option_identity(row):continue
        if whole_delisted:
            # A previously confirmed whole-product delist already notified this SID.
            merged[sid]=dict(row,missing=True,state='OUT',evidence='PRIOR_WHOLE_DELIST')
            continue
        if row.get('state') not in ('OK','UPCOMING'):continue
        prior=prior_counts.get(sid,{})
        runs=prior.get('runs',[]) if isinstance(prior,dict) else []
        if not isinstance(runs,list) or len(runs)>2 or any(not isinstance(r,str) or not r for r in runs) or len(set(runs))!=len(runs):
            runs=[]
        runs=next_absence_runs(runs,round_id)
        streak=len(runs)
        counts[sid]={'streak':streak,'last_run':round_id,'runs':runs}
        if streak==3:
            merged[sid]=dict(row,missing=True,state='OUT',evidence='THREE_COMPLETE_OPTION_ABSENCES',absence_runs=runs)
            events[sid]=merged[sid]
            counts.pop(sid,None)
    return merged,counts,events

def variant_absence_note(events, *, html_format=True):
    """Keep the usual mail table/subject intact; append evidence separately."""
    lines=[]
    for e in events:
        if e.get('stock_hint')!='THREE_COMPLETE_OPTION_ABSENCES':continue
        sid=e.get('source_sku_id') or e.get('sku_id')
        if not sid:continue
        runs=', '.join(str(r) for r in e.get('absence_runs',[]))
        lines.append(f"{e.get('number','')} / {e.get('sku','')} / 官网SKU {sid} / 3次完整实购页规格缺失（非接口库存） / 核验轮次 {runs}")
    if not lines:return ''
    if not html_format:return '\n### 历史规格已连续三轮不存在（待核对预约库存）\n'+'\n'.join('- '+line for line in lines)+'\n'
    from html import escape
    return '<p>历史规格已连续三轮不存在（待核对预约库存，国内现货不动）：</p><ul>'+''.join('<li>'+escape(line)+'</li>' for line in lines)+'</ul>'

import urllib.request, urllib.error, html
from html.parser import HTMLParser
VOID=set("area base br col embed hr img input link meta param source track wbr".split())
class RowParser(HTMLParser):
 def __init__(self): super().__init__(convert_charrefs=True);self.stack=[];self.inputs={};self.favorites=[];self.actions=[];self.mail=[];self.hint=[];self.future=[];self.shipping=[];self.dt_depth=0
 def handle_starttag(self,tag,attrs):
  a=dict(attrs);classes=set((a.get('class') or '').split()); style=re.sub(r'\s+','',(a.get('style') or '').lower())
  hidden=(self.stack[-1][1] if self.stack else False) or 'hidden' in a or a.get('aria-hidden')=='true' or 'display:none' in style or 'visibility:hidden' in style or 'opacity:0' in style
  disabled=(self.stack[-1][2] if self.stack else False) or 'disabled' in a or a.get('aria-disabled')=='true' or 'inert' in a or any('disabled' in c.lower() for c in classes) or 'pointer-events:none' in style
  future=(self.stack[-1][3] if self.stack else False) or 'sales_before' in classes
  dt=(self.stack[-1][4] if self.stack else False) or tag=='dt'
  if tag=='input' and a.get('name') and a.get('value'): self.inputs.setdefault(a['name'],[]).append(a['value'])
  if not hidden:
   if 'evt-add-favorite' in classes: self.favorites.append(a)
   if tag=='a' and ('evt-add-cart' in classes or 'evt-add-reserve' in classes): self.actions.append([a,disabled,[]])
   if 'mail_Push' in classes: self.mail.append([a,disabled])
  if tag not in VOID:self.stack.append((tag,hidden,disabled,future,dt,('deliveryplan' in classes) or (self.stack[-1][5] if self.stack else False)))
 def handle_endtag(self,tag):
  for i in range(len(self.stack)-1,-1,-1):
   if self.stack[i][0]==tag:
    del self.stack[i:];break
 def handle_data(self,d):
  if not self.stack or self.stack[-1][1]:return
  if self.stack[-1][3]:self.future.append(d)
  if self.stack[-1][4]:self.hint.append(d)
  if self.stack[-1][5]:self.shipping.append(d)
  if self.actions and any(t[0]=='a' for t in self.stack):self.actions[-1][2].append(d)
 def handle_startendtag(self,tag,attrs): self.handle_starttag(tag,attrs); self.handle_endtag(tag)
def visible_text(t):return re.sub(r'\s+',' ',t).strip()
class BuyerRows(dict):
    absence_complete=False

class PurchaseTableWitness(HTMLParser):
    """Evidence for the exact main buyer options table (not the hidden commonCartBox template)."""
    def __init__(self):
        super().__init__(); self.stack=[]; self.tables=0; self.table_closes=0; self.body_closes=0; self.total_real=0; self.rows=[]; self.wrappers=[]; self.valid=True
    def handle_starttag(self,t,attrs):
        d=dict(attrs); cl=d.get('class','').split(); ident=d.get('id','')
        main=any(e['table'] for e in self.stack)
        real=(t=='dl' and 'cart_inbox' in cl)
        table=(t=='div' and ident=='details_right' and any(e['tag']=='article' and e['id']=='item' for e in self.stack))
        if table:self.tables+=1
        wrap=main and t=='div' and 'cbk_sku_wrapper' in cl and ident!='cbk_sku_wrapper_base'
        current_wrap=next((e['wrap'] for e in reversed(self.stack) if e['wrap'] is not None),None)
        if (table or wrap) and ('hidden' in d or d.get('aria-hidden')=='true' or
                                re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',d.get('style',''),re.I)):
            self.valid=False
        if wrap:
            current_wrap={'rows':0,'color':[],'closed':False};self.wrappers.append(current_wrap)
        row=None
        if real:
            self.total_real+=1
            if not main or current_wrap is None:self.valid=False
            else:
                current_wrap['rows']+=1;row={'sid':[],'wrap':current_wrap,'closed':False};self.rows.append(row)
        if t=='input' and d.get('name')=='shopSkuCd':
            current_row=next((e['row'] for e in reversed(self.stack) if e['row'] is not None),None)
            if current_row is not None:current_row['sid'].append(d.get('value',''))
        color=bool(current_wrap is not None and 'cart_pic__desc__color' in cl)
        if t not in VOID:self.stack.append({'tag':t,'id':ident,'table':table,'wrap':current_wrap if wrap else None,'row':row,'color':color})
    def handle_endtag(self,t):
        if t=='body':self.body_closes+=1
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i]['tag']==t:
                e=self.stack[i]; self.stack=self.stack[:i]
                if e['table']:self.table_closes+=1
                for key in ('wrap','row'):
                    if e[key] is not None:e[key]['closed']=True
                break
    def handle_data(self,d):
        if any(e['color'] for e in self.stack):
            wrap=next((e['wrap'] for e in reversed(self.stack) if e['wrap'] is not None),None)
            if wrap is not None:wrap['color'].append(d)
    def handle_startendtag(self,t,attrs):
        self.handle_starttag(t,attrs)
        if t not in VOID:self.handle_endtag(t)
    def complete(self,rows):
        if not(self.valid and self.tables==self.table_closes==self.body_closes==1 and self.total_real==len(self.rows)==len(rows) and self.rows):return False
        if any(not w['closed'] or not w['rows'] or not w['color'] for w in self.wrappers):return False
        sids=[]
        for row in self.rows:
            if not row['closed'] or len(row['sid'])!=1:return False
            sid=row['sid'][0]; sids.append(sid)
            color=visible_text(''.join(row['wrap']['color']))
            if not re.match(r'^カラー\s*[:：]',color):return False
            label=re.sub(r'^カラー\s*[:：]\s*','',color)
            if sid not in rows or option_identity({'variant':label,'size':rows[sid]['size']})!=option_identity(rows[sid]):return False
        return len(sids)==len(set(sids)) and set(sids)==set(rows)

def parse_public_purchase_controls(s,gid,brand):
 rows=BuyerRows()
 # Only real main purchase rows; the explicitly blank skuEvent is a separate template.
 s=re.sub(r'<!--.*?-->', '', s, flags=re.S)
 for raw in re.findall(r'<dl\b[^>]*cart_inbox[^>]*>.*?</dl>',s,re.S):
  p=RowParser();p.feed(raw)
  sid=(p.inputs.get('shopSkuCd') or [''])[0]
  ident=(p.inputs.get('parteGoodsId') or [''])[0]
  if not sid:return None,'MISSING_REAL_ROW_ID'
  if gid!=ident:return None,'GID_MISMATCH'
  fav=[x for x in p.favorites if x.get('data-sku-cd')==sid]
  if len(fav)!=1:return None,'FAVORITE_ID_UNKNOWN'
  color=fav[0].get('data-item_variant',''); label=fav[0].get('data-item_brand','')
  expected={'olivedesolive':('OLIVE des OLIVE',),'niceclaup':('one after another NICE CLAUP',),'bellecharme':('Belle Charme',)}
  if label not in expected[brand] or not color:return None,'BRAND_COLOR_MISMATCH:'+label
  hint=visible_text(' '.join(p.hint));size=hint.split('/')[0].strip() if '/' in hint else ''
  if not size:return None,'MISSING_SIZE'
  btn=[a for a,d,_ in p.actions if not d and a.get('data-sku-cd')==sid and a.get('data-item_variant')==color and a.get('data-item_brand')==label]
  mail=[a for a,d in p.mail if not d and a.get('data-shop-sku-cd')==sid and a.get('data-color-nm')==color and a.get('data-size-name')==size]
  compact=re.sub(r'\s+','',hint)
  upcoming=any(a.get('data-request-tp-arrival')=='2' for a in mail) and bool(visible_text(' '.join(p.future))) and any(x in compact for x in ('予約受付前','販売前','販売予定','販売開始前'))
  out=any(a.get('data-request-tp-restock')=='1' for a in mail)
  actually_buy=any('evt-add-cart' in a.get('class','').split() or 'evt-add-reserve' in a.get('class','').split() for a in btn)
  if any(x in compact for x in ('店舗お取寄せ','店舗お取り寄せ','店舗取寄せ')):state,reason='OUT','STORE_TRANSFER'
  elif sum((upcoming,out,actually_buy))!=1:state,reason='UNKNOWN','AMBIGUOUS_CONTROLS'
  elif upcoming:state,reason='UPCOMING','ARRIVAL_CONTROL+SALES_BEFORE'
  elif out:state,reason='OUT','RESTOCK_CONTROL'
  else:state,reason='OK','RESERVATION_CONTROL' if any('evt-add-reserve' in a.get('class','') for a in btn) else 'CART_CONTROL'
  price=(p.inputs.get('parteGoodsSalePrice') or ['0'])[0]
  value={'variant':color,'size':size,'state':state,'stock_hint':hint.split('/',1)[-1].strip(),'price':int(price) if price.isdigit() else 0,'shipping':visible_text(' '.join(p.shipping)),'opens_at_jst':visible_text(' '.join(p.future)),'evidence':reason}
  if sid in rows:return None,'DUPLICATE_REAL_ROW'
  rows[sid]=value
 # Even absent evidence must never be credited to an incomplete real row.
 if len(re.findall(r'<dl\b[^>]*cart_inbox[^>]*>',s,re.S)) != len(rows):return None,'INCOMPLETE_REAL_ROWS'
 witness=PurchaseTableWitness()
 try:
  witness.feed(s);witness.close();rows.absence_complete=witness.complete(rows)
 except Exception:rows.absence_complete=False
 return (rows,'LIVE') if rows else (None,'NO_REAL_ROWS')

def challenge(s):
    low = s.lower()
    return any(t.lower() in low for t in CHALLENGE) or "awswaf-captcha" in low or "captcha.amazon.com" in low
def visible_unavailable(s):
    body=re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>|<!--.*?-->', '', s, flags=re.I|re.S)
    visible=html.unescape(re.sub(r'<[^>]+>','',body))
    return UNAVAILABLE in re.sub(r'\s+','',visible)
def fetch_public_html(url, timeout=25):
    """Ordinary GET of a public official buyer page. Blocking is fatal to this scan."""
    try:
        response=urllib.request.urlopen(url,timeout=timeout)
    except urllib.error.HTTPError as ex:
        if ex.code in (401,403,429,503): raise ScanBlocked('official site access unavailable') from ex
        if ex.code not in (404,410): raise
        response=ex
    with response:
        final=response.geturl()
        a,b=urlsplit(url),urlsplit(final)
        if a.scheme!=b.scheme or b.scheme!='https' or a.hostname!=b.hostname or b.hostname!='www.palcloset.jp' or a.path.rstrip('/')!=b.path.rstrip('/'):
            raise ValueError('official buyer page redirected')
        s=response.read().decode('utf-8','replace')
        if challenge(s):raise ScanBlocked('official site verification required')
        if getattr(response,'status',getattr(response,'code',200)) in (404,410) and not visible_unavailable(s):
            raise ValueError('unverified missing page')
    return s
def read_buyer_page(requested,gid):
    """Explicit purchase controls in the actual public buyer HTML, not JSON/API/stock text."""
    from urllib.parse import parse_qs
    brand=(parse_qs(urlsplit(requested).query).get('b') or [''])[0]
    if brand not in ('olivedesolive','niceclaup','bellecharme'):return {},0,'UNKNOWN'
    try:
        s=fetch_public_html(requested)
    except ScanBlocked:
        raise
    except Exception:
        return {},0,'UNKNOWN'
    if visible_unavailable(s) and not re.search(r'<dl\b[^>]*cart_inbox[^>]*>',s):
        return {},0,'DELISTED'
    rows,status=parse_public_purchase_controls(s,gid,brand)
    if not rows or status!='LIVE' or any(s['state']=='UNKNOWN' for s in rows.values()):
        return {},0,'UNKNOWN'
    return rows,next((s['price'] for s in rows.values() if s['price']),0),'LIVE'
def close_browser():
    # The verified direct public buyer HTML does not need a browser session.
    return None

def parse_catalog_cards(s, page, expected_brand):
    """Public listing is discovery only; verify page identity and complete card count."""
    st=s.find('id="item_list"')
    en=s.find('<!-- ページング -->',st)
    if st<0 or en<0: raise ValueError('missing official catalog boundary')
    pager=re.search(r'<p class="pager_number">([\s\S]*?)</p>',s[en:])
    if not pager or not re.search(r'class="on"[^>]*id="'+str(page)+r'"',pager.group(1)):raise ValueError('unexpected catalog page')
    last=max(map(int,re.findall(r'id="(\d+)"',pager.group(1))))
    count=re.search(r'<p class="top">\s*すべて\s*\(([\d,]+)\)',s)
    total=int(count.group(1).replace(',','')) if count else None
    area=s[st:en];goods={};cards=0
    for match in re.finditer(r'href="/display/item/([^/?"]+)/\?cl=(\d+)',area):
        gid=match.group(1);ae=area.find('</a>',match.start())
        if ae<0:raise ValueError('missing card anchor')
        block=area[match.start():ae]
        data=re.search(r"&#39;items&#39;: \[(\{.*?\})\]",block)
        if not data:raise ValueError('missing card identity')
        values=dict(re.findall(r"'(\w+)':'([^']*)'",data.group(1).replace("&#39;","'")))
        name=html.unescape(values.get('item_name',''));brand=html.unescape(values.get('item_brand',''))
        if brand!=expected_brand or not name:raise ValueError('wrong catalog identity')
        im=re.search(r'data-src="([^"]+)"',block)
        goods.setdefault(gid,{'name':name,'image':html.unescape(im.group(1)) if im else ''})
        cards+=1
    if not cards:raise ValueError('empty catalog page')
    return goods,cards,total,last
