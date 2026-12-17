"""毎朝の記事作成の前に行う「学習」。結果は記事づくりの参考として product_writer が読む。

1. 下書きに戻した記事のうち、まだ検索やアクセスがあるものを公開に戻す (⑩記事の整理)
2. 伸びた記事 (新しい記事も古い記事も) を並べる (⑪伸びた記事)
   → 検索語選び・タイトルの参考にする
3. 他のブログで人気の記事タイトルを集める (はてなブックマーク。タイトルと人気度だけ) (⑬)
   → タイトルの形・話題の参考にする。本文は読まない
4. 週1回、2 と 3 から新しいテーマを最大3つ提案させ、楽天で商品が見つかるものだけ追加する (⑫)
5. サイトマップを Search Console に送る (新しい記事を早く見つけてもらう)

どれかが失敗しても、ほかと記事作成は続ける。
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from datetime import date, datetime, timedelta

from . import sheets

log = logging.getLogger(__name__)

# 下書きから戻す基準 (直近28日)。どれか1つ満たせば戻す
REVIVE_MIN_CLICKS = 1
REVIVE_MIN_IMPRESSIONS = 20
REVIVE_MIN_PV = 5
REVIVE_MAX_PER_RUN = 20
WINNERS_TOP = 15
THEME_PROPOSAL_INTERVAL_DAYS = 6
THEME_PROPOSALS_PER_WEEK = 3
OTHER_BLOG_TAGS = ['ガジェット', '家電', '買ってよかった', '便利グッズ']


def score(m: dict) -> float:
    return (m.get('clicks', 0) * 10 + m.get('impressions', 0) * 0.5 + m.get('pv', 0)
            + m.get('link_clicks', 0) * 20)


# ──────────── 1. 下書きから戻す ────────────

def should_revive(m: dict) -> bool:
    return (m.get('clicks', 0) >= REVIVE_MIN_CLICKS or m.get('impressions', 0) >= REVIVE_MIN_IMPRESSIONS
            or m.get('pv', 0) >= REVIVE_MIN_PV)


def revive(metrics: dict[str, dict], today: date, dry_run: bool = False) -> str:
    from . import hatena_edit, tidy
    from .hatena_cleanup import _entries
    from .performance import path_of
    rows = sheets.read_rows(tidy.SHEET_TIDY)
    drafted = [r for r in rows if str(r.get('結果', '')).startswith('下書きに戻した')]
    hits = [(r, metrics.get(path_of(r['URL']), {})) for r in drafted]
    hits = [(r, m) for r, m in hits if should_revive(m)]
    hits.sort(key=lambda x: -score(x[1]))
    hits = hits[:REVIVE_MAX_PER_RUN]
    if not hits:
        return ''
    if dry_run:
        return f'下書き記事の再公開: {len(hits)}記事が対象 (確認のみ)'
    user, blog, auth = hatena_edit._auth()
    entries = _entries(user, blog, auth)
    by_url = {e['alternate']: e['edit'] for e in entries if e['alternate'] and e['edit']}
    by_title = {e['title']: e['edit'] for e in entries if e['draft'] and e['edit']}
    done, moved = 0, 0
    for r, m in hits:
        edit = by_url.get(r['URL']) or by_title.get(r['タイトル'])
        if not edit:
            continue
        try:
            ok, new_url = hatena_edit.set_published(edit)
        except Exception as e:
            log.warning('republish failed %s: %s', r['URL'], e)
            continue
        if not ok:
            log.warning('republish did not take effect: %s', r['URL'])
            break  # はてなが受け付けないなら、ほかも同じなので止める
        note = f'復活 {today.isoformat()}'
        if new_url and new_url != r['URL']:
            note += f' (URL変更: {new_url})'
            moved += 1
        sheets.update_cells(tidy.SHEET_TIDY, r['_row'], 'G', [tidy.KEEP, note])
        sheets.set_queue_status_by_url(r['URL'], 'posted')
        done += 1
    msg = f'下書き記事の再公開: {done}記事 (検索やアクセスがあったもの)'
    return msg + (f'、うち{moved}記事はURLが変わった' if moved else '')


# ──────────── 2. 伸びた記事 ────────────

def winners(metrics: dict[str, dict], gsc_queries: dict[str, list[str]], today: date) -> list[list]:
    from . import tidy
    from .performance import path_of
    from .product_writer import angle_of, categories_for, theme_kw_of
    arts: dict[str, dict] = {}
    for r in sheets.read_rows_safe(tidy.SHEET_TIDY):
        if r.get('判断') == tidy.KEEP and r.get('URL'):
            arts[r['URL']] = {'title': r.get('タイトル', ''), 'id': ''}
    for a in sheets.list_posted_articles():
        arts[a['url']] = {'title': a['title'], 'id': a['id']}
    rows = []
    for url, a in arts.items():
        p = path_of(url)
        m = metrics.get(p, {})
        sc = score(m)
        if sc <= 0:
            continue
        q = angle_of(a['id']) or (gsc_queries.get(p) or [''])[0]
        rows.append([0, a['title'], url, theme_kw_of(a['id']), q, ' / '.join(categories_for(a['id'])),
                     m.get('impressions', 0), m.get('clicks', 0), m.get('pv', 0), m.get('link_clicks', 0),
                     round(sc, 1), today.isoformat()])
    rows.sort(key=lambda r: -r[10])
    rows = rows[:WINNERS_TOP]
    for i, r in enumerate(rows, 1):
        r[0] = i
    return rows


# ──────────── 3. 他のブログの人気記事 ────────────

_ITEM_RE = re.compile(r'<item[^>]*>.*?<title>(.*?)</title>.*?<link>(.*?)</link>.*?'
                      r'<hatena:bookmarkcount>(\d+)</hatena:bookmarkcount>', re.S)


def other_blogs(today: date) -> list[list]:
    """はてなブックマークで人気の記事 (タグ別)。タイトル・ブックマーク数・サイト名だけ。"""
    import requests
    rows, seen = [], set()
    for tag in OTHER_BLOG_TAGS:
        try:
            r = requests.get('https://b.hatena.ne.jp/search/tag', timeout=20,
                             params={'q': tag, 'mode': 'rss', 'sort': 'popular'},
                             headers={'User-Agent': 'BlogAutoTool/1.0'})
            r.raise_for_status()
        except Exception as e:
            log.info('hatena bookmark rss failed for %s: %s', tag, e)
            continue
        for title, link, n in _ITEM_RE.findall(r.text):
            title = html.unescape(title).strip()
            if title in seen:
                continue
            seen.add(title)
            site = re.sub(r'^https?://([^/]+).*$', r'\1', html.unescape(link))
            rows.append([today.isoformat(), tag, title[:120], int(n), site])
    rows.sort(key=lambda r: -r[3])
    return rows[:80]


# ──────────── 4. 新しいテーマの提案 ────────────

_THEME_PROMPT = """ガジェット・家電の比較ブログで、新しく扱う商品ジャンルを最大{n}つ提案してください。

