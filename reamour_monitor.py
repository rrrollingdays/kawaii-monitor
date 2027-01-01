"""ReAmour rendered buyer-control monitor candidate.
Public product/variant metadata is identity only. No hidden stock, API available
fields or quantity values; no cart submission. Default dry run; live mode is
intentionally gated until a real browser validation of the current site.
"""
from __future__ import annotations
import argparse, json, re, time, os, html
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, quote
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from shopify_buyer_page import launch_date, JST

HOST = "reamour.jp"
BASE = "https://" + HOST
BUY = {"カートに追加", "カートに入れる"}
RESERVE = {"予約する","予約購入する","予約注文"}
NOTIFY = {"再入荷通知を受け取る", "再入荷リクエスト", "再入荷通知"}
SOON = {"COMING SOON","販売開始前","販売開始通知","販売開始通知メール","予約受付前"}
SOLD = re.compile(r"SOLD\s*OUT|在庫なし|在庫切れ|完売",re.I)
POS = re.compile(r"在庫あり|残り\s*[1-9]\d*\s*点")
CHALLENGE = re.compile(r"captcha|verify you are human|access denied|too many requests|local_rate_limited|ロボット.*確認",re.I)
SEED = Path(__file__).with_name("reamour_public_identity_seed.json")
KNOWN = {"BUYABLE","PREORDER","SOLD_OUT"}
MAX_PAGES = 24
# Release future-sale classification only after a real independent positive
# control sample of this brand has been verified. Until then preserve UNKNOWN.
PREORDER_RENDERED_VERIFIED = False

def norm(x):
    return " ".join(str(x or "").split())

def classify(row, date=None):
    if not row or not row.get("identity") or row.get("conflict"):
        return "UNKNOWN"
    labels={a["label"] for a in row.get("actions",[]) if a.get("visible") is True}
    enabled={a["label"] for a in row.get("actions",[]) if a.get("visible") is True and a.get("enabled") is True}
    text=row.get("text","")
    buy=bool(enabled & BUY)
    reserve=bool(enabled & RESERVE)
    notify=bool(labels & NOTIFY)
    soon=bool(labels & SOON)
    sold=bool(SOLD.search(text))
    positive=bool(POS.search(text))
    if buy and not (sold or notify or soon) and positive:
        return "BUYABLE"
    if date and (reserve or soon) and not (sold or notify or buy):
        return "PREORDER" if PREORDER_RENDERED_VERIFIED else "UNKNOWN"
    if sold and notify and not (buy or reserve or soon or positive):
        return "SOLD_OUT"
    return "UNKNOWN"

