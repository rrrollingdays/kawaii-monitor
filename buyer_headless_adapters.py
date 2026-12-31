"""Actual visible public buyer page variant observers for GRL and Rosé.
No account, stock interface, checkout, restock request or notification action.
"""
import json,time
import buyer_page_evidence as m
from public_buyer_chrome import PublicChrome, AccessRestricted

def stable_cards(chrome,tries=16):
    out=None
    for _ in range(tries):
        out=chrome.read(m.GRL_RENDERED_READ)
        if out and out.get('cards'):return out
        time.sleep(.25)
    return out or {}

def grl_observe(chrome,style,route):
    url='https://www.grail.bz/item/'+route+'/'
    page=chrome.get(url)
    x=stable_cards(chrome)
    if '['+style.lower()+']' not in x.get('title','').lower():
        return {'style':style,'route':route,'page_status':page.get('pageStatus'),'error':'exact buyer style identity missing'}
    rows=[]
    for orig in x.get('cards',[]):
        for opt in orig['options']:
            expected=opt['value']
            # Only choose a buyer-visible size drop-down, never click purchase.
            if expected!=orig.get('selected'):
                params=json.dumps({'colour':orig['colour'],'name':orig['selector_name'],'value':expected},ensure_ascii=False)
                ok=chrome.cdp.evaluate("""((p) => {
                    const vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden],[aria-hidden=true]');
                    const cards=[...document.querySelectorAll('.card-item-addcart')].filter(vis);
                    const card=cards.find(c=>c.querySelector('.box-feature .txt-info')?.innerText.trim()===p.colour&&c.querySelector('select.size-select')?.name===p.name);
                    const s=card?.querySelector('select.size-select');
                    if(!s||!vis(s)||![...s.options].some(o=>o.value===p.value))return false;
                    s.value=p.value;s.dispatchEvent(new Event('change',{bubbles:true}));return true;
                })("""+params+")")
                if not ok:
                    rows.append([orig['colour'],opt['label'].split('/')[0],m.UNKNOWN,expected]);continue
            result=m.UNKNOWN; stable=None; hits=0
            for _ in range(12):
                y=chrome.read(m.GRL_RENDERED_READ)
                c=next((t for t in y.get('cards',[]) if t['colour']==orig['colour'] and t['selector_name']==orig['selector_name']),{})
                result=m.grl_selected_status({**c,'expected':expected})
                if result!=m.UNKNOWN and result==stable:
                    hits+=1
                else:
                    hits=1 if result!=m.UNKNOWN else 0
                    stable=result
                if hits>=2:break
                time.sleep(.22)
            if hits<2:result=m.UNKNOWN
            rows.append([orig['colour'],opt['label'].split('/')[0],result,expected])
    return {'style':style,'route':route,'rows':rows}

EXTRA_ROSE = """(() => {
 const f=document.querySelector('.variations_form'), vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden],[aria-hidden=true]');
 const sku=document.querySelector('.product_meta .sku')||document.querySelector('.sku');
 return {ready:document.readyState,product:f?.dataset?.product_id,
 variant:f?.querySelector('input.variation_id')?.value||'', sku:sku?.innerText.trim()||'',
 stock:[...document.querySelectorAll('.variations_form .woocommerce-variation-availability,.variations_form p.stock')].filter(vis).map(e=>[e.innerText.trim(),e.className]),
 onsite_only:(document.querySelector('.summary')?.innerText||document.body?.innerText||'').includes('LUMINE EST現地決済のみ有効'),
 explicit_preorder:/Preorder|予約商品/i.test(document.querySelector('.summary')?.innerText||'')};
})()"""
def rose_read(ch):
    a=ch.read(m.ROSE_RENDERED_READ); b=ch.cdp.evaluate(EXTRA_ROSE)
    return {**(a or {}),**(b or {})}

def rose_choice(ch,group,value):
    p=json.dumps({'group':group,'value':value})
    return ch.cdp.evaluate("""((p)=>{
      const group=p.group==='colour'?'.wc-variation-thumbnails-variations-pa_colour':'.wc-variation-thumbnails-variations-pa_size';
      const e=[...document.querySelectorAll('.variations_form '+group+' [role=button]')].find(x=>x.getAttribute('data-value')===p.value&&x.getClientRects().length&&getComputedStyle(x).visibility!=='hidden');
      if(!e)return false;
      if(!e.classList.contains('selected'))e.click();
      return true;
    })("""+p+")")

