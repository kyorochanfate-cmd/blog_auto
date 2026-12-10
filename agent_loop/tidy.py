"""薄い記事を「下書きに戻す」(削除はしない。あとで書き直して再公開できる)。

手順:
  1. --tidy-list  公開中の全記事を ⑩記事の整理 シートに書き出し、提案と「判断」を入れる
  2. シートを見て、残したい記事の「判断」を「残す」に、外したい記事を「下書き」に直す
  3. --tidy-run   「判断」が「下書き」の行を表示するだけ
     HATENA_CLEANUP_CONFIRM=1 で --tidy-run  実際に下書きに戻す

提案の決め方:
  - 商品比較記事 (このシステムの今の書き方)       → 残す
  - テスト記事                                    → 下書き
  - このシステムが書いたニュース解説・体験談風の記事 → 下書き
  - ③にない記事 (手で書いた記事、または以前のツールの記事) → 残す (要確認)
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import hatena_edit, sheets
from .hatena_cleanup import _entries

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))

SHEET_TIDY = '⑩記事の整理'
TIDY_HEADER = ['公開日', 'タイトル', 'URL', '書いた人', '提案', '理由', '判断', '結果']
KEEP, DRAFT = '残す', '下書き'


def propose(title: str, article_id: str | None) -> tuple[str, str, str]:
    """(書いた人, 提案, 理由)"""
    if article_id is None:
        return ('手書き/以前のツール', KEEP,
                '③にない記事。たこちゃんが書いたものなら残す。AIの記事なら「下書き」に')
    if 'テスト' in title and ('疎通' in title or title.startswith('【テスト】')):
        return 'このシステム', DRAFT, 'テスト記事'
    if 'p:' in article_id:
        return 'このシステム', KEEP, '商品比較記事 (今の書き方)'
    return 'このシステム', DRAFT, 'ニュース解説・体験談風のAI記事 (実際には使っていない)'


def build_list() -> list[list]:
    """公開中の記事の一覧 (新しい順)。前回のシートの「判断」と「結果」は引き継ぐ。"""
    user, blog, auth = hatena_edit._auth()
    ids = {a['url']: a['id'] for a in sheets.list_posted_articles()}
    prev = {r['URL']: r for r in sheets.read_rows(SHEET_TIDY)}
    rows = []
    for e in _entries(user, blog, auth):
        if e['draft'] or not e['alternate']:
            continue
        who, prop, why = propose(e['title'], ids.get(e['alternate']))
        old = prev.get(e['alternate'], {})
        rows.append([e.get('published', '')[:10], e['title'], e['alternate'], who, prop, why,
                     old.get('判断') or prop, old.get('結果', '')])
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


def run_list() -> int:
    sheets.ensure_sheet(SHEET_TIDY, TIDY_HEADER)
    rows = build_list()
    sheets.replace_rows(SHEET_TIDY, TIDY_HEADER, rows)
    n_draft = sum(r[6] == DRAFT for r in rows)
    print(f'[tidy] 公開中 {len(rows)} 記事を「{SHEET_TIDY}」に書き出しました。'
          f'判断=下書き: {n_draft} / 残す: {len(rows) - n_draft}')
    for r in rows:
        print(f'  [{r[6]}] {r[0]} {r[1][:40]} ({r[5]})')
    print('[tidy] シートの「判断」列を確認・修正してから --tidy-run を実行してください')
    return 0


def run_apply(confirm: bool) -> int:
    rows = sheets.read_rows(SHEET_TIDY)
    targets = [r for r in rows if r.get('判断', '').strip() == DRAFT and not r.get('結果')]
    print(f'[tidy] 下書きに戻す対象: {len(targets)} 記事')
    for r in targets:
        print(f'  - {r["公開日"]} {r["タイトル"][:50]}')
    if not confirm:
        print('[tidy] 確認モードのため何も変えていません (CONFIRM=1 で実行)')
        return 0
    if not targets:
        return 0

    edits = hatena_edit.find_edit_urls({r['URL'] for r in targets})
    today = datetime.now(JST).date().isoformat()
    done = 0
    for r in targets:
        edit = edits.get(r['URL'])
        if not edit:
            sheets.update_cells(SHEET_TIDY, r['_row'], 'H', ['記事が見つからない'])
            continue
        try:
            ok = hatena_edit.set_draft(edit)
        except Exception as e:
            log.exception('set_draft failed')
            ok = False
            print(f'[tidy] ERROR: {r["タイトル"][:40]}: {e}')
        if not ok:
            # 1本目で失敗したら、はてなが「公開→下書き」を受け付けないとみなして止める
            sheets.update_cells(SHEET_TIDY, r['_row'], 'H', ['失敗 (下書きにならなかった)'])
            print('[tidy] 下書きに戻せませんでした。ここで止めます。'
                  'はてなの管理画面から手で下書きにしてください。')
            return 1
        sheets.update_cells(SHEET_TIDY, r['_row'], 'H', [f'下書きに戻した {today}'])
        # 週報・リンク点検の対象から外す (③の status を posted 以外に)。
        # cleanup-drafts は status=posted の下書きだけを消すので、これで削除の対象にもならない
        sheets.set_queue_status_by_url(r['URL'], 'unpublished')
        done += 1
    print(f'[tidy] {done}/{len(targets)} 記事を下書きに戻しました')
    return 0
