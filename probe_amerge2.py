#!/usr/bin/env python3
import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=['--no-sandbox'])
        ctx = await browser.new_context(locale='ja-JP', user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
        for url in ['https://amerge.stores.jp/','https://amerge.stores.jp/items/all','https://amerge.base.shop/']:
            page = await ctx.new_page()
            print('=== GOTO',url, flush=True)
            try:
                r=await page.goto(url, wait_until='domcontentloaded', timeout=45000)
                print('  HTTP', r.status if r else '?', flush=True)
            except Exception as e:
                print('  goto warn', str(e)[:100], flush=True)
            await page.wait_for_timeout(8000)
            try:
                txt=await page.eval_on_selector('body','e=>e.innerText')
            except Exception as e:
                txt='ERR '+str(e)[:80]
            print('  BODY TEXT:', repr(txt[:600]), flush=True)
            n=await page.eval_on_selector_all('a[href*="/items/"]','e=>e.length')
            print('  item links:',n, flush=True)
            await page.close()
        await browser.close()

asyncio.run(main())
