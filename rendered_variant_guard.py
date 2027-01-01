"""Conservative exact rendered variant disappearance confirmation for GRL and Rosé.
No site requests, stock APIs, notification destinations or seller access.
"""
KNOWN={"BUYABLE","PREORDER","SOLD_OUT"}
POSITIVE={"BUYABLE","PREORDER"}
KEY="_rendered_variant_disappearance"

def formal_run(environ):
    raw=str(environ.get("GITHUB_RUN_NUMBER",""))
    rid=str(environ.get("GITHUB_RUN_ID",""))
    return int(raw) if raw.isdecimal() and int(raw)>0 and rid.isdecimal() and int(rid)>0 else None

def priorities(history,run,limit):
    if not run or history.get("last_run")!=run-1:return []
    routes=history.get("routes",{})
    active=[(route,max((v.get("count",0) for v in rec.get("missing",{}).values() if not v.get("delivered")),default=0))
            for route,rec in routes.items()]
    return [r for r,n in sorted(active,key=lambda x:(-x[1],x[0])) if n>0][:max(0,min(16,limit//2))]

def batch_plan(ordered,start,limit,priority):
    """Priority confirms are inside the normal budget; regular cursor moves only for regular attempts."""
    if not ordered:return []
    regular=ordered[start:]
    pre=[r for r in dict.fromkeys(priority) if r in ordered][:max(0,min(16,limit//2))]
    result=[(r,0) for r in pre];used=set(pre);advance=0
    for route in regular:
        advance+=1
        if route in used:continue
        result.append((route,advance));used.add(route)
        if len(result)>=limit:break
    return result

def advance(history,observations,run,*,healthy,unique_routes,run_id=None):
    """Pure decision: 3 consecutive formal run numbers, and only exact observed prior positives.
    Each current observation is {complete, visible, variants[label]={id,status}}.
    complete requires all current visible options confidently read and uniquely identified.
    Missing rows are never reconstructed, and no status is inferred from stale saved booleans.
    """
    import copy
    out=copy.deepcopy(history or {})
    records=out.setdefault("routes",{})
    if not run or run<=out.get("last_run",0) or (run_id and out.get("last_run_id")==run_id):return out,[]
    consecutive=out.get("last_run")==run-1
    out["last_run"]=run
    if run_id:out["last_run_id"]=run_id
    confirmed=[]
    for route, rec in records.items():
        if not healthy or not consecutive or route not in unique_routes or route not in observations:
            # Preserve delivered tombstones until exact label reappears.
            rec["missing"]={k:v for k,v in rec.get("missing",{}).items() if v.get("delivered")}
    for route,obs in observations.items():
        owner=obs.get("owner")
        if route not in unique_routes or not owner:continue  # an alias can be the same seller product
        rec=records.setdefault(route,{"owner":owner,"actual":{},"missing":{}})
        if rec.get("owner")!=owner:
            rec={"owner":owner,"actual":{},"missing":{}};records[route]=rec
        actual=rec.setdefault("actual",{});missing=rec.setdefault("missing",{})
        visible=set(obs.get("visible",[]));variants=obs.get("variants",{})
        exact={label:row for label,row in variants.items() if row.get("id") and row.get("status") in KNOWN and label in visible}
        # An exact fresh row, even on an otherwise partial healthy observation, is valid direct history.
        if not healthy:continue
        complete=obs.get("complete") is True and bool(visible) and set(exact)==visible
        for label,row in exact.items():
            actual[label]={"id":row["id"],"status":row["status"],"run":run}
        for label in list(missing):
            if label in visible or (not complete and not missing[label].get("delivered")):missing.pop(label,None)
        if not complete:continue
        for label,previous in actual.items():
            if label in visible or previous.get("status") not in POSITIVE:continue
            old=missing.get(label,{})
            if old.get("delivered"):continue
            count=old.get("count",0)+1 if consecutive and old.get("last_run")==run-1 else 1
            missing[label]={"count":count,"last_run":run,"id":previous["id"],"delivered":False}
            if count>=3:confirmed.append((route,label,previous["id"]))
    return out,confirmed

def mark_delivered(history,route,label,identity,run):
    row=history.get("routes",{}).get(route,{}).get("missing",{}).get(label,{})
    if row.get("id")!=identity or row.get("count",0)<3 or row.get("last_run")!=run:return False
    row["delivered"]=True
    return True
