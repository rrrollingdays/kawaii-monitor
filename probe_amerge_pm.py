#!/usr/bin/env python3
"""探测 onlinestore.pandm.co.jp/shop/brand/amerge 的平台与商品结构"""
import requests, re, json

HEAD = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ja,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
BASE = "https://onlinestore.pandm.co.jp"
BRAND = BASE + "/shop/brand/amerge"

def log(*a): print(*a, flush=True)

def main():
    s = requests.Session(); s.headers.update(HEAD)
    r = s.get(BRAND, timeout=40)
    log("BRAND", r.status_code, len(r.content), r.url, r.headers.get('content-type',''))
    h = r.text
    open('/tmp/pm_brand.html','w').write(h)
    m = re.search(r"<title[^>]*>(.*?)</title>", h, re.S)
    log("TITLE:", m.group(1).strip() if m else "?")
    log("COOKIES:", dict(s.cookies))

    # 平台线索
    log("\n=== PLATFORM CLUES ===")
    for kw in ['Shopify','shopify','makeshop','makeSHOP','futureshop','Futureshop','ecbeing','EC-CUBE','ec-cube','Sureshare','カート','monoCre','Shopathome','果子','小売','pandm','CloudFront','/shop/','ajax','api/','graphql']:
        c = h.count(kw)
        if c: log(f"  {kw}: {c}")

    # 商品链接
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', h)
    itemlinks = [x for x in hrefs if re.search(r'/shop/(goods|item|product|detail|brand/amerge)', x, re.I)]
    log(f"\n=== ITEM-LIKE LINKS: {len(itemlinks)} (uniq {len(set(itemlinks))}) ===")
    for x in list(dict.fromkeys(itemlinks))[:30]: log("  ", x)

    # 所有含 goods/item/detail 的链接样本
    generic = [x for x in hrefs if re.search(r'(goods|item|detail|product)', x, re.I)]
    log(f"\n=== GENERIC product links: {len(generic)} (uniq {len(set(generic))}) ===")
    for x in list(dict.fromkeys(generic))[:30]: log("  ", x)

    # 分页线索
    log("\n=== PAGINATION ===")
    for m in re.finditer(r'.{0,80}(page|p=|PAGE|_next|次へ|ページ).{0,120}', h, re.I):
        seg = m.group(0).replace('\n',' ')
        if any(k in seg for k in ['page=','p=','次へ','ページ','/page']):
            log("  ", seg[:200])
    for m in list(re.finditer(r'.{0,80}(page|p=|次へ|ページ).{0,120}', h, re.I))[:15]:
        log("  ", m.group(0).replace('\n',' ')[:200])

    # 商品数 / 售罄 / 价格
    log("\n=== CONTENT STATS ===")
    for kw in ['¥','円','税込','售罄','完売','SOLD','soldout','売り切れ','在庫','カートに入れる','個数','商品点数','件の商品']:
        log(f"  {kw}: {h.count(kw)}")

    # 内嵌 JSON / data
    log("\n=== EMBEDDED DATA ===")
    for pat in ['application/ld+json','__NEXT_DATA__','window.__','data-goods','data-item','var goods','ajax','/api/']:
        log(f"  {pat}: {h.count(pat)}")
    for m in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', h, re.S)[:2]:
        log("  LDJSON:", m[:400])

    # 页面文本样本
    txt = re.sub(r'<script.*?</script>|<style.*?</style>', '', h, flags=re.S)
    txt = re.sub(r'<[^>]+>', ' ', txt)
    txt = re.sub(r'\s+', ' ', txt).strip()
    log("\n=== BODY TEXT (first 2500) ===")
    log(txt[:2500])

if __name__ == "__main__":
    main()
