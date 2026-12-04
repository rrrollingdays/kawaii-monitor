#!/usr/bin/env python3
"""探测 amerge.base.shop (BASE平台) 的商品数据结构"""
import requests, re, json

HEAD = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ja,en;q=0.9",
}
BASE = "https://amerge.base.shop"

def log(*a): print(*a, flush=True)

def main():
    s = requests.Session()
    s.headers.update(HEAD)

    # 1. 首页
    r = s.get(BASE + "/", timeout=30)
    log("HOME", r.status_code, len(r.content), r.url)
    h = r.text
    log("TITLE:", re.search(r"<title>(.*?)</title>", h, re.S).group(1) if re.search(r"<title>(.*?)</title>", h, re.S) else "?")
    log("COOKIES:", dict(s.cookies))

    # 2. 尝试常见 API 路径
    api_paths = [
        "/api/v1/items?limit=100",
        "/api/v1/items",
        "/api/items?limit=100",
        "/items/all.json",
        "/api/v1/shop/items?limit=100",
    ]
    for p in api_paths:
        try:
            rr = s.get(BASE + p, timeout=20, headers={"Accept": "application/json"})
            ct = rr.headers.get("content-type", "")
            log("API", p, rr.status_code, ct[:30], len(rr.content))
            if "json" in ct:
                log("  BODY:", rr.text[:400])
        except Exception as e:
            log("API ERR", p, str(e)[:80])

    # 3. 找商品ID - sitemap / google 缓存线索
    sm = s.get(BASE + "/sitemap.xml", timeout=20)
    log("SITEMAP", sm.status_code, len(sm.content))
    log(sm.text[:800])

    # 4. 检查 robots
    rb = s.get(BASE + "/robots.txt", timeout=20)
    log("ROBOTS", rb.status_code)
    log(rb.text[:300])

    # 5. 分析首页嵌入的 JS 配置和 data-set
    for pat in ["data-current-route", "data-shop-id", "data-shop-url", "__NEXT_DATA__", "data-set-category-item"]:
        m = re.search(r'.{0,80}'+re.escape(pat)+r'.{0,200}', h, re.S)
        if m: log("PAT", pat, m.group(0)[:280].replace("\n", " "))

    # 6. 列出 JS 文件
    jss = re.findall(r'<script[^>]*src="([^"]+\.js[^"]*)"', h)
    log("JS FILES:", jss)

    # 7. 尝试 BASE 官方公开 API (thebase.in)
    for u in [
        "https://api.thebase.in/1/items?limit=100",
        "https://api.thebase.in/v1/items?shop_id=amerge-base-shop&limit=100",
    ]:
        try:
            rr = requests.get(u, timeout=20, headers=HEAD)
            log("THEBASE API", u[:70], rr.status_code, rr.text[:200])
        except Exception as e:
            log("THEBASE ERR", str(e)[:60])

if __name__ == "__main__":
    main()