今扱っているジャンル: {names}
このブログで読まれた記事: {wins}
他のブログで話題の記事タイトル: {others}

条件:
- 楽天市場で買える、具体的な商品ジャンル (例: 「エルゴノミクスマウス」「ふとん乾燥袋」)。今のジャンルと重ならない
- 読まれた記事・話題の記事に関係があり、大手サイトが手薄な、用途のはっきりしたもの
- カテゴリーは次から1つ選ぶ: {groups}

出力 (JSONのみ): {{"themes": [{{"kw": "楽天の検索キーワード (2〜3語)", "name": "記事での呼び名", "category": "...", "reason": "理由 (30字以内)"}}]}}
"""


def propose_themes(win_rows: list[list], other_rows: list[list], today: date) -> list[list]:
    from google import genai
    from .product_writer import (CATEGORY_GROUPS, _products_for, _rakuten_blog, _strip_fences,
                                 all_themes)
    themes = all_themes()
    names = '、'.join(t['name'] for t in themes)
    wins = ' / '.join(r[1] for r in win_rows[:10]) or '(まだ少ない)'
    others = ' / '.join(r[2] for r in other_rows[:20]) or '(なし)'
    prompt = (_THEME_PROMPT.replace('{n}', str(THEME_PROPOSALS_PER_WEEK)).replace('{names}', names)
              .replace('{wins}', wins).replace('{others}', others)
              .replace('{groups}', '、'.join(CATEGORY_GROUPS))
              .replace('{{', '{').replace('}}', '}'))
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    resp = client.models.generate_content(model=os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash'),
                                          contents=prompt)
    cands = json.loads(_strip_fences(resp.text or '{}')).get('themes') or []
    known_kw = {t['kw'] for t in themes}
    known_name = {t['name'] for t in themes}
    blog = _rakuten_blog()
    out = []
    for c in cands[:THEME_PROPOSALS_PER_WEEK]:
        kw, name = str(c.get('kw') or '').strip(), str(c.get('name') or '').strip()
        cat = str(c.get('category') or '').strip()
        if not kw or not name or kw in known_kw or name in known_name or cat not in CATEGORY_GROUPS:
            continue
        products = _products_for({'kw': kw, 'name': name}, kw, blog)
        if len(products) < 2:
            log.info('proposed theme %s: only %d products, skipped', name, len(products))
            continue
        out.append([today.isoformat(), kw, name, cat, str(c.get('reason') or '')[:60], len(products)])
    return out


def _last_proposal(rows: list[dict]) -> date | None:
    ds = []
    for r in rows:
        try:
            ds.append(date.fromisoformat(r.get('追加日', '')))
        except ValueError:
            pass
    return max(ds) if ds else None


# ──────────── 5. サイトマップ ────────────

def submit_sitemap() -> str:
    from googleapiclient.discovery import build
    from .gauth import credentials
    site = os.environ['GSC_SITE_URL']
    blog_url = site if site.startswith('http') else f'https://{os.environ["HATENA_BLOG_ID"]}/'
    feed = blog_url.rstrip('/') + '/sitemap.xml'
    svc = build('searchconsole', 'v1', credentials=credentials(['https://www.googleapis.com/auth/webmasters']),
                cache_discovery=False)
    svc.sitemaps().submit(siteUrl=site, feedpath=feed).execute()
    return feed


# ──────────── 本体 ────────────

def run_daily(today: date | None = None, dry_run: bool = False) -> list[str]:
    from .performance import JST, fetch_ga4, fetch_gsc
    today = today or datetime.now(JST).date()
    out: list[str] = []
    for name, header in [(sheets.SHEET_WINNERS, sheets.WINNERS_HEADER),
                         (sheets.SHEET_EXTRA_THEMES, sheets.EXTRA_THEMES_HEADER),
                         (sheets.SHEET_OTHERS, sheets.OTHERS_HEADER)]:
        sheets.ensure_sheet(name, header)

    gsc_pages, gsc_queries, ga4 = {}, {}, {}
    try:
        gsc_pages, gsc_queries = fetch_gsc(today)
    except Exception as e:
        log.warning('Search Console を読めませんでした: %s', e)
    try:
        ga4 = fetch_ga4(today)
    except Exception as e:
        log.warning('GA4 を読めませんでした: %s', e)
    metrics: dict[str, dict] = {}
    for p in set(gsc_pages) | set(ga4):
        metrics[p] = {**gsc_pages.get(p, {}), **ga4.get(p, {})}

    steps = [
        ('再公開', lambda: revive(metrics, today, dry_run)),
    ]
    for label, fn in steps:
        try:
            msg = fn()
            if msg:
                out.append(msg)
        except Exception as e:
            log.warning('%s failed: %s', label, e)
            out.append(f'{label}: 失敗 ({str(e)[:60]})')

    win_rows: list[list] = []
    try:
        win_rows = winners(metrics, gsc_queries, today)
        # 検索データもアクセスデータも読めなかった日は、前回の記録を消さない
        if metrics and win_rows and not dry_run:
            sheets.replace_rows(sheets.SHEET_WINNERS, sheets.WINNERS_HEADER, win_rows)
        out.append(f'伸びた記事: {len(win_rows)}記事を記録'
                   + (f' (1位: {win_rows[0][1][:25]})' if win_rows else ''))
    except Exception as e:
        log.warning('winners failed: %s', e)

    other_rows: list[list] = []
    try:
        other_rows = other_blogs(today)
        if other_rows and not dry_run:
            sheets.replace_rows(sheets.SHEET_OTHERS, sheets.OTHERS_HEADER, other_rows)
        out.append(f'他ブログの人気記事: {len(other_rows)}件')
    except Exception as e:
        log.warning('other blogs failed: %s', e)

    try:
        last = _last_proposal(sheets.read_rows_safe(sheets.SHEET_EXTRA_THEMES))
        if last is None or (today - last).days >= THEME_PROPOSAL_INTERVAL_DAYS:
            new = propose_themes(win_rows, other_rows, today)
            if new and not dry_run:
                sheets.append_rows(sheets.SHEET_EXTRA_THEMES, new)
            out.append('新しいテーマ: ' + ('、'.join(r[2] for r in new) if new else 'なし'))
    except Exception as e:
        log.warning('theme proposal failed: %s', e)

    if not dry_run:
        try:
            out.append(f'サイトマップ送信: {submit_sitemap()}')
        except Exception as e:
            log.warning('sitemap submit failed: %s', e)
            out.append(f'サイトマップ送信: 失敗 ({str(e)[:60]})')
    return out
