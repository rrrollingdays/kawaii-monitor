"""Actual visible public buyer page variant observers for GRL and Rosé.
No account, stock interface, checkout, restock request or notification action.
"""
import json,time,re
import buyer_page_evidence as m
from public_buyer_chrome import PublicChrome, AccessRestricted

def stable_cards(chrome,tries=16):
    out=None
    for _ in range(tries):
        out=chrome.read(m.GRL_RENDERED_READ)
        if out and out.get('cards'):return out
        time.sleep(.25)
    return out or {}

def grl_identity_set(snapshot):
    if snapshot.get("ready")!="complete":return None
    cards=snapshot.get("cards",[])
    if not cards:return None
    labels={}
    for card in cards:
        colour=card.get("colour");selector=card.get("selector_name")
        if not colour or not selector or not card.get("options"):return None
        for opt in card["options"]:
            size=str(opt.get("label","")).split("/")[0];value=opt.get("value")
            label=colour+" / "+size
            if not size or not value or label in labels:return None
            labels[label]=selector+"|"+str(value)
    return labels

def grl_observe(chrome,style,route):
    url='https://www.grail.bz/item/'+route+'/'
    page=chrome.get(url)
    x=stable_cards(chrome)
    if '['+style.lower()+']' not in x.get('title','').lower():
        return {'style':style,'route':route,'page_status':page.get('pageStatus'),'error':'exact buyer style identity missing'}
    before=grl_identity_set(x)
    second=grl_identity_set(chrome.read(m.GRL_RENDERED_READ))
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
    after=grl_identity_set(chrome.read(m.GRL_RENDERED_READ))
    variants={}
    for colour,size,status,value in rows:
        label=colour+" / "+size
        if before and label in before and status in (m.BUYABLE,m.PREORDER,m.SOLD_OUT):
            variants[label]={"id":before[label],"status":status}
    visible=set(before or {})
    complete=bool(before) and before==second==after and len(rows)==len(visible) and set(variants)==visible
    return {'style':style,'route':route,'rows':rows,'variant_scope':{'complete':complete,'visible':sorted(visible),'variants':variants}}

