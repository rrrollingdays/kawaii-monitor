"""Experimental read-only buyer-page evidence adapters.

Only rendered purchase controls are authoritative. These helpers have no
network, shop, state or mail side effects and are intentionally NOT wired
into a production monitor. A caller must navigate the exact official page
normally, wait for it to render, and pass the verified product identity.
No add-to-cart, restock subscription or account actions are performed.
"""
from urllib.parse import parse_qs, urlsplit

BUYABLE = "BUYABLE"
SOLD_OUT = "SOLD_OUT"
UNKNOWN = "UNKNOWN"
PREORDER = "PREORDER"

def liz_row_status(code, row):
    """A global header or hidden control is not a variant's evidence."""
    controls = [c for c in row.get("controls", []) if c.get("visible") and not c.get("disabled")]
    buys = {c.get("variant") for c in controls if c.get("kind") == "buy"
            and c.get("variant") and c.get("label") == "カートに入れる"}
    notices = set()
    for c in controls:
        if c.get("kind") != "notice" or c.get("label") != "入荷お知らせメール":
            continue
        link = urlsplit(c.get("href", ""))
        query = parse_qs(link.query)
        if (link.scheme == "https" and link.hostname == "www.tokyokawaiilife.jp"
                and link.path.endswith("/ArrivalInformationEntry.html")
                and query.get("goods") == [code] and len(query.get("variation", [])) == 1):
            notices.add(query["variation"][0])
    if len(buys) == 1 and not notices:
        return BUYABLE
    if len(notices) == 1 and not buys:
        return SOLD_OUT
    return UNKNOWN


def liz_result(expected_code, product):
    if product.get("code") != expected_code:
        return {}
    status = {}
    for row in product.get("rows", []):
        colour, size = row.get("colour"), row.get("size")
        if not colour or not size:
            continue
        key = (colour, size)
        status[key] = UNKNOWN if key in status else liz_row_status(expected_code, row)
    return status


def grl_selected_status(observation):
    """Require current selected size AND consistent visible actionable link."""
    if not observation.get("selected") or observation.get("selected") != observation.get("expected"):
        return UNKNOWN
    selected_text = observation.get("label", "").strip()
    links = [c for c in observation.get("links", []) if c.get("visible") and not c.get("disabled")]
    buys = [c for c in links if "add-cart-button" in c.get("classes", [])
            and c.get("text") in {"カートに入れる","予約する"}]
    notices = [c for c in links if "switch-restock-notice" in c.get("classes", [])
               and c.get("variant") == observation.get("selected")
               and c.get("text", "").startswith("再入荷通知を受け取る")]
    if selected_text.endswith("/在庫あり") and len(buys) == 1 and not notices and buys[0]["text"]=="カートに入れる":
        return BUYABLE
    if "/予約販売" in selected_text and "入荷予定" in selected_text and len(buys)==1 and not notices:
        return PREORDER
    # Low stock still allows an ordinary reservation if the actual selected
    # purchase control is visible. The discount approval rule is separate.
    if "/残りわずか" in selected_text and len(buys)==1 and not notices:
        return PREORDER if "入荷予定" in selected_text else BUYABLE
    if selected_text.endswith("/在庫なし") and len(notices) == 1 and not buys:
        return SOLD_OUT
    return UNKNOWN


def rose_selected_status(observation):
    """Require settled rendered selection. CSS .disabled is significant."""
    if not observation.get("identity_confirmed"):
        return UNKNOWN
    if observation.get("expected_colour") != observation.get("selected_colour"):
        return UNKNOWN
    if observation.get("expected_size") != observation.get("selected_size"):
        return UNKNOWN
    explicit_out = observation.get("colour_sold_out") or observation.get("size_sold_out")
    cart = observation.get("cart", {})
    cart_enabled = (cart.get("visible") and cart.get("text") == "マイバッグに入れる"
                    and not cart.get("disabled") and not cart.get("aria_disabled")
                    and not set(cart.get("classes", [])) &
                        {"disabled", "wc-variation-selection-needed", "wc-variation-is-unavailable"})
    if explicit_out and cart_enabled:
        return UNKNOWN
    if explicit_out:
        return SOLD_OUT
    if cart_enabled:
        # Store-only reservation text is not proof of online purchase.
        if observation.get("onsite_only"):
            return UNKNOWN
        if observation.get("explicit_preorder"):
            return PREORDER
        return BUYABLE
    return UNKNOWN


def wego_positive_status(observation):
    """Only the actually verified positive row pattern is implemented.

    WEGO's inaccessible/untested negative and preorder paths remain UNKNOWN.
    The caller must first bind the visible button to the exact colour/size row.
    """
    if not observation.get("identity_confirmed") or not observation.get("exact_row"):
        return UNKNOWN
    if not observation.get("visible") or observation.get("disabled"):
        return UNKNOWN
    if observation.get("stock_text") == "在庫あり" and observation.get("button_text") == "カートに入れる":
        return BUYABLE
    return UNKNOWN