# Locate controls by visible exact public labels. A row must have one exact
# visible color and, when present, one exact size. A public variant ID on
# visible controls/links is an identity cross-check, never inventory evidence.
ROWS_JS = r"""
(expected) => {
  const n=s=>String(s||'').replace(/\s+/g,' ').trim();
  const vis=e=>{
    if(!e||!e.getClientRects().length||e.getBoundingClientRect().width<=1||e.getBoundingClientRect().height<=1)return false;
    for(let x=e;x;x=x.parentElement){
      const s=getComputedStyle(x);
      if(x.hidden||x.getAttribute('aria-hidden')==='true'||s.display==='none'||['hidden','collapse'].includes(s.visibility)||Number(s.opacity)===0)return false;
    }return true;
  };
  const yes=e=>vis(e)&&!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&getComputedStyle(e).pointerEvents!=='none'&&!e.closest('[inert]');
  const text=e=>vis(e)?n(e.innerText):'';
  const acts=new Set(['カートに追加','カートに入れる','予約する','予約購入する','予約注文','再入荷通知を受け取る','再入荷リクエスト','再入荷通知','COMING SOON','販売開始前','販売開始通知','販売開始通知メール','予約受付前']);
  const actionEls=e=>[...e.querySelectorAll('button,a,[role="button"],input[type="submit"]')].filter(x=>vis(x)&&acts.has(n(x.innerText||x.value)));
  const tokens=e=>String(e.innerText||'').split(/\s+/).map(n).filter(Boolean);
  const ids=e=>{
    const out=new Set();
    for(const q of [e,...e.querySelectorAll('a[href],[data-variant-id],[data-id]')]){
      if(!vis(q))continue;
      let id=q.dataset?.variantId||q.dataset?.id||'';
      if(/^[0-9]+$/.test(id))out.add(id);
      if(q.tagName==='A'){
        try{const p=new URL(q.href,location.href);if(p.origin===location.origin&&p.pathname===location.pathname&&p.searchParams.get('variant'))out.add(p.searchParams.get('variant'));}catch{}
      }
    }return out;
  };
  const E=Object.entries(expected).map(([label,v])=>({label,id:String(v.id||''),parts:label.split(' / ')}));
  const colors=[...new Set(E.map(v=>v.parts[0]))];
  const sizes=[...new Set(E.filter(v=>v.parts.length===2).map(v=>v.parts[1]))];
  const root=document.querySelector('main')||document.body;
  const heading=[...root.querySelectorAll('h1')].filter(vis).map(text).filter(Boolean);
  const found={};
  for(const a of actionEls(root)){
    let row=null,identity=null;
    for(let e=a.parentElement,depth=0;e&&e!==root&&depth<9;e=e.parentElement,depth++){
      const ac=actionEls(e);
      // A container with multiple purchase rows is not a row.
      if(ac.length!==1||ac[0]!==a)break;
      const t=tokens(e), cs=colors.filter(c=>t.includes(c)), ss=sizes.filter(s=>t.includes(s));
      let idSet=ids(e);const actualIds=[...idSet].filter(id=>E.some(v=>v.id===id));
      if(actualIds.length>1)break;
      let c=cs.length===1?cs[0]:null;
      if(cs.length>1)break;
      // Some color groups show their heading once above M/L rows. Inspect only
      // the nearest single-color ancestor; never borrow another color's name.
      if(!c&&ss.length===1){
        for(let p=e.parentElement,di=0;p&&p!==root&&di<4;p=p.parentElement,di++){
          const pc=colors.filter(v=>tokens(p).includes(v));
          if(pc.length>1)break;
          if(pc.length===1){c=pc[0];break;}
        }
      }
      const cand=E.filter(v=>v.parts[0]===c&&((v.parts.length===1&&ss.length===0)||(v.parts.length===2&&ss.length===1&&ss[0]===v.parts[1]))&&(!actualIds.length||!v.id||v.id===actualIds[0]));
      if(cand.length!==1)continue;
      if(actualIds.length===1&&cand[0].id&&actualIds[0]!==cand[0].id)continue;
      const line=n(e.innerText);
      if(!/在庫あり|残り\s*[1-9]\d*\s*点|SOLD\s*OUT|在庫なし|在庫切れ|完売|販売開始|予約|COMING SOON/i.test(line))continue;
      row=e;identity=cand[0];break;
    }
    if(!row||!identity)continue;
    const evidence={identity:identity.label,text:text(row),actions:[{label:n(a.innerText||a.value),visible:true,enabled:yes(a)}]};
    if(found[identity.label]&&JSON.stringify(found[identity.label])!==JSON.stringify(evidence))found[identity.label]={conflict:true};
    else if(found[identity.label])found[identity.label]={conflict:true};
    else found[identity.label]=evidence;
  }
  // A still-visible exact colour/size without a recognised action is not an
  // absent SKU. Independently collect possible visible row identity; uncertainty
  // blocks only inferred disappearance, not a directly proven control.
  const visibleLabels=new Set(Object.keys(found));
  const leaves=[...root.querySelectorAll('*')].filter(e=>vis(e)&&![...e.children].some(vis));
  for(const v of E){
    if(visibleLabels.has(v.label))continue;
    const [colour,size]=v.parts;
    for(const leaf of leaves){
      if(!tokens(leaf).includes(colour))continue;
      if(!size){visibleLabels.add(v.label);break;}
      // Only a local single-colour scope can establish a still-present size.
      // If its sizes cannot be read, conservatively preserve all candidates.
      let sawSize=false;
      for(let p=leaf,d=0;p&&p!==root&&d<5;p=p.parentElement,d++){
        const ts=tokens(p),cs=colors.filter(c=>ts.includes(c));
        if(cs.length!==1||cs[0]!==colour)break;
        const ss=sizes.filter(s=>ts.includes(s));
        if(ss.length)sawSize=true;
        if(ss.includes(size)){visibleLabels.add(v.label);break;}
      }
      if(!sawSize)visibleLabels.add(v.label);
      if(visibleLabels.has(v.label))break;
    }
  }
  const dates=[...root.querySelectorAll('time,[class*="metafield-date_time"]')].filter(vis).map(x=>String(x.parentElement.innerText||'').slice(0,300));
  for(const a of actionEls(root))if(/販売開始|発売開始|予約受付開始/.test(text(a)))dates.push(text(a));
  return {heading:heading.length===1?heading[0]:'',rows:found,visibleLabels:[...visibleLabels].sort(),dates,actionCount:actionEls(root).length};
}
"""