EXTRA_ROSE = r"""(() => {
 const f=document.querySelector('.variations_form'), vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden],[aria-hidden=true]');
 const sku=document.querySelector('.product_meta .sku')||document.querySelector('.sku');
 const strictVis=e=>{
  if(!e||!e.getClientRects().length||e.getBoundingClientRect().width<=1||e.getBoundingClientRect().height<=1)return false;
  for(let n=e;n;n=n.parentElement){const s=getComputedStyle(n);if(n.hidden||n.getAttribute('aria-hidden')==='true'||s.display==='none'||['hidden','collapse'].includes(s.visibility)||Number(s.opacity)===0)return false;}
  return true;
 };
 const colourControls=[...(f?.querySelectorAll('.wc-variation-thumbnails-variations-pa_colour [role=button]')||[])].filter(strictVis);
 const sizeControls=[...(f?.querySelectorAll('.wc-variation-thumbnails-variations-pa_size [role=button]')||[])].filter(strictVis);
 const values=es=>es.map(e=>e.getAttribute('data-value')).filter(Boolean);
 const colourOut=values(colourControls.filter(e=>[e.getAttribute('aria-label')||'',e.innerText||''].some(t=>/(?:^|[\s,])Sold\s+out\s*$/i.test(t.trim()))));
 const strictCartVisible=strictVis(f?.querySelector('button.single_add_to_cart_button'));
 const sizeControlPresent=!!f?.querySelector('.wc-variation-thumbnails-variations-pa_size,select[name="attribute_pa_size"],input[name="attribute_pa_size"],[data-attribute_name="attribute_pa_size"]');
 return {ready:document.readyState,product:f?.dataset?.product_id,
 visible_colour_out:colourOut,size_control_present:sizeControlPresent,visible_colour_values:values(colourControls),
 visible_size_values:values(sizeControls),strict_cart_visible:strictCartVisible,
 variant:f?.querySelector('input.variation_id')?.value||'', sku:sku?.innerText.trim()||'',
 stock:[...document.querySelectorAll('.variations_form .woocommerce-variation-availability,.variations_form p.stock')].filter(strictVis).map(e=>[e.innerText.trim(),e.className]),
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
        a['_rose_settled']=False
        c=selected(a,'colours');s=selected(a,'sizes')
        if (a.get('product')==pid and a.get('colours') and a.get('ready')!='loading'
            and (colour is None or c.get('value')==colour)
            and (size is None or s.get('value')==size)):
            key=(c.get('value'),s.get('value'),a.get('variant'),a.get('sku'),
                 str(a.get('cart')),str(a.get('stock')),str(a.get('sizes')),
                 str(a.get('colours')),str(a.get('visible_colour_out')),a.get('size_control_present'),
                 str(a.get('visible_colour_values')),str(a.get('visible_size_values')),a.get('strict_cart_visible'))
            if key==last:hits+=1
            else:last=key;hits=1
            if hits>=2:
                a['_rose_settled']=True
                return a
        else:
            # An intervening mismatching/unstable observation is not consecutive evidence.
            last=None;hits=0
        time.sleep(.35)
    return a

def rose_class(a,pid,colour,size):
    c=selected(a,'colours');s=selected(a,'sizes')
    if not a.get('_rose_settled') or a.get('product')!=pid or c.get('value')!=colour or (size is not None and s.get('value')!=size):
        return m.UNKNOWN,'selection not settled'
    if (a.get('ready')!='complete' or a.get('visible_colour_values',[]).count(colour)!=1
            or (size is not None and a.get('visible_size_values',[]).count(size)!=1)):
        return m.UNKNOWN,'page or selected visible controls not settled'
    # The independent strict visibility scan checks all ancestors, including opacity.
    # Never classify a hidden cart as purchase evidence or a hidden positive conflict.
    a={**a,'cart':{**a.get('cart',{}),'visible':bool(a.get('cart',{}).get('visible') and a.get('strict_cart_visible'))}}
    colour_out=bool(c.get('sold_out') or colour in a.get('visible_colour_out',[]))
    # A whole-colour indicator is not a precise size-level negative. Contradictory
    # same selected cart also means UNKNOWN, for either a one-size or sized page.
    if colour_out and rose_cart_enabled(a.get('cart',{})):
        return m.UNKNOWN,'same selected colour has conflicting visible cart'
    single_colour_out=colour_out and size is None and a.get('size_control_present') is False and not a.get('sizes')
    if not a.get('variant') or a.get('variant')=='0':
        if (single_colour_out or s.get('sold_out')) and not rose_cart_enabled(a.get('cart',{})):
            return m.SOLD_OUT,'explicit visible sold-out selection'
        return m.UNKNOWN,'no exact selected variation'
    stock_out=any(('out-of-stock' in str(cls) or '在庫切れ' in text or 'Sold out' in text or '在庫なし' in text) for text,cls in a.get('stock',[]))
    o={**a,'identity_confirmed':True,'expected_colour':colour,'selected_colour':c.get('value'),
       'expected_size':size,'selected_size':s.get('value') if size is not None else None,
       'colour_sold_out':single_colour_out or stock_out,'size_sold_out':s.get('sold_out')}
    v=m.rose_selected_status(o)
    if v==m.UNKNOWN and (o.get('colour_sold_out') or o.get('size_sold_out')):
        return m.UNKNOWN,'explicit visible Sold out; generic cart contradictory'
    return v,'settled visible buyer selection'

def label(x):
    # Remove only the exact trailing visible status, leaving exact colour/size identity.
    return re.sub(r'(?:,\s*|\s+)Sold\s+out\s*$','',x.get('label',''),flags=re.I).strip()
def rose_simple_observe(ch,code,pid):
    """Exact visible single-product form; never treat a missing variant form as sold out."""
    data=ch.cdp.evaluate("""(() => {
      const vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden],[aria-hidden=true]');
      const sku=document.querySelector('.product_meta .sku')||document.querySelector('.sku');
      const forms=[...document.querySelectorAll('form.cart')].filter(vis);
      const buttons=forms.flatMap(f=>[...f.querySelectorAll('button.single_add_to_cart_button')]).filter(vis)
         .map(b=>({text:b.innerText.trim(),classes:[...b.classList],disabled:!!b.disabled,
          aria:b.getAttribute('aria-disabled'),name:b.name,value:b.value}));
      return {ready:document.readyState,sku:sku?.innerText.trim()||'',visibleSku:vis(sku),buttons,
       onsite:(document.querySelector('.summary')?.innerText||'').includes('LUMINE EST現地決済のみ有効')};
    })()""")
    if data.get("ready")!="complete" or not data.get("visibleSku") or data.get("sku")!=code or data.get("onsite"):
        return None
    controls=[b for b in data.get("buttons",[]) if b.get("name")=="add-to-cart" and b.get("value")==pid
      and b.get("text")=="マイバッグに入れる" and not b.get("disabled") and b.get("aria")!="true"
      and not set(b.get("classes",[])) & {"disabled","wc-variation-is-unavailable","wc-variation-selection-needed"}]
    if len(controls)==1:
        return {"code":code,"pid":pid,"simple":True,"rows":[["",None,m.BUYABLE,"exact visible simple buyer button",code,pid]],"whole":m.BUYABLE}
    return None


def rose_cart_enabled(cart):
    return (cart.get('visible') and cart.get('text')=='マイバッグに入れる'
            and not cart.get('disabled') and not cart.get('aria_disabled')
            and not set(cart.get('classes',[])) & {'disabled','wc-variation-selection-needed','wc-variation-is-unavailable'})

def rose_single_colour_out(a,pid,cv):
    """Only an exact stable one-size public form with same-swatch visible Sold out.
    Never turn a multi-size colour into individual sold-out SKU rows."""
    if (not a.get('_rose_settled') or a.get('product')!=pid or a.get('ready')!='complete'
            or a.get('size_control_present') is not False or a.get('sizes')):
        return False
    matching=[c for c in a.get('colours',[]) if c.get('value')==cv]
    if len(matching)!=1 or a.get('visible_colour_out',[]).count(cv)!=1:
        return False
    # The generic cart may belong to a different selected colour. A positive
    # actual cart for this same colour is conflicting and stays UNKNOWN.
    c=matching[0]
    return not (c.get('selected') and a.get('strict_cart_visible') and rose_cart_enabled(a.get('cart',{})))

def rose_identity_values(snapshot,group):
    visible=snapshot.get("visible_"+("colour" if group=="colours" else "size")+"_values",[])
    vals=[v.get("value") for v in snapshot.get(group,[])]
    if not vals or any(not v for v in vals) or len(set(vals))!=len(vals) or sorted(vals)!=sorted(visible):
        return None
    return sorted(vals)

def rose_variant_scope(rows,complete):
    visible=[];variants={}
    for row in rows:
        colour,size,status,_why,sku=row[:5]
        vid=str(row[5]) if len(row)>5 else ""
        label="色: "+colour+(", サイズ: "+size if size else "")
        visible.append(label)
        # Identity comes from an exact settled selected public option, never stock API.
        if colour and sku and re.fullmatch(r"[1-9][0-9]*",vid) and status in (m.BUYABLE,m.PREORDER,m.SOLD_OUT):
            variants[label]={"id":vid+"|"+sku,"status":status}
    complete=bool(complete and visible and len(set(visible))==len(visible) and set(variants)==set(visible)
                  and len({v["id"] for v in variants.values()})==len(variants))
    return {"complete":complete,"visible":sorted(set(visible)),"variants":variants}

def rose_observe(ch,code,pid):
    url='https://bunnyapartment.com/product/'+pid+'/'
    page=ch.get(url)
    a=settle(ch,pid)
    if a.get('product')!=pid or a.get('ready')=='loading' or not a.get('colours'):
        simple=rose_simple_observe(ch,code,pid)
        if simple:return simple
        return {'code':code,'pid':pid,'page_status':page.get('pageStatus'),'error':'no settled exact colour form','sku':a.get('sku')}
    if not a.get('_rose_settled'):
        return {'code':code,'pid':pid,'page_status':page.get('pageStatus'),'error':'no settled exact colour form','sku':a.get('sku')}
    identity_colours=rose_identity_values(a,'colours')
    scope_complete=bool(identity_colours and a.get('ready')=='complete')
    rows=[]
    for col in a['colours']:
        cv=col.get('value')
        if not cv:
            scope_complete=False;continue
        if rose_single_colour_out(a,pid,cv):
            scope_complete=False  # no selected exact variant ID; direct swatch status remains valid
            rows.append([label(col),None,m.SOLD_OUT,'stable visible same-colour Sold out on exact one-size product',''])
            continue
        if not rose_choice(ch,'colour',cv):
            scope_complete=False
            rows.append([label(col),None,m.UNKNOWN,'no buyer-visible colour choice','']);continue
        q=settle(ch,pid,cv,timeout=6)
        if not q.get('_rose_settled') or selected(q,'colours').get('value')!=cv:
            scope_complete=False
            rows.append([label(col),None,m.UNKNOWN,'colour selection not settled',''])
            continue
        # If the explicit colour swatch itself is sold out, individual sizes
        # can still be enumerated if present; otherwise use colour-level evidence.
        if rose_identity_values(q,'colours')!=identity_colours:scope_complete=False
        sizes=q.get('sizes') or []
        identity_sizes=rose_identity_values(q,'sizes') if sizes else []
        if (sizes and not identity_sizes) or (not sizes and q.get('size_control_present')):scope_complete=False
        if not sizes:
            st,why=rose_class(q,pid,cv,None)
            rows.append([label(col),None,st,why,q.get('sku',''),q.get('variant','')]);continue
        for si in sizes:
            sv=si.get('value')
            if not sv:
                scope_complete=False;continue
            if not rose_choice(ch,'size',sv):
                scope_complete=False
                rows.append([label(col),label(si),m.UNKNOWN,'no buyer-visible size control','']);continue
            q2=settle(ch,pid,cv,sv,timeout=5)
            if (rose_identity_values(q2,'colours')!=identity_colours or rose_identity_values(q2,'sizes')!=identity_sizes):scope_complete=False
            # A stable exact per-size explicit label on the selected exact colour
            # is already direct evidence; do not treat a failed SELECT as evidence.
            # If the size cannot be selected, preserve UNKNOWN rather than widen
            # to the whole colour or trust a stale preceding selected variant.
            st,why=rose_class(q2,pid,cv,sv)
            rows.append([label(col),label(si),st,why,q2.get('sku',''),q2.get('variant','')])
    return {'code':code,'pid':pid,'rows':rows,'whole':m.whole_product_status([r[2] for r in rows]),
            'variant_scope':rose_variant_scope(rows,scope_complete)}
