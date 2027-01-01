#!/usr/bin/env python3
"""AN MILLE Japan (brand_id=2 only). Separate snapshot/queue; real per-SKU online stock."""
import os, re, json, time, logging, html, sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit, parse_qs, urljoin
import asyncio
from mycolor_evelyn_anmille_rendered_probe import scan_rendered_catalog, audit_summary, RenderUnknown
from evelyn_monitor import fetch_html, parse_item_stock, send_email, send_bark, BASE_HEADERS, resolve_recipients, EMAIL_TO
from delist_html_evidence import fetch_evidence, same_route, texts

BASE="https://evelyn.tokyo.jp"
BRAND="An MILLE"
LIST=BASE+"/item?brand_id=2&menu_store_id=3"
STATE=os.environ.get("STATE_FILE","anmille_state.json")
JST=timezone(timedelta(hours=9))
LIMIT=40
log=logging.getLogger("anmille")
LABEL={"NEW_PRODUCT":"新商品上新","NEW_SKU":"SKU上新","SOLD_OUT":"SKU卖空","RESTOCK":"SKU补货","OPEN":"SKU补货（首次开售/预约开放）","UPCOMING":"再次开放预约预告","SALE":"折扣","PRICE_UP":"价格回调","DELISTED":"整款下架"}
ICON={"NEW_PRODUCT":"🆕","NEW_SKU":"🆕","SOLD_OUT":"🚨","RESTOCK":"📦","OPEN":"📦","UPCOMING":"🆕","SALE":"📉","PRICE_UP":"📈","DELISTED":"⚠️"}

def strict_page(h,p,allow_empty=False):
    m=re.search(r'class="item-page__count__val">\s*([\d,]+)件',h)
    if not m or "An MILLEの商品一覧" not in h or "item-page__list" not in h and not allow_empty:
        raise ValueError("not verified AN MILLE catalog")
    total=int(m[1].replace(",",""))
    cards=[]
    for seg in re.split(r"<li data-index=",h)[1:]:
        brand=re.search(r'data-ga_ec_goods_brand="([^"]+)"',seg)
        code=re.search(r'data-ga_ec_goods_id="([^"]+)"',seg)
        name=re.search(r'data-ga_ec_goods_name="([^"]+)"',seg)
        route=re.search(r'href="([^"]*?/item/detail/(1_2_[A-Za-z0-9-]+_\d+)/([^?"\s/]+)[^"]*)"',seg)
        im=re.search(r'<img src="([^"]+/photo/[^"]+|/photo/[^"]+)"',seg)
        if not brand or html.unescape(brand[1])!=BRAND or not code or not route or not name or not re.fullmatch(r"[A-Za-z0-9-]+",code[1]):
            raise ValueError("invalid/mixed brand catalog row page "+str(p))
        c=code[1]
        if not route[2].startswith("1_2_"+c+"_") or urlsplit(route[1]).hostname!="evelyn.tokyo.jp":
            raise ValueError("catalog identity mismatch")
        cards.append((c,route[2],route[3],html.unescape(name[1]),urljoin(BASE,html.unescape(im[1])) if im else ""))
    return total,cards

def discover(fetch=fetch_html):
    total=None; expected_pages=None; cards=[]; keys=set()
    for p in range(1,LIMIT+1):
        n, rows=strict_page(fetch(LIST if p==1 else LIST+"&page="+str(p)),p)
        if p==1:
            total=n
            if total<10 or not rows: raise ValueError("catalog too small")
            expected_pages=(total+len(rows)-1)//len(rows)
            if expected_pages>LIMIT: raise ValueError("catalog page limit")
        if n!=total or not rows: raise ValueError("catalog changed mid-scan")
        for c,d,col,name,im in rows:
            key=(d,col)
            if key in keys: raise ValueError("duplicate catalog card / moving pagination")
            keys.add(key); cards.append((c,d,col,name,im))
        log.info("catalog page %s/%s cards %s/%s",p,expected_pages,len(cards),total)
        if p==expected_pages: break
        time.sleep(.5)
    if len(cards)!=total: raise ValueError("incomplete catalog")
    goods={}
    for c,d,col,name,im in cards:
        x=goods.setdefault(c,{"code":c,"name":name,"routes":{},"image":im})
        x["routes"].setdefault(d,[]).append(col)
    return goods,total

