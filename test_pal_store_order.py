"""PAL Japan per-SKU store-sourcing policy regression (OLIVE and NICE CLAUP)."""
import copy
import unittest
from unittest.mock import patch
import olive_monitor
import niceclaup_monitor

# Captured visible status and supplier SKU identifiers from PAL Japan, 2026-12-23.
OLIVE_ID = "OLV1062409A0170"
OLIVE_ROWS = [
    ("オフホワイト","30159487","F","在庫あり","カートに入れる","OK"),
    ("ミント","30161112","F","店舗お取寄せ","カートに入れる","OUT"),
    ("ブルー","30161111","F","店舗お取寄せ","カートに入れる","OUT"),
    ("サックスブルー","30159489","F","在庫あり","カートに入れる","OK"),
    ("バイオレット","30161113","F",'在庫あり <br><span class="deliveryplan">1月上旬頃出荷予定</span>',"予約する","OK"),
]
NICE_ID = "OAA1062406A0180"
NICE_ROWS = [
    ("オフホワイト","30157586","F","在庫あり","カートに入れる","OK"),
    ("ブラック","30157589","F","店舗お取寄せ","カートに入れる","OUT"),
    ("ベージュ","30157588","F","在庫なし","入荷通知","OUT"),
    ("ピンク","30157587","F","在庫なし","入荷通知","OUT"),
]
NICE_SIZES = [
    ("サックスブルー","01620201501","1","店舗お取寄せ","カートに入れる","OUT"),
    ("サックスブルー","01620201502","2","在庫あり","カートに入れる","OK"),
    ("ネイビー","01620201503","1","店舗お取寄せ","カートに入れる","OUT"),
    ("ネイビー","01620201504","2","店舗お取寄せ","カートに入れる","OUT"),
]

def fixture(rows):
    html = "<p>店舗お取寄せの説明（全商品共通）</p>"
    last = None
    for color, sku, size, hint, button, _ in rows:
        if color != last:
            html += f'<p class="cart_pic__desc__color">カラー：{color}</p>'
            last = color
        html += (f'<dl class="cart_inbox clearfix f_wrap"><dt>{size}/{hint}'
                 f' <p><span>レディースM 相当</span></p></dt><dd>'
                 f'<input name="shopSkuCd" value="{sku}"><button>{button}</button></dd></dl>')
    return html + '<input name="parteGoodsSalePrice" value="12000">'

class PalStoreOrderTests(unittest.TestCase):
    def check_fixture(self, monitor, rows):
        skus, price = monitor.parse_item_page(fixture(rows))
        self.assertEqual(price, 12000)
        self.assertEqual(set(skus), {x[1] for x in rows})
        for color, sid, size, _, _, expected in rows:
            self.assertEqual((skus[sid]["variant"], skus[sid]["size"], skus[sid]["state"]), (color,size,expected))

    def test_real_olive_colors_and_preorder(self):
        self.check_fixture(olive_monitor, OLIVE_ROWS)

    def test_real_nice_colors_and_sizes(self):
        self.check_fixture(niceclaup_monitor, NICE_ROWS)
        self.check_fixture(niceclaup_monitor, NICE_SIZES)

    def test_both_parsers_dont_treat_global_help_or_regular_reservations_as_store(self):
        rows = [
            ("黒","11","S","残りわずか","カートに入れる","OK"),
            ("白","12","S",'<span>店舗</span> <span>お取り寄せ</span>',"カートに入れる","OUT"),
            ("白","13","M","在庫あり <p>店舗お取寄せについて</p>","カートに入れる","OK"),
            ("灰","14","S","予約","予約する","OK"),
        ]
        for monitor in (olive_monitor,niceclaup_monitor):
            self.check_fixture(monitor, rows)

    def test_entrypoints_old_ok_to_out_then_stays_out_then_recovers(self):
        for monitor, gid, rows in [(olive_monitor,OLIVE_ID,OLIVE_ROWS),(niceclaup_monitor,NICE_ID,NICE_ROWS)]:
            with self.subTest(monitor=monitor.__name__):
                skus, price = monitor.parse_item_page(fixture(rows))
                previous = copy.deepcopy(skus)
                # Recreate legacy wrong classification: only store-sourcing rows were falsely OK.
                store_ids = {r[1] for r in rows if "店舗" in r[3]}
                for sid in store_ids:
                    previous[sid]["state"] = "OK"
                others = {f"DUMMY{i}":{"name":"dummy","url":"https://www.palcloset.jp/display/item/DUMMY/","skus": copy.deepcopy(skus)} for i in range(10)}
                info = {"name":"real","url":f"https://www.palcloset.jp/display/item/{gid}/","skus":previous}
                state = {"_goods":dict(others, **{gid:info}), "_seen_goods":[gid,*others], "_prices":{gid:price}}
                events = []
                def save(s):
                    state.clear()
                    state.update(copy.deepcopy(s))
                def notify(batch):
                    events.extend(copy.deepcopy(batch))
                    return True
                ok_status = getattr(monitor, "ITEM_OK", True)
                def run(parsed):
                    def fetch(code):
                        return copy.deepcopy(parsed if code==gid else skus), price if code==gid else 0, ok_status
                    with patch.object(monitor,"fetch_list_goods",return_value=dict(others, **{gid: info})), patch.object(monitor,"fetch_item_state",side_effect=fetch), patch.object(monitor,"load_state",side_effect=lambda:copy.deepcopy(state)), patch.object(monitor,"save_state",side_effect=save), patch.object(monitor,"notify_events",side_effect=notify), patch.object(monitor.time,"sleep"), patch.object(monitor.sys,"argv",[monitor.__name__+".py"]), patch.dict(monitor.os.environ,{"OLIVE_STOCK_UPDATES_CSV":"","OLIVE_BRAND_CHANGES_CSV":""}):
                        monitor.main()
                run(skus)
                self.assertEqual({e["sku"] for e in events},{f"{r[0]} / {r[2]}" for r in rows if r[1] in store_ids})
                self.assertTrue(all(e["type"]=="SOLD_OUT" for e in events))
                before=len(events)
                run(skus)
                self.assertEqual(len(events),before)
                current = copy.deepcopy(skus)
                for sid in store_ids:
                    current[sid]["state"]="OK"
                run(current)
                self.assertEqual(len(events),2*before)
                self.assertTrue(all(e["type"]=="RESTOCK" for e in events[before:]))

if __name__ == "__main__":
    unittest.main()
