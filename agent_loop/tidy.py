"""薄い記事を「下書きに戻す」(削除はしない。あとで書き直して再公開できる)。

週1回の分析 (--weekly-review) の中で自動で行う:
  1. 公開中の全記事を ⑩記事の整理 シートに書き出し、「判断」を入れる
  2. 「判断」が「下書き」でまだ処理していない記事を下書きに戻す
シートの「判断」を「残す」に直すと、次から対象外になる (手で直した判断は引き継ぐ)。
手で動かすとき: --tidy-list (書き出すだけ) / --tidy-run (HATENA_CLEANUP_CONFIRM=1 で実行)

判断の決め方:
  - 商品比較記事 (このシステムの今の書き方)                   → 残す
  - テスト記事、このシステムのニュース解説・体験談風の記事      → 下書き
  - ③にない記事で、商品比較に切り替える前 (CUTOFF より前) のもの → 下書き
    (以前のツールがニュースを元に自動で書いた記事。実際には使っていないのに
     「私」の体験談のように書かれている)
  - ③にない記事で、それ以降のもの (たこちゃんが手で投稿した記事)  → 残す
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone

from . import hatena_edit, sheets
from .hatena_cleanup import _entries

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))

SHEET_TIDY = '⑩記事の整理'
TIDY_HEADER = ['公開日', 'タイトル', 'URL', '書いた人', '提案', '理由', '判断', '結果']
KEEP, DRAFT = '残す', '下書き'
CUTOFF = '2026-12-06'  # 商品比較記事に切り替えた日 (日本時間)


def propose(title: str, article_id: str | None, published: str = '') -> tuple[str, str, str]:
    """(書いた人, 提案, 理由)。published は日本時間の YYYY-MM-DD。"""
    if article_id is None:
        if published and published < CUTOFF:
            return '以前のツール', DRAFT, 'ニュースを元にAIが書いた記事 (体験談風)'
        return '手書き', KEEP, 'たこちゃんが投稿した記事'

    if 'テスト' in title and ('疎通' in title or title.startswith('【テスト】')):
        return 'このシステム', DRAFT, 'テスト記事'
    if '-f:' in article_id:
        return 'このシステム', KEEP, '製品解説記事 (今の書き方)'
    if 'p:' in article_id:
        return 'このシステム', KEEP, '商品比較記事'
    return 'このシステム', DRAFT, 'ニュース解説・体験談風のAI記事 (実際には使っていない)'


def _jst_date(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(JST).date().isoformat()
    except ValueError:
        return ts[:10]


def build_list() -> list[list]:
    """公開中の記事の一覧 (新しい順)。前回のシートの「判断」と「結果」は引き継ぐ。"""
    user, blog, auth = hatena_edit._auth()
    ids = {a['url']: a['id'] for a in sheets.list_posted_articles()}
    prev = {r['URL']: r for r in sheets.read_rows(SHEET_TIDY)}
    rows = []
    for e in _entries(user, blog, auth):
        if e['draft'] or not e['alternate']:
            continue
        published = _jst_date(e.get('published', ''))
        who, prop, why = propose(e['title'], ids.get(e['alternate']), published)
        old = prev.get(e['alternate'], {})
        rows.append([published, e['title'], e['alternate'], who, prop, why,
                     old.get('判断') or prop, old.get('結果', '')])
    # 下書きに戻した記事の行は消さずに残す (アクセスがあれば再公開するため)
    listed = {r[2] for r in rows}
    for url, old in prev.items():
        if url not in listed and old.get('結果'):
            rows.append([old.get(h, '') for h in TIDY_HEADER])
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


def run_list() -> int:
    rows = write_list()
    n_draft = sum(r[6] == DRAFT for r in rows)
    print(f'[tidy] 公開中 {len(rows)} 記事を「{SHEET_TIDY}」に書き出しました。'
          f'判断=下書き: {n_draft} / 残す: {len(rows) - n_draft}')
    for r in rows:
        print(f'  [{r[6]}] {r[0]} {r[1][:40]} ({r[5]})')
    print('[tidy] シートの「判断」列を確認・修正してから --tidy-run を実行してください')
    return 0


def write_list() -> list[list]:
    sheets.ensure_sheet(SHEET_TIDY, TIDY_HEADER)
    rows = build_list()
    sheets.replace_rows(SHEET_TIDY, TIDY_HEADER, rows)
    return rows


def auto() -> str:
    """週1回の分析から呼ぶ: 一覧を更新して、判断=下書き の記事を下書きに戻す。週報に書く1行を返す。"""
    write_list()
    rows = sheets.read_rows(SHEET_TIDY)
    n = sum(1 for r in rows if r.get('判断', '').strip() == DRAFT and not r.get('結果'))
    if not n:
        return ''
    rc = run_apply(confirm=True)
    after = sheets.read_rows(SHEET_TIDY)
    done = sum(1 for r in after if str(r.get('結果', '')).startswith('下書きに戻した'))
    msg = f'薄い記事の整理: {n}記事が対象'
    return msg + (' → はてなが下書きへの変更を受け付けず中止' if rc else f' → 下書きに戻した (累計{done}記事)')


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
        time.sleep(1)  # はてなに負担をかけない
    print(f'[tidy] {done}/{len(targets)} 記事を下書きに戻しました')
    return 0


_MOVED_RE = re.compile(r'URL変更:\s*(https?://[^\s)）]+)')


def restore_urls() -> str:
    """12/18 に公開に戻した記事は、はてな側でURLが変わってしまった (Google に載っていた元のURLが 404)。
    ⑩の結果に「URL変更: 新URL」とある記事を、カスタムURLで元のURLに戻す。
    戻せたら結果に「URL復旧済み」と書くので、毎朝呼んでも同じ記事は2回処理しない。"""
    rows = [r for r in sheets.read_rows(SHEET_TIDY)
            if _MOVED_RE.search(str(r.get('結果', ''))) and 'URL復旧済み' not in str(r.get('結果', ''))]
    if not rows:
        return ''
    user, blog, auth = hatena_edit._auth()
    by_url = {e['alternate']: e['edit'] for e in _entries(user, blog, auth) if e['alternate'] and e['edit']}
    done = 0
    for r in rows:
        old_url = str(r['URL']).strip()
        new_url = _MOVED_RE.search(str(r['結果'])).group(1)
        edit = by_url.get(new_url) or by_url.get(old_url)
        if not edit:
            log.warning('restore: entry not found %s', new_url)
            continue
        if old_url in by_url:  # すでに元のURL
            sheets.update_cells(SHEET_TIDY, r['_row'], 'H', [f'{r["結果"]} URL復旧済み'])
            done += 1
            continue
        path = old_url.split('/entry/', 1)[1]
        try:
            got = hatena_edit.set_custom_url(edit, path)
        except Exception as e:
            log.warning('restore failed %s: %s', old_url, e)
            break
        if got.rstrip('/') != old_url.rstrip('/'):
            log.warning('restore did not take effect: wanted %s, got %s', old_url, got)
            break  # はてなが受け付けないなら、ほかも同じなので止める
        sheets.update_cells(SHEET_TIDY, r['_row'], 'H', [f'{r["結果"]} URL復旧済み'])
        done += 1
        time.sleep(1)
    return f'URLの復旧: {done}/{len(rows)}記事を元のURLに戻した'