def whole_product_status(statuses):
    """A single positive SKU suffices for buyability; all must be neg for sold-out."""
    statuses = list(statuses)
    if any(s in {BUYABLE, PREORDER} for s in statuses):
        return BUYABLE
    if statuses and all(s == SOLD_OUT for s in statuses):
        return SOLD_OUT
    return UNKNOWN


# These JS collectors read the current rendered DOM only. Callers use Playwright
# page.evaluate on the exact official product page, not initial HTML/JSON/API.
LIZ_RENDERED_READ = r"""() => {
    const visible = e => !!e && !!e.getClientRects().length &&
       getComputedStyle(e).visibility !== 'hidden' && getComputedStyle(e).display !== 'none' &&
       !e.closest('[hidden],[aria-hidden=true]');
    const disabled = e => !!e.disabled || e.getAttribute('aria-disabled') === 'true' ||
       e.classList.contains('disabled') || !!e.closest('fieldset[disabled]');
    const codeRow = [...document.querySelectorAll('tr')].find(tr =>
       tr.cells.length === 2 && tr.cells[0].innerText.trim() === '品番');
    let size = '';
    const rows = [...document.querySelectorAll('table.FS2_additional_image_tableVariation_table tr')]
       .filter(visible).map(tr => {
        const th = tr.querySelector('th'); if (th) size = th.innerText.trim() || size;
        const cells = tr.querySelectorAll('td'); if (!cells.length) return null;
        const controls = [];
        for (const e of tr.querySelectorAll('input[type=image]')) {
            const m = /^varno_(\d+_\d+)$/.exec(e.name);
            if (m && e.alt === 'カートに入れる') controls.push({
                kind:'buy', label:e.alt, variant:m[1], visible:visible(e), disabled:disabled(e)});
        }
        for (const e of tr.querySelectorAll('a[href]')) {
            const label = e.querySelector('img')?.alt || e.innerText.trim();
            if (label === '入荷お知らせメール') controls.push({
                kind:'notice', href:e.href, label, visible:visible(e), disabled:disabled(e)});
        }
        return {colour:cells[0].innerText.trim(), size, controls};
       }).filter(Boolean);
    return {url:location.href, code:codeRow?.cells[1].innerText.trim()||'', rows};
}"""

GRL_RENDERED_READ = r"""() => {
    const vis = e => !!e && !!e.getClientRects().length &&
       getComputedStyle(e).visibility !== 'hidden' && !e.closest('[hidden],[aria-hidden=true]');
    return {url:location.href, ready:document.readyState, title:document.querySelector('h1')?.innerText || '',
       cards:[...document.querySelectorAll('.card-item-addcart')].filter(vis).map(c=> {
        const s=c.querySelector('select.size-select');
        return {colour:c.querySelector('.box-feature .txt-info')?.innerText.trim()||'',
          selector_name:s?.name || '', selected:s?.value||'',
          label:s?.selectedOptions[0]?.text.trim()||'',
          options:[...(s?.options||[])].map(o=>({value:o.value,label:o.text.trim()})),
          links:[...c.querySelectorAll('a.btn-buy')].map(a=>({text:a.innerText.trim(),
             classes:[...a.classList],variant:a.getAttribute('data-restock-notice-goods'),
             visible:vis(a),disabled:a.getAttribute('aria-disabled')==='true'||a.classList.contains('disabled')}))};
       })};
}"""

ROSE_RENDERED_READ = r"""() => {
    const vis=e=>!!e&&!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&
       !e.closest('[hidden],[aria-hidden=true]');
    const form=document.querySelector('.variations_form'), c=form?.querySelector('button.single_add_to_cart_button');
    const options=sel=>[...(form?.querySelectorAll(sel+' [role=button]')||[])].filter(vis)
       .map(e=>({label:e.getAttribute('aria-label')||e.innerText.trim(),
        value:e.getAttribute('data-value'),selected:e.classList.contains('selected'),
        sold_out:e.classList.contains('sold-out') && /Sold out/i.test(e.getAttribute('aria-label')||'')}));
    return {url:location.href, title:document.querySelector('h1')?.innerText||'',
        colours:options('.wc-variation-thumbnails-variations-pa_colour'),
        sizes:options('.wc-variation-thumbnails-variations-pa_size'),
        cart:c?{visible:vis(c), text:c.innerText.trim(), classes:[...c.classList],
            disabled:!!c.disabled, aria_disabled:c.getAttribute('aria-disabled')==='true'}:{}};
}"""