def opening_date(label,now=None):
    now=now or datetime.now(JST)
    m=re.search(r"(\d{1,2})月(\d{1,2})日[（(]([月火水木金土日])[）)]\s*(\d{1,2}):(\d{2})\s*より販売開始",label or "")
    if not m: return None
    month,day,hour,minute=map(int,(m[1],m[2],m[4],m[5]))
    years=(now.year,now.year+1) if now.month>=11 and month<=2 else (now.year,)
    for year in years:
        try:
            d=datetime(year,month,day,hour,minute,tzinfo=JST)
            if "月火水木金土日"[d.weekday()]==m[3] and timedelta(0)<d-now<=timedelta(days=100): return d
        except ValueError: continue
    return None

def integer(v):
    s=str(v).replace(",","").strip()
    if not re.fullmatch(r"\d+",s): raise ValueError("invalid numeric value")
    return int(s)

def rendered_metadata(doc):
    """Static public price and shipping metadata only, matched to rendered SKU keys."""
    h=doc["metadata_html"]; obj=parse_item_stock(h)
    meta={}
    for col in obj["colors"]:
        cc=str(col.get("color_code","")).strip()
        for sz in col.get("sizes") or []:
            sc=str(sz.get("size_code","")).strip()
            sn=str(sz.get("size_name","")).strip()
            if not cc or not sc or not sn:raise RenderUnknown("incomplete price metadata SKU")
            k=cc+"-"+sc
            if k in meta:raise RenderUnknown("duplicate price metadata SKU")
            original=integer(sz.get("size_proper") or col.get("color_proper"))
            price=integer(sz.get("size_sale") or col.get("color_sale") or original)
            if not original or not price:raise RenderUnknown("invalid price metadata")
            meta[k]={"price":price,"original":original,"shipping":str(sz.get("color_deliveryDate") or ""), "size":sn}
    return meta

def rendered_anmille_product(info,parts):
    all_skus={};urls=[];absence_routes=[]
    for doc in parts:
        meta=rendered_metadata(doc)
        url=doc["url"];urls.append(url)
        absence_routes.append({"url":url,"keys":sorted(doc["rows"]),
                               "notice":doc.get("notice",[]),
                               "eligible":doc.get("absence_eligible") is True
                                and doc.get("complete") is True
                                and doc.get("brand")==BRAND and doc.get("code")==info["code"]})
        if set(doc["rows"])!=set(meta):
            raise RenderUnknown("rendered SKU and metadata identity mismatch")
        for k,row in doc["rows"].items():
            state=row["state"]
            if state not in ("OK","OUT","UPCOMING"):raise RenderUnknown("ambiguous rendered SKU")
            m=meta[k];sn=row["size_name"];cc=row["color_code"]
            if sn!=m["size"]:raise RenderUnknown("size metadata mismatch")
            v={"label":row["color_name"]+"("+cc+") / "+sn,"color":cc,"size":sn,"state":state,
               "price":m["price"],"original":m["original"],"opens_at_jst":row["opens_at_jst"],
               "shipping":m["shipping"],"url":url}
            if absence_routes[-1]["eligible"]:
                v["buyer_verified"]=True
            if k in all_skus:
                if {x:y for x,y in all_skus[k].items() if x!="url"}!={x:y for x,y in v.items() if x!="url"}:
                    raise RenderUnknown("conflicting rendered SKU route")
                continue
            all_skus[k]=v
    if not all_skus:raise RenderUnknown("no rendered SKUs")
    result={"code":info["code"],"name":info["name"],"url":urls[0],"urls":urls,"image":info["image"],"skus":all_skus}
    expected_routes={BASE+"/item/detail/"+route+"?menu_store_id=3":set(cols)
                     for route,cols in info.get("routes",{}).items()}
    if (expected_routes and len(urls)==len(set(urls))
            and set(urls)==set(expected_routes)
            and all(r["eligible"] for r in absence_routes)
            and all(expected_routes[r["url"]].issubset({doc["rows"][k]["color_code"] for k in r["keys"]})
                    for r,doc in zip(absence_routes,parts))):
        result["sku_absence_evidence"]={"complete":True,
          "routes":[{"url":r["url"],"keys":r["keys"],"notice":r["notice"]} for r in sorted(absence_routes,key=lambda r:r["url"])],
          "catalog_colors":{u:sorted(cols) for u,cols in sorted(expected_routes.items())},
          "keys":sorted(all_skus)}
    return result

