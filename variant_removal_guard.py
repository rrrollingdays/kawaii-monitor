"""Conservative removal proof for individually verified buyer options.
No network or notification side effects. Counters only advance on exact complete
healthy product observations from consecutive, distinct formal workflow runs.
"""
import os, re, unicodedata

def norm(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()

def formal_round():
    n, rid = os.getenv("GITHUB_RUN_NUMBER", ""), os.getenv("GITHUB_RUN_ID", "")
    return (int(n), rid) if n.isdigit() and rid.isdigit() and int(n)>0 else None

def advance(previous, current):
    if not current:return []
    history=previous if isinstance(previous,list) else []
    if any(not isinstance(x,list) or len(x)!=2 or type(x[0]) is not int or
           not isinstance(x[1],str) or not x[1].isdigit() for x in history):
        history=[]
    if len(history)>2 or len(set(x[1] for x in history))!=len(history) or any(
        b[0]!=a[0]+1 for a,b in zip(history,history[1:])):
        history=[]
    n,rid=current
    if history:
        if n<=history[-1][0] or any(rid==r[1] for r in history):
            return history
        if n!=history[-1][0]+1:history=[]
    return history+[[n,rid]]

def absent_rows(previous, stocks, current, prior, round_id, *, healthy):
    """Identities are exact canonical supplier colour x size keys, not old stock.
    previous maps canonical keys to proven historical exact local label, stocks
    has only prior stock booleans; current includes every actual visible row,
    including UNKNOWN (None). An old label never becomes historical proof solely
    because a previous boolean exists.
    """
    counts,removed={},[]
    if not healthy or not round_id or not current or any(type(s) is not bool for s in current.values()):
        return counts,removed
    for identity,label in previous.items():
        if identity in current or stocks.get(label) is not False:continue
        runs=advance(prior.get(identity,[]),round_id)
        if len(runs)==3:removed.append((identity,label,runs))
        elif runs:counts[identity]=runs
    return counts,removed

def honey_id(color,size):
    c,s=norm(color),norm(size)
    return c+"\x1f"+s if c and s else None

def liz_size(label):
    s=norm(label).replace(' ','')
    if s in ('f','free','フリー','フリーサイズ','onesize'):return 'free'
    m=re.fullmatch(r'(xs|s|m|l|xl|xxl)サイズ',s)
    return m[1] if m else s

def liz_id(label):
    m=re.fullmatch(r'(.*?)\s*\((\d{3})\)(?:\s*/\s*(.+))?',norm(label))
    if not m or not m[1].strip():return None
    size=liz_size(m[3] or 'free')
    return m[2]+"\x1f"+size
