#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Belle Charme 日本 PAL CLOSET 商品/SKU/库存/价格独立监控。
列表唯独发现货号，详情页是库存与公开售价的真相源。
首次完整扫描静默建立基线；抓取异常无法推断库存变化。
仅真实日本官方不展示提示连续三轮才发送整款下架待复核。
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit
from pal_buyer_evidence import read_buyer_page, merge_history, reset_round, ScanBlocked, close_browser
from html import unescape

# curl_cffi（TLS 指纹伪装）：GitHub Actions 数据中心 IP 被 Palcloset 按 IP+TLS 指纹
# 降级渲染——返回 title 正常但无 SKU 区块的页面版本（失败率曾达 62-64%）。
# 用 impersonate="chrome124" 模拟真 Chrome 的 TLS/JA3 指纹可恢复完整页面。
try:
    from curl_cffi import requests as _creq
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

# ======================== 配置 ========================
BASE_URL = "https://www.palcloset.jp"
BRAND = "bellecharme"
BRAND_NAME = "Belle Charme"
LIST_URL = f"{BASE_URL}/display/display/?mode=zSearch&b={BRAND}&stock=0&g=1&type=01"
MAX_PAGES = 30            # 独立抓取所有目录页；达到上限视为未完整，禁止提交
REQUEST_TIMEOUT = 25
LIST_PAGE_DELAY = 3      # 列表页翻页间隔
ITEM_DELAY = 1.2         # 详情页请求间隔（0.4s 会触发网站限流，返回拦截页导致解析为空）
MAX_ITEM_FAILURE_RATE = 0.30   # 一轮内详情页失败率超 30% → 本轮作废
ITEM_FAIL_CONFIRM = 3    # 连续 3 轮官方明确不展示，发送一次下架复核通知
ITEM_OK = "OK"
ITEM_TRANSIENT = "TRANSIENT"
ITEM_UNAVAILABLE = "UNAVAILABLE"

SMTP_SERVER = "smtp.gmail.com"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")


# —— 邮件收件人黑名单 ——
# rrrollingdays@gmail.com 不再接收任何监控邮件（其他收件人不受影响）。
# 过滤后若无有效收件人，不发送，保留待通知。
BLOCKED_EMAILS = {"rrrollingdays@gmail.com"}

def resolve_recipients():
    rcp = [x.strip() for x in EMAIL_TO.split(",") if x.strip()]
    rcp = [x for x in rcp if x.lower() not in BLOCKED_EMAILS]
    return rcp
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
ENABLE_WECHAT = False     # 微信推送总开关（当前停用，改为 True 恢复）
BARK_URL = os.environ.get("BARK_URL", "").rstrip("/")
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/bellecharme_state.json")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("bellecharme-monitor")

# ======================== 网络请求 ========================
def explicit_unavailable(html):
    """PAL 日本商品页的明确不展示提示；不从 JS 模板或空 SKU 推断。"""
    visible = re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>|<!--.*?-->', '', html, flags=re.I | re.S)
    visible = unescape(re.sub(r'<[^>]+>', '', visible))
    visible = re.sub(r'\s+', '', visible)
    return "この商品は売り切れなどの理由により表示しておりません。" in visible

def same_japan_item(requested, final):
    a, b = urlsplit(requested), urlsplit(final)
    return (a.scheme == b.scheme == "https" and a.hostname == b.hostname == "www.palcloset.jp"
            and a.path.startswith("/display/item/") and a.path == b.path)

def fetch_url(url):
    # 优先 curl_cffi：模拟 Chrome 124 的 TLS/JA3 指纹，防范按客户端指纹的反爬（当前虽是改版误判，保留作纵深防御）
    if HAS_CURL_CFFI:
        r = _creq.get(url, impersonate="chrome124", timeout=REQUEST_TIMEOUT,
                      headers={"Accept-Language": "ja,en;q=0.9",
                               "Accept": "text/html,application/xhtml+xml,*/*"})
        if r.status_code >= 400:
            # PAL 明确下架页实测返回 404，不能把所有 404 都当成下架。
            if r.status_code in (404, 410) and same_japan_item(url, str(r.url)) and explicit_unavailable(r.text):
                return r.text
            raise HTTPError(url, r.status_code, f"HTTP {r.status_code}", None, None)
        if explicit_unavailable(r.text) and not same_japan_item(url, str(r.url)):
            raise ValueError("非原商品详情页，不采用下架提示")
        return r.text
    # 兜底：本机无 curl_cffi 时走 urllib
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        "Accept-Language": "ja,en;q=0.9",
        "Accept": "text/html,*/*"
    })
    try:
        with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if explicit_unavailable(body) and not same_japan_item(url, resp.geturl()):
                raise ValueError("非原商品详情页，不采用下架提示")
            return body
    except HTTPError as e:
        if e.code in (404, 410) and same_japan_item(url, e.geturl()):
            body = e.read().decode("utf-8", errors="replace")
            if explicit_unavailable(body):
                return body
        raise