def route(handle):
    if not re.fullmatch(r"[A-Za-z0-9_-]+",handle):
        raise ValueError("invalid public handle")
    return BASE+"/products/"+quote(handle,safe="-_")

def catalog(fetch=None):
    """Only public name/handle/variant ID/option/SKU, no inventory values."""
    out={}
    for p in range(1,11):
        url=f"{BASE}/products.json?limit=250&page={p}"
        if fetch is None:
            try:
                with urlopen(Request(url,headers={"Accept":"application/json"}),timeout=20) as r:
                    data=json.load(r)
            except (HTTPError,URLError) as exc:
                raise RuntimeError(f"catalog unavailable; stop brand run: {type(exc).__name__} {str(exc)[:100]}")
        else:data=fetch(url)
        products=data.get("products")
        if not isinstance(products,list) or (p==1 and not products):
            raise RuntimeError("catalog incomplete; stop brand run")
        for x in products:
            h=str(x.get("handle","")); u=route(h)
            if h in out:raise RuntimeError("catalog duplicate; stop brand run")
            vv={}
            for v in x.get("variants",[]):
                label=" / ".join(norm(y) for y in (v.get("option1"),v.get("option2")) if norm(y))
                ident=str(v.get("id",""))
                if not label or not ident.isdigit() or label in vv or v.get("option3"):
                    raise RuntimeError("catalog variant identity ambiguous; stop brand run")
                vv[label]={"id":ident,"sku":str(v.get("sku") or "")}
            if not vv:raise RuntimeError("catalog missing labels; stop brand run")
            out[h]={"title":str(x.get("title","")),"url":u,"variants":vv}
        if len(products)<250:return out
        time.sleep(3)
    raise RuntimeError("catalog pagination incomplete; stop brand run")

def unknown(reason,stop=False):
    return {"page":"UNKNOWN","rows":{},"reason":reason,"stop":stop}

