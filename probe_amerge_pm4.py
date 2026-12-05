#!/usr/bin/env python3
"""全量统计 amerge 商品 + 详情页库存结构"""
import requests, re, json

HEAD = {"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36","Accept-Language":"ja,en;q=0.9"}
BASE = "https://onlinestore.pandm.co.jp"
def log(*a): print(*a, flush=True)

def parse_cards(h):
    """解析商品卡片: id, name, variation, price, soldout icon"""
    cards=[]
    # 每个商品卡片以 <a href="/shop/g/ID/" ... js-enhanced-ecommerce-image 开头
    for m in re.finditer(r'<a href="(/shop/g/(g\d+)/)"[^>]*class="js-enhanced-ecommerce-image"', h):
        gid=m.group(2)
        start=m.start()
        seg=h[start:start+2500]
        nm=re.search(r'class="js-enhanced-ecommerce-goods-name"[^>]*>([^<]+)<', seg)
        vm=re.search(r'js-enhanced-ecommerce-variation-name">([^<]*)<', seg)
        pm=re.search(r'block-goods-detail-j--price[^>]*>.*?￥([\d,]+)', seg, re.S)
        # 售罄/予约 icon
        icon=re.search(r'block-icon[^>]*>(.*?)</div>', seg, re.S)
        icon_txt=re.sub(r'<[^>]+>',' ',icon.group(1)).strip() if icon else ''
        cards.append({'gid':gid,'name':nm.group(1).strip() if nm else '','var':vm.group(1).strip() if vm else '',
                      'price':pm.group(1) if pm else '','icon':icon_txt[:30]})
    # 去重
    seen=set(); out=[]
    for c in cards:
        if c['gid'] in seen: continue
        seen.add(c['gid']); out.append(c)
    return out

def main():
    s=requests.Session(); s.headers.update(HEAD)
    s.get(BASE+"/shop/brand/amerge", timeout=40)

    log("=== FULL PAGINATION (ps=100) ===")
    all_cards={}
    for p in range(1,8):
        url=f"{BASE}/shop/goods/search.aspx?brand=amerge&search=x&ps=100&p={p}"
        r=s.get(url, timeout=40)
        cards=parse_cards(r.text)
        log(f"  p={p}: {len(cards)} cards, status {r.status_code}")
        for c in cards: all_cards[c['gid']]=c
        if len(cards)<100: break
    log(f"TOTAL UNIQUE goods: {len(all_cards)}")
    log("\n=== sample 15 cards ===")
    for gid,c in list(all_cards.items())[:15]:
        log(f"  {gid} | {c['name'][:35]:35} | {c['var'][:18]:18} | ￥{c['price']} | icon={c['icon']}")

    # icon 分布
    from collections import Counter
    icons=Counter(c['icon'] for c in all_cards.values())
    log(f"\n=== icon distribution === {dict(icons)}")

    # 详情页库存结构 - 取第一个商品
    log("\n=== DETAIL PAGE analysis ===")
    first=list(all_cards.keys())[0]
    for gid in [first]:
        r=s.get(f"{BASE}/shop/g/{gid}/", timeout=40)
        h=r.text
        log(f"  detail {gid}: status {r.status_code} size {len(h)}")
        open(f'/tmp/pm_detail_{gid}.html','w').write(h)
        # 库存相关关键词
        for kw in ['完売','売り切れ','soldout','sold-out','SOLD OUT','在庫','在庫あり','在庫なし','カートに入れる','カートに入れる']:
            c=h.count(kw)
            if c: log(f"    {kw}: {c}")
        # 库存 select / 选项
        for m in re.finditer(r'.{0,80}(?:完売|売り切れ|soldout|在庫なし|カートに入れる|在庫あり).{0,120}', h):
            log("    ", m.group(0).replace('\n',' ')[:200])
        # 型号/品番
        for m in re.finditer(r'.{0,40}(?:品番|型番|商品コード|goods code|JAN|商品番号).{0,80}', h):
            log("    CODE:", m.group(0).replace('\n',' ')[:150])

if __name__=="__main__":
    main()