def scan_items(catalog):
    return asyncio.run(scan_rendered_catalog("An MILLE",catalog,rendered_anmille_product))

def stock_view(p):
    return {k:v["state"] for k,v in p.get("skus",{}).items() if v.get("state") in ("OK","OUT","UPCOMING")}

def absent_confirmation(old,fetch=fetch_evidence):
    code=old["code"]
    for url in old.get("urls") or [old["url"]]:
        status,final,body=fetch(url,BASE_HEADERS)
        title=re.search(r"<title\b[^>]*>(.*?)</title\s*>",body,re.S|re.I)
        txt=texts(body)
        if not (status==200 and same_route(url,final) and title and "Not Found" in title[1] and "An MILLE" in title[1]
                and "ご指定の商品が見つかりませんでした。" in txt and "削除されてしまった可能性" in txt):
            return False
    q=LIST+"&"+urlencode({"freeword":code})
    st,fin,h=fetch(q,BASE_HEADERS)
    if st!=200 or urlsplit(fin).hostname!="evelyn.tokyo.jp" or urlsplit(fin).path!="/item" or parse_qs(urlsplit(fin).query).get("freeword")!=[code]:
        return False
    try:
        n,rows=strict_page(h,1,allow_empty=True)
        return n==0 and not rows
    except Exception: return False

def event(kind,product,key="",**extra):
    row=product.get("skus",{}).get(key,{})
    return {"type":kind,"code":product["code"],"name":product["name"],"url":row.get("url",product["url"]),"image":product.get("image",""),
            "key":key,"label":row.get("label","全款"),"opens_at_jst":row.get("opens_at_jst",""),**extra}

def changes(prev,cur,was_delisted=False):
    if not prev: return [event("NEW_PRODUCT",cur,labels=[s["label"] for s in cur["skus"].values()])]
    out=[]; groups={}
    for k,s in cur["skus"].items():
        old=prev.get("skus",{}).get(k)
        if old is None:
            out.append(event("NEW_SKU",cur,k)); continue
        a,b=old["state"],s["state"]
        if a=="UPCOMING" and b=="OK": out.append(event("OPEN",cur,k))
        elif b=="OK" and (a=="OUT" or was_delisted): out.append(event("RESTOCK",cur,k))
        elif b=="OUT" and a in ("OK","UPCOMING"): out.append(event("SOLD_OUT",cur,k))
        elif b=="UPCOMING" and a=="OUT": out.append(event("UPCOMING",cur,k))
        p0,p1=old["price"],s["price"]
        if p0 and p1 and abs(p1-p0)*100>=2*p0:
            groups.setdefault((p0,p1),[]).append(k)
    for (p0,p1),keys in groups.items():
        out.append(event("SALE" if p1<p0 else "PRICE_UP",cur,keys[0],keys=keys,
                         labels=[cur["skus"][k]["label"] for k in keys],old_price=p0,new_price=p1))
    return out

def valid_pending(e,current,delisted,confirmed_missing=None):
    if e["type"]=="DELISTED": return e["code"] in delisted
    cur=current.get(e["code"])
    if e["code"] in delisted: return False
    if not cur: return None
    k=e["key"]; kind=e["type"]
    if kind=="NEW_PRODUCT": return True
    if kind=="NEW_SKU": return True if k in cur["skus"] else None
    if kind in ("SALE","PRICE_UP"):
        return all(cur["skus"].get(x,{}).get("price")==e["new_price"] for x in e["keys"])
    if k not in cur["skus"]:
        return True if kind=="SOLD_OUT" and (e["code"],k) in (confirmed_missing or set()) else None
    return cur["skus"].get(k,{}).get("state")=={"SOLD_OUT":"OUT","RESTOCK":"OK","OPEN":"OK","UPCOMING":"UPCOMING"}[kind]

