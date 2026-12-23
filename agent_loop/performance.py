"""週1回の分析と改善 (--weekly-review)。

0. (停止中) 薄い記事を下書きに戻す処理。手で --tidy-list / --tidy-run を使う時だけ
1. 記事ごとに直近28日の数値を集める
   - Search Console: 検索表示回数・クリック数・平均掲載順位
   - GA4: PV・平均滞在時間・商品リンク (楽天/Amazon 別) のクリック数
2. 記事ごとに「どこで詰まっているか」を判定する
   ①検索にほぼ出ていない ②出ているがクリックされない ③読まれてもすぐ帰られる
   ④読まれても商品リンクが押されない
3. 改善する (データが足りないうちは何もしない)
   - テーマの選ばれやすさを、成績の良いテーマが選ばれやすいように調整 (⑦テーマ評価)
   - ②の記事のうち表示の多いものは、検索された言葉を踏まえてタイトルを書き直す
     (週2本まで。4週間後に判定し、クリック率が下がっていたら元に戻す)
4. 販売終了した商品のリンクを、同じ商品名の楽天検索リンクに直す (link_check)
   発売前に書いた製品解説に、楽天で売られ始めた商品のカードを入れる (release_update)
   Google に登録されている記事の数を調べ、サイトマップを送る (index_status)
5. 楽天リンクが月30回以上押されるようになったら、Amazon の再登録を週報で知らせる
6. ⑥週報 と ⑨改善ログ に結果を残す

判定・スコア計算は純粋関数にしてあり、データ取得とは分けている。
"""

from __future__ import annotations

import json
import logging
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from . import sheets

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))

# ── 判定の基準 ──
WINDOW_DAYS = 28
MIN_AGE_DAYS = 21            # 公開からこの日数たっていない記事は判定しない
LOW_IMPRESSIONS = 30         # 28日の検索表示がこれ未満、または平均20位より下 → ①
LOW_CTR = 0.015              # (20位以内なのに) CTR がこれ未満 → ②
LOW_ENGAGEMENT_SEC = 20      # 平均滞在がこれ未満 (PV 20以上の時) → ③
LOW_LINK_RATE = 0.02         # 商品リンククリック / PV がこれ未満 (PV 30以上の時) → ④
# ── 改善を始める基準 (データが少ないうちは偶然に振り回されるので何もしない) ──
MIN_ARTICLES_FOR_THEMES = 15
MIN_SITE_PV_FOR_THEMES = 300
TITLE_MIN_IMPRESSIONS = 100
TITLE_REWRITES_PER_WEEK = 2
TITLE_EVAL_DAYS = 28
TITLE_COOLDOWN_DAYS = 56
AMAZON_REJOIN_CLICKS = 30   # 楽天リンクが28日でこれだけ押されたら、Amazon を再登録する目安

STAGE_NAMES = {
    'no_search': '①検索で上位に出ていない',
    'weak_title': '②タイトルが弱い',
    'bounce': '③すぐ帰られる',
    'no_link_click': '④リンクが押されない',
    'ok': '問題なし',
    'too_new': '判定保留(データ不足)',
}


def theme_of(article_id: str) -> str:
    from .product_writer import theme_kw_of
    return theme_kw_of(article_id)


def path_of(url: str) -> str:
    return urlparse(url).path or '/'


def diagnose(m: dict, age_days: int) -> str:
    """記事1本の数値から、詰まっている段階を1つ返す (上流から順に見る)。"""
    if age_days < MIN_AGE_DAYS:
        return 'too_new'
    if m.get('impressions', 0) < LOW_IMPRESSIONS or m.get('position', 99) > 20:
        return 'no_search'
    if m.get('clicks', 0) / m['impressions'] < LOW_CTR:
        return 'weak_title'
    pv = m.get('pv', 0)
    if pv >= 20 and m.get('engagement_sec', 0) < LOW_ENGAGEMENT_SEC:
        return 'bounce'
    if pv >= 30 and m.get('link_clicks', 0) / pv < LOW_LINK_RATE:
        return 'no_link_click'
    return 'ok'


