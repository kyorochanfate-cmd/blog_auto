"""Google Sheets I/O for the AI agent loop.

シート構成 (1つの SPREADSHEET_ID 内に以下の3タブ):

  ①現状データ      : ts | date | page_path | page_title | views | avg_engagement_sec | gemini_summary
  ②新テイスト方針指示書 : Claude Pro が Web UI から手動で更新するので Python は読まない
  ③投稿待ち記事    : id | created_at | title | body_md | status | hatena_url | posted_at | error
                    status: pending / posted / failed
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from googleapiclient.discovery import build

SCOPES = ['https://www.googleapis.com/auth/spreadsheets']

SHEET_CURRENT = '①現状データ'
SHEET_POLICY = '②新テイスト方針指示書'
SHEET_QUEUE = '③投稿待ち記事'
SHEET_PUBLISHED = '④公開済み記事'
SHEET_FEEDBACK = '⑤フィードバック'

QUEUE_HEADER = [
    'id', 'created_at', 'title', 'body_md',
    'status', 'hatena_url', 'posted_at', 'error',
]
CURRENT_HEADER = [
    'ts', 'date', 'page_path', 'page_title',
    'views', 'avg_engagement_sec', 'gemini_summary',
]
PUBLISHED_HEADER = ['posted_at', 'title', 'url']
FEEDBACK_HEADER = ['date', 'article_url_or_topic', 'feedback']


@dataclass
class QueuedArticle:
    row: int  # 1-indexed sheet row
    id: str
    title: str
    body_md: str
    created_at: str = ''


def _service():
    from .gauth import credentials
    return build('sheets', 'v4', credentials=credentials(SCOPES), cache_discovery=False)


def _spreadsheet_id() -> str:
    return os.environ['SPREADSHEET_ID']


def ensure_headers() -> None:
    """初回実行時に各シートのヘッダ行を整える。"""
    svc = _service()
    sid = _spreadsheet_id()
    meta = svc.spreadsheets().get(spreadsheetId=sid).execute()
    existing = {s['properties']['title'] for s in meta.get('sheets', [])}

    requests_body: list[dict[str, Any]] = []
    for name in (SHEET_CURRENT, SHEET_POLICY, SHEET_QUEUE, SHEET_PUBLISHED, SHEET_FEEDBACK):
        if name not in existing:
            requests_body.append({'addSheet': {'properties': {'title': name}}})
    if requests_body:
        svc.spreadsheets().batchUpdate(
            spreadsheetId=sid, body={'requests': requests_body}
        ).execute()

    for name, header in (
        (SHEET_CURRENT, CURRENT_HEADER),
        (SHEET_QUEUE, QUEUE_HEADER),
        (SHEET_PUBLISHED, PUBLISHED_HEADER),
        (SHEET_FEEDBACK, FEEDBACK_HEADER),
    ):
        rng = f"'{name}'!1:1"
        got = svc.spreadsheets().values().get(spreadsheetId=sid, range=rng).execute()
        if not got.get('values'):
            svc.spreadsheets().values().update(
                spreadsheetId=sid,
                range=rng,
                valueInputOption='RAW',
                body={'values': [header]},
            ).execute()


def append_current(rows: list[list[Any]]) -> None:
    if not rows:
        return
    svc = _service()
    svc.spreadsheets().values().append(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_CURRENT}'!A1",
        valueInputOption='RAW',
        insertDataOption='INSERT_ROWS',
        body={'values': rows},
    ).execute()


def fetch_pending_articles() -> list[QueuedArticle]:
    """status が空 or 'pending' な行を返す。"""
    svc = _service()
    rng = f"'{SHEET_QUEUE}'!A1:H"
    got = svc.spreadsheets().values().get(spreadsheetId=_spreadsheet_id(), range=rng).execute()
    values = got.get('values', [])
    if len(values) <= 1:
        return []
    out: list[QueuedArticle] = []
    for idx, row in enumerate(values[1:], start=2):
        padded = row + [''] * (len(QUEUE_HEADER) - len(row))
        rid, created, title, body, status, *_ = padded
        if status and status.lower() not in ('', 'pending'):
            continue
        if not title or not body:
            continue
        out.append(QueuedArticle(row=idx, id=rid or f'row{idx}', title=title, body_md=body,
                                 created_at=created))
    return out


def mark_posted(row: int, hatena_url: str, posted_at: str) -> None:
    svc = _service()
    svc.spreadsheets().values().update(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!E{row}:H{row}",
        valueInputOption='RAW',
        body={'values': [['posted', hatena_url, posted_at, '']]},
    ).execute()


def read_current_recent(limit: int = 200) -> list[list[Any]]:
    """①現状データから直近 limit 行を返す (ヘッダ除く)。"""
    svc = _service()
    rng = f"'{SHEET_CURRENT}'!A1:G"
    got = svc.spreadsheets().values().get(spreadsheetId=_spreadsheet_id(), range=rng).execute()
    values = got.get('values', [])
    if len(values) <= 1:
        return []
    return values[1:][-limit:]


def read_policy() -> str:
    """②新テイスト方針指示書 A1 セルの内容を返す。空なら ''。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_POLICY}'!A1",
    ).execute()
    values = got.get('values', [])
    if not values or not values[0]:
        return ''
    return values[0][0]