def fetch_url_with_retry(url, retries=3, base_delay=2):
    for attempt in range(1, retries + 1):
        try:
            return fetch_url(url)
        except HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(f"{e.code} 限流，{delay}s 后重试 ({attempt}/{retries})")
                time.sleep(delay)
                continue
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))
                continue
            raise

# ======================== PAL 目录与详情 ========================
def html_text(value):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", value))).strip()

def catalog_page(html, page):
    """复用 PAL 已验证 stock=0（所有库存）+g=1（单货号）的目录结构。"""
    count=re.search(r'<p class="top">\s*すべて\s*\(([\d,]+)\)\s*</p>',html)
    if not count:
        raise ValueError("目录未确认全库存筛选及总数")
    total=int(count.group(1).replace(",",""))
    start=html.find('id="item_list"')
    if start<0:
        raise ValueError("缺商品目录区")
    end=html.find("<!-- ページング -->",start)
    if end<0:
        end=html.find('class="pager_wrap"',start)
    if end<0:
        end=html.find("<!-- SilverEgg",start)
    if end<0:
        raise ValueError("缺目录分页边界")
    area=html[start:end]
    pager=re.search(r'<p class="pager_number">([\s\S]*?)</p>',html[end:])
    if pager:
        current=re.search(r'<a [^>]*class="on"[^>]*id="(\d+)"',pager.group(1))
        if not current or int(current.group(1))!=page:
            raise ValueError(f"目录分页身份不一致：{page}")
    elif page>1:
        raise ValueError("缺分页身份")
    goods={}
    card_count=0
    for match in re.finditer(r'href="/display/item/([^/?"]+)/\?cl=(\d+)',area):
        card_count+=1
        gid=match.group(1)
        anchor_end=area.find("</a>",match.start())
        if anchor_end<0:
            raise ValueError(f"目录商品卡片缺失: {gid}")
        block=area[match.start():anchor_end]
        dl=re.search(r"&#39;items&#39;: \[(\{.*?\})\]",block)
        if not dl:
            raise ValueError(f"目录商品缺失分析字段: {gid}")
        raw=dl.group(1).replace("&#39;", "'")
        pairs=dict(re.findall(r"'(\w+)':'([^']*)'",raw))
        name=unescape(pairs.get("item_name","")).strip()
        brand=re.sub(r"\s+","",pairs.get("item_brand","")).lower()
        if not name or brand not in (BRAND,"ベルシャルム"):
            raise ValueError(f"目录商品身份或名称不符: {gid}")
        im=re.search(r'data-src="([^"]+)"',block)
        image=unescape(im.group(1)) if im else ""
        goods.setdefault(gid,{"name":name,"image":image,
                              "url":f"{BASE_URL}/display/item/{gid}/?b={BRAND}"})
    return goods,total,card_count

def parse_list_page(html):
    return catalog_page(html,1)[0]

def fetch_list_goods():
    result={}
    page_count=None
    first_total=None
    card_sum=0
    for page in range(1,MAX_PAGES+1):
        html=fetch_url_with_retry(f"{LIST_URL}&p={page}")
        goods,total,cards=catalog_page(html,page)
        if not goods or cards<1:
            raise ValueError(f"第 {page} 页目录未能验证")
        if page==1:
            first_total=total
            page_count=(total+cards-1)//cards
            if total<10 or page_count>MAX_PAGES or page_count<1:
                raise ValueError("目录总数/页数异常")
        elif total!=first_total:
            raise ValueError("扫描期间目录总数变动，下一轮重新扫描")
        card_sum+=cards
        result.update(goods)
        logger.info("目录第 %d/%d 页：%d 张卡片，累计 %d 个货号，总 %d",page,page_count,cards,len(result),first_total)
        if page==page_count:
            break
        time.sleep(LIST_PAGE_DELAY)
    if card_sum!=first_total or len(result)!=first_total:
        # g=1 应为每个货号一张卡片；不同页面重复/缺失不得作为完整目录。
        raise ValueError(f"目录覆盖未确认：卡片 {card_sum}，去重 {len(result)}，官方总数 {first_total}")
    return result