def selected(a,key):
    return next((x for x in a.get(key,[]) if x.get('selected')),{})

def settle(ch,pid,colour=None,size=None,timeout=18):
    end=time.monotonic()+timeout
    last=None;hits=0;a={}
    while time.monotonic()<end:
        a=rose_read(ch)
        c=selected(a,'colours');s=selected(a,'sizes')
        if (a.get('product')==pid and a.get('colours') and a.get('ready')!='loading'
            and (colour is None or c.get('value')==colour)
            and (size is None or s.get('value')==size)):
            key=(c.get('value'),s.get('value'),a.get('variant'),a.get('sku'),str(a.get('cart')),str(a.get('stock')),str(a.get('colours')),str(a.get('sizes')),a.get('onsite_only'),a.get('explicit_preorder'))
            if key==last:hits+=1
            else:last=key;hits=1
            if hits>=2:return {**a,'_settled':True}
        time.sleep(.35)
    return {**a,'_settled':False}

def rose_class(a,pid,colour,size):
    if not a.get('_settled'):
        return m.UNKNOWN,'rendered selection did not settle'
    c=selected(a,'colours');s=selected(a,'sizes')
    if a.get('product')!=pid or c.get('value')!=colour or (size is not None and s.get('value')!=size):
        return m.UNKNOWN,'selection not settled'
    if a.get('ready')=='loading':
        return m.UNKNOWN,'page not settled'
    if not a.get('variant') or a.get('variant')=='0':
        if c.get('sold_out') or s.get('sold_out'):
            return m.SOLD_OUT,'explicit visible sold-out selection'
        return m.UNKNOWN,'no exact selected variation'
    stock_out=any(('out-of-stock' in str(cls) or '在庫切れ' in text or 'Sold out' in text or '在庫なし' in text) for text,cls in a.get('stock',[]))
    o={**a,'identity_confirmed':True,'expected_colour':colour,'selected_colour':c.get('value'),
       'expected_size':size,'selected_size':s.get('value') if size is not None else None,
       'colour_sold_out':c.get('sold_out') or stock_out,'size_sold_out':s.get('sold_out')}
    v=m.rose_selected_status(o)
    if v==m.UNKNOWN and (o.get('colour_sold_out') or o.get('size_sold_out')):
        return m.UNKNOWN,'explicit visible Sold out; generic cart contradictory'
    return v,'settled visible buyer selection'

def rendered_proof(a, colour=None, size=None):
    """Only public, rendered control evidence; no embedded stock data or quantities."""
    c=selected(a,'colours');s=selected(a,'sizes')
    cart=a.get('cart') or {}
    return {'settled':a.get('_settled') is True,'kind':'rendered_selection',
            'colour':c.get('label',''),'colour_value':c.get('value',''),
            'size':s.get('label',''),'size_value':s.get('value',''),
            'expected_colour':colour,'expected_size':size,
            'colour_sold_out':c.get('sold_out') is True,'size_sold_out':s.get('sold_out') is True,
            'cart':{k:cart.get(k) for k in ('visible','text','disabled','aria_disabled','classes')},
            'stock':[list(x) for x in a.get('stock',[])],
            'onsite_only':a.get('onsite_only') is True,
            'explicit_preorder':a.get('explicit_preorder') is True}

def swatch_proof(a,swatch,group):
    return {'settled':a.get('_settled') is True,'kind':'visible_sold_out_swatch',
            'group':group,'label':swatch.get('label',''),'value':swatch.get('value',''),
            'sold_out':swatch.get('sold_out') is True,
            'colour':selected(a,'colours').get('label','')}

def label(x):
    return x.get('label','').removesuffix(', Sold out')