def write_policy(text: str) -> None:
    """②新テイスト方針指示書 A1 セルに上書き。"""
    svc = _service()
    svc.spreadsheets().values().update(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_POLICY}'!A1",
        valueInputOption='RAW',
        body={'values': [[text]]},
    ).execute()


def list_queue_titles() -> list[str]:
    """③投稿待ち記事の全タイトル (重複検出用)。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!C2:C",
    ).execute()
    return [row[0] for row in got.get('values', []) if row]


def list_queue_ids() -> list[str]:
    """③投稿待ち記事の ID 列 (商品紹介記事はテーマを ID に含めている)。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!A2:A",
    ).execute()
    return [row[0] for row in got.get('values', []) if row]


def list_agent_posted_urls() -> set[str]:
    """このシステムが Hatena に送った記事の URL (③で status=posted のもの)。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!E2:F",
    ).execute()
    return {r[1] for r in got.get('values', []) if len(r) >= 2 and r[0] == 'posted' and r[1]}


def append_queue_article(article_id: str, created_at: str, title: str, body_md: str) -> None:
    """③投稿待ち記事の末尾に1行追加。status は空 = pending 扱い。"""
    svc = _service()
    svc.spreadsheets().values().append(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!A1",
        valueInputOption='RAW',
        insertDataOption='INSERT_ROWS',
        body={'values': [[article_id, created_at, title, body_md, '', '', '', '']]},
    ).execute()


def backfill_published_from_queue() -> int:
    """③で status=posted な記事を ④ に取り込む (URL重複は無視)。

    一度だけ走らせれば既存ブログ記事を内部リンクの素材に使えるようになる。
    冪等: 既に ④ に存在する URL は再追加しない。
    """
    svc = _service()
    sid = _spreadsheet_id()
    # ③ の posted 行
    q = svc.spreadsheets().values().get(
        spreadsheetId=sid, range=f"'{SHEET_QUEUE}'!A1:H",
    ).execute().get('values', [])
    # ④ に既にあるURL
    p = svc.spreadsheets().values().get(
        spreadsheetId=sid, range=f"'{SHEET_PUBLISHED}'!A2:C",
    ).execute().get('values', [])
    have = {r[2] for r in p if len(r) >= 3 and r[2]}

    added: list[list[str]] = []
    for row in q[1:]:
        padded = row + [''] * (8 - len(row))
        _id, _created, title, _body, status, hatena_url, posted_at, _err = padded[:8]
        if status != 'posted' or not hatena_url or not title:
            continue
        if hatena_url in have:
            continue
        added.append([posted_at or '', title, hatena_url])
        have.add(hatena_url)

    if added:
        svc.spreadsheets().values().append(
            spreadsheetId=sid,
            range=f"'{SHEET_PUBLISHED}'!A1",
            valueInputOption='RAW',
            insertDataOption='INSERT_ROWS',
            body={'values': added},
        ).execute()
    return len(added)


def record_published(title: str, url: str, posted_at: str) -> None:
    """④公開済み記事の末尾に1行追加。"""
    svc = _service()
    svc.spreadsheets().values().append(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_PUBLISHED}'!A1",
        valueInputOption='RAW',
        insertDataOption='INSERT_ROWS',
        body={'values': [[posted_at, title, url]]},
    ).execute()


def list_published(limit: int = 50) -> list[dict[str, str]]:
    """④公開済み記事を新しい順で limit 件返す。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_PUBLISHED}'!A2:C",
    ).execute()
    rows = got.get('values', [])
    out: list[dict[str, str]] = []
    for r in rows:
        padded = r + [''] * (3 - len(r))
        posted_at, title, url = padded[:3]
        if title and url:
            out.append({'posted_at': posted_at, 'title': title, 'url': url})
    return out[::-1][:limit]