def event_id(e):
    return (e["type"],e["code"],e["key"],e.get("new_price"))

def notify(events):
    pending=[]
    for kind,label in LABEL.items():
        batch=[e for e in events if e["type"]==kind]
        if not batch: continue
        icon=ICON[kind]
        subject=f"{icon} [an mille] {label}: {batch[0]['name']}（货号{batch[0]['code']}） - {batch[0]['label']}" if len(batch)==1 else f"{icon} [an mille] {len(batch)} 个{label}"
        rows=[]
        for e in batch:
            spec="；".join(e.get("labels") or [e["label"]])
            if e.get("opens_at_jst"): spec+="；日本时间 "+e["opens_at_jst"]
            if kind in ("SALE","PRICE_UP"):
                spec+=f"；¥{e['old_price']:,} → ¥{e['new_price']:,}（公开含税价）"
            if kind=="DELISTED": spec+="；官网连续3轮明确撤下，待复核"
            rows.append("<tr><td>"+(f'<img src="{html.escape(e["image"],quote=True)}" width="120">' if e["image"] else "")+
                        "</td><td>"+html.escape(e["name"])+"<br>货号: "+html.escape(e["code"])+"</td><td>"+
                        html.escape(spec)+f'</td><td><a href="{html.escape(e["url"],quote=True)}">查看</a></td></tr>')
        body=f"<html><body><h2>{icon} [An MILLE] {label}</h2><table>"+''.join(rows)+"</table></body></html>"
        if send_email(subject,body):
            send_bark(subject,body)
        else: pending.extend(batch)
    return pending

def save(state):
    tmp=STATE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(state,f,ensure_ascii=False,indent=1);f.flush();os.fsync(f.fileno())
    os.replace(tmp,STATE)

def load():
    if not os.path.exists(STATE): return {}
    with open(STATE,encoding="utf-8") as f: return json.load(f)

def formal_round_from_env(env):
    """Use only the formal main workflow's stable ID/sequence, never wall clock."""
    if (env.get("GITHUB_ACTIONS")!="true" or env.get("GITHUB_WORKFLOW")!="AN MILLE Monitor"
            or env.get("GITHUB_REF")!="refs/heads/main"
            or env.get("GITHUB_EVENT_NAME") not in ("schedule","workflow_dispatch")):
        return None
    rid=env.get("GITHUB_RUN_ID",""); number=env.get("GITHUB_RUN_NUMBER","")
    if not isinstance(rid,str) or not isinstance(number,str) or not rid.isdigit() or not number.isdigit():
        return None
    if int(rid)<1 or int(number)<1:return None
    return {"id":rid,"number":int(number)}

def valid_formal_round(value):
    return (isinstance(value,dict) and isinstance(value.get("id"),str)
            and value["id"].isdigit() and int(value["id"])>0
            and type(value.get("number")) is int and value["number"]>0)

def follows_formal_round(current,prior):
    if not valid_formal_round(current) or not valid_formal_round(prior):return False
    return current["id"]!=prior["id"] and current["number"]==prior["number"]+1

