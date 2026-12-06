"""公開済み記事の楽天リンクの点検 (週1回、--weekly-review の中で実行)。

公開したときは正しくても、時間がたつと商品が販売終了になり、リンク先が
「売り切れ」のページになる。記事ごとに商品カードの楽天リンクを確かめ、
買えなくなった商品のカードは「楽天市場で同じ商品名を検索する」リンクに差し替える。

別の商品に差し替えないのは、本文がその商品について書いているから
(本文と違う商品を載せると、リンクがずれる問題がまた起きる)。

安全のため:
  - 楽天APIが答えない時・商品を特定できない時 (None) は何もしない
  - 1回の点検で、調べた商品の半分以上が「販売終了」になったら、
    API 側の異常とみなして記事を書き換えない
"""

from __future__ import annotations

import logging
import os
import re

from src import product_search

from . import hatena_edit, sheets

log = logging.getLogger(__name__)

# build_card_html が作る商品カード1枚
#   以前の形: 外側 div の中に 情報 div、その中に ボタン div (閉じタグが3つ続く)
#   今の形  : 外側 div の中に 情報 div と ボタン div が並ぶ (ボタン div の後に閉じタグが2つ)
_CARD_RE = re.compile(
    r'<div style="display:flex;align-items:center;gap:16px;.*?</div>\s*</div>\s*</div>'
    r'|<div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px;.*?<div style="display:flex;gap:8px;.*?</div>\s*</div>',
    re.S)
_RAKUTEN_HREF_RE = re.compile(r'href="(https://hb\.afl\.rakuten\.co\.jp/[^"]+|https://item\.rakuten\.co\.jp/[^"]+)"')
_NAME_RE = re.compile(r'<h3[^>]*>(.*?)</h3>|<p style="font-weight:700;[^"]*">(.*?)</p>', re.S)
_CODE_RE = re.compile(r'<!-- rakuten-item:([^ ]+) -->')
_PRICE_RE = re.compile(r'<p style="[^"]*">楽天市場価格: ¥[\d,]+</p>')
MAX_ITEMS_PER_RUN = 300


def _unescape(s: str) -> str:
    return s.replace('&quot;', '"').replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')


def ended_card(card: str, affiliate_id: str) -> str:
    """販売終了した商品のカードを、同じ商品名の検索リンクにしたカードに直す。"""
    from .product_writer import clean_listing_name
    m = _NAME_RE.search(card)
    query = clean_listing_name(_unescape(m.group(1) or m.group(2)) if m else '')
    url = product_search.rakuten_search_affiliate_url(query, affiliate_id)
    card = _RAKUTEN_HREF_RE.sub(f'href="{url.replace("&", "&amp;")}"', card, count=1)
    card = _PRICE_RE.sub('<p style="font-size:13px;color:#888;margin:0 0 12px 0;">'
                         'この商品ページは販売終了しました。楽天市場で同じ商品名を検索できます。</p>', card)
    return card.replace('>楽天市場</a>', '>楽天市場で探す</a>').replace('>楽天市場で見る</a>', '>楽天市場で探す</a>')


def run(dry_run: bool = False) -> list[str]:
    """点検して、週報に書く短い報告の文を返す。"""
    blog = {'rakuten_app_id': os.environ.get('RAKUTEN_APP_ID', ''),
            'rakuten_access_key': os.environ.get('RAKUTEN_ACCESS_KEY', '')}
    aff = os.environ.get('RAKUTEN_AFFILIATE_ID', '')
    posted = sheets.list_posted_articles()
    edits = hatena_edit.find_edit_urls({a['url'] for a in posted})

    # 1) 全記事のカードを集める
    pages = []  # (公開URL, 編集URL, 本文, [(カード, itemCode)])
    for a in posted:
        edit = edits.get(a['url'])
        if not edit:
            continue
        content = hatena_edit.get_content(edit)
        cards = []
        for card in _CARD_RE.findall(content):
            h = _RAKUTEN_HREF_RE.search(card)
            ss = product_search.item_shop_slug(_unescape(h.group(1))) if h else None
            if not ss:
                continue  # 検索リンクに直し済み、または楽天以外
            c, n = _CODE_RE.search(card), _NAME_RE.search(card)
            key = (c.group(1) if c else '', ss[0], ss[1], _unescape(n.group(1) or n.group(2)) if n else '')
            cards.append((card, key))
        if cards:
            pages.append((a['url'], edit, content, cards))

    # 2) 楽天で買えるか確かめる (同じ商品は1回だけ)
    from .product_writer import clean_listing_name
    status: dict[tuple, bool | None] = {}
    for _, _, _, cards in pages:
        for _, key in cards:
            if key not in status and len(status) < MAX_ITEMS_PER_RUN:
                code, shop, slug, name = key
                status[key] = product_search.item_status(
                    blog, item_code=code, shop=shop, slug=slug, name=clean_listing_name(name))
    known = [v for v in status.values() if v is not None]
    ended = [c for c, v in status.items() if v is False]
    if not known:
        return ['商品リンク点検: 楽天APIが答えず、今週は休み'] if status else []
    if len(ended) >= 2 and len(ended) * 2 >= len(known):
        log.warning('link check: %d/%d ended — treating as an API problem', len(ended), len(known))
        return [f'商品リンク点検: {len(ended)}/{len(known)}件が販売終了と出たため、楽天側の異常とみなし書き換えなし']

    # 3) 販売終了の商品カードを差し替える
    fixed_pages = 0
    for url, edit, content, cards in pages:
        new = content
        for card, key in cards:
            if status.get(key) is False:
                new = new.replace(card, ended_card(card, aff))
        if new != content:
            fixed_pages += 1
            if not dry_run:
                hatena_edit.set_content(edit, new)
            log.info('link check: replaced ended items in %s', url)
    return [f'商品リンク点検: {len(known)}商品を確認、販売終了{len(ended)}件 '
            f'({fixed_pages}記事のリンクを検索リンクに変更)']
