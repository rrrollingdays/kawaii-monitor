"""Amerge exact immutable buyer-page purchase rows only; never inspect v_stock fields."""
import re
from urllib.parse import urlsplit,parse_qs
from liz_purchase_page import Tree

def has(n,c):
    return c in (n.attrs.get("class") or "").split()

def parse_amerge_purchase_page(html,gid,evidence=None):
    if not re.fullmatch(r"g\d{16}",gid or ""):return "",[]
    code=gid[1:13];tree=Tree();tree.feed(html)
    identity=[n.text().strip().lstrip("：:").strip() for n in tree.root.descendants("dd") if n.attrs.get("id")=="spec_goods" and n.visible()]
    brand=[n.text().strip().lstrip("：:").strip().lower() for n in tree.root.descendants("dd") if n.attrs.get("id")=="spec_brand" and n.visible()]
    if set(identity)!={code} or set(brand)!={"amerge."}:return "",[]
    results={}
    for row in tree.root.descendants("div"):
        if not (has(row,"block-color-size-with-cart--color-line") or has(row,"block-color-size-with-cart--size-line")) or not row.visible():continue
        # Shoes use additional size-line siblings within the same exact colour item-box.
        box=row.parent
        if box is None or not has(box,"block-color-size-with-cart--item-box"):continue
        colours=[n.text() for n in box.descendants("div") if has(n,"block-goods-variation-color--name") and n.visible()]
        if len(set(colours))!=1 or not colours[0]:continue
        colour=colours[0]
        # Actual size control and immediately following buyer actions within one
        # colour line. Hidden input fields are never read.
        sections=[]
        for child in row.children:
            if has(child,"block-color-size-with-cart--size-item-term"):
                if child.visible():sections.append([child,[]])
            elif sections:
                sections[-1][1].append(child)
        for size_node,children in sections:
            text=size_node.text()
            parts=re.split(r"\s*[／/]\s*",text,maxsplit=1)
            if len(parts)!=2:continue
            size,label=parts[0].strip(),parts[1].strip()
            if not size:continue
            buys=set();notes=set();bad=False
            for child in children:
                for n in [child,*child.descendants()]:
                    if not n.enabled():continue
                    if n.tag=="button" and has(n,"block-variation-add-cart--btn"):
                        vid=re.fullmatch(r"variation_cart_button_(\d{16})",n.attrs.get("id",""))
                        if not vid or not vid[1].startswith(code):bad=True;continue
                        if n.text() in ("カートに入れる","予約する","予約注文する"):buys.add(vid[1])
                        else:bad=True
                    elif n.tag=="a" and has(n,"block-goods-variation-arrival-notice--btn"):
                        href=urlsplit(n.attrs.get("href",""));q=parse_qs(href.query)
                        vid=q.get("goods",[])
                        if href.path.endswith("/shop/customer/backorder.aspx") and len(vid)==1 and re.fullmatch(r"\d{16}",vid[0]) and vid[0].startswith(code) and n.text()=="再入荷リクエスト":
                            notes.add(vid[0])
                        else:bad=True
            positive=bool(re.match(r"在庫あり|残り\s*[1-9]\d*\s*個|残りわずか|予約販売|予約受付中",label))
            negative=label.startswith("在庫なし") or label.startswith("SOLD OUT")
            value=None;variant=""
            if not bad and len(buys)==1 and not notes and positive and not negative:value=True;variant=next(iter(buys))
            if not bad and len(notes)==1 and not buys and negative and not positive:value=False;variant=next(iter(notes))
            key=f"{size}_{colour}"
            results[key]={"name":key,"colour":colour,"size":size,"buyable": value,"variant":variant,"label":label} if key not in results else {"name":key,"colour":colour,"size":size,"buyable":None,"variant":"","label":"conflict"}
    if evidence is not None:
        relevant=[n for n in tree.root.descendants("div")
                  if has(n,"block-color-size-with-cart--size-item-term")]
        vals=list(results.values())
        complete=(bool(relevant) and len(relevant)==len(vals)
                  and all(n.visible() for n in relevant)
                  and all(type(r["buyable"]) is bool and r["variant"] and r["name"] for r in vals)
                  and len({r["variant"] for r in vals})==len(vals))
        evidence.update({"healthy":bool(complete),
                         "present":{r["name"]:r["variant"] for r in vals} if complete else {},
                         "observed":{r["name"]:r["variant"] for r in vals if type(r["buyable"]) is bool and r["variant"]}})
    return code,list(results.values())
