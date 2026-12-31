"""Offline tests for bounded Darich route priority, with synthetic public paths."""
import copy
import unittest
from unittest.mock import patch
import shopify_buyer_page as buyer

def url(code):
    return "https://"+buyer.HOSTS["darich"]+"/products/"+code

def fixture(urgent=True):
    old={f"fixture-{i:03d}":{"skus":{"BLK / FREE":i>=80},"image":f"https://example.invalid/img.jpg?v={1700000000+i}"} for i in range(200)}
    catalog={url(f"new-{i:03d}"):["BLK / FREE"] for i in range(40)}
    if urgent:
        old["_buyer_pending"]={str(i):{"type":"SOLD_OUT","url":url(f"fixture-{i:03d}")} for i in range(16)}
    old["_buyer_page_schedule"]={"round":1,"last_attempt":{},"last_verified":{}}
    return old,catalog

def selected(old,catalog):
    return [u for u,_ in buyer.select_render_targets("darich",old,catalog)]

class DarichRotationTests(unittest.TestCase):
    def test_cap_no_duplicates_and_urgent_recent_and_oldest(self):
        old,cat=fixture()
        result=selected(old,cat)
        expected=[url(f"fixture-{i:03d}") for i in range(16)]
        expected += [url(f"new-{i:03d}") for i in range(16)]
        expected += [url(f"fixture-{i:03d}") for i in range(199,191,-1)]
        expected += [url(f"fixture-{i:03d}") for i in range(16,24)]
        self.assertEqual(result,expected)
        self.assertEqual(len(result),48)
        self.assertEqual(len(set(result)),48)
    def test_no_urgent_half_oldest(self):
        old,cat=fixture(False)
        expected=[url(f"new-{i:03d}") for i in range(16)]
        expected += [url(f"fixture-{i:03d}") for i in range(199,183,-1)]
        expected += [url(f"fixture-{i:03d}") for i in range(16)]
        self.assertEqual(selected(old,cat),expected)
    def test_exhausted_priority_falls_back_to_original_rotation(self):
        old,cat=fixture(False)
        s=old["_buyer_page_schedule"]
        s["last_verified"]={url(k):1 for k in old if not k.startswith("_")}
        s["last_attempt"]=dict(s["last_verified"])
        # Fresh catalogue URLs still lead. Unattempted catalogue routes
        # are next, followed by the original least-attempted URL order.
        expected=[url(f"new-{i:03d}") for i in range(40)]
        expected += [url(f"fixture-{i:03d}") for i in range(8)]
        self.assertEqual(selected(old,cat),expected)
    def test_repeat_rotation_no_starvation(self):
        old,cat=fixture()
        all_old={url(k) for k in old if not k.startswith("_")}
        seen=set()
        for rd in range(2,32):
            result=selected(old,cat)
            self.assertEqual(len(result),len(set(result)))
            self.assertLessEqual(len(result),48)
            seen.update(result)
            s=old["_buyer_page_schedule"]
            for u in result:
                s["last_attempt"][u]=rd
                s["last_verified"][u]=rd
            s["round"]=rd
        self.assertTrue(all_old<=seen)
    def test_actual_round_uses_observed_status_not_old_positive(self):
        old,cat=fixture(False)
        untouched=copy.deepcopy(old)
        def reader(u,labels):
            return buyer.Observation(url=u,page="LIVE",skus={"BLK / FREE":"SOLD_OUT"},reason="stable rendered purchase controls")
        with patch.object(buyer.time,"sleep",lambda _:None):
            observed,sched=buyer.monitor_render_round("darich",old,cat,probe_page=reader)
        self.assertEqual(old,untouched)
        self.assertEqual(len(observed),48)
        self.assertTrue(all(v.skus=={"BLK / FREE":"SOLD_OUT"} for v in observed.values()))
        self.assertEqual(sched["coverage"]["confirmed_skus"],48)
    def test_access_block_stops_and_stays_unknown(self):
        old,cat=fixture(False)
        calls=[]
        def reader(u,labels):
            calls.append(u)
            return buyer.Observation(url=u,page="UNKNOWN",skus={},reason="HTTP 429; stop brand run")
        with patch.object(buyer.time,"sleep",lambda _:None):
            _,sched=buyer.monitor_render_round("darich",old,cat,probe_page=reader)
        self.assertEqual(len(calls),1)
        self.assertEqual(sched["coverage"]["unknown_pages"],1)
        self.assertEqual(sched["coverage"]["confirmed_skus"],0)
        self.assertNotIn(calls[0],sched["last_verified"])
if __name__=="__main__": unittest.main()
