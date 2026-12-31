"""Only for the isolated branch's read-only GitHub Actions smoke. No credentials."""
import json
import subprocess
import sys
import re

CASES = {
"pium": [
 ("https://piumofficial.com/products/1026a110621302","LIVE",{"ピンク / Free":"BUYABLE","ブラウン / Free":"BUYABLE","ブラック / Free":"SOLD_OUT"}),
 ("https://piumofficial.com/products/1026a090401238","LIVE",{"チャコール / Free":"PREORDER","グリーンチェック / Free":"PREORDER","ブラック / Free":"PREORDER"}),
 ("https://piumofficial.com/products/1025s020610692","DELISTED",{})],
"bubbles": [
 ("https://bubblesclothing.jp/products/bs72468","LIVE",{f"{c} / {s}":"PREORDER" for c in ["gray","beige","pink"] for s in ["S","M"]}),
 ("https://bubblesclothing.jp/products/bs72302","LIVE",{"ブラウン / S":"SOLD_OUT","ブラウン / M":"SOLD_OUT","グレー / S":"BUYABLE","グレー / M":"BUYABLE","ブラック / S":"SOLD_OUT","ブラック / M":"BUYABLE"})],
"andmary":[
 ("https://andmary.co.jp/products/am2224","LIVE",{"white / F":"PREORDER","black / F":"PREORDER"}),
 ("https://andmary.co.jp/products/am2172","LIVE",{"blue / S":"BUYABLE","blue / M":"SOLD_OUT","brown / S":"SOLD_OUT","brown / M":"SOLD_OUT"})],
"darich":[
 ("https://www.darich.shop/products/612633002","LIVE",{"L-BEG / FREE":"SOLD_OUT","BEG / FREE":"BUYABLE","BLK / FREE":"BUYABLE"}),
 ("https://www.darich.shop/products/112634040","LIVE",{"B-PNK / FREE":"SOLD_OUT","WHT / FREE":"BUYABLE"})],
"chalmiere":[
 ("https://shop.axesfemme.com/Chalmiere-%e3%82%ad%e3%83%a9%e3%82%ad%e3%83%a9%e3%83%aa%e3%83%9c%e3%83%b3%e3%82%b0/brandproduct/chalmiere/0/BL645X04C/?cat=&swrd=","LIVE",{"赤 / F":"BUYABLE","サックス / F":"BUYABLE","イエロー / F":"SOLD_OUT","ラベンダー / F":"BUYABLE","ピンク / F":"BUYABLE","濃ピンク / F":"BUYABLE"})]
}
def run():
    for brand,cases in CASES.items():
        result=subprocess.run([sys.executable,f"{brand}_monitor.py","--buyer-stock-dry-run",*[x[0] for x in cases]],capture_output=True,text=True,timeout=240)
        print(result.stdout,flush=True)
        if result.stderr:
            print(result.stderr,file=sys.stderr,flush=True)
        if result.returncode:
            raise RuntimeError(f"{brand} read-only production CLI returned {result.returncode}")
        rows=[json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert len(rows)==len(cases),(brand,len(rows),len(cases))
        for row,(url,page,skus) in zip(rows,cases):
            assert row["url"]==url and row["page"]==page,(brand,row)
            assert all(row["skus"].get(label)==status for label,status in skus.items()),(brand,row)
            assert not any(s=="UNKNOWN" for s in row["skus"].values()),(brand,row)
            if brand=="chalmiere":
                assert all(re.fullmatch(r"BL645X04C\d+",row["identities"].get(s,"")) for s in skus),row
    print("All five actual monitor CLI entry points confirmed; no mail or state writes.")
if __name__=="__main__":
    run()
