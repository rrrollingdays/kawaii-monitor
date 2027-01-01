"""Safe server-rendered LIZ LISA buyer table, independently cross-checked
against the visible Japanese purchase UI. No stock interfaces or gallery inference."""
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs
from datetime import datetime, timedelta, timezone
import re

VOID = set("area base br col embed hr img input link meta param source track wbr".split())
class Node:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children, self.parts = tag, dict(attrs), parent, [], []
        self.closed = False
    def descendants(self, tag=''):
        for n in self.children:
            if not tag or n.tag == tag:
                yield n
            yield from n.descendants(tag)
    def text(self):
        return ''.join(self.parts).strip()
    def visible(self):
        n = self
        while n:
            a = n.attrs
            cls = set((a.get('class') or '').lower().split())
            style = a.get('style') or ''
            if ('hidden' in a or a.get('aria-hidden') == 'true' or
                cls & {'hidden','hide','d-none','is-hidden'} or re.search(
                    r'\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b',style,re.I)):
                return False
            n = n.parent
        return True
    def enabled(self):
        n=self
        while n:
            a=n.attrs
            if 'disabled' in a or a.get('aria-disabled') == 'true' or 'disabled' in (a.get('class') or '').split():
                return False
            n=n.parent
        return self.visible()

class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root=Node(); self.current=self.root
    def handle_starttag(self,tag,attrs):
        n=Node(tag,attrs,self.current); self.current.children.append(n)
        if tag not in VOID: self.current=n
    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in VOID:self.handle_endtag(tag)
    def handle_endtag(self,tag):
        n=self.current
        while n.parent is not None and n.tag!=tag:n=n.parent
        if n.parent is not None:
            n.closed=True
            self.current=n.parent
    def handle_data(self,data):
        n=self.current
        while n:
            n.parts.append(data); n=n.parent

class PurchaseRows(list):
    absence_complete=False


def parse_liz_purchase_page(html, expected_code, now=None):
    if not re.fullmatch(r'\d+-\d+-\d+',expected_code or ''):
        return []
    tree=Tree();tree.feed(html)
    # Confirm exact identity from product description.
    codes=[]
    visible_codes=[]
    for tr in tree.root.descendants('tr'):
        cells=[c for c in tr.children if c.tag in {'td','th'}]
        if len(cells)==2 and cells[0].text()=='品番':
            codes.append(cells[1].text())
            if tr.visible() and all(c.visible() for c in cells):visible_codes.append(cells[1].text())
    if set(codes)!={expected_code}:return []
    tables=[t for t in tree.root.descendants('table') if
            'FS2_additional_image_tableVariation_table' in (t.attrs.get('class') or '').split()
            and t.visible()]
    if len(tables)!=1:return []
    # Explicit official future sales/appointment term is not sold out. Only
    # genuine visible scheduled sale dates on this exact product qualify.
    start=[]
    for n in tree.root.descendants('span'):
        if 'sellTerms_from' in (n.attrs.get('class') or '').split() and n.visible():
            try:start.append(datetime.strptime(n.text(),'%Y年%m月%d日%H時%M分').replace(tzinfo=timezone(timedelta(hours=9))))
            except ValueError:pass
    now=now or datetime.now(timezone.utc)
    pending=len(set(start))==1 and start[0]>now and any(
        n.visible() and any(mark in n.text() for mark in ('予約受付期間','販売期間'))
        for n in tree.root.descendants('p') if 'sellTerms' in (n.attrs.get('class') or '').split())
    rows={}
    complete=bool(set(visible_codes)=={expected_code} and tables[0].closed and re.search(r'</html\s*>\s*$',html,re.I))
    seen_control_ids=set()
    size=''
    for tr in tables[0].descendants('tr'):
        if not tr.visible():
            if any(c.tag=='td' for c in tr.children):complete=False
            continue
        th=[c for c in tr.children if c.tag=='th']
        if th and th[0].text():size=th[0].text()
        cells=[c for c in tr.children if c.tag=='td']
        if not cells:continue
        if not size:
            complete=False
            continue
        if not cells[0].visible():complete=False
        colour=cells[0].text()
        explicit_out=bool(re.search(r'\s*/\s*SOLD\s*OUT\s*$',colour,re.I))
        if explicit_out:
            colour=re.sub(r'\s*/\s*SOLD\s*OUT\s*$','',colour,flags=re.I).strip()
        if not colour:
            complete=False
            continue
        buys=set();notices=set(); bad=False
        for cell in cells[1:]:
            for n in cell.descendants('input'):
                a=n.attrs
                if not n.enabled() or (a.get('type') or '').lower()!='image':continue
                v=re.fullmatch(r'varno_(\d+_\d+)',a.get('name') or '')
                src=urlsplit(a.get('src') or '').path.rsplit('/',1)[-1]
                if v and src=='AdditionalImageInCartButton.gif' and a.get('alt')=='カートに入れる':
                    buys.add(v[1])
            for n in cell.descendants('a'):
                if not n.enabled():continue
                a=n.attrs; href=urlsplit(a.get('href') or '')
                labels={n.text()}|{i.attrs.get('alt') for i in n.descendants('img') if i.visible()}
                if '入荷お知らせメール' not in labels:continue
                q=parse_qs(href.query)
                if (href.scheme in ('','https') and href.hostname in (None,'www.tokyokawaiilife.jp') and
                    href.path.endswith('/ArrivalInformationEntry.html') and q.get('goods')==[expected_code]
                    and len(q.get('variation',[]))==1 and re.fullmatch(r'\d+_\d+',q['variation'][0])):
                    notices.add(q['variation'][0])
                else:bad=True
        value=(None if bad or (buys and (notices or explicit_out)) or len(buys)>1 or len(notices)>1
               else False if buys else True if notices or explicit_out else None)
        key=(colour,size)
        if (key in rows or value is None or not re.search(r'\(\d{3}\)\s*$',colour)
                or len(buys|notices)>1 or bool((buys|notices)&seen_control_ids)):
            complete=False
        seen_control_ids.update(buys|notices)
        # User has approved reservation stock 5 for actual upcoming products.
        # A conflict/malformed row is still unknown, not upcoming.
        if pending and not bad and not (buys and (notices or explicit_out)) and len(buys)<=1 and len(notices)<=1:
            value=False
        rows[key]=None if key in rows else value
    single_free={s.casefold() for _,s in rows}=={'free'}
    result=PurchaseRows([{'name':c if single_free else f'{c} / {s}','colour':c,'size':s,'sold_out':out,
             'preorder_pending':bool(pending and out is False)}
            for (c,s),out in rows.items()])
    # No absent historical variant is inferred from a scheduled/not-yet-open
    # product, unknown row, partial document, or non-purchase table.
    result.absence_complete=bool(complete and rows and not pending and
                                 all(type(v) is bool for v in rows.values()))
    return result