def rose_simple_observe(ch,code,pid):
    """Exact visible single-product form; never treat a missing variant form as sold out."""
    script="""(() => {
      const vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden],[aria-hidden=true]');
      const sku=document.querySelector('.product_meta .sku')||document.querySelector('.sku');
      const forms=[...document.querySelectorAll('form.cart')].filter(vis);
      const buttons=forms.flatMap(f=>[...f.querySelectorAll('button.single_add_to_cart_button')]).filter(vis)
         .map(b=>({text:b.innerText.trim(),classes:[...b.classList],disabled:!!b.disabled,
          aria:b.getAttribute('aria-disabled'),name:b.name,value:b.value}));
      return {ready:document.readyState,sku:sku?.innerText.trim()||'',visibleSku:vis(sku),buttons,
       onsite:(document.querySelector('.summary')?.innerText||'').includes('LUMINE EST現地決済のみ有効')};
    })()"""
    data=ch.cdp.evaluate(script)
    time.sleep(.35)
    again=ch.cdp.evaluate(script)
    if data!=again:return None
    if data.get("ready")!="complete" or not data.get("visibleSku") or data.get("sku")!=code or data.get("onsite"):
        return None
    controls=[b for b in data.get("buttons",[]) if b.get("name")=="add-to-cart" and b.get("value")==pid
      and b.get("text")=="マイバッグに入れる" and not b.get("disabled") and b.get("aria")!="true"
      and not set(b.get("classes",[])) & {"disabled","wc-variation-is-unavailable","wc-variation-selection-needed"}]
    if len(controls)==1:
        return {"code":code,"pid":pid,"simple":True,"rows":[["",None,m.BUYABLE,"exact visible simple buyer button",code,pid,{"settled":True,"kind":"visible_simple_cart","button":controls[0],"sku":data.get("sku")}]],"whole":m.BUYABLE}
    return None


def rose_observe(ch,code,pid):
    url='https://bunnyapartment.com/product/'+pid+'/'
    page=ch.get(url)
    a=settle(ch,pid)
    if not a.get('_settled') or a.get('product')!=pid or a.get('ready')=='loading' or not a.get('colours'):
        simple=rose_simple_observe(ch,code,pid)
        if simple:return simple
        return {'code':code,'pid':pid,'page_status':page.get('pageStatus'),'error':'no settled exact colour form','sku':a.get('sku')}
    rows=[]
    for col in a['colours']:
        cv=col.get('value')
        if not cv:continue
        if not rose_choice(ch,'colour',cv):
            rows.append([label(col),None,m.UNKNOWN,'no buyer-visible colour choice','']);continue
        q=settle(ch,pid,cv,timeout=6)
        if selected(q,'colours').get('value')!=cv:
            if a.get('_settled') and col.get('sold_out'):
                rows.append([label(col),None,m.SOLD_OUT,'visible disabled sold-out colour control','','',swatch_proof(a,col,'colour')])
            else:
                rows.append([label(col),None,m.UNKNOWN,'colour selection not settled',''])
            continue
        if not q.get('_settled'):
            rows.append([label(col),None,m.UNKNOWN,'colour options did not settle','']);continue
        # If the explicit colour swatch itself is sold out, individual sizes
        # can still be enumerated if present; otherwise use colour-level evidence.
        sizes=q.get('sizes') or []
        if not sizes:
            st,why=rose_class(q,pid,cv,None)
            rows.append([label(col),None,st,why,q.get('sku',''),q.get('variant',''),rendered_proof(q,cv,None)]);continue
        for si in sizes:
            sv=si.get('value')
            if not sv:continue
            if not rose_choice(ch,'size',sv):
                rows.append([label(col),label(si),m.UNKNOWN,'no buyer-visible size control','']);continue
            q2=settle(ch,pid,cv,sv,timeout=5)
            if selected(q2,'sizes').get('value')!=sv and selected(q2,'colours').get('value')==cv and q.get('_settled') and si.get('sold_out'):
                rows.append([label(col),label(si),m.SOLD_OUT,'visible disabled sold-out size control','','',swatch_proof(q,si,'size')])
                continue
            st,why=rose_class(q2,pid,cv,sv)
            rows.append([label(col),label(si),st,why,q2.get('sku',''),q2.get('variant',''),rendered_proof(q2,cv,sv)])
    return {'code':code,'pid':pid,'rows':rows,'whole':m.whole_product_status([r[2] for r in rows])}