def probe(page,product):
    url=product["url"]
    if urlsplit(url).hostname!=HOST or not re.fullmatch(r"/products/[A-Za-z0-9_-]+",urlsplit(url).path):
        return unknown("invalid route")
    try:
        r=page.goto(url,wait_until="domcontentloaded",timeout=25000)
        if r is None:return unknown("no response",True)
        if r.status in (401,403,429,503):return unknown(f"HTTP {r.status}",True)
        if page.url.rstrip("/")!=url.rstrip("/"):return unknown("redirect")
        t=page.title(); body=page.locator("body").inner_text(timeout=5000)
        if CHALLENGE.search(t+" "+body[:800]):return unknown("access challenge",True)
        if r.status==404:
            if re.search(r"404|not found|見つかりません",t,re.I) and re.search(r"ページ.*見つかりません|お探し.*見つかりません",body):
                return {"page":"DELISTED","rows":{},"reason":"explicit official 404"}
            return unknown("unverified 404")
        if r.status!=200:return unknown(f"HTTP {r.status}")
        # Only a clearly named open-selector control may be clicked; never cart or notify.
        # Current archive contains no selector DOM. Until live confirmation no speculative clicks.
        page.wait_for_timeout(1800)
        a=page.evaluate(ROWS_JS,product["variants"])
        page.wait_for_timeout(1800)
        b=page.evaluate(ROWS_JS,product["variants"])
        if not a.get("heading") or norm(a["heading"])!=norm(product["title"]) or a!=b:
            return unknown("title/controls not stable")
        date=launch_date(b.get("dates",[]),datetime.now(JST))
        rows={k:classify(b.get("rows",{}).get(k),date) for k in product["variants"]}
        controls={}
        for label,v in b.get("rows",{}).items():
            # Only stable, actual public rendered text and actions are retained.
            controls[label]={"identity":str(v.get("identity") or ""),
                             "text":str(v.get("text") or "")[:500],
                             "conflict":v.get("conflict") is True,
                             "actions":[{"label":str(a.get("label") or "")[:120],
                                          "visible":a.get("visible") is True,
                                          "enabled":a.get("enabled") is True}
                                         for a in v.get("actions",[])]}
        known=any(v in KNOWN for v in rows.values())
        visible_labels=set(b.get("visibleLabels",[]))|set(b["rows"])
        return {"page":"LIVE" if known else "UNKNOWN","rows":rows,
                "reason":"two stable rendered buyer controls" if known else "stable controls but no confirmed actual buyability",
                "launch_at":date.isoformat() if date else "",
                "complete_controls":known and bool(b.get("actionCount")) and b["actionCount"]==len(b["rows"]) and all(classify(v,date) in KNOWN for v in b["rows"].values()) and all(rows.get(k) in KNOWN for k in visible_labels),
                "visible_labels":sorted(visible_labels),"control_evidence":controls,
                "action_count":int(b.get("actionCount") or 0)} 
    except Exception as exc:
        return unknown(type(exc).__name__+": "+str(exc)[:100],bool(re.search(r"net::ERR|DNS|timeout",str(exc),re.I)))

def seed_state(seed):
    return {"version":1,"round":0,"catalog_initialized":False,"products":{h:{"identity":v,"stock":{},"absence":0,"missing":{},"last_attempt":0,"baseline":True} for h,v in seed.items()},"pending":{}}