def reconcile_missing_skus(before,p,catalog_info,counts,round_id,previous_round,healthy):
    """Preserve old exact identities until 3 distinct fully healthy matching scans.
    No new IDs, API stock, additional site requests, or whole-colour inference.
    """
    missing={};next_counts={};confirmed=set();events=[]
    if not before:return missing,next_counts,confirmed,events
    proof=p.get("sku_absence_evidence",{})
    routes={BASE+"/item/detail/"+route+"?menu_store_id=3":sorted(set(cols))
            for route,cols in catalog_info.get("routes",{}).items()}
    actual_urls={r.get("url") for r in proof.get("routes",[])}
    old_urls=set(before.get("urls") or [before.get("url")])
    healthy=(healthy and valid_formal_round(round_id) and p.get("code")==before.get("code")==catalog_info.get("code")
             and proof.get("complete") is True and bool(routes)
             and proof.get("catalog_colors")==routes and actual_urls==set(routes)
             and old_urls.issubset(actual_urls)
             and proof.get("keys")==sorted(p.get("skus",{}))
             and bool(p.get("skus"))
             and all(v.get("buyer_verified") is True and v.get("state") in ("OK","OUT")
                     and not v.get("opens_at_jst") for v in p["skus"].values()))
    if valid_formal_round(round_id) and valid_formal_round(previous_round):
        if ((round_id["id"]==previous_round["id"]) != (round_id["number"]==previous_round["number"]) or round_id["number"]<previous_round["number"]):
            healthy=False
    signature=json.dumps(proof,ensure_ascii=False,sort_keys=True,separators=(",",":")) if healthy else ""
    for key,row in before.get("skus",{}).items():
        if key in p["skus"]:continue
        stale=dict(row,missing=True)
        missing[key]=stale
        if (not healthy or row.get("buyer_verified") is not True or row.get("state") not in ("OK","OUT")
                or row.get("opens_at_jst") or not row.get("label") or not row.get("color")
                or not row.get("size") or not key.startswith(str(row["color"])+"-")
                or row.get("url") not in actual_urls):
            continue
        old_count=counts.get(key,{})
        same=old_count.get("signature")==signature
        duplicate=same and old_count.get("round")==round_id
        if duplicate:
            streak=min(3,int(old_count.get("streak",0)))
        elif same and old_count.get("round")==previous_round and follows_formal_round(round_id,previous_round):
            streak=min(3,int(old_count.get("streak",0))+1)
        else: streak=1
        next_counts[key]={"streak":streak,"round":round_id,"signature":signature}
        if streak<3 or duplicate:continue
        stale["state"]="OUT";stale["missing_confirmed"]=True
        confirmed.add((p["code"],key))
        if row["state"]=="OK":
            events.append(event("SOLD_OUT",dict(p,skus={key:stale}),key))
    return missing,next_counts,confirmed,events

def reconcile(prev,catalog,current,errors,absent=absent_confirmation,*,round_id=None):
    first=not prev.get("goods")
    old=prev.get("goods",{})
    seen=set(prev.get("seen",old))
    goods=dict(old); counts=dict(prev.get("absent_count",{})); delisted=set(prev.get("delisted",[]))
    ev=[];sku_counts={};confirmed_missing=set()
    previous_round=prev.get("sku_absence_round")
    full_round=not errors and set(current)==set(catalog)
    if any("scan stopped safely" in x or "HTTP 429" in x or "HTTP 403" in x for x in errors.values()) or len(current)<max(10,int(len(catalog)*.85)) or (old and len(catalog)<len(prev.get("last_catalog",catalog))*.75):
        raise ValueError("coverage too low: no state/notifications")
    for c,p in current.items():
        was_delisted=c in delisted
        delisted.discard(c);counts.pop(c,None)
        before=old.get(c)
        if not first and (c not in seen or before):
            ev.extend(changes(before,p,was_delisted))
        # Retain exact historical identifiers. Only the separate strict,
        # confirmed absence guard can emit a stock change for a missing row.
        if before:
            missing,counts_for_code,confirmed,new_events=reconcile_missing_skus(
                before,p,catalog.get(c,{}),prev.get("sku_absent_count",{}).get(c,{}),
                round_id,previous_round,full_round and not was_delisted)
            if counts_for_code:sku_counts[c]=counts_for_code
            confirmed_missing.update(confirmed);ev.extend(new_events)
            goods[c]=dict(p,urls=sorted(set(before.get("urls") or [before["url"]])|set(p.get("urls") or [p["url"]])),skus={**missing,**p["skus"]})
        else: goods[c]=p
    # Only absent from a fully validated catalog and explicitly removed detail/search in 3 rounds.
    for c,p in old.items():
        if c in catalog:
            counts.pop(c,None); continue
        if c in delisted: continue
        if absent(p):
            counts[c]=counts.get(c,0)+1
            if counts[c]>=3:
                delisted.add(c)
                ev.append(event("DELISTED",p,labels=[s["label"] for s in p["skus"].values()]))
        else: counts.pop(c,None)
    seen.update(current)
    ready={}; waiting=[]
    if not first:
        for e in prev.get("pending",[]):
            v=valid_pending(e,current,delisted,confirmed_missing)
            if v is None: waiting.append(e)
            elif v: ready[event_id(e)]=e
        for e in ev: ready[event_id(e)]=e
    return {"goods":goods,"seen":sorted(seen),"absent_count":counts,"delisted":sorted(delisted),
            "last_catalog":sorted(catalog),"pending":waiting+list(ready.values()),
            "sku_absent_count":sku_counts,"sku_absence_round":round_id}, waiting, list(ready.values())

