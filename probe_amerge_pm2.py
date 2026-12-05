#!/usr/bin/env python3
"""深入探测 P&M 商品搜索页：商品链接、货号、库存、分页、接口"""
import requests, re, json

HEAD = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ja,en;q=0.9",
}
BASE = "https://onlinestore.pandm.co.jp"

def log(*a): print(*a, flush=True)

def analyze(s, url, tag):
    r = s.get(url, timeout=40)
    log(f"\n===== {tag}: {r.status_code} size={len(r.content)} {r.url} =====")
    h = r.text
    open(f'/tmp/pm_{tag}.html','w').write(h)
    m = re.search(r"<title[^>]*>(.*?)</title>", h, re.S)
    log("TITLE:", m.group(1).strip() if m else "?")

    # 商品详情链接 - 各种可能格式
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', h)
    detail = [x for x in hrefs if re.search(r'/shop/goods/detail|/shop/goods/goods|goods\.aspx|detail\.aspx|/shop/goods/\d|/goods/detail', x, re.I)]
    log(f"DETAIL links: {len(detail)} uniq {len(set(detail))}")
    for x in list(dict.fromkeys(detail))[:25]: log("   ", x)

    # goods code / JAN / 品番 patterns
    for pat in ['goods_code','goodsCode','goods-code','data-code','品番','商品コード','itemCode','item_code','jan','sku','goods_no','goodsNo']:
        c = h.count(pat)
        if c: log(f"  KW {pat}: {c}")

    # Vue component item-list config
    for m in re.finditer(r'<item-list[^>]*>', h, re.I):
        log("  ITEM-LIST TAG:", m.group(0)[:400])

    # ajax URLs
    for m in re.finditer(r'.{0,60}(ajax|api/|\.json|searchGoods|getGoods|loadGoods).{0,100}', h, re.I):
        seg = m.group(0).replace('\n',' ')
        if any(k in seg for k in ['url','ajax','api','.json','/shop/']):
            log("  AJAX?:", seg[:180])

    # 件数 / ページ
    for m in re.finditer(r'.{0,40}(\d+件|全\d+|\d+商品|ページ|page=\d+|pageno|pageNo|現在).{0,60}', h):
        log("  COUNT?:", m.group(0).replace('\n',' ')[:150])

    # price lines with item names
    names = re.findall(r'amerge\.[^<]{0,80}', h)
    log(f"  amerge. mentions: {len(names)}")
    for n in names[:12]: log("    ", n.strip()[:90])

def main():
    s = requests.Session(); s.headers.update(HEAD)
    # 先访问品牌页拿 cookie
    s.get(BASE + "/shop/brand/amerge", timeout=40)

    # 搜索页 - 全商品
    analyze(s, BASE + "/shop/goods/search.aspx?brand=amerge&search=x", "search_all")
    # 排序/分页变体
    analyze(s, BASE + "/shop/goods/search.aspx?brand=amerge&search=x&page=2", "search_p2")

if __name__ == "__main__":
    main()