def reconcile(rec,current,obs,complete_catalog,round_no):
    """Pure state transition. Unknown never changes stock. Missing requires 3
    consecutive completed observations; omitted/unobserved route never increments.
    Initial confirmed row is baseline, not a sellout/restock event.
    """
    old=dict(rec.get("stock",{})); resulting=dict(old); events=[]
    if rec.get("last_attempt",-1)>=round_no:return rec,events
    rec=dict(rec); rec["last_attempt"]=round_no
    rec["missing"]=dict(rec.get("missing",{}))
    if obs["page"]=="UNKNOWN" or not complete_catalog:
        rec["absence"]=0;rec["missing"]={};return rec,events
    if obs["page"]=="DELISTED" and current is None:
        rec["absence"]=rec.get("absence",0)+1
        rec["missing"]={}
        if rec["absence"]>=3:
            for label,value in old.items():
                if value in ("BUYABLE","PREORDER"):
                    resulting[label]="SOLD_OUT";events.append((label,"SOLD_OUT","confirmed three explicit 404"))
        rec["stock"]=resulting;return rec,events
    rec["absence"]=0
    if obs["page"]!="LIVE" or current is None:
        rec["missing"]={};return rec,events
    expected=set(current["variants"]); known={k:v for k,v in obs["rows"].items() if v in KNOWN and k in expected}
    fully_verified=bool(expected) and set(known)==expected
    absence_verified=fully_verified and obs.get("complete_controls") is True
    old_visible=set(obs.get("visible_labels",[]))-expected
    # An old variant still shown by the actual controls beats missing catalog metadata.
    for label in old_visible:
        status=obs["rows"].get(label)
        if status not in KNOWN:continue
        before=old.get(label)
        if before in KNOWN and (before=="SOLD_OUT")!=(status=="SOLD_OUT"):
            events.append((label,status,"actual historical variant control transition"))
        resulting[label]=status
    for label,status in known.items():
        before=old.get(label)
        if before in KNOWN and (before=="SOLD_OUT")!=(status=="SOLD_OUT"):
            events.append((label,status,"actual buyer control transition"))
        elif before is None and rec.get("announce_new"):
            events.append((label,"NEW","first verified newly discovered spec"))
        resulting[label]=status
    for label in list(rec["missing"]):
        if label in expected or label in old_visible or not absence_verified:rec["missing"].pop(label,None)
    if absence_verified:
        for label in set(old)-expected-old_visible:
            rec["missing"][label]=rec["missing"].get(label,0)+1
            if rec["missing"][label]>=3 and old[label]!="SOLD_OUT":
                resulting[label]="SOLD_OUT";events.append((label,"SOLD_OUT","three full buyer-page observations with absent spec"))
    else:rec["missing"]={}
    # Identity is historical union; current exact variants used for actual classification.
    previous=rec.get("identity",{})
    rec["identity"]={**current,"variants":{**previous.get("variants",{}),**current["variants"]}}
    rec["stock"]=resulting
    if fully_verified:rec["announce_new"]=True
    return rec,events

def reset_absence_streaks(state):
    """An unavailable/incomplete whole source round breaks consecutive absence."""
    for rec in state.get("products",{}).values():
        rec["absence"]=0
        rec["missing"]={}

def public_observation(handle,info,obs):
    """Exact public official identity and this attempt's actual rendered evidence only."""
    labels=set(info.get("variants",{}))
    controls={}
    for label,v in obs.get("control_evidence",{}).items():
        if label not in labels or not isinstance(v,dict):continue
        controls[label]={"identity":str(v.get("identity") or ""),"text":str(v.get("text") or "")[:500],
                         "conflict":v.get("conflict") is True,
                         "actions":[{"label":str(a.get("label") or "")[:120],"visible":a.get("visible") is True,
                                      "enabled":a.get("enabled") is True} for a in v.get("actions",[]) if isinstance(a,dict)]}
    return {"handle":handle,"url":info["url"],"title":info.get("title",""),
            "official_variants":{label:{"id":str(v.get("id","")),"sku":str(v.get("sku",""))}
                                 for label,v in info.get("variants",{}).items()},
            "observed_at":datetime.now(timezone.utc).isoformat(),
            "page":obs.get("page","UNKNOWN"),"rows":{label:status for label,status in obs.get("rows",{}).items() if label in labels and status in KNOWN|{"UNKNOWN"}},
            "reason":str(obs.get("reason",""))[:200],"launch_at":obs.get("launch_at",""),
            "complete_controls":obs.get("complete_controls") is True,
            "visible_labels":[label for label in obs.get("visible_labels",[]) if label in labels],
            "control_evidence":controls,
            "action_count":int(obs.get("action_count",0)), "stop":obs.get("stop") is True}

