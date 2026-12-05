#!/usr/bin/env python3
"""dump P&M 商品卡片 HTML 结构，找商品链接/货号/库存"""
import requests, re

HEAD = {"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36","Accept-Language":"ja,en;q=0.9"}
BASE = "https://onlinestore.pandm.co.jp"
def log(*a): print(*a, flush=True)

def main():
    s = requests.Session(); s.headers.update(HEAD)
    s.get(BASE + "/shop/brand/amerge", timeout=40)
    r = s.get(BASE + "/shop/goods/search.aspx?brand=amerge&search=x&ps=100", timeout=40)
    h = r.text
    log("STATUS", r.status_code, "SIZE", len(h))
    open('/tmp/pm_search.html','w').write(h)

    # 所有 href 里带 goods/detail/商品ID 的
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', h)
    # 过滤出非 search.aspx 的 shop 链接
    uniq = list(dict.fromkeys(hrefs))
    detailish = [x for x in uniq if '/shop/goods/' in x and 'search.aspx' not in x]
    log(f"\n=== NON-SEARCH goods links: {len(detailish)} ===")
    for x in detailish[:40]: log("  ", x)

    # js-enhanced-ecommerce-goods-name 上下文
    log("\n=== GOODS NAME contexts ===")
    for m in list(re.finditer(r'js-enhanced-ecommerce-goods-name', h))[:3]:
        seg = h[max(0,m.start()-800):m.start()+300]
        log("---\n", seg.replace('\n',' ')[:1100])

    # 找商品卡片容器 class
    log("\n=== CARD class candidates ===")
    for pat in ['goods-list','goodsList','item-list','block-goods','goods-item','goodsBox','goods_box','goods-detail','block-item','list-item','goodsDetail','js-enhanced-ecommerce']:
        log(f"  {pat}: {h.count(pat)}")

    # 找商品码 (常见 P&M 货号格式: 字母数字组合 8-12位)
    log("\n=== GOODS CODE patterns ===")
    # data 属性
    for m in re.finditer(r'data-[a-z-]*(?:code|no|id|goods)[a-z-]*=["\']([^"\']+)["\']', h, re.I):
        log("  data:", m.group(0)[:120])
    # 商品名后面的括号内容 (如 M BLACK) 和 JAN
    # enhanced ecommerce data layer
    for m in re.finditer(r'(?:goodsCode|goods_code|itemCode|item_code|sku|jan)["\']?\s*[:=]\s*["\']([^"\']+)["\']', h, re.I):
        log("  js:", m.group(0)[:120])

    # 库存/售罄标记
    log("\n=== STOCK markers ===")
    for pat in ['完売','売り切れ','soldout','sold-out','SOLD OUT','在庫なし','在庫あり','残り','予約','入荷待ち','品切れ','outofstock','out-of-stock','js-soldout']:
        c = h.count(pat)
        if c: log(f"  {pat}: {c}")

    # 分页总数
    log("\n=== PAGINATION total ===")
    for m in re.finditer(r'(\d+)\s*[／/]\s*(\d+)\s*ページ', h):
        log("  pages:", m.group(0))
    # ps= 参数
    pss = set(re.findall(r'ps=(\d+)', h))
    log("  ps values:", pss)

if __name__ == "__main__":
    main()