def theme_scores(articles: list[dict], all_themes: list[str]) -> dict[str, dict]:
    """テーマごとの成績と「選ばれやすさ」(重み) を出す。

    スコア = 1記事あたり (商品リンククリック×5 + PV + 検索表示×0.05)。
    記事のないテーマは中央値を与え、新しいテーマも試され続けるようにする。
    重みはスコアの比 (最低0.3・最高3.0) にして、極端に偏らせない。
    """
    agg: dict[str, dict] = defaultdict(lambda: {'n': 0, 'impressions': 0, 'pv': 0, 'link_clicks': 0})
    for a in articles:
        t = a.get('theme')
        if not t or a.get('stage') == 'too_new':
            continue
        g = agg[t]
        g['n'] += 1
        for k in ('impressions', 'pv', 'link_clicks'):
            g[k] += a.get(k, 0)
    for g in agg.values():
        g['score'] = (g['link_clicks'] * 5 + g['pv'] + g['impressions'] * 0.05) / g['n']
    scored = sorted(g['score'] for g in agg.values())
    median = scored[len(scored) // 2] if scored else 1.0
    base = median or 1.0
    out = {}
    for t in all_themes:
        g = agg.get(t, {'n': 0, 'impressions': 0, 'pv': 0, 'link_clicks': 0, 'score': median})
        w = max(0.3, min(3.0, (g['score'] or 0) / base)) if base else 1.0
        out[t] = {**g, 'weight': round(w, 2)}
    return out


def title_candidates(articles: list[dict], recently_changed: set[str]) -> list[dict]:
    """タイトルを書き直す記事: ②判定で表示が多く、最近変えていないもの (表示が多い順)。"""
    c = [a for a in articles if a.get('stage') == 'weak_title'
         and a.get('impressions', 0) >= TITLE_MIN_IMPRESSIONS and a['url'] not in recently_changed]
    return sorted(c, key=lambda a: -a['impressions'])[:TITLE_REWRITES_PER_WEEK]


def judge_title_change(before: dict, after: dict) -> str:
    """書き直しの前後 28日の CTR を比べる。表示が少なすぎれば判定しない。"""
    if after.get('impressions', 0) < 50:
        return 'pending'
    ctr_b = before['clicks'] / before['impressions'] if before.get('impressions') else 0
    ctr_a = after['clicks'] / after['impressions']
    return 'kept' if ctr_a >= ctr_b else 'reverted'


# ──────────────── データ取得 ────────────────

def _range(today: date, offset_days: int = 3) -> tuple[str, str]:
    end = today - timedelta(days=offset_days)  # Search Console は数日遅れる
    return (end - timedelta(days=WINDOW_DAYS - 1)).isoformat(), end.isoformat()


def fetch_gsc(today: date) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """ページごとの {impressions, clicks, position} と、ページごとの上位検索語。"""
    from googleapiclient.discovery import build
    from .gauth import credentials
    creds = credentials(['https://www.googleapis.com/auth/webmasters.readonly'])
    svc = build('searchconsole', 'v1', credentials=creds, cache_discovery=False)
    site = os.environ['GSC_SITE_URL']
    start, end = _range(today)
    pages = {}
    resp = svc.searchanalytics().query(siteUrl=site, body={
        'startDate': start, 'endDate': end, 'dimensions': ['page'], 'rowLimit': 5000}).execute()
    for r in resp.get('rows', []):
        pages[path_of(r['keys'][0])] = {'impressions': int(r['impressions']), 'clicks': int(r['clicks']),
                                         'position': round(float(r['position']), 1)}
    queries: dict[str, list[str]] = defaultdict(list)
    resp = svc.searchanalytics().query(siteUrl=site, body={
        'startDate': start, 'endDate': end, 'dimensions': ['page', 'query'], 'rowLimit': 5000}).execute()
    for r in sorted(resp.get('rows', []), key=lambda r: -r['impressions']):
        p = path_of(r['keys'][0])
        if len(queries[p]) < 10:
            queries[p].append(r['keys'][1])
    return pages, dict(queries)


def fetch_ga4(today: date) -> dict[str, dict]:
    """ページごとの {pv, engagement_sec, link_clicks}。"""
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import (DateRange, Dimension, Filter, FilterExpression,
                                                    Metric, RunReportRequest)
    client = BetaAnalyticsDataClient()
    prop = f'properties/{os.environ["GA4_PROPERTY_ID"]}'
    start, end = _range(today, offset_days=1)
    out: dict[str, dict] = defaultdict(lambda: {'pv': 0, 'engagement_sec': 0.0, 'link_clicks': 0,
                                                'rakuten_clicks': 0, 'amazon_clicks': 0})
    resp = client.run_report(RunReportRequest(
        property=prop, date_ranges=[DateRange(start_date=start, end_date=end)],
        dimensions=[Dimension(name='pagePath')],
        metrics=[Metric(name='screenPageViews'), Metric(name='userEngagementDuration'),
                 Metric(name='activeUsers')], limit=10000))
    for r in resp.rows:
        p = r.dimension_values[0].value
        pv, eng, users = (float(m.value or 0) for m in r.metric_values)
        out[p]['pv'] += int(pv)
        out[p]['engagement_sec'] = round(eng / users, 1) if users else 0.0
    # 外部リンクのクリック (GA4 の拡張計測で自動記録される click イベント)
    resp = client.run_report(RunReportRequest(
        property=prop, date_ranges=[DateRange(start_date=start, end_date=end)],
        dimensions=[Dimension(name='pagePath'), Dimension(name='linkDomain')],
        metrics=[Metric(name='eventCount')],
        dimension_filter=FilterExpression(filter=Filter(
            field_name='eventName', string_filter=Filter.StringFilter(value='click'))),
        limit=10000))
    for r in resp.rows:
        p, domain = (d.value for d in r.dimension_values)
        n = int(r.metric_values[0].value or 0)
        for shop in ('rakuten', 'amazon'):
            if shop in domain:
                out[p][f'{shop}_clicks'] += n
                out[p]['link_clicks'] += n
    return dict(out)


# ──────────────── タイトルの書き直し ────────────────

_TITLE_PROMPT = """ガジェット紹介ブログの記事タイトルを書き直してください。
検索結果には表示されているのに、ほとんどクリックされていません。

現在のタイトル: {title}
この記事が表示された主な検索語: {queries}

ルール:
- 検索語の中で記事の内容に合うものを自然に含め、読む価値がひと目で分かるようにする
- 32字前後。誇張（最強・神・絶対など）や、記事に無い内容は書かない
- 商品ジャンル名は残す

新しいタイトルだけを1行で出力:"""


def rewrite_title(title: str, queries: list[str]) -> str:
    from google import genai
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    model = os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')
    prompt = _TITLE_PROMPT.replace('{title}', title).replace('{queries}', '、'.join(queries) or '(不明)')
    resp = client.models.generate_content(model=model, contents=prompt)
    new = (resp.text or '').strip().splitlines()[0].strip().strip('「」"')
    return new[:60]


# ──────────────── 本体 ────────────────

def run(today: date | None = None, dry_run: bool = False) -> dict:
    from . import hatena_edit, product_writer
    today = today or datetime.now(JST).date()
    for name, header in [(sheets.SHEET_WEEKLY, sheets.WEEKLY_HEADER), (sheets.SHEET_THEMES, sheets.THEMES_HEADER),
                         (sheets.SHEET_SALES, sheets.SALES_HEADER), (sheets.SHEET_CHANGES, sheets.CHANGES_HEADER)]:
        sheets.ensure_sheet(name, header)

    # 0) 以前は薄い記事を自動で下書きに戻していたが、検索から読まれていた記事まで
    #    外してしまったので止めた (2026-12-19)。手で行う時だけ --tidy-list / --tidy-run
    tidy_msg = ''

    gsc_ok = True
    try:
        gsc_pages, gsc_queries = fetch_gsc(today)
    except Exception as e:
        log.warning('Search Console を読めませんでした: %s', e)
        gsc_ok, gsc_pages, gsc_queries = False, {}, {}
    ga4 = fetch_ga4(today)

    articles = []
    for a in sheets.list_posted_articles():
        p = path_of(a['url'])
        try:
            posted = datetime.fromisoformat(a['posted_at'].replace('Z', '+00:00')).date()
        except ValueError:
            posted = today
        m = {**gsc_pages.get(p, {}), **ga4.get(p, {})}
        art = {**a, **m, 'path': p, 'theme': theme_of(a['id']), 'age': (today - posted).days}
        # Search Console が読めない週は ①② を判定できないので、③④だけ見る
        art['stage'] = diagnose(m, art['age']) if gsc_ok else diagnose(
            {**m, 'impressions': 10**6, 'clicks': 10**6, 'position': 1}, art['age'])
        articles.append(art)

    actions = [tidy_msg] if tidy_msg else []
    judged = [a for a in articles if a['stage'] != 'too_new']
    site_pv = sum(a.get('pv', 0) for a in articles)

    # 1) テーマの選ばれやすさ
    all_themes = [t['kw'] for t in product_writer.THEMES]
    scores = theme_scores(articles, all_themes)
    themes_active = len(judged) >= MIN_ARTICLES_FOR_THEMES and site_pv >= MIN_SITE_PV_FOR_THEMES
    if not themes_active:
        for s in scores.values():
            s['weight'] = 1.0
    else:
        top = sorted(scores.items(), key=lambda kv: -kv[1]['weight'])[:3]
        actions.append('テーマ調整: ' + '、'.join(f'{k}(×{v["weight"]})' for k, v in top) + ' を出やすく')
    theme_rows = [[t, s['n'], s['impressions'], s['pv'], s['link_clicks'], round(s.get('score', 0), 1),
                   s['weight'], today.isoformat()] for t, s in scores.items()]

    # 2) 以前のタイトル変更の判定と、必要なら元に戻す
    changes = sheets.read_rows(sheets.SHEET_CHANGES)
    recently_changed = set()
    by_path = {a['path']: a for a in articles}
    for c in changes:
        try:
            changed_on = date.fromisoformat(c['日付'])
        except ValueError:
            continue
        if (today - changed_on).days < TITLE_COOLDOWN_DAYS:
            recently_changed.add(c['記事URL'])
        if c['状態'] != 'testing' or (today - changed_on).days < TITLE_EVAL_DAYS + 3:
            continue
        before = json.loads(c['変更前の数値'] or '{}')
        now_m = by_path.get(path_of(c['記事URL']), {})
        verdict = judge_title_change(before, now_m)
        if verdict == 'pending':
            continue
        if verdict == 'reverted' and not dry_run:
            edit = hatena_edit.find_edit_urls({c['記事URL']}).get(c['記事URL'])
            if edit:
                hatena_edit.set_title(edit, c['変更前'])
        if not dry_run:
            sheets.update_cells(sheets.SHEET_CHANGES, c['_row'], 'G', [verdict, today.isoformat(),
                                json.dumps({k: now_m.get(k, 0) for k in ('impressions', 'clicks')})])
        actions.append(f'タイトル判定: {"維持" if verdict == "kept" else "元に戻した"} ({c["変更後"][:20]}…)')

    # 3) 新しいタイトルの書き直し (Search Console が読める週だけ)
    if gsc_ok:
        cands = title_candidates(articles, recently_changed)
        edits = hatena_edit.find_edit_urls({a['url'] for a in cands}) if cands and not dry_run else {}
        for a in cands:
            new = rewrite_title(a['title'], gsc_queries.get(a['path'], []))
            if not new or new == a['title']:
                continue
            if not dry_run and a['url'] in edits:
                hatena_edit.set_title(edits[a['url']], new)
                sheets.append_rows(sheets.SHEET_CHANGES, [[
                    today.isoformat(), a['url'], 'タイトル書き直し', a['title'], new,
                    json.dumps({'impressions': a.get('impressions', 0), 'clicks': a.get('clicks', 0)}),
                    'testing', '', '']])
            actions.append(f'タイトル書き直し: {a["title"][:20]}… → {new[:20]}…')

    # 4) 販売終了した商品のリンクを直す
    try:
        from . import link_check
        actions += link_check.run(dry_run=dry_run)
    except Exception as e:
        log.warning('link check failed: %s', e)
        actions.append(f'商品リンク点検: 失敗 ({str(e)[:60]})')

    # 4a) 発売前に書いた製品解説の記事に、楽天で売られ始めた商品のカードを入れる
    try:
        from . import release_update
        actions += release_update.run(dry_run=dry_run, today=today)
    except Exception as e:
        log.warning('release update failed: %s', e)

    # 4b) カテゴリーが付いていない商品紹介記事に付ける (2026年12月6日より前に公開した分)
    try:
        from .hatena_publisher import _categories
        cats = {a['url']: _categories(a['id']) for a in sheets.list_posted_articles()}
        cats = {u: c for u, c in cats.items() if c}
        missing = hatena_edit.entries_without_category(set(cats)) if cats else {}
        for url, edit_url in missing.items():
            if not dry_run:
                hatena_edit.add_categories(edit_url, cats[url])
        if missing:
            actions.append(f'カテゴリー追加: {len(missing)}記事')
    except Exception as e:
        log.warning('category backfill failed: %s', e)

    # 4c) Google に登録 (インデックス) されている記事の数
    try:
        from . import index_status
        actions += index_status.run(sheets.list_posted_articles(), dry_run=dry_run)
    except Exception as e:
        log.warning('index status failed: %s', e)

    # 5) Amazon アソシエイトを登録し直す時期か (楽天リンクが月30回以上押されるようになったら)
    rakuten_clicks = sum(a.get('rakuten_clicks', 0) for a in articles)
    if not os.environ.get('AMAZON_AFFILIATE_TAG', '').strip() and rakuten_clicks >= AMAZON_REJOIN_CLICKS:
        actions.append(f'★Amazon アソシエイトを再登録する時期です (楽天リンクのクリック 28日で{rakuten_clicks}回)')

    # 6) 週報
    counts = defaultdict(int)
    for a in articles:
        counts[a['stage']] += 1
    sales = sheets.read_rows(sheets.SHEET_SALES)
    last_sale = sales[-1] if sales else {}
    sales_text = (f'{last_sale.get(sheets.SALES_HEADER[0], "")} 楽天{last_sale.get(sheets.SALES_HEADER[1], "")}円 '
                  f'Amazon{last_sale.get(sheets.SALES_HEADER[2], "")}円') if last_sale else '(未入力)'
    if not gsc_ok:
        actions.insert(0, 'Search Console を読めなかったため、①②の判定とタイトル改善は休み')
    if not themes_active:
        actions.append(f'テーマ調整はまだ (判定できる記事{len(judged)}/{MIN_ARTICLES_FOR_THEMES}本、'
                       f'PV{site_pv}/{MIN_SITE_PV_FOR_THEMES})')
    row = [today.isoformat(), sum(a.get('impressions', 0) for a in articles),
           sum(a.get('clicks', 0) for a in articles), site_pv, sum(a.get('link_clicks', 0) for a in articles),
           len(articles)] + [counts[k] for k in ('no_search', 'weak_title', 'bounce', 'no_link_click', 'ok', 'too_new')] \
        + [' / '.join(actions) or '変更なし', sales_text]
    if not dry_run:
        sheets.replace_rows(sheets.SHEET_THEMES, sheets.THEMES_HEADER, theme_rows)
        sheets.append_rows(sheets.SHEET_WEEKLY, [row])
    return {'row': row, 'actions': actions, 'articles': articles}


def load_theme_weights() -> dict[str, float]:
    """⑦テーマ評価 の「選ばれやすさ」。読めなければ空 (= 全テーマ同じ重み)。"""
    try:
        return {r['テーマ']: float(r['選ばれやすさ'] or 1) for r in sheets.read_rows(sheets.SHEET_THEMES)}
    except Exception as e:
        log.info('theme weights unavailable: %s', e)
        return {}