def record_buyer_round(state,round_no,latest,totals):
    rows=list(latest.values())
    statuses=[v for r in rows for v in r.get("rows",{}).values()]
    counts={name:sum(r.get("page")==name for r in rows) for name in ("LIVE","DELISTED","UNKNOWN")}
    state["_buyer_page_schedule"]={"round":round_no,"observed_at":datetime.now(timezone.utc).isoformat(),
        "coverage":{**totals,"attempted":len(rows),"live":counts["LIVE"],"delisted":counts["DELISTED"],
                    "unknown_pages":counts["UNKNOWN"],"confirmed_skus":sum(v in KNOWN for v in statuses),
                    "unknown_skus":sum(v=="UNKNOWN" for v in statuses)},
        "latest_evidence":latest}

def failed_source_round(state,reason):
    # Do not overwrite any stock or pending alert. A missed source observation
    # cannot bridge two older absence observations into a new confirmation.
    reset_absence_streaks(state)
    state["round"]=state.get("round",0)+1
    record_buyer_round(state,state["round"],{},{"catalogue_available":False,"reason":reason,
                       "total_known_routes":len(state.get("products",{})),"batch_requested":0,"stopped":True})

def pending_conclusive(ev,obs,rec,current):
    label=ev["label"];status=obs.get("rows",{}).get(label)
    if obs.get("page")=="LIVE":
        if ev["status"]=="NEW" and status in KNOWN:return True
        if ev["status"]==status and status in KNOWN:return True
        # A removed variant has no row after confirmation. Retry an earlier
        # pending sellout only on a fresh complete buyer-control observation
        # that again proves the same exact variant absent.
        if ev["status"]=="SOLD_OUT" and current and obs.get("complete_controls") is True:
            expected=set(current.get("variants",{}))
            known={k for k,v in obs.get("rows",{}).items() if v in KNOWN and k in expected}
            return bool(expected) and known==expected and label not in expected and label not in set(obs.get("visible_labels",[])) and rec.get("missing",{}).get(label,0)>=3
    return ev["status"]=="SOLD_OUT" and obs.get("page")=="DELISTED" and current is None and rec.get("absence",0)>=3

def save_verified_state(path,state):
    tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps(state,ensure_ascii=False,indent=2));tmp.replace(path)

def prepare_formal_round(state,environ,live):
    """A retry/gap/failed run cannot be used as extra absence evidence."""
    if not live:return True
    number=str(environ.get("GITHUB_RUN_NUMBER",""))
    run_id=str(environ.get("GITHUB_RUN_ID",""))
    if not number.isdecimal() or not run_id.isdecimal() or int(number)<=0 or int(run_id)<=0:
        reset_absence_streaks(state)
        state.pop("_disappearance_formal_run",None)
        return True
    number=int(number)
    last=state.get("_disappearance_formal_run",{})
    previous=last.get("number",0)
    if number<=previous or run_id==last.get("id"):return False
    if previous!=number-1:
        reset_absence_streaks(state)
    else:
        for rec in state.get("products",{}).values():
            if rec.get("last_attempt")!=state.get("round"):
                rec["absence"]=0;rec["missing"]={}
    state["_disappearance_formal_run"]={"number":number,"id":run_id}
    return True

