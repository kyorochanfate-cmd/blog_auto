"""発売後の更新 (週1回、--weekly-review の中で実行)。

製品解説の記事 (focus_writer) は発表の直後に書くので、まだ楽天で売られていないことが多く、
その時は「楽天市場で「製品名」を探す」という検索ボタンを置いている。
発売されて楽天に商品ページができたら、そのボタンを商品カード (写真・価格つき) に差し替え、
記事の頭に「追記」を1行入れる。買いたい人がすぐ買えるようにするため。

安全のため:
  - 書いた時と同じ探し方 (focus_writer.rakuten_item: 製品名との一致度 0.6 以上) で見つかった時だけ差し替える
  - 公開から MAX_AGE_DAYS 日を過ぎた記事は探さない (話題が過ぎているため)
  - 1回に MAX_PER_RUN 記事まで
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone

from . import focus_writer, hatena_edit, sheets

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
MIN_AGE_DAYS = 2
MAX_AGE_DAYS = 120
MAX_PER_RUN = 250  # 1日2本 × MAX_AGE_DAYS 日ぶんが入る数

# focus_writer.rakuten_button が商品を見つけられなかった時に置くボタン
SEARCH_BUTTON_RE = re.compile(
    r'<a href="[^"]*" target="_blank" rel="nofollow sponsored noopener" '
    r'style="display:block;text-align:center;background:#bf0000;[^"]*">楽天市場で「([^」<]+)」を探す</a>')
NOTE_MARK = '楽天市場で取り扱いが始まったので'


def replace_buttons(content: str, card: str, today: date) -> str:
    """検索ボタンを商品カードにし、広告表示の注記のあとに追記を1行入れる。"""
    new = SEARCH_BUTTON_RE.sub(lambda _m: card, content)
    if new == content or NOTE_MARK in new:
        return new
    note = (f'<p style="font-size:13px;color:#777;">※{today.month}月{today.day}日追記: '
            f'{NOTE_MARK}、商品ページへのリンクに差し替えました。価格は変わることがあります。</p>')
    first = new.find('</p>')  # 書き出しのあとの注記 (広告表示) の後ろ
    if first != -1 and 'アフィリエイト広告' in new[:first]:
        return new[:first + 4] + '\n\n' + note + new[first + 4:]
    return note + '\n\n' + new


def run(dry_run: bool = False, today: date | None = None) -> list[str]:
    today = today or datetime.now(JST).date()
    targets = []
    for a in sheets.list_posted_articles():
        if '-f:' not in a.get('id', ''):
            continue
        try:
            age = (today - datetime.fromisoformat(a['posted_at'].replace('Z', '+00:00')).date()).days
        except ValueError:
            continue
        if MIN_AGE_DAYS <= age <= MAX_AGE_DAYS:
            targets.append(a)
    if not targets:
        return []
    edits = hatena_edit.find_edit_urls({a['url'] for a in targets})
    checked = updated = 0
    for a in sorted(targets, key=lambda a: a['posted_at'], reverse=True):
        if checked >= MAX_PER_RUN:
            break
        edit = edits.get(a['url'])
        if not edit:
            continue
        content = hatena_edit.get_content(edit)
        m = SEARCH_BUTTON_RE.search(content)
        if not m:
            continue  # 書いた時から商品カードがある、または差し替え済み
        checked += 1
        product = focus_writer.product_of(a['id']) or m.group(1)
        found = focus_writer.rakuten_item(product)
        if not found:
            continue
        card = focus_writer.rakuten_button({'product': product}, found, os.environ.get('AMAZON_AFFILIATE_TAG', ''))
        new = replace_buttons(content, card, today)
        if new != content:
            updated += 1
            if not dry_run:
                hatena_edit.set_content(edit, new)
            log.info('release update: added rakuten card to %s', a['url'])
    if not checked:
        return []
    return [f'発売後の更新: {checked}記事で楽天を確認、{updated}記事に商品カードを追加']