def parse_item_page(html, expected_gid=None):
    colors = [(m.start(),html_text(m.group(1))) for m in re.finditer(r'cart_pic__desc__color">カラー：([^<]+)</p>',html)]
    dls = [(m.start(),m.group(0)) for m in re.finditer(r'<dl class="[^"]*clearfix f_wrap[^"]*"[^>]*>.*?</dl>',html,re.S)]
    if not dls:
        return {},0
    skus = {}
    color = ""
    ci = 0
    for pos,dl in dls:
        while ci < len(colors) and colors[ci][0] < pos:
            color = colors[ci][1]
            ci += 1
        sku_m = re.search(r'name="shopSkuCd" value="(\d+)"',dl)
        if not sku_m:
            continue # JS 模板，不是有效 SKU
        dt = re.search(r'<dt>(.*?)</dt>',dl,re.S)
        if not dt:
            return {},0
        gid_m = re.search(r'name="parteGoodsId"\s+value="([^"]+)"',dl)
        if expected_gid and (not gid_m or gid_m.group(1) != expected_gid):
            return {},0
        row_brand = re.search(r'data-item_brand="([^"]+)"',dl)
        if expected_gid and row_brand and re.sub(r"\s+","",unescape(row_brand.group(1))).lower() not in (BRAND,"ベルシャルム"):
            return {},0
        dt_text = html_text(dt.group(1))
        if "/" not in dt_text or not color:
            return {},0
        size, hint = map(str.strip,dt_text.split("/",1))
        raw_hint = re.sub(r"\s+","",hint)
        # 店舗お取寄せ即使带购物车也不可用；以该行状态而非全页帮助文本判断。
        if raw_hint.startswith(("店舗お取寄せ","店舗お取り寄せ","在庫なし","売り切れ","完売","SOLDOUT","残り0点")):
            state = "OUT"
        elif raw_hint.startswith(("販売前","販売開始前","販売予定","COMINGSOON","予約受付前","予約開始前")):
            state = "UPCOMING"
        elif raw_hint.startswith(("在庫あり","残りわずか","残り","在庫僅少","予約")):
            state = "OK"
        else:
            # 未知状态不可从空块或未知提示推断有货/售罄；整款留旧。
            return {},0
        price = re.search(r'name="parteGoodsSalePrice"\s+value="(\d+)"',dl)
        if not price:
            # 兼容商品级统一价格字段；实际官网此字段为含税公开售价。
            price = re.search(r'name="parteGoodsSalePrice"\s+value="(\d+)"',html)
        shipping = re.search(r'<span class="deliveryplan">(.*?)</span>',dt.group(1),re.S)
        opening = re.search(r'<div class="sales_before">.*?<span>(.*?)</span>',dl,re.S)
        row = {"variant":color,"size":size,"state":state,"stock_hint":hint,
               "price":int(price.group(1)) if price else 0,
               "shipping": html_text(shipping.group(1)) if shipping else "",
               "opens_at_jst":html_text(opening.group(1)) if opening else ""}
        sid = sku_m.group(1)
        if sid in skus and skus[sid] != row:
            return {},0
        skus[sid] = row
    return skus,next((r["price"] for r in skus.values() if r["price"]),0)

def fetch_item_state(gid):
    skus, price, status = read_buyer_page(f"{BASE_URL}/display/item/{gid}/?b={BRAND}", gid)
    if status == "LIVE":
        return skus, price, ITEM_OK
    if status == "DELISTED":
        return None, 0, ITEM_UNAVAILABLE
    return None, 0, ITEM_TRANSIENT

