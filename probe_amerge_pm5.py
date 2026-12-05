#!/usr/bin/env python3
"""修正分页统计全量 + 详情页库存值分布"""
import requests, re
from collections import Counter

HEAD={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36","Accept-Language":"ja,en;q=0.9"}
BASE="https://onlinestore.pandm.co.jp"
def log(*a): print(*a, flush=True)

def parse_cards(h):
    cards=[]
    for m in re.finditer(r'<a href="(/shop/g/(g\d+)/)"[^>]*class="js-enhanced-ecommerce-image"', h):
        gid=m.group(2); seg=h[m.start():m.start()+2500]
        nm=re.search(r'js-enhanced-ecommerce-goods-name"[^>]*>([^<]+)<', seg)
        vm=re.search(r'js-enhanced-ecommerce-variation-name">([^<]*)<', seg)
        pm=re.search(r'￥([\d,]+)', seg)
        cards.append((gid, nm.group(1).strip() if nm else '', vm.group(1).strip() if vm else '', pm.group(1) if pm else ''))
    seen=set(); out=[]
    for c in cards:
        if c[0] in seen: continue
        seen.add(c[0]); out.append(c)
    return out

def main():
    s=requests.Session(); s.headers.update(HEAD)
    s.get(BASE+"/shop/brand/amerge", timeout=40)

    log("=== PAGINATION (p=1..10, no ps) ===")
    allg={}
    for p in range(1,11):
        url=f"{BASE}/shop/goods/search.aspx?brand=amerge&search=x&p={p}"
        r=s.get(url, timeout=40)
        cards=parse_cards(r.text)
        new=[c for c in cards if c[0] not in allg]
        log(f"  p={p}: {len(cards)} cards, {len(new)} new")
        for c in cards: allg[c[0]]=c
        if len(cards)==0: break
        if len(new)==0 and p>1: break
    log(f"TOTAL UNIQUE: {len(allg)}")

    log("\n=== 详情页库存值分布 (抓取前 25 个) ===")
    stock_values=Counter()
    detail_samples=[]
    gids=list(allg.keys())[:25]
    for i,gid in enumerate(gids):
        try:
            r=s.get(f"{BASE}/shop/g/{gid}/", timeout=30)
            h=r.text
            # v_stock_msg_XXX value=YYY
            vals=re.findall(r'<input[^>]*value="([^"]*)"[^>]*id="v_stock_msg_[^"]+"', h)
            if not vals:
                vals=re.findall(r'id="v_stock_msg_[^"]+"[^>]*value="([^"]*)"', h)
            # 品番
            hinban=re.search(r'品番\s*:\s*([0-9A-Za-z\-]+)', h)
            for v in vals: stock_values[v]+=1
            detail_samples.append((gid, hinban.group(1) if hinban else '?', vals[:6]))
            if i<8: log(f"  {gid} 品番={hinban.group(1) if hinban else '?'} stock={vals[:6]}")
        except Exception as e:
            log(f"  {gid} ERR {str(e)[:60]}")
    log(f"\nSTOCK VALUE DISTRIBUTION: {dict(stock_values)}")

if __name__=="__main__":
    main()
