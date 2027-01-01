#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
amerge. (P&M OFFICIAL ONLINE STORE, onlinestore.pandm.co.jp) 卖空/补货/上新/折扣监控
- P&M 自研 ASP.NET 站，CloudFront 地域封锁，需在 GitHub Actions(海外IP)运行
- 列表页 /shop/goods/search.aspx?brand=amerge&search=x&p=N 翻页拿全部 gID（SKU级，品番+色+码）
- 实际公开购买页读取准确品番、可见颜色尺码及购买/到货通知控件；隐藏库存字段不作依据
- 每个商品(gID)是独立SKU，货号=品番，变体=颜色尺码
- 邮件 + Bark 通知（微信停用，Gmail 不接收）
- 首轮仅建基线不推送
"""
import sys, os, re, json, smtplib, logging, ssl, time, html as htmlmod
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit, parse_qs
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from delist_html_evidence import fetch_evidence, evidence_kind
from amerge_purchase_page import parse_amerge_purchase_page
from sku_absence_guard import advance_variant_absence, formal_workflow_run
from liz_purchase_page import Tree

BASE = "https://onlinestore.pandm.co.jp"
BRAND = BASE + "/shop/brand/amerge"
LIST_URL = BASE + "/shop/goods/search.aspx?brand=amerge&search=x&p={page}"
DETAIL_URL = BASE + "/shop/g/{gid}/"
# Nine verified historical public buyer routes absent from the current catalogue.
# These are exact original official URLs, not inferred variants or stock values.
HISTORICAL_ROUTES = {
    "g2506391030012002": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506391030012002/",
    "g2506207890108902": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506207890108902/",
    "g2506427890020602": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506427890020602/",
    "g2506207890082002": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506207890082002/",
    "g2506207890090902": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506207890090902/",
    "g2506201030030602": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506201030030602/",
    "g2506207890062302": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506207890062302/",
    "g2506297890050702": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506297890050702/",
    "g2506207890010802": "https://onlinestore.pandm.co.jp/shop/amerge/g/g2506207890010802/",
}

def detail_url(gid, info=None):
    actual=_catalogue_path(gid,(info or {}).get("buyer_url"))
    return HISTORICAL_ROUTES.get(gid) or actual or DETAIL_URL.format(gid=gid)

def include_historical_routes(catalogue, previous):
    """Keep the real catalogue separate from historical route coverage.

    The latter is not evidence of a currently listed product. Preserve old
    metadata if available; an unlisted route never invents a new price.
    """
    items = dict(catalogue)
    for gid in HISTORICAL_ROUTES:
        if gid in items:
            continue
        old = previous.get(gid, {})
        if not isinstance(old, dict):
            old = {}
        items[gid] = {"gid": gid, "name": old.get("name", ""),
                      "variation": old.get("variation", ""),
                      "price": old.get("price", 0), "image": old.get("image", "")}
    return items

SMTP_SERVER = "smtp.gmail.com"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")
BLOCKED_EMAILS = {"rrrollingdays@gmail.com"}

def resolve_recipients():
    rcp = [x.strip() for x in EMAIL_TO.split(",") if x.strip()]
    rcp = [x for x in rcp if x.lower() not in BLOCKED_EMAILS]
    if not rcp and SMTP_USER:
        rcp = [SMTP_USER]
    return rcp

SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
ENABLE_WECHAT = False
BARK_URL = os.environ.get("BARK_URL", "").rstrip("/")
REQUEST_TIMEOUT = 25
PAGE_DELAY = 1.5
DETAIL_DELAY = 0.5
MAX_PAGES = 8
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/amerge_pm_state.json")
ACCESS_RESTRICTED = False

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("monitor")

# ======================== 通知 ========================
def send_email(subject, body_html):
    recipients = resolve_recipients()
    if not SMTP_USER or not SMTP_PASSWORD or not recipients:
        return False
    msg = MIMEMultipart("alternative")
    msg["From"] = SMTP_USER; msg["To"] = ", ".join(recipients); msg["Subject"] = subject
    msg.attach(MIMEText(re.sub(r'<[^>]+>', '', body_html), "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    ctx = ssl.create_default_context()
    for attempt in range(2):
        for port in [587, 465]:
            try:
                if port == 587:
                    with smtplib.SMTP(SMTP_SERVER, 587, timeout=25) as s:
                        s.ehlo(); s.starttls(context=ctx); s.ehlo()
                        s.login(SMTP_USER, SMTP_PASSWORD)
                        s.sendmail(SMTP_USER, recipients, msg.as_string())
                else:
                    with smtplib.SMTP_SSL(SMTP_SERVER, 465, context=ctx, timeout=25) as s:
                        s.login(SMTP_USER, SMTP_PASSWORD)
                        s.sendmail(SMTP_USER, recipients, msg.as_string())
                logger.info(f"邮件已发送: {subject} | 收件人: {', '.join(recipients)}")
                return True
            except Exception as e:
                logger.warning(f"端口{port}失败: {type(e).__name__}: {e}")
        if attempt == 0:
            logger.warning("587/465 两端口均失败，8s 后整体重试")
            time.sleep(8)
    logger.error("邮件发送失败（重试后仍失败）")
    return False

def send_wechat(title, desp):
    if not ENABLE_WECHAT or not SERVERCHAN_KEY:
        return False
    url = f"https://sctapi.ftqq.com/{SERVERCHAN_KEY}.send"
    data = urlencode({"title": title[:32], "desp": desp}).encode("utf-8")
    try:
        with urlopen(Request(url, data=data, method="POST"), timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 0:
                logger.info(f"微信推送已发送: {title}")
                return True
    except Exception as e:
        logger.error(f"微信推送失败: {e}")
    return False

def send_bark(title, desp):
    if not BARK_URL:
        logger.warning("Bark 未配置，跳过")
        return False
    text = re.sub(r"<[^>]+>", "", desp)
    text = text.replace("**", "").replace("### ", "")[:900]
    payload = {"title": title[:60], "body": text, "group": "kawaii-monitor", "level": "timeSensitive"}
    try:
        req = Request(BARK_URL, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json; charset=utf-8"})
        with urlopen(req, timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 200:
                logger.info(f"Bark 推送已发送: {title}")
                return True
            logger.error(f"Bark 推送失败: {r.get('message')}")
    except Exception as e:
        logger.error(f"Bark 推送失败: {e}")
    return False

def _event_desp(events, heading):
    desp = f"### {heading}\n\n"
    for e in events:
        code_line = f"- 货号(品番): {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**\n{code_line}- 变体: {e.get('sku', '')}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _rows(events, price_col=False):
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        code_html = f'<br><span style="color:#999;font-size:12px;">货号(品番): {e["code"]}</span>' if e.get("code") else ""
        if price_col:
            last = f'<td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt","")} ¥{e["new_price"]:,}</td>'
        else:
            last = f'<td style="padding:8px;border:1px solid #ddd;">{e.get("sku","")}</td>'
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code_html}</td>{last}<td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    return rows

def notify_events(events):
    if not events:
        return set()
    delivered=set()
    by = {}
    for e in events:
        by.setdefault(e["type"], []).append(e)

    # 上新
    if by.get("NEW"):
        ev = by["NEW"]
        subject = f"🆕 [amerge] 上新: {ev[0]['product_name']}（货号{ev[0]['code']}）" if len(ev)==1 else f"🆕 [amerge] {len(ev)} 个商品上新"
        title = f"[amerge]上新:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[amerge]{len(ev)}个上新"
        body = f'<html><body><h2 style="color:#e67e22;">🆕 [amerge] 上新通知</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if send_email(subject, body) is True:
            delivered.add("NEW")
            send_wechat(title, _event_desp(ev, "[amerge] 上新通知")); send_bark(title, _event_desp(ev, "[amerge] 上新通知"))
    # 补货
    if by.get("RESTOCK"):
        ev = by["RESTOCK"]
        subject = f"📦 [amerge] 补货: {ev[0]['product_name']}（货号{ev[0]['code']}） - {ev[0]['sku']}" if len(ev)==1 else f"📦 [amerge] {len(ev)} 个SKU补货"
        title = f"[amerge]补货:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[amerge]{len(ev)}个SKU补货"
        body = f'<html><body><h2 style="color:#27ae60;">📦 [amerge] 补货通知</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if send_email(subject, body) is True:
            delivered.add("RESTOCK")
            send_wechat(title, _event_desp(ev, "[amerge] 补货通知")); send_bark(title, _event_desp(ev, "[amerge] 补货通知"))
    # 卖空
    if by.get("SOLD_OUT"):
        ev = by["SOLD_OUT"]
        subject = f"🚨 [amerge] 卖空: {ev[0]['product_name']}（货号{ev[0]['code']}） - {ev[0]['sku']}" if len(ev)==1 else f"🚨 [amerge] {len(ev)} 个SKU卖空"
        title = f"[amerge]卖空:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[amerge]{len(ev)}个SKU卖空"
        body = f'<html><body><h2 style="color:#e74c3c;">🚨 [amerge] 卖空告警</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if send_email(subject, body) is True:
            delivered.add("SOLD_OUT")
            send_wechat(title, _event_desp(ev, "[amerge] 卖空告警")); send_bark(title, _event_desp(ev, "[amerge] 卖空告警"))
    # 折扣
    if by.get("SALE"):
        ev = by["SALE"]
        subject = f"📉 [amerge] 折扣: {ev[0]['product_name']}（货号{ev[0]['code']}） -{ev[0]['discount']}" if len(ev)==1 else f"📉 [amerge] {len(ev)} 个商品折扣"
        title = f"[amerge]折扣:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[amerge]{len(ev)}个折扣"
        body = f'<html><body><h2 style="color:#c0392b;">📉 [amerge] 折扣</h2><table style="border-collapse:collapse;">{_rows(ev, price_col=True)}</table></body></html>'
        if send_email(subject, body) is True:
            delivered.add("SALE")
            send_wechat(title, _event_desp(ev, "[amerge] 折扣")); send_bark(title, _event_desp(ev, "[amerge] 折扣"))
    # 回调
    if by.get("PRICE_UP"):
        ev = by["PRICE_UP"]
        subject = f"📈 [amerge] 回调: {ev[0]['product_name']}（货号{ev[0]['code']}） +{ev[0]['discount']}" if len(ev)==1 else f"📈 [amerge] {len(ev)} 个商品回调"
        title = f"[amerge]回调:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[amerge]{len(ev)}个回调"
        body = f'<html><body><h2 style="color:#27ae60;">📈 [amerge] 价格回调</h2><table style="border-collapse:collapse;">{_rows(ev, price_col=True)}</table></body></html>'
        if send_email(subject, body) is True:
            delivered.add("PRICE_UP")
            send_wechat(title, _event_desp(ev, "[amerge] 回调")); send_bark(title, _event_desp(ev, "[amerge] 回调"))

    return delivered


def flush_buyer_outbox(state):
    queue=state.get("_event_outbox",[])
    if queue:
        eligible={tuple(x) for x in state.get("_buyer_sku_absence_ready",[])}
        ready=[e for e in queue if not e.get("_sku_absence_variant") or
               (e.get("code"),e.get("sku"),e.get("_sku_absence_variant")) in eligible]
        if ready:
            sent=notify_events(ready)
            sent_ids={id(e) for e in ready if e.get("type") in sent}
            state["_event_outbox"]=[e for e in queue if id(e) not in sent_ids]
            save_state(state)


# ======================== 抓取与解析 ========================
def fetch_html(url, retries=2, base_delay=4):
    global ACCESS_RESTRICTED
    if ACCESS_RESTRICTED:
        raise RuntimeError("official access restricted this round")
    for attempt in range(1,retries+1):
        try:
            req=Request(url,headers=BASE_HEADERS)
            with urlopen(req,timeout=REQUEST_TIMEOUT) as resp:
                if resp.geturl()!=url:
                    raise RuntimeError("unexpected public page redirect")
                return resp.read().decode("utf-8",errors="strict")
        except HTTPError as exc:
            if exc.code in (401,403,429):
                ACCESS_RESTRICTED=True
                raise
            if exc.code not in (500,502,503) or attempt>=retries:raise
            time.sleep(base_delay*attempt)
        except Exception:
            if attempt>=retries or ACCESS_RESTRICTED:raise
            time.sleep(base_delay*attempt)


def _catalogue_path(gid, url):
    if not re.fullmatch(r"g\d{16}", gid or "") or not isinstance(url, str):
        return ""
    expected={BASE+"/shop/g/"+gid+"/", BASE+"/shop/amerge/g/"+gid+"/"}
    return url if url in expected else ""


def _catalogue_page(html, page):
    """Require visible explicit mutually consistent public pager evidence."""
    tree=Tree();tree.feed(html)
    def has(node, cls):
        return cls in (node.attrs.get("class") or "").split()
    def rendered(node):
        if not node.visible():return False
        while node is not None:
            if node.tag in {"template","script","noscript"}:return False
            node=node.parent
        return True
    def nodes(root, cls, tag=""):
        return [x for x in root.descendants(tag) if has(x,cls) and rendered(x)]
    def single(root, cls, tag=""):
        found=nodes(root,cls,tag)
        return found[0] if len(found)==1 and found[0].closed else None
    def link_page(url, expected):
        if not isinstance(url,str):return False
        p=urlsplit(url)
        q=parse_qs(p.query)
        return (not p.scheme and not p.netloc and p.path=="/shop/goods/search.aspx" and not p.fragment
                and q=={"brand":["amerge"],"p":[str(expected)],"search":["x"],"ps":["40"]})
    if not re.search(r"</html\s*>\s*$",html,re.I):
        return None
    if not all(x in html for x in ("block-goods-list--sale-items","block_list_personalize")):
        return None
    pagers=[]
    for loc in ("top","bottom"):
        p=single(tree.root,"block-goods-list--pager-"+loc)
        if p is None:return None
        t,scope,current=(single(p,k) for k in ("pager-total","pager-scope","pager-current"))
        if any(x is None for x in (t,scope,current)):return None
        total=re.fullmatch(r"(\d[\d,]*)\s*件",t.text())
        bounds=re.fullmatch(r"(\d[\d,]*)\s*[～〜]\s*(\d[\d,]*)\s*件表示",scope.text())
        if not total or not bounds or current.text().strip()!=str(page):return None
        n=int(total.group(1).replace(",",""));a,b=(int(x.replace(",","")) for x in bounds.groups())
        if n<=0 or a!=(page-1)*40+1 or b!=min(n,page*40) or b<a:return None
        nxt=nodes(p,"pager-next");last=nodes(p,"pager-last")
        if b<n:
            if len(nxt)!=1 or len(last)!=1:return None
            nl=[x for x in nxt[0].descendants("a") if x.visible()]
            ll=[x for x in last[0].descendants("a") if x.visible()]
            if len(nl)!=1 or len(ll)!=1 or nl[0].attrs.get("rel")!="next":return None
            if not link_page(nl[0].attrs.get("href"),page+1) or not link_page(ll[0].attrs.get("href"),(n+39)//40):return None
        elif nxt or last or any(x.visible() and x.attrs.get("rel")=="next" for x in p.descendants("a")):
            return None
        pagers.append((n,a,b))
    if pagers[0]!=pagers[1]:return None
    listing=single(tree.root,"block-goods-detail-j--items","ul")
    if listing is None:return None
    cards=nodes(listing,"block-goods-detail-j--goods","dl")
    links=nodes(listing,"js-enhanced-ecommerce-image","a")
    n,a,b=pagers[0]
    if len(cards)!=b-a+1 or len(links)!=len(cards):return None
    out={}
    for card in cards:
        link=single(card,"js-enhanced-ecommerce-image","a")
        name=single(card,"js-enhanced-ecommerce-goods-name","a")
        brand=single(card,"block-goods-detail-j--goods-brand")
        if any(x is None for x in (link,name,brand)) or brand.text().strip()!="amerge.":return None
        href=link.attrs.get("href","")
        match=re.fullmatch(r"/shop/(?:amerge/)?g/(g\d{16})/",href)
        if not match or name.attrs.get("href")!=href or name.attrs.get("data-brand")!="amerge.(amerge)":return None
        gid=match.group(1)
        if gid in out:return None
        out[gid]=BASE+href
    return {"total":n,"first":a,"last":b,"routes":out}


def discover_gids():
    """翻页收集全部商品 gID 与列表页信息（名称/变体/价格/图片）"""
    global SKU_ABSENCE_CATALOGUE_COMPLETE
    SKU_ABSENCE_CATALOGUE_COMPLETE=False
    items = {}
    total=None
    healthy_chain=True
    for p in range(1, MAX_PAGES + 1):
        h = fetch_html(LIST_URL.format(page=p))
        cards = []
        proof=_catalogue_page(h,p)
        for m in re.finditer(r'<a href="(/shop/(?:amerge/)?g/(g\d{16})/)"[^>]*class="js-enhanced-ecommerce-image"', h):
            gid = m.group(2)
            href=BASE+m.group(1)
            # Admit newly recognized branded routes only from positively
            # identified visible catalogue rows. Known historical pins remain
            # independently covered even if the catalogue is deficient.
            if "/shop/amerge/" in m.group(1) and (not proof or proof["routes"].get(gid)!=href):
                continue
            seg = h[m.start():m.start()+2500]
            nm = re.search(r'js-enhanced-ecommerce-goods-name"[^>]*>([^<]+)<', seg)
            vm = re.search(r'js-enhanced-ecommerce-variation-name">([^<]*)<', seg)
            pm = re.search(r'￥([\d,]+)', seg)
            im = re.search(r'data-src="([^"]+/img/goods/[^"]+)"', seg)
            cards.append({
                "gid": gid,
                "buyer_url": BASE+m.group(1),
                "name": htmlmod.unescape(nm.group(1).strip()) if nm else "",
                "variation": htmlmod.unescape(vm.group(1).strip()) if vm else "",
                "price": int(pm.group(1).replace(",", "")) if pm else 0,
                "image": BASE + im.group(1) if im and im.group(1).startswith("/") else (im.group(1) if im else ""),
            })
        # 去重（列表页每个 gID 唯一）
        new = 0
        for c in cards:
            if c["gid"] not in items:
                items[c["gid"]] = c; new += 1
        logger.info(f"列表页 p={p}: {len(cards)} 卡片, {new} 新, 累计 {len(items)}")
        routes={c["gid"]:c["buyer_url"] for c in cards}
        if (proof is None or len(routes)!=len(cards) or new!=len(cards) or
                (proof is not None and (routes!=proof["routes"] or (total is not None and total!=proof["total"])))):
            healthy_chain=False
        if proof is not None and total is None:total=proof["total"]
        if healthy_chain and proof and proof["last"]==total and len(items)==total:
            SKU_ABSENCE_CATALOGUE_COMPLETE=True
            break
        if not cards or new==0:
            break
        time.sleep(PAGE_DELAY)
    return items

def parse_detail(gid, info=None):
    # Exact public Japanese buyer purchase controls only. No v_stock fields.
    html=fetch_html(detail_url(gid,info))
    evidence={}
    code,rows=parse_amerge_purchase_page(html,gid,evidence)
    if info is not None:
        info["_actual_sku_rows"]=evidence
    if code and info is not None and gid in HISTORICAL_ROUTES and not info.get("name"):
        tree = Tree()
        tree.feed(html)
        names = [n.text() for n in tree.root.descendants("h1") if n.visible()
                 and "block-goods-name--text" in (n.attrs.get("class") or "").split()]
        info["name"] = names[0] if len(names) == 1 and names[0] else code
    return code,{r["name"]:r["buyable"] for r in rows if type(r["buyable"]) is bool}


def probe_delisted(candidate):
    global ACCESS_RESTRICTED
    if ACCESS_RESTRICTED:return "UNKNOWN"
    # All historical representative GIDs for the same true item number must
    # explicitly disappear. A single deleted color cannot delist a product.
    for url in candidate["urls"]:
        status, final, body = fetch_evidence(url, BASE_HEADERS)
        if status in (401,403,429):
            ACCESS_RESTRICTED=True
            return "UNKNOWN"
        verdict = evidence_kind("amerge", url, status, final, body)
        if verdict != "DELISTED":
            return "UNKNOWN"
    # Cross-check the official exact item-number search to catch a previously
    # unseen color/size URL even when the main listing changed.
    query_url = BASE + "/shop/goods/search.aspx?" + urlencode(
        {"brand": "amerge", "search": "x", "keyword": candidate["code"]})
    status, final, body = fetch_evidence(query_url, BASE_HEADERS)
    if status in (401,403,429):
        ACCESS_RESTRICTED=True
        return "UNKNOWN"
    parsed = urlsplit(final)
    if (status != 200 or parsed.hostname != urlsplit(BASE).hostname
            or parsed.path != "/shop/goods/search.aspx"
            or parse_qs(parsed.query).get("keyword") != [candidate["code"]]
            or 'block-search-goods--header' not in body
            or 'block-goods-list--sale-items' not in body
            or 'block_list_personalize' not in body):
        return "UNKNOWN"
    cards = re.findall(r'href=["\'](?:https://onlinestore\.pandm\.co\.jp)?/shop/(?:amerge/)?g/(g\d+)/', body)
    if any(gid.startswith("g" + candidate["code"]) for gid in cards):
        return "LIVE"
    # Search absence only corroborates all explicit historical detail errors.
    return "DELISTED"


def candidate_styles(previous, current_items):
    groups = {}
    for gid, old in previous.items():
        if gid.startswith("_") or not isinstance(old, dict):
            continue
        code = old.get("hinban", "")
        if not re.fullmatch(r"\d{12}", code) or not gid.startswith("g" + code):
            continue
        stocks = old.get("stocks", {})
        # Historical labels locate exact old product rows only; neither old
        # interface-derived availability nor previous all-sold-out state is
        # evidence of current buyer availability. Every exact historical item
        # with real labelled SKU records may need a disappearance review.
        historical = [sku for sku,value in stocks.items() if sku and type(value) is bool]
        if not historical:
            continue
        group = groups.setdefault(code, {"code": code, "name": old.get("name", code),
            "url": detail_url(gid,old), "urls": [], "skus": []})
        group["urls"].append(detail_url(gid,old))
        group["skus"].extend(historical)
    # Even an unparsed listed sibling protects the whole item against delisting.
    active_codes = {code for code in groups
                    if any(gid.startswith("g" + code) for gid in current_items)}
    return {code: group for code, group in groups.items()
            if code not in active_codes and group["skus"]}


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return {}

def save_state(state):
    tmp=STATE_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(state,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(tmp,STATE_FILE)


def main():
    global ACCESS_RESTRICTED, SKU_ABSENCE_CATALOGUE_COMPLETE
    ACCESS_RESTRICTED=False
    SKU_ABSENCE_CATALOGUE_COMPLETE=False
    if "--test-notify" in sys.argv:
        url = DETAIL_URL.format(gid="g2706501030010902")
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】giselle lace ribbon tops", "code": "270650103001", "sku": "M BLACK", "url": url, "image": ""},
            {"type": "RESTOCK", "product_name": "【测试-补货】candy ribbon 3piece setup", "code": "260624789022", "sku": "M MINT GREEN", "url": url, "image": ""},
            {"type": "NEW", "product_name": "【测试-上新】laceup cherie tops", "code": "260650195004", "sku": "M IVORY", "url": url, "image": ""},
            {"type": "SALE", "product_name": "【测试-折扣】mary tulle rib setup", "code": "260624103018", "sku": "M GRAY", "url": url, "image": "", "new_price": 15950, "discount": "50%", "compare_txt": "~~¥31,900~~ →"},
        ])
        return

    try:
        items = discover_gids()
    except Exception:
        logger.exception("商品目录读取失败，保留旧状态")
        invalidate_round(load_state(), save_state)
        return
    if not items:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        invalidate_round(load_state(), save_state)
        return

    prev = load_state()
    catalogue = items  # Only genuine list discovery protects absent detail routes.
    items = include_historical_routes(catalogue, prev)
    logger.info("额外历史实际购买页: %s", len(set(items) - set(catalogue)))
    seen = set(prev.get("_seen", []))
    product_states = {k: v for k, v in prev.items() if not k.startswith("_")}
    if not seen and product_states:
        seen = set(product_states.keys())
    is_baseline = not product_states

    confirmed = confirmed_keys(prev)
    recovered_skus = set()
    stock_events_seen=set()
    current = {}
    events = []
    actual_sku_samples={}
    actual_stock_rows={}
    for i, (gid, info) in enumerate(items.items()):
        if ACCESS_RESTRICTED:break
        try:
            hinban, stocks = parse_detail(gid, info)
        except Exception as exc:
            logger.warning("Amerge官方实际购买页读取失败，保留旧状态 %s: %s",gid,exc)
            if ACCESS_RESTRICTED:break
            time.sleep(DETAIL_DELAY)
            continue
        if not stocks or not re.fullmatch(r"\d{12}", hinban) or not gid.startswith("g" + hinban):
            # 详情页无库存字段，跳过该 gID，避免误判卖空
            logger.warning(f"无库存字段，跳过: {gid} {info['name']}")
            time.sleep(DETAIL_DELAY); continue
        actual_sku_samples[gid]=info.get("_actual_sku_rows",{})
        actual_stock_rows[gid]=dict(stocks)
        url = detail_url(gid,info)
        prev_info = prev.get(gid, {})
        prev_stocks = prev_info.get("stocks", {}) if isinstance(prev_info, dict) else {}
        # Unobserved/ambiguous variants retain their prior state.
        cur = {"name": info["name"], "variation": info["variation"], "hinban": hinban,
               "price": info["price"], "image": info["image"], "buyer_url": url, "stocks": {**prev_stocks,**stocks},
               "buyer_verified_skus": sorted(set(prev_info.get("buyer_verified_skus",[]))|set(stocks))}
        current[gid] = cur

        # 上新
        if gid not in seen:
            seen.add(gid)
            if not is_baseline and hinban not in confirmed and gid not in HISTORICAL_ROUTES:
                first_sku = next(iter(stocks.keys()), info["variation"])
                events.append({"type": "NEW", "product_name": info["name"], "code": hinban, "sku": first_sku, "url": url, "image": info["image"]})
                logger.info(f"🆕 上新: {info['name']} ({hinban})")

        # 卖空/补货
        if not is_baseline and (prev_stocks or hinban in confirmed):
            for sn, available in stocks.items():
                was = False if hinban in confirmed else prev_stocks.get(sn)
                if type(was) is not bool:continue
                if hinban in confirmed:
                    if (hinban, sn) in recovered_skus:
                        continue
                    recovered_skus.add((hinban, sn))
                if available and not was and (hinban,sn,"RESTOCK") not in stock_events_seen:
                    stock_events_seen.add((hinban,sn,"RESTOCK"))
                    events.append({"type": "RESTOCK", "product_name": info["name"], "code": hinban, "sku": sn, "url": url, "image": info["image"]})
                    logger.info(f"📦 补货: {info['name']} - {sn}")
                elif not available and was and (hinban,sn,"SOLD_OUT") not in stock_events_seen:
                    stock_events_seen.add((hinban,sn,"SOLD_OUT"))
                    events.append({"type": "SOLD_OUT", "product_name": info["name"], "code": hinban, "sku": sn, "url": url, "image": info["image"]})
                    logger.info(f"🚨 卖空: {info['name']} - {sn}")

        # 折扣/回调
        if not is_baseline and prev_info.get("price"):
            old_price = prev_info["price"]; new_price = info["price"]
            if new_price and new_price != old_price:
                if new_price > old_price:
                    rise = round((new_price / old_price - 1) * 100)
                    if rise >= 2:
                        events.append({"type": "PRICE_UP", "product_name": info["name"], "code": hinban, "sku": info["variation"], "url": url, "image": info["image"], "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →"})
                        logger.info(f"📈 回调: {info['name']} ¥{old_price:,}→¥{new_price:,}")
                else:
                    discount = round((1 - new_price / old_price) * 100)
                    if discount >= 2:
                        events.append({"type": "SALE", "product_name": info["name"], "code": hinban, "sku": info["variation"], "url": url, "image": info["image"], "new_price": new_price, "discount": f"{discount}%", "compare_txt": f"¥{old_price:,} →"})
                        logger.info(f"📉 折扣: {info['name']} ¥{old_price:,}→¥{new_price:,}")
        time.sleep(DETAIL_DELAY)

    logger.info(f"本轮扫描完成: {len(current)} 个商品, {len(events)} 个变化")

    # 兜底：保留未扫到的旧状态
    final_state = {k: v for k, v in prev.items() if k.startswith("_")}
    for gid, cur in current.items():
        final_state[gid] = cur
    for gid, old in prev.items():
        if not gid.startswith("_") and gid not in current and isinstance(old, dict) and old.get("stocks"):
            final_state[gid] = old
    final_state["_seen"] = sorted(seen)
    # One logical variant per exact 12-digit product. Every known same-code
    # alias must have a healthy complete and identical actual matrix; a hidden
    # or unobserved historical route must prevent absence inference.
    code_gids={}
    for gid in set(product_states)|set(items):
        if re.fullmatch(r"g\d{16}",gid):
            code_gids.setdefault(gid[1:13],set()).add(gid)
    groups={code:[code] for code in code_gids}
    old_labels={code:set().union(*(set(product_states.get(gid,{}).get("stocks",{})) for gid in gids))
                for code,gids in code_gids.items()}
    samples={}
    for code,gids in code_gids.items():
        observations=[actual_sku_samples.get(gid,{}) for gid in gids]
        matrices=[o.get("present",{}) for o in observations]
        complete=(SKU_ABSENCE_CATALOGUE_COMPLETE and not ACCESS_RESTRICTED
                  and any(gid in catalogue for gid in gids)
                  and bool(matrices) and bool(matrices[0])
                  and all(o.get("healthy") for o in observations)
                  and all(m==matrices[0] for m in matrices))
        samples[code]={"healthy":bool(complete),"present":matrices[0] if complete else {}}
    sku_absence, absences=advance_variant_absence(prev.get("_buyer_sku_absence",{}),samples,groups,old_labels,formal_workflow_run())
    final_state["_buyer_sku_absence"]=sku_absence
    ready_absence=set()
    for code,rows in absences.items():
        for label,variant in rows.items():
            old_gids=[gid for gid in sorted(code_gids[code])
                      if type(product_states.get(gid,{}).get("stocks",{}).get(label)) is bool]
            prior_values={product_states[gid]["stocks"][label] for gid in old_gids}
            if not old_gids or len(prior_values)!=1:
                continue
            ready_absence.add((code,label,variant))
            for gid in old_gids:
                if gid in final_state:
                    final_state[gid]={**final_state[gid],"stocks":{**final_state[gid]["stocks"],label:False}}
            if not is_baseline and prior_values=={True}:
                gid=old_gids[0]
                info=final_state[gid]
                events.append({"type":"SOLD_OUT","product_name":info["name"],"code":code,
                               "sku":label,"url":detail_url(gid,info),"image":info.get("image",""),
                               "_sku_absence_variant":variant})
    # A formerly absent variation can reappear with an explicit exact OUT
    # button; the undelivered event is then freshly confirmed by that button.
    for gid,rows in actual_stock_rows.items():
        for label,value in rows.items():
            vid=actual_sku_samples.get(gid,{}).get("observed",{}).get(label)
            if value is False and vid:
                ready_absence.add((gid[1:13],label,vid))
    final_state["_buyer_sku_absence_ready"]=[list(x) for x in sorted(ready_absence)]
    # A positively observed opposite result cancels stale unsent synthetic OUT.
    # A skipped or incomplete observation must not send it or erase it.
    present_buyable={(gid[1:13],label) for gid,rows in actual_stock_rows.items()
                     for label,value in rows.items() if value is True}
    if not is_baseline and not ACCESS_RESTRICTED:
        reconcile_delists(prev, final_state,
                          live_keys={info["hinban"] for info in current.values()},
                          candidates=candidate_styles(product_states, catalogue),
                          probe=probe_delisted, send_email=send_email, brand="amerge",
                          logger=logger, max_probes=6)
    else:
        if ACCESS_RESTRICTED:invalidate_round(final_state,lambda st:final_state.update(st))
    prior_queue=[e for e in prev.get("_event_outbox",[])
                 if not e.get("_sku_absence_variant") or (e.get("code"),e.get("sku")) not in present_buyable]
    final_state["_event_outbox"]=prior_queue+([] if is_baseline else events)
    save_state(final_state)
    flush_buyer_outbox(final_state)
    logger.info(f"状态已保存（共 {len(final_state)-1} 个商品，已见 {len(seen)} 个）")

if __name__ == "__main__":
    main()