def main():
    if "--rendered-audit" in sys.argv:
        catalog,cards=discover(lambda url:fetch_html(url,retries=1))
        current,errors=scan_items(catalog)
        previous=load().get("goods",{})
        audit_summary("An MILLE",catalog,current,errors,previous,stock_view)
        if errors:raise RuntimeError("Read-only audit incomplete; unknowns retained")
        for c in sorted(set(previous)-set(catalog)):
            try:
                if absent_confirmation(previous[c]):print("PUBLIC_EXPLICIT_ABSENT_CANDIDATE",c,flush=True)
            except Exception as exc:
                print("UNKNOWN_ABSENCE",c,str(exc),flush=True)
                if "429" in str(exc) or "403" in str(exc):break
        return
    recipients=resolve_recipients()
    if len(recipients)!=1 or not recipients[0].lower().endswith("@qq.com"):
        raise RuntimeError("AN MILLE requires existing approved QQ-only recipient configuration")
    if "--test-notify" in sys.argv:
        if not send_email("[an mille] 监控测试（非库存通知）","<p>AN MILLE 日本官网监控邮件通道测试。不是卖空、补货、上新或折扣，请勿更改库存。</p>"):
            raise RuntimeError("test email rejected")
        log.info("AN MILLE test email accepted");return
    prev=load()
    scan_round_id=formal_round_from_env(os.environ)
    try: catalog,cards=discover(lambda url:fetch_html(url,retries=1))
    except Exception:
        # An invalid whole round breaks consecutive absence evidence; never emit or update SKU.
        if prev:
            prev["absent_count"]={};prev["sku_absent_count"]={};prev["sku_absence_round"]=None;save(prev)
        raise
    try:current,errors=scan_items(catalog)
    except Exception:
        if prev:prev["absent_count"]={};prev["sku_absent_count"]={};prev["sku_absence_round"]=None;save(prev)
        raise
    try: state,waiting,ready=reconcile(prev,catalog,current,errors,round_id=scan_round_id)
    except Exception:
        if prev: prev["absent_count"]={};prev["sku_absent_count"]={};prev["sku_absence_round"]=None;save(prev)
        raise
    # Persist pending before notifications; first-run stays silent.
    summary={"at":datetime.now(JST).isoformat(),"cards":cards,"catalog_products":len(catalog),"parsed":len(current),
             "unknown":errors,"skus":sum(len(p["skus"]) for p in current.values()),
             "ok":sum(s["state"]=="OK" for p in current.values() for s in p["skus"].values()),
             "out":sum(s["state"]=="OUT" for p in current.values() for s in p["skus"].values()),
             "upcoming":sum(s["state"]=="UPCOMING" for p in current.values() for s in p["skus"].values()),
             "events":len(ready),"baseline":not bool(prev.get("goods"))}
    state["summary"]=summary;save(state)
    if ready:
        state["pending"]=waiting+notify(ready);save(state)
    summary["pending"]=len(state["pending"]);state["summary"]=summary;save(state)
    log.info("AN MILLE summary: %s",json.dumps(summary,ensure_ascii=False))
if __name__=="__main__": main()
