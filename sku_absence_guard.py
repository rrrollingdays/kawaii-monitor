"""Conservative withdrawal of one historical, UI-verified variant on an otherwise LIVE item.
Pure state transition; no network, notification or seller access. Three distinct
consecutive successful workflow run numbers are required, not local retries.
"""
import os
import re
import unicodedata
from dataclasses import dataclass

@dataclass(frozen=True)
class WorkflowRun:
    stream: str
    number: int
    identity: str

def formal_workflow_run(env=None):
    e=os.environ if env is None else env
    stream=e.get("GITHUB_WORKFLOW_REF","")
    number=e.get("GITHUB_RUN_NUMBER","")
    identity=e.get("GITHUB_RUN_ID","")
    if not stream or not re.fullmatch(r"[1-9]\d*",number) or not re.fullmatch(r"[1-9]\d*",identity):
        return None
    return WorkflowRun(stream,int(number),identity)

def label_key(v):
    return " / ".join(" ".join(unicodedata.normalize("NFKC",p).strip().split()).casefold() for p in str(v).split("/"))

def advance_variant_absence(previous, samples, groups, historical_labels, run):
    """samples[url] = {healthy, present: {visible label: immutable actual ID}}.
    groups[url] = all same-product official aliases, historical + current.
    historical_labels[url] = exact previous stock labels; never use stock values here.
    Result carries only confirmed, freshly absent labels. No hidden data used.
    """
    previous=previous or {}
    # No formal workflow identity => no absence decision and no counter migration.
    if run is None:
        return dict(previous),{}
    old_ids=previous.get("identities",{})
    old_records=previous.get("records",{})
    identities={url:dict(rows) for url,rows in old_ids.items()}
    records={}
    absent={}
    for url, before in old_ids.items():
        allowed=set(historical_labels.get(url,()))
        aliases=groups.get(url,())
        # Only a complete same-product alias group can establish absence.
        healthy=bool(aliases) and all(samples.get(a,{}).get("healthy") for a in aliases)
        all_present=[(label,vid) for a in aliases for label,vid in samples.get(a,{}).get("present",{}).items()]
        for label,vid in before.items():
            if label not in allowed or not isinstance(vid,str) or not vid or not healthy:
                continue
            # Presence by label or immutable ID (including renamed label) protects
            # this row. ID disagreement cannot count as disappearance.
            if any(label_key(l)==label_key(label) or i==vid for l,i in all_present):
                continue
            # Multiple historical aliases owning this exact label are ambiguous
            # without a separate canonical notification identity. Preserve them.
            if any(a!=url and (any(label_key(l)==label_key(label) or i==vid
                       for l,i in old_ids.get(a,{}).items())
                       or any(label_key(l)==label_key(label) for l in historical_labels.get(a,())))
                   for a in aliases):
                continue
            old=old_records.get(url,{}).get(label,{})
            same=(old.get("stream")==run.stream and old.get("variant")==vid)
            if same and old.get("number")==run.number and old.get("run_id")==run.identity:
                # A rerun of one workflow cannot add a confirmation.
                count=old.get("count",0)
            elif same and old.get("number")==run.number-1 and old.get("run_id")!=run.identity:
                count=min(3,int(old.get("count",0))+1)
            else:
                count=1
            records.setdefault(url,{})[label]={"variant":vid,"count":count,"stream":run.stream,
                     "number":run.number,"run_id":run.identity}
            if count>=3:
                absent.setdefault(url,{})[label]=vid
    # Add only identities observed in a complete, healthy buyer page. Legacy
    # booleans and absent IDs do not seed evidence. Do not replace an existing
    # label identity after conflict; remove it and require a later healthy baseline.
    for url,sample in samples.items():
        if not sample.get("healthy"):
            continue
        target=identities.setdefault(url,{})
        prior_targets=dict(target)
        for label,vid in sample.get("present",{}).items():
            renamed=[l for l,i in prior_targets.items() if i==vid and label_key(l)!=label_key(label)]
            changed=[l for l,i in prior_targets.items() if label_key(l)==label_key(label) and i!=vid]
            if renamed or changed:
                for old_label in set(renamed+changed+[label]):
                    target.pop(old_label,None)
                    records.get(url,{}).pop(old_label,None)
                    absent.get(url,{}).pop(old_label,None)
                # Do not assign the new identity in a conflict/rename round.
                continue
            target[label]=vid
    return {"identities":identities,"records":records},absent