def prioritize_formal_targets(state,limit):
    ordered=sorted(state["products"],key=lambda h:(state["products"][h].get("last_attempt",0),h))
    def needs_confirmation(h):
        rec=state["products"][h];stock=rec.get("stock",{})
        return (rec.get("absence",0)>0 and any(v in ("BUYABLE","PREORDER") for v in stock.values())) or any(count>0 and stock.get(label) in ("BUYABLE","PREORDER") for label,count in rec.get("missing",{}).items())
    active=[h for h in ordered if needs_confirmation(h)]
    priority=active[:max(0,limit//2)]
    return (priority+[h for h in ordered if h not in priority])[:limit]

def ambiguous_variant_handles(state,current):
    """Shared official IDs/SKUs across handles are possible aliases, not disappearance evidence."""
    owners={}
    for handle,product in state.get("products",{}).items():
        for v in product.get("identity",{}).get("variants",{}).values():
            for field in ("id","sku"):
                value=str(v.get(field) or "")
                if value:owners.setdefault((field,value),set()).add(handle)
    for handle,product in current.items():
        for v in product.get("variants",{}).values():
            for field in ("id","sku"):
                value=str(v.get(field) or "")
                if value:owners.setdefault((field,value),set()).add(handle)
    return {handle for hs in owners.values() if len(hs)>1 for handle in hs}

def complete_identity_scope(record,current):
    if not current:return False
    prior=record.get("identity",{}).get("variants",{})
    now=current.get("variants",{})
    old_ids={str(v.get("id") or ""):label for label,v in prior.items()}
    current_ids=[str(v.get("id") or "") for v in now.values()]
    if not current_ids or any(not ident.isdecimal() for ident in current_ids) or len(set(current_ids))!=len(current_ids):return False
    # A label renamed/reused under the same public variation ID is not a removal.
    if len(old_ids)!=len(prior):return False
    return all(old_ids.get(str(v.get("id")),label)==label for label,v in now.items())

def main(argv=None):
    p=argparse.ArgumentParser(__doc__)
    p.add_argument("--live",action="store_true")
    p.add_argument("--state",default="reamour_state.json")
    p.add_argument("--probe-only",help="One exact archived public handle; dry-run current DOM preflight, no catalog/state/notifications")
    p.add_argument("--limit",type=int,choices=range(1,MAX_PAGES+1),default=MAX_PAGES)
    args=p.parse_args(argv)
    if args.live and os.environ.get("REAMOUR_RENDERED_RELEASE")!="1":
        raise SystemExit("Live disabled until current official rendered controls pass independent verification")
    seed=json.loads(SEED.read_text())
    if args.probe_only:
        if args.live or args.probe_only not in seed:raise SystemExit("probe-only requires one exact archived public handle and no --live")
        from playwright.sync_api import sync_playwright
        info=seed[args.probe_only]
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            context=browser.new_context(locale="ja-JP",timezone_id="Asia/Tokyo")
            try:result=probe(context.new_page(),info)
            finally:context.close();browser.close()
        print(json.dumps({**public_observation(args.probe_only,info,result),"dry_run":True},ensure_ascii=False));return
    path=Path(args.state)
    state=json.loads(path.read_text()) if path.exists() else seed_state(seed)
    if not prepare_formal_round(state,os.environ,args.live):
        print(json.dumps({'status':'SKIPPED_DUPLICATE_FORMAL_RUN'}));return
    try:current=catalog()
    except Exception as e:
        failed_source_round(state,"catalog unavailable")
        if args.live:save_verified_state(path,state)
        print(json.dumps({"status":"BLOCKED","reason":str(e),"round":state["round"]},ensure_ascii=False));return
    prior_total=state.get("last_catalog_count",len(seed))
    if len(current)<max(1,int(prior_total*.70)):
        failed_source_round(state,"incomplete catalog count")
        if args.live:save_verified_state(path,state)
        print(json.dumps({"status":"UNKNOWN","reason":"incomplete catalog count","round":state["round"]},ensure_ascii=False));return
    round_no=state["round"]+1
    baseline=not state.get("catalog_initialized")
    for h,data in current.items():
        if h not in state["products"]:
            state["products"][h]={"identity":data,"stock":{},"absence":0,"missing":{},"last_attempt":0,"baseline":baseline,"announce_new":not baseline}
    state["catalog_initialized"]=True
    state["last_catalog_count"]=len(current)
    aliases=ambiguous_variant_handles(state,current)
    targets=prioritize_formal_targets(state,args.limit)
    stopped=False; observed=0; conclusive_pending=set();latest_evidence={}
    renderer_reason=""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            context=browser.new_context(locale="ja-JP",timezone_id="Asia/Tokyo")
            page=context.new_page();start=time.monotonic()
            try:
                for h in targets:
                    if time.monotonic()-start>600:break
                    if observed:time.sleep(3)
                    rec=state["products"][h]
                    info=current.get(h) or rec["identity"]
                    # Current + historical identities ensure a still-visible historical variant is not ignored.
                    probe_info={**info,"variants":{**rec["identity"].get("variants",{}),**info["variants"]}}
                    obs=probe(page,probe_info);observed+=1
                    if h in aliases or (current.get(h) and not complete_identity_scope(rec,current[h])):
                        obs={**obs,"complete_controls":False}
                    evidence=public_observation(h,probe_info,obs);latest_evidence[info["url"]]=evidence
                    print(json.dumps(evidence,ensure_ascii=False),flush=True)
                    old_stock=dict(rec.get("stock",{}))
                    rec,events=reconcile(rec,current.get(h),obs,True,round_no)
                    # An inferred single-spec removal is not committed to stock until its
                    # existing notification succeeds. A failed alert must not create a fake restock.
                    for label,status,reason in events:
                        if reason=="three full buyer-page observations with absent spec" and label in old_stock:
                            rec["stock"][label]=old_stock[label]
                    state["products"][h]=rec
                    for label,status,reason in events:
                        key=h+"|"+label
                        ident=rec.get("identity",{}).get("variants",{}).get(label,{})
                        state["pending"][key]={"handle":h,"title":info["title"],"url":info["url"],"label":label,"official_sku":ident.get("sku",""),"status":status,"reason":reason}
                        conclusive_pending.add(key)
                    for key,ev in list(state["pending"].items()):
                        if ev["handle"]!=h:continue
                        if ev.get("reason")=="three full buyer-page observations with absent spec" and ev["label"] in set(obs.get("visible_labels",[])):
                            # This precise variant has reappeared; direct current events supersede old absence.
                            state["pending"].pop(key,None);conclusive_pending.discard(key);continue
                        if pending_conclusive(ev,obs,rec,current.get(h)):
                            conclusive_pending.add(key)
                    if obs.get("stop"):stopped=True;break
            finally:context.close();browser.close()
    except Exception as exc:
        stopped=True;renderer_reason="renderer unavailable: "+type(exc).__name__
        print(json.dumps({"status":"UNKNOWN","reason":renderer_reason},ensure_ascii=False),flush=True)
    state["round"]=round_no
    if stopped or (args.live and not state.get("_disappearance_formal_run")):reset_absence_streaks(state)
    else:
        for rec in state["products"].values():
            if rec.get("last_attempt")!=round_no:
                rec["absence"]=0;rec["missing"]={}
    record_buyer_round(state,round_no,latest_evidence,{"catalogue_available":True,"total_known_routes":len(state["products"]),
                        "batch_requested":len(targets),"stopped":stopped,"reason":renderer_reason})
    if args.live:
        # Only existing approved notification transport/recipient; no store access.
        # Suppress all messages on rate-limit/challenge/network stop.
        if not stopped:
            from darich_monitor import send_email,send_bark
            for key,ev in list(state["pending"].items()):
                if key not in conclusive_pending:continue
                word={"BUYABLE":"补货","PREORDER":"补货","SOLD_OUT":"卖空","NEW":"上新"}[ev["status"]]
                subject=f"【ReAmour】{word} 1个SKU"
                detail=f"<p>{html.escape(ev['title'])}</p><p>{html.escape(ev['official_sku'] or ev['handle'])} / {html.escape(ev['label'])}</p><p><a href=\"{html.escape(ev['url'],quote=True)}\">官网商品</a></p>"
                if send_email(subject,detail):
                    if ev.get("reason")=="three full buyer-page observations with absent spec":
                        state["products"][ev["handle"]]["stock"][ev["label"]]="SOLD_OUT"
                    state["pending"].pop(key);send_bark(subject,detail)
        save_verified_state(path,state)
    print(json.dumps({"status":"STOPPED" if stopped else "DONE","round":round_no,"attempted":observed,"dry_run":not args.live,"pending":len(state["pending"])},ensure_ascii=False))
if __name__=="__main__":main()