# ======================== 通知 ========================
def send_email(subject, body_html):
    recipients = resolve_recipients()
    if not SMTP_USER or not SMTP_PASSWORD or not recipients:
        logger.warning("邮件配置不完整，跳过")
        return False
    msg = MIMEMultipart("alternative")
    msg["From"] = SMTP_USER
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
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
                logger.info(f"邮件已发送: {subject} | 收件人数: {len(recipients)}")
                return True
            except Exception as e:
                logger.warning(f"端口{port}失败: {type(e).__name__}: {e}")
        if attempt == 0:
            logger.warning("587/465 两端口均失败，8s 后整体重试")
            time.sleep(8)
    logger.error("邮件发送失败（重试后仍失败）")
    return False

def send_wechat(title, desp):
    # 微信推送已停用（Server酱）。如需恢复，把 ENABLE_WECHAT 改回 True 即可。
    if not ENABLE_WECHAT:
        return False
    if not SERVERCHAN_KEY:
        logger.warning("Server酱未配置，跳过")
        return False
    url = f"https://sctapi.ftqq.com/{SERVERCHAN_KEY}.send"
    data = urlencode({"title": title[:32], "desp": desp}).encode("utf-8")
    try:
        with urlopen(Request(url, data=data, method="POST"), timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 0:
                logger.info(f"微信推送已发送: {title}")
                return True
            logger.error(f"微信推送失败: {r.get('message')}")
    except Exception as e:
        logger.error(f"微信推送失败: {e}")
    return False

def send_bark(title, desp):
    if not BARK_URL:
        logger.warning("Bark 未配置，跳过")
        return False
    m = re.search(r'src="([^"]+)"', desp)
    image_url = m.group(1) if m else ""
    text = re.sub(r"<[^>]+>", "", desp)
    text = text.replace("**", "").replace("### ", "")[:900]
    payload = {"title": title[:60], "body": text, "group": "kawaii-monitor", "level": "timeSensitive"}
    if image_url:
        payload["image"] = image_url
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

def _event_rows(events, color):
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:{color};font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    return rows

def _event_desp(events):
    desp = ""
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp


TYPE_LABEL = {
    "NEW_PRODUCT": "新商品上新",
    "NEW_SKU": "SKU上新",
    "SOLD_OUT": "SKU卖空",
    "RESTOCK": "SKU补货",
    "OPEN": "SKU补货（首次开售/预约开放）",
    "SALE": "降价/折扣",
    "PRICE_UP": "涨价/价格回调",
    "DELISTED": "日本官网整款下架（待复核）",
}
TYPE_ICON = {"NEW_PRODUCT":"🆕","NEW_SKU":"🆕","SOLD_OUT":"🚨","RESTOCK":"📦","OPEN":"📦","SALE":"📉","PRICE_UP":"📈","DELISTED":"⚠️"}

def make_event(kind,gid,info,sku,**extra):
    return {"type":kind,"product_name":info.get("name",gid),"sku":sku,
            "number":gid,"url":info.get("url",f"{BASE_URL}/display/item/{gid}/?b={BRAND}"),
            "image":info.get("image",""),"time":datetime.now().isoformat(),**extra}

def notify_events(events):
    """按事件类型独立发送并返回未成功邮件的事件，不让静默丢信。
    微信直接推送沿用原品牌默认停用；折扣朋友圈由主控邮件线处理。
    """
    pending = []
    for kind,label in TYPE_LABEL.items():
        batch = [e for e in events if e["type"] == kind]
        if not batch:
            continue
        icon = TYPE_ICON[kind]
        if len(batch)==1:
            e=batch[0]
            subject=f"{icon} [belle charme] {label}: {e['product_name']}（货号{e['number']}）"
            if kind in ("NEW_SKU","SOLD_OUT","RESTOCK","OPEN"):
                subject += f" - {e['sku']}"
        else:
            unit = "款" if kind in ("NEW_PRODUCT","DELISTED","SALE","PRICE_UP") else "个"
            subject=f"{icon} [belle charme] {len(batch)} {unit}{label}"
        desc = f"### [{BRAND_NAME}] {label}\n\n"
        rows=[]
        for e in batch:
            item=dict(e)
            if kind in ("SALE","PRICE_UP"):
                item["sku"] = (f"{e['sku']}：¥{e['old_price']:,} → ¥{e['new_price']:,} "
                               f"（{e['discount']}%，含税公开价）")
            rows.append(item)
        if kind == "DELISTED":
            desc += f"日本官网连续 {ITEM_FAIL_CONFIRM} 轮明确商品不展示；以下为历史规格，仅供待复核，不是逐SKU卖空。\n\n"
        if kind in ("SALE","PRICE_UP"):
            desc += "仅公开销售价变化，不代表需要会员或购物车领取的优惠券，也不推断折扣截止时间。\n\n"
        body = f'<html><body><h2>{icon} [{BRAND_NAME}] {label}</h2><p>{desc}</p><table style="border-collapse:collapse;">{_event_rows(rows,"#c0392b" if kind in ("SOLD_OUT","SALE","DELISTED") else "#27ae60")}</table></body></html>'
        desc += _event_desp(rows)
        if not send_email(subject,body):
            pending.extend(batch)
            continue
        send_wechat(subject,desc)
        send_bark(subject,desc)
    return pending

# ======================== 状态管理 ========================
def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        state=json.load(f)
    if not isinstance(state,dict):
        raise ValueError("非法状态文件")
    return state

def save_state(state):
    tmp = STATE_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(state,f,ensure_ascii=False,indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,STATE_FILE)

def sku_label(s):
    return f"{s.get('variant','')} / {s.get('size','')}".strip(" /")

def main():
    prev=load_state()
    try:
        list_goods = fetch_list_goods()
    except Exception:
        reset_round(prev, save_state)
        raise
    prev_goods=prev.get("_goods",{})
    seen_goods=set(prev.get("_seen_goods",prev_goods))
    first_run=not (seen_goods or prev_goods)
    unavailable_count=dict(prev.get("_unavailable_count",{}))
    delisted=set(prev.get("_delisted",[]))
    old_pending=prev.get("_pending_events",[])
    # 已在基线看到但当时详情失败的款，恢复后不误发新品。
    targets=sorted(set(list_goods)|seen_goods)
    logger.info("%s：本轮 %d 款（目录 %d 个去重货号）", "首次静默建基线" if first_run else BRAND_NAME,len(targets),len(list_goods))
    events=[]
    new_goods={}
    prices=dict(prev.get("_prices",{}))
    failed_ids=[]
    unavailable_ids=[]
    newly_unavailable=0
    consecutive=0
    for i,gid in enumerate(targets,1):
        old_item=prev_goods.get(gid,{})
        info=list_goods.get(gid) or old_item or prev.get("_last_catalog",{}).get(gid,{})
        try:
            skus, price, status=fetch_item_state(gid)
        except ScanBlocked:
            reset_round(prev, save_state)
            logger.warning("真实购买页验证受阻，停止本轮；不发通知、不改库存")
            return
        if status != ITEM_OK:
            # 保留完整旧历史；只有明确原页面三轮不展示才报警。
            if old_item:
                new_goods[gid]=old_item
            if status == ITEM_UNAVAILABLE and gid not in list_goods:
                consecutive=0
                unavailable_ids.append(gid)
                if gid not in delisted:
                    newly_unavailable+=1
                unavailable_count[gid]=min(ITEM_FAIL_CONFIRM,unavailable_count.get(gid,0)+1)
                if not first_run and unavailable_count[gid]>=ITEM_FAIL_CONFIRM and gid not in delisted and old_item:
                    labels=[f"{sku_label(s)} (SKU {sid})" for sid,s in old_item.get("skus",{}).items()]
                    events.append(make_event("DELISTED",gid,info,"；".join(labels) or "无历史规格"))
                    delisted.add(gid)
            else:
                unavailable_count.pop(gid,None)
                failed_ids.append(gid)
                consecutive+=1
                if consecutive>=3:
                    logger.warning("连续失败 3 款，冷却 45 秒")
                    time.sleep(45)
                    consecutive=0
            if (len(failed_ids)+newly_unavailable)/len(targets)>MAX_ITEM_FAILURE_RATE:
                reset_round(prev, save_state)
                raise RuntimeError("详情异常率超阈值，保留旧基线，不发通知")
            time.sleep(ITEM_DELAY)
            continue
        consecutive=0
        unavailable_count.pop(gid,None)
        was_delisted=gid in delisted
        delisted.discard(gid)
        if price:
            prices[gid]=price
        old_skus=old_item.get("skus",{})
        # 保留未再次出现的旧SKU作历史，不能从缺行推断卖空，也不误报重现为新增。
        merged={sid:dict(s,missing=True) for sid,s in old_skus.items() if sid not in skus}
        price_groups={}
        if not first_run and gid not in seen_goods and not old_item:
            events.append(make_event("NEW_PRODUCT",gid,info,"；".join(sku_label(s) for s in skus.values())))
        for sid,s in skus.items():
            old=old_skus.get(sid)
            current=dict(s)
            if old and not current.get("price"):
                current["price"]=old.get("price",0)
            if not first_run and old_item:
                if old is None:
                    events.append(make_event("NEW_SKU",gid,info,sku_label(s),sku_id=sid))
                elif old.get("state")=="UPCOMING" and s["state"]=="OK":
                    events.append(make_event("OPEN",gid,info,sku_label(s),sku_id=sid))
                elif (old.get("state")=="OUT" or was_delisted) and s["state"] in ("OK","UPCOMING"):
                    events.append(make_event("RESTOCK",gid,info,sku_label(s),sku_id=sid))
                elif old.get("state") in ("OK","UPCOMING") and s["state"]=="OUT":
                    events.append(make_event("SOLD_OUT",gid,info,sku_label(s),sku_id=sid))
                if old and old.get("price") and s.get("price") and old["price"]!=s["price"]:
                    p0,p1=old["price"],s["price"]
                    change=abs((p1-p0)*100/p0)
                    if change >= 2:
                        price_groups.setdefault((p0,p1),[]).append(sku_label(s))
            merged[sid]=current
        # 同一货号、相同原价/新价合并通知；不同颜色价不混。
        for (p0,p1),labels in price_groups.items():
            kind="SALE" if p1<p0 else "PRICE_UP"
            change=round((p1-p0)*100/p0,1)
            label="全规格" if len(labels)==len(skus) else "；".join(labels)
            events.append(make_event(kind,gid,info,label,old_price=p0,new_price=p1,discount=f"{change:+g}"))
        new_goods[gid]={"name":info.get("name",gid),"url":info.get("url",f"{BASE_URL}/display/item/{gid}/?b={BRAND}"),
                        "image":info.get("image",""),"skus":merged}
        time.sleep(ITEM_DELAY)
    if (len(failed_ids)+newly_unavailable)/len(targets)>MAX_ITEM_FAILURE_RATE:
        reset_round(prev, save_state)
        raise RuntimeError("详情异常率超阈值，保留旧基线，不发通知")
    if first_run:
        # 基线必须有至少10款健康详情；不将任何已发现历史款误当做次轮新品。
        if len(new_goods)<10:
            raise RuntimeError("首次扫描健康详情不足10款")
        seen_goods |= set(list_goods)
        pending=[]
        logger.info("静默基线已建立，首轮不推送")
    else:
        pending=old_pending+events
    seen_goods |= set(new_goods)
    summary={"observed_at":datetime.now().astimezone().isoformat(),
             "catalog_products":len(list_goods),
             "target_products":len(targets),
             "parsed_products":len(targets)-len(failed_ids)-len(unavailable_ids),
             "current_catalog_skus":sum(len([s for s in new_goods.get(gid,{}).get("skus",{}).values() if not s.get("missing")]) for gid in list_goods if gid not in failed_ids and gid not in unavailable_ids),
             "transient_failures":failed_ids,"explicit_unavailable":unavailable_ids,
             "event_count":len(events),"pending_count":len(pending)}
    final={"_goods":new_goods,"_seen_goods":sorted(seen_goods),
                "_unavailable_count":unavailable_count,"_delisted":sorted(delisted),
                "_prices":prices,"_pending_events":pending,"_last_catalog":list_goods,
                "_last_coverage":summary}
    save_state(final)
    if not first_run:
        final["_pending_events"]=notify_events(pending)
        final["_last_coverage"]["pending_count"]=len(final["_pending_events"])
        save_state(final)
    logger.info("状态已保存：%s",json.dumps(summary,ensure_ascii=False))

if __name__=="__main__":
    main()