def read_feedback(limit: int = 10) -> list[dict[str, str]]:
    """⑤フィードバックを新しい順で limit 件返す。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_FEEDBACK}'!A2:C",
    ).execute()
    rows = got.get('values', [])
    out: list[dict[str, str]] = []
    for r in rows:
        padded = r + [''] * (3 - len(r))
        d, target, fb = padded[:3]
        if fb.strip():
            out.append({'date': d, 'target': target, 'feedback': fb})
    return out[::-1][:limit]


def mark_failed(row: int, error: str) -> None:
    svc = _service()
    svc.spreadsheets().values().update(
        spreadsheetId=_spreadsheet_id(),
        range=f"'{SHEET_QUEUE}'!E{row}:H{row}",
        valueInputOption='RAW',
        body={'values': [['failed', '', '', error[:500]]]},
    ).execute()


# ──────────────── 週1回の分析用シート ────────────────

SHEET_WEEKLY = '⑥週報'
SHEET_THEMES = '⑦テーマ評価'
SHEET_SALES = '⑧売上（月1回手入力）'
SHEET_CHANGES = '⑨改善ログ'

WEEKLY_HEADER = ['週', '検索表示', '検索クリック', 'PV', '商品リンククリック', '記事数',
                 '①検索で上位に出ていない', '②タイトルが弱い', '③すぐ帰られる', '④リンクが押されない',
                 '問題なし', '判定保留(データ不足)', '今週やったこと', '売上(直近の手入力)']
THEMES_HEADER = ['テーマ', '記事数', '検索表示', 'PV', '商品リンククリック', 'スコア', '選ばれやすさ', '更新日']
SALES_HEADER = ['月(例 2026-12)', '楽天の成果(円)', 'Amazonの成果(円)', 'メモ']
CHANGES_HEADER = ['日付', '記事URL', '変更内容', '変更前', '変更後', '変更前の数値', '状態', '判定日', '判定結果']


def ensure_sheet(name: str, header: list[str]) -> None:
    svc = _service()
    sid = _spreadsheet_id()
    meta = svc.spreadsheets().get(spreadsheetId=sid).execute()
    if name not in {s['properties']['title'] for s in meta.get('sheets', [])}:
        svc.spreadsheets().batchUpdate(spreadsheetId=sid, body={
            'requests': [{'addSheet': {'properties': {'title': name}}}]}).execute()
    got = svc.spreadsheets().values().get(spreadsheetId=sid, range=f"'{name}'!1:1").execute()
    if not got.get('values'):
        svc.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{name}'!A1", valueInputOption='RAW',
            body={'values': [header]}).execute()


def read_rows(name: str) -> list[dict]:
    """1行目を見出しとして、2行目以降を dict のリストで返す。"""
    svc = _service()
    got = svc.spreadsheets().values().get(spreadsheetId=_spreadsheet_id(), range=f"'{name}'!A1:Z").execute()
    values = got.get('values', [])
    if len(values) <= 1:
        return []
    header = values[0]
    return [{h: (r[i] if i < len(r) else '') for i, h in enumerate(header)} | {'_row': n}
            for n, r in enumerate(values[1:], start=2)]


def append_rows(name: str, rows: list[list]) -> None:
    if not rows:
        return
    _service().spreadsheets().values().append(
        spreadsheetId=_spreadsheet_id(), range=f"'{name}'!A1", valueInputOption='RAW',
        insertDataOption='INSERT_ROWS', body={'values': rows}).execute()


def replace_rows(name: str, header: list[str], rows: list[list]) -> None:
    """見出しを残して中身を入れ替える。"""
    svc = _service()
    sid = _spreadsheet_id()
    svc.spreadsheets().values().clear(spreadsheetId=sid, range=f"'{name}'!A2:Z").execute()
    if rows:
        svc.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{name}'!A2", valueInputOption='RAW',
            body={'values': rows}).execute()


def update_cells(name: str, row: int, first_col: str, values: list) -> None:
    _service().spreadsheets().values().update(
        spreadsheetId=_spreadsheet_id(), range=f"'{name}'!{first_col}{row}",
        valueInputOption='RAW', body={'values': [values]}).execute()


def list_posted_articles() -> list[dict]:
    """③で公開済みの記事: id, title, url, posted_at。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(), range=f"'{SHEET_QUEUE}'!A2:G").execute()
    out = []
    for r in got.get('values', []):
        r = r + [''] * (7 - len(r))
        rid, _created, title, _body, status, url, posted_at = r[:7]
        if status == 'posted' and url:
            out.append({'id': rid, 'title': title, 'url': url, 'posted_at': posted_at})
    return out


def set_queue_status_by_url(url: str, status: str) -> bool:
    """③で hatena_url が一致する行の status を書き換える。"""
    svc = _service()
    got = svc.spreadsheets().values().get(
        spreadsheetId=_spreadsheet_id(), range=f"'{SHEET_QUEUE}'!E2:F").execute()
    for n, r in enumerate(got.get('values', []), start=2):
        if len(r) >= 2 and r[1] == url:
            update_cells(SHEET_QUEUE, n, 'E', [status])
            return True
    return False


# ──────────────── 学習用シート (伸びた記事・追加テーマ・他ブログ) ────────────────

SHEET_WINNERS = '⑪伸びた記事'
SHEET_EXTRA_THEMES = '⑫追加テーマ'
SHEET_OTHERS = '⑬他ブログの人気記事'
WINNERS_HEADER = ['順位', 'タイトル', 'URL', 'テーマ', '検索語', 'カテゴリー', '検索表示', '検索クリック',
                  'PV', '商品リンククリック', 'スコア', '更新日']
EXTRA_THEMES_HEADER = ['追加日', 'キーワード', '呼び名', 'カテゴリー', '理由', '楽天の商品数']
OTHERS_HEADER = ['取得日', 'タグ', 'タイトル', 'ブックマーク数', 'サイト']


def read_rows_safe(name: str) -> list[dict]:
    """シートが無い・読めない時は空。記事作成を止めないため。"""
    try:
        return read_rows(name)
    except Exception as e:
        logging.getLogger(__name__).info('read %s failed: %s', name, e)
        return []
