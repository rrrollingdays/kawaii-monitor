"""Conservative whole-product Japanese official delisting alerts.

A missing list row is only a candidate, never proof. Each brand adapter probes
its own official exact product route; only its verified DELISTED result counts.
State is independent from legacy product/price/SKU snapshots.
"""
from datetime import datetime, timezone
from html import escape
import copy
from urllib.parse import urlsplit

CONFIRM_ROUNDS = 3


def confirmed_keys(state):
    data = state.get("_delist", {})
    if not isinstance(data, dict):
        return set()
    return {key for key, row in data.get("records", {}).items()
            if isinstance(row, dict) and row.get("confirmed")}


def invalidate_round(previous_state, save_state):
    """Reset only unconfirmed streaks when the entire source round fails."""
    prior = previous_state.get("_delist", {})
    if not isinstance(prior, dict):
        return False
    if not any(row.get("streak") and not row.get("confirmed")
               for row in prior.get("records", {}).values()):
        return False
    state = dict(previous_state)
    guard = copy.deepcopy(prior)
    guard["round"] = int(guard.get("round", 0)) + 1
    for row in guard.get("records", {}).values():
        if not row.get("confirmed"):
            row["streak"] = 0
    state["_delist"] = guard
    save_state(state)
    return True


def _meta(candidate):
    # Keep a stable exact item locator and every known historical SKU. Do not
    # synthesize color/size or use product titles as identities.
    code = str(candidate.get("code", "")).strip()
    url = str(candidate.get("url", "")).strip()
    if not code or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        return None
    skus = list(dict.fromkeys(str(s).strip() for s in candidate.get("skus", [])
                              if str(s).strip()))
    if not skus:
        return None
    return {"code": code, "name": str(candidate.get("name", code)), "url": url, "skus": skus}


def _mail(brand, batch):
    esc = lambda value: escape(str(value), quote=True)
    rows = []
    for item in batch:
        rows.append("<tr><td>" + esc(item["code"]) + "</td><td>" + esc(item["name"])
                    + '</td><td><a href="' + esc(item["url"]) + '">' + esc(item["url"])
                    + "</a></td><td>" + "<br>".join(esc(s) for s in item["skus"])
                    + "</td><td>" + esc(item["confirmed_at"]) + "</td></tr>")
    subject = f"⚠️ [{brand}] {len(batch)} 款日本官网整款下架（待复核）"
    body = ("<h2>" + esc(subject) + "</h2><p>DELISTED：连续三轮官方明确证据。"
            "以下为历史真实规格，并非新的颜色库存告警；请再次核对官网货号后，仅清店铺预约库存，国现不动。"
            "</p><table border='1'><thead><tr><th>货号</th><th>商品</th><th>日本官网链接</th>"
            "<th>历史SKU</th><th>确认时间UTC</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>")
    return subject, body


def reconcile(previous_state, final_state, *, live_keys, candidates, probe, send_email,
              brand, logger, max_probes=12):
    """Check a bounded, rotating candidate queue and persist alert tombstones.

    Only the brand adapter can produce explicit DELISTED. UNKNOWN resets a
    nonconfirmed streak. Successful observations of the same item clear its
    tombstone and any undelivered notification. Already confirmed absent items
    are not re-probed except failed mail retries. A healthy catalog is the
    caller's precondition. No delivery is attempted on the first observation.
    """
    prior = previous_state.get("_delist", {})
    if not isinstance(prior, dict):
        prior = {}
    records = copy.deepcopy(prior.get("records", {}))
    round_no = int(prior.get("round", 0)) + 1
    live_keys = set(live_keys)
    recovered = []
    for key in live_keys:
        old = records.pop(key, None)
        if old and old.get("confirmed"):
            recovered.append(key)
            logger.info("已确认下架商品日本官网重新可见: %s", key)

    queue = []
    for key, candidate in candidates.items():
        if key in live_keys:
            continue
        meta = _meta(candidate)
        if meta is None:
            continue
        row = records.setdefault(key, {"streak": 0, "last_round": 0})
        row["meta"] = meta
        if not row.get("confirmed") or row.get("pending"):
            queue.append((key, candidate, row))
    # Complete a streak while evidence is fresh; then rotate old unconfirmed
    # candidates. Existing all-out records are excluded by brand adapters.
    queue.sort(key=lambda item: (0 if item[2].get("pending") else 1 if item[2].get("streak") else 2,
                                item[2].get("last_round", 0), item[0]))
    checked = []
    deliverable = []
    new = []
    for key, candidate, row in queue[:max(0, int(max_probes))]:
        try:
            result = probe(candidate)
        except Exception:
            logger.exception("下架证据读取失败，保留原状态: %s", key)
            result = "UNKNOWN"
        checked.append(key)
        row["last_round"] = round_no
        if result == "LIVE":
            if row.get("confirmed") and not row.get("pending"):
                # A delivered alert needs its tombstone until the normal
                # parser compares the recovered SKU stock.
                pass
            else:
                # If delivery never succeeded there is no stale mail to send.
                records.pop(key, None)
            continue
        if result != "DELISTED":
            if not row.get("confirmed"):
                row["streak"] = 0
            continue
        row["streak"] = min(CONFIRM_ROUNDS, int(row.get("streak", 0)) + 1)
        if row["streak"] >= CONFIRM_ROUNDS and not row.get("confirmed"):
            row["confirmed"] = True
            row["pending"] = True
            row["confirmed_at"] = datetime.now(timezone.utc).isoformat()
            new.append(key)
            logger.warning("日本官网连续三轮明确下架待复核: %s", row["meta"]["code"])
        if row.get("pending"):
            deliverable.append((key, dict(row["meta"], confirmed_at=row["confirmed_at"])))

    # A streak does not survive an unobserved round; this ensures three
    # consecutive healthy runs, rather than three arbitrary old observations.
    checked_set = set(checked)
    for key, row in records.items():
        if key not in checked_set and not row.get("confirmed"):
            row["streak"] = 0
    if deliverable:
        subject, body = _mail(brand, [item for _, item in deliverable])
        try:
            sent = send_email(subject, body) is True
        except Exception:
            logger.exception("整款下架邮件发送失败，本轮留待重试")
            sent = False
        if sent:
            for key, _ in deliverable:
                records[key]["pending"] = False
        else:
            logger.warning("整款下架邮件发送失败，保留 %s 个待通知项目", len(deliverable))
    final_state["_delist"] = {"version": 1, "round": round_no, "records": records}
    logger.info("整款下架检查：候选=%s，本轮实际检查=%s，新确认=%s，待邮件=%s，复活=%s",
                len(queue), len(checked), len(new),
                sum(bool(row.get("pending")) for row in records.values()), len(recovered))
    return {"checked": checked, "new": new, "recovered": recovered,
            "pending": [key for key, row in records.items() if row.get("pending")]}
