"""1記事で1製品を扱う解説記事 (2026-12-19〜 毎朝の記事はこれ)。

このブログで検索から読まれていたのは「具体的な製品名 + 読者の疑問」の記事
(彩速ナビ MDV-L613、reMarkable Paper Pure、3COINS のイヤーカフ型イヤホンなど) で、
「〇〇おすすめ3選」はほぼ検索に出なかった。そこで:

1. 家電・AV・PC・ケータイ系ニュースの見出し (直近3日) から、個人が買える具体的な製品の発表を選ぶ
2. その記事本文を材料にする (AI が仕様を作り話しないように。数字は材料にあるものだけ)
3. Google の指針 (良いレビューの書き方) に沿った形で書く:
   - 冒頭で「買うべき人 / やめた方がいい人」を言い切る
   - 仕様の数字を「生活での意味」に直す (メーカーの説明を超えて、使う人にどう影響するか)
   - 前のモデル・競合との違いを表にする (材料にある時だけ)
   - 引っかかる点・買う前に確かめること、たこちゃんの本音、出典
   - 文体は話し言葉まじりで本音とツッコミを入れる (AIっぽい定型句は使わせない)。
     検索候補から作る「よくある質問」は、無関係な語が混ざって意味不明になったのでやめた
   - 消費電力が分かれば電気代の目安を Python で計算して載せる
4. 楽天で同じ製品が見つかればリンク、無ければ楽天の検索リンク
5. 数字の裏付け・材料からの丸写し (20文字以上の一致) を確かめ、通らなければ書き直し1回、だめなら書かない

体験したふりはしない (実機は触っていない、発表と仕様を整理した記事だと明記する)。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from google import genai

from . import sheets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import product_search  # noqa: E402

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))

FEEDS = [
    ('家電Watch', 'https://kaden.watch.impress.co.jp/data/rss/1.0/kdw/feed.rdf'),
    ('AV Watch', 'https://av.watch.impress.co.jp/data/rss/1.0/avw/feed.rdf'),
    ('ケータイWatch', 'https://k-tai.watch.impress.co.jp/data/rss/1.0/ktw/feed.rdf'),
    ('PC Watch', 'https://pc.watch.impress.co.jp/data/rss/1.0/pcw/feed.rdf'),
    ('ITmedia', 'https://rss.itmedia.co.jp/rss/2.0/news_products.xml'),
]
# セール速報・コラム・編集後記などは製品の発表ではない
_SKIP_TITLE_RE = re.compile(r'(お買い得品|セール|編集後記|連載|インタビュー|まとめ|ランキング|試乗|使ってみた|'
                            r'レビュー】|プレゼント|キャンペーン|配信開始|映画|ドラマ|アニメ|決算|株|銀行)')
ELECTRICITY_YEN_PER_KWH = 31  # 全国家庭電気製品公正取引協議会の目安単価 (税込)
PLAGIARISM_NGRAM = 20
PLAGIARISM_MAX = 2  # 材料と20文字以上一致する箇所がこれより多ければ書き直し
DAILY_ARTICLES = 2  # 1日に書く本数 (製品名で検索される入り口を増やす)


# ──────────────── 題材選び ────────────────

def fetch_headlines(hours: int = 72) -> list[dict]:
    import feedparser
    since = time.time() - hours * 3600
    out, seen = [], set()
    for source, url in FEEDS:
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            log.warning('feed %s failed: %s', source, e)
            continue
        for e in feed.entries[:40]:
            title = (e.get('title') or '').strip()
            link = (e.get('link') or '').strip()
            ts = e.get('published_parsed') or e.get('updated_parsed')
            if not title or not link or link in seen or _SKIP_TITLE_RE.search(title):
                continue
            if ts and time.mktime(ts) < since:
                continue
            seen.add(link)
            out.append({'source': source, 'title': title, 'link': link,
                        'summary': re.sub(r'<[^>]+>', ' ', e.get('summary') or '')[:200]})
    return out


_PICK_PROMPT = """ガジェット・家電ブログで、明日の記事にする製品を選びます。
下はニュースの見出しです (各行の [N] は番号)。

{headlines}

# 選ぶ条件 (すべて満たすもの)
- 個人が日本で買える (または発売予定の) 具体的な製品が1つ主役になっている
  (家電・オーディオ・PC周辺機器・スマホ周辺機器・生活家電・ガジェット)
- 製品名か型番がはっきりしている
- スマホ本体・PC本体・アプリ・サービス・ソフト・車・法人向け機器・発表会の話・業界ニュースは選ばない
- 次の製品はもう書いたので選ばない: {used}
- 最近は「{recent_categories}」の記事が続いているので、同じくらい良い候補なら別のカテゴリーを先にする
  (読者の層と検索の入り口を広げるため。ただし条件に合わない製品を無理に選ばない)

# 出力 (JSONのみ。コードフェンス不要。良い順に最大6件。無ければ [])
[{"index": 番号, "product": "メーカー名 + 製品名 (型番があれば型番。メーカー名と製品名の頭が同じ語なら1回だけ)", "category": "次から1つ: {categories}"}]
"""


def clean_product_name(name: str) -> str:
    """「Rimo Rimo Recorder」のように同じ語が続いたら1つにする。"""
    out: list[str] = []
    for w in name.split():
        if not out or _norm(out[-1]) != _norm(w):
            out.append(w)
    return ' '.join(out)


def pick_products(headlines: list[dict], used: list[str], k: int = 6,
                  recent_categories: list[str] | None = None) -> list[dict]:
    from .product_writer import CATEGORY_GROUPS
    if not headlines:
        return []
    lines = '\n'.join(f'[{i}] ({h["source"]}) {h["title"]}' for i, h in enumerate(headlines))
    prompt = (_PICK_PROMPT.replace('{headlines}', lines)
              .replace('{used}', '、'.join(used[-60:]) or '(なし)')
              .replace('{recent_categories}', '、'.join(dict.fromkeys(recent_categories or [])) or '(なし)')
              .replace('{categories}', '、'.join(CATEGORY_GROUPS)))
    data = _gemini_json(prompt)
    out = []
    for d in data if isinstance(data, list) else []:
        try:
            h = headlines[int(d['index'])]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        product = clean_product_name(str(d.get('product') or ''))
        if not product or _norm(product) in {_norm(u) for u in used}:
            continue
        cat = str(d.get('category') or '').strip()
        out.append({**h, 'product': product[:60], 'category': cat if cat in CATEGORY_GROUPS else ''})
    return out[:k]


# ──────────────── 材料 ────────────────

def fetch_source(item: dict) -> dict | None:
    """ニュース記事の本文。短すぎる (本文が取れなかった) ものは使わない。"""
    from src import researcher
    got = researcher.fetch_article_texts([item], max_items=1, per_source_chars=6000)
    if not got or len(got[0].get('text') or '') < 600:
        return None
    return {'title': item['title'], 'url': got[0].get('url') or item['link'], 'text': got[0]['text']}


def rakuten_item(product: str) -> dict | None:
    from .product_writer import _rakuten_blog
    blog = _rakuten_blog()
    try:
        found = product_search.search(product, blog, hits=1, min_relevance=0.6)
    except Exception as e:
        log.info('rakuten search failed: %s', e)
        return None
    return found[0] if found else None


# ──────────────── 執筆 ────────────────

_PROMPT = """あなたはガジェット・家電ブログ「たこちゃん、今日もガジェットに絡まる。」の書き手「たこちゃん」です。
ガジェットが好きすぎて、新製品が出るとつい絡んでしまう。下の材料 (ニュース記事) を読んで、
「{product}」を買うか迷っている人に、友だちに話すような調子で本音の解説を書きます。

# 中身 (Google の「良いレビュー」の条件。全部入れる)
1. 先に結論: どんな人なら買い、どんな人はやめておくべきか。誰にでも勧めない
2. 仕様の数字を、生活での意味に直す。メーカーの説明の言い換えではなく、使う人にどう効くかを書く
3. 前のモデルや競合との違い (材料に書かれている時だけ。無ければ compare は空にする)
4. 良い点だけでなく、引っかかる点・買う前に確かめること (サイズ・対応機種・消耗品・月額料金・発売時期など)
5. たこちゃんの本音 (欲しいか、どこが惜しいか、誰に刺さるか)

# 文体 (いちばん大事。AIっぽい文章にしない)
- です・ます調だが、かしこまらない。話し言葉をまぜる (「〜なんですよね」「ここ、地味に大事です」「正直、〜」「〜じゃないですか」)
- 短い文と長い文をまぜる。体言止めや「…」もたまに使う。同じ文末を3回続けない
- 本音とツッコミを入れる (「このお値段なら…うーん、悪くない」「3カ月たつと自動で月額課金。ここ、忘れがちなので要注意です」)
- 具体的な場面で語る (満員電車、在宅会議、寝室、台所など)。抽象的なほめ言葉で終わらせない
- 次の言い回しは使わない: 徹底解説 / 〜と言えるでしょう / 〜が魅力です / 〜を実現 / 非常に / シームレス / 〜な設計になっています / いかがでしたか / 注目です / 最適です / 〜となっています / 魅力的
- 箇条書きの各行も、説明書のようにせず、ひとことで言い切る

# 絶対のルール
- 実際に使った・触った・買ったとは書かない (「使ってみた」「試したら」「届いた」は禁止)。感想は「発表を見て思ったこと」として書く
- 数字 (価格・重さ・サイズ・時間・容量・日付など) は材料にあるものだけ。単位も材料と同じ書き方にする
  材料に無いことは「発表では触れられていない」「公式サイトで要確認」と書く
- 材料の文章を写さない。20文字以上同じ文を続けない
- 製品名は「{product}」と書く (メーカー名と製品名が同じ語なら1回だけ)
- タイトルに「{product_short}」を必ず入れる。読者の迷い (買い？・注意点・どんな人向け など) と、ちょっとした本音を入れる。32字前後。「徹底解説」は使わない

# 文体の例 (別の製品の例。言い回しをそのまま使わない)
「重さは約250g。スマホよりちょっと重いくらいなので、カバンに入れっぱなしでも気にならないはずです。ただ、片手で長く持つとじわじわ効いてくる重さでもあるんですよね。」
「正直、いちばん引っかかったのは充電端子。いまどき専用ケーブルって…。なくしたら地味に困るやつです。」

# 材料
出典: {source_title} ({source_url})
{source_text}

# 出力 (JSONのみ。コードフェンス不要)
{"title": "...", "description": "検索結果に出る説明 (80字以内)",
 "lead": "書き出し (2〜3文。読者の「これ気になる」に共感して、何が分かる記事かを言う。検索結果の説明に使われるので、2文目までに製品名を入れる)",
 "buy_if": ["買いな人 (具体的に、話し言葉で)", "..."], "skip_if": ["やめておきたい人", "..."],
 "overview": "どんな製品か (2〜3文)",
 "facts": {"release": "発売日・発売時期 (材料の書き方のまま。無ければ空)", "price": "価格 (材料の書き方のまま。例: 25,200円 / オープンプライス (実売2万円前後)。無ければ空)"},
 "specs": [{"item": "項目 (例: 重さ)", "value": "材料の値 (例: 約250g)", "meaning": "つまりどういうことか (使う場面で、話し言葉でひとこと)"}],
 "compare": {"target": "比べる相手 (前モデル名など。無ければ空)", "rows": [{"item": "項目", "this": "この製品", "target": "相手"}]},
 "sections": [{"heading": "読者が気になるところを、話し言葉の小見出しで", "body": "本文 (2〜4段落)"}],
 "cautions": ["買う前に確かめること", "...", "..."],
 "honest": "たこちゃんの本音 (3〜5文)",
 "power_w": 消費電力の数字 (材料にW表記がある時だけ。無ければ null),
 "price_yen": 価格の数字 (材料にある時だけ。無ければ null)}
"""

# AIっぽい定型句 (使っていたら書き直させる)
AI_PHRASES = ['徹底解説', 'と言えるでしょう', 'が魅力です', 'を実現', '非常に', 'シームレス', 'な設計になっています',
              'いかがでしたか', '注目です', '最適です', 'となっています', '魅力的']


def _norm(s: str) -> str:
    return unicodedata.normalize('NFKC', s or '').lower().replace(' ', '')


def _strip_fences(s: str) -> str:
    s = (s or '').strip()
    if s.startswith('```'):
        s = s.split('\n', 1)[1] if '\n' in s else ''
        s = s.rsplit('```', 1)[0]
    return s.strip()


def _gemini_json(prompt: str):
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    models = [m for m in dict.fromkeys([os.environ.get('GEMINI_WRITER_MODEL', ''),
                                         os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')]) if m]
    last = None
    for model in models:
        try:
            resp = client.models.generate_content(model=model, contents=prompt)
            return json.loads(_strip_fences(resp.text or ''))
        except Exception as e:
            last = e
            log.warning('model %s failed: %s', model, str(e)[:200])
    raise last


def short_name(product: str) -> str:
    """タイトルに必ず入れる名前: 型番らしい語 (英数字を含む) があればそれ、無ければメーカー名 + 次の語。"""
    words = product.split()
    models = [w for w in words if re.search(r'[A-Za-z]', w) and re.search(r'\d', w)]
    if models:
        return models[-1]
    return ' '.join(words[:2]) if words else product


def title_has_name(title: str, product: str) -> bool:
    t = _norm(title)
    return all(_norm(w) in t for w in short_name(product).split())


def _write(item: dict, source: dict, fix_note: str = '') -> dict:
    prompt = (_PROMPT.replace('{product_short}', short_name(item['product']))
              .replace('{product}', item['product'])
              .replace('{source_title}', source['title'])
              .replace('{source_url}', source['url'])
              .replace('{source_text}', source['text']))  # 記事本文に { } が入ることがあるので最後に置換
    if fix_note:
        prompt += f'\n\n# 前回の下書きの問題 (必ず直す)\n{fix_note}\n'
    art = _gemini_json(prompt)
    if not isinstance(art, dict):
        raise ValueError('article is not a JSON object')
    return art


# ──────────────── 確認 ────────────────

_NUM_RE = re.compile(r'(\d[\d,.]*)\s*(円|g|kg|mm|cm|m|mAh|Wh|W|V|時間|分|秒|インチ|型|GB|TB|Hz|kHz|dB|L|ml|mL|'
                     r'畳|℃|%|倍|年|段階|万画素|fps|Mbps|ch)')


def _flatten(art: dict, with_meaning: bool = True) -> str:
    parts = [art.get('title', ''), art.get('description', ''), art.get('lead', ''), art.get('overview', ''),
             art.get('honest', '')]
    parts += art.get('buy_if') or []
    parts += art.get('skip_if') or []
    parts += art.get('cautions') or []
    for s in art.get('specs') or []:
        parts += [str(s.get('value', ''))] + ([str(s.get('meaning', ''))] if with_meaning else [])
    cmp = art.get('compare') or {}
    for r in cmp.get('rows') or []:
        parts += [str(r.get('this', '')), str(r.get('target', ''))]
    for s in art.get('sections') or []:
        parts += [s.get('heading', ''), s.get('body', '')]
    return '\n'.join(str(p) for p in parts)


def unverified_numbers(art: dict, source_text: str) -> list[str]:
    """本文の「数字+単位」のうち、材料に無いもの。「生活での意味」の欄は、仕様から置いた前提で
    計算した目安 (「往復2時間なら3週間」など) を書く欄なので数えない。"""
    src = unicodedata.normalize('NFKC', source_text).replace(',', '').replace(' ', '')
    bad = []
    for num, unit in _NUM_RE.findall(unicodedata.normalize('NFKC', _flatten(art, with_meaning=False))):
        n = num.replace(',', '').rstrip('.')
        # 「42時間」の中の「2時間」のような部分一致は認めない
        if not re.search(r'(?<![\d.])' + re.escape(n + unit), src):
            bad.append(f'{num}{unit}')
    return sorted(set(bad))


def copied_fragments(art: dict, source_text: str) -> list[str]:
    from src.compliance import _find_long_common_substrings, _normalize_for_compare
    return _find_long_common_substrings(_normalize_for_compare(_flatten(art)),
                                        _normalize_for_compare(source_text), PLAGIARISM_NGRAM)


def problems(art: dict, item: dict, source: dict) -> list[str]:
    out = []
    title = str(art.get('title') or '')
    if not title:
        out.append('タイトルがありません')
    elif not title_has_name(title, item['product']):
        out.append(f'タイトルに「{short_name(item["product"])}」を入れてください')
    cmp = art.get('compare') or {}
    if '違い' in title and not (str(cmp.get('target') or '').strip() and cmp.get('rows')):
        out.append('材料に比べる相手が無いので、タイトルに「違い」を入れないでください')
    if len(art.get('buy_if') or []) < 1 or len(art.get('skip_if') or []) < 1:
        out.append('「買うべき人」「やめた方がいい人」を1つ以上ずつ書いてください')
    if len(art.get('specs') or []) < 2:
        out.append('仕様と「生活での意味」を2つ以上書いてください')
    if len(art.get('sections') or []) < 2:
        out.append('読者の疑問に答える小見出しを2つ以上書いてください')
    if not str(art.get('honest') or '').strip():
        out.append('「たこちゃんの本音」(honest) を書いてください')
    text = _flatten(art)
    used = [p for p in AI_PHRASES if p in text]
    if used:
        out.append('AIっぽい言い回しを使わず、話し言葉で書き直してください: ' + '、'.join(used))
    for w in ('使ってみた', '試してみた', '試したところ', '届いた', '購入した'):
        if w in text:
            out.append(f'実際に使ったような表現「{w}」は禁止です')
    bad = unverified_numbers(art, source['text'])
    if bad:
        out.append('次の数字は材料に無いので、消すか材料にある書き方に直してください: ' + '、'.join(bad))
    frags = copied_fragments(art, source['text'])
    if len(frags) > PLAGIARISM_MAX:
        out.append('次の部分が材料の文章とほぼ同じです。自分の言葉で言い換えてください: '
                   + ' / '.join(f'「{f[:25]}…」' for f in frags[:5]))
    return out


_FACT_NUM_RE = re.compile(r'(\d[\d,.]*)\s*(年|月|日|万|円)')


def verified_facts(art: dict, source_text: str) -> dict[str, str]:
    """発売日・価格の要約。数字が材料と合わない項目は載せない (書き直しまではしない)。"""
    src = unicodedata.normalize('NFKC', source_text).replace(',', '').replace(' ', '')
    facts = art.get('facts') if isinstance(art.get('facts'), dict) else {}
    out = {}
    for key in ('release', 'price'):
        v = _cell(facts.get(key))
        if not v or v in ('なし', '不明', '未定') or len(v) > 40:
            continue
        nums = _FACT_NUM_RE.findall(unicodedata.normalize('NFKC', v))
        if all(re.search(r'(?<![\d.])' + re.escape(n.replace(',', '').rstrip('.') + u), src) for n, u in nums):
            out[key] = v
    return out


# ──────────────── 組み立て ────────────────

def _cell(s) -> str:
    return str(s or '').replace('|', '／').replace('\n', ' ').strip()


def _paragraphs(text: str) -> str:
    return '\n\n'.join(p.strip() for p in re.split(r'\n+', str(text or '')) if p.strip())


def electricity_lines(power_w) -> list[str]:
    try:
        w = float(power_w)
    except (TypeError, ValueError):
        return []
    if not 0 < w <= 3000:
        return []
    per_hour = w / 1000 * ELECTRICITY_YEN_PER_KWH
    rows = [('1時間', per_hour), ('1日1時間 × 30日', per_hour * 30), ('1日1時間 × 365日', per_hour * 365),
            ('1日8時間 × 30日', per_hour * 8 * 30)]
    out = [f'## 電気代の目安', '',
           f'発表されている消費電力 {w:g}W をもとに、電気料金の目安単価 {ELECTRICITY_YEN_PER_KWH}円/kWh で計算しました'
           '（最大の消費電力で動き続けた場合の上限の目安です。実際はモードや使い方で下がります）。', '',
           '| 使い方 | 電気代の目安 |', '|---|---|']
    out += [f'| {k} | 約{v:,.1f}円 |' if v < 10 else f'| {k} | 約{round(v):,}円 |' for k, v in rows]
    return out + ['']


def rakuten_button(item: dict, found: dict | None, amazon_tag: str) -> str:
    if found:
        from .product_writer import clean_listing_name
        return product_search.build_card_html(
            short_name(item['product']),
            {**found, 'name': clean_listing_name(found['name'], max_words=10, max_len=80)},
            amazon_tag=amazon_tag)
    aff = os.environ.get('RAKUTEN_AFFILIATE_ID', '')
    url = (product_search.rakuten_search_affiliate_url(item['product'], aff) if aff
           else f'https://search.rakuten.co.jp/search/mall/{quote(item["product"])}/')
    return (f'<a href="{url}" target="_blank" rel="nofollow sponsored noopener" '
            'style="display:block;text-align:center;background:#bf0000;color:#fff;padding:12px;border-radius:8px;'
            f'font-weight:700;text-decoration:none;margin:16px 0;">楽天市場で「{item["product"]}」を探す</a>')


def assemble(item: dict, source: dict, art: dict, found: dict | None, related: list[tuple[str, str]],
             amazon_tag: str = '') -> str:
    name = item['product']
    # はてなは本文の頭から検索結果・SNS用の説明文を作るので、書き出しを先に置く。
    # 広告の表示は、最初の商品リンクより前・画面の最初に見える位置に置く (ステマ規制)
    L = [_paragraphs(art.get('lead')), '',
         '<p style="font-size:13px;color:#777;">※本記事にはアフィリエイト広告（楽天市場）が含まれます。<br>'
         '※実機はまだ触っていません。発表された情報をもとに、気になるところを掘っています。'
         '発売後の評判は各ショップのレビューもあわせてどうぞ。</p>', '']
    facts = verified_facts(art, source.get('text', ''))
    maker = name.split()[0] if len(name.split()) > 1 else ''
    fact_items = ([f'**メーカー**: {maker}'] if maker else []) + \
        ([f'**発売**: {facts["release"]}'] if 'release' in facts else []) + \
        ([f'**価格**: {facts["price"]}'] if 'price' in facts else [])
    if len(fact_items) >= 2:
        L += [' ／ '.join(fact_items), '']
    L += ['## 先に結論：こんな人は買い、こんな人はやめておこう', '', '**買いな人**', '']
    L += [f'- {s}' for s in art.get('buy_if') or []] + ['', '**やめておきたい人**', '']
    L += [f'- {s}' for s in art.get('skip_if') or []] + ['']
    L += [rakuten_button(item, found, amazon_tag), '']
    L += [f'## {name}とは', '', _paragraphs(art.get('overview')), '']
    specs = [s for s in art.get('specs') or [] if str(s.get('value', '')).strip()]
    if specs:
        L += ['## スペックをざっくり言うと', '', '| 項目 | スペック | つまり… |', '|---|---|---|']
        L += [f'| {_cell(s.get("item"))} | {_cell(s.get("value"))} | {_cell(s.get("meaning"))} |' for s in specs]
        L += ['']
    cmp = art.get('compare') or {}
    rows = [r for r in cmp.get('rows') or [] if str(r.get('item', '')).strip()]
    if str(cmp.get('target') or '').strip() and rows:
        t = _cell(cmp['target'])
        # 列名は「型番だけ」だと相手と同じになることがある (MAPro2000 Type-S と MAPro2000) ので、メーカー名を除いた製品名
        me = ' '.join(name.split()[1:]) or name
        if _norm(me) == _norm(t):
            me = name
        L += [f'## {t}との違い', '', f'| 項目 | {_cell(me)} | {t} |', '|---|---|---|']
        L += [f'| {_cell(r.get("item"))} | {_cell(r.get("this"))} | {_cell(r.get("target"))} |' for r in rows]
        L += ['']
    L += electricity_lines(art.get('power_w'))
    for s in art.get('sections') or []:
        if str(s.get('heading', '')).strip():
            L += [f'## {s["heading"].strip()}', '', _paragraphs(s.get('body')), '']
    cautions = [c for c in art.get('cautions') or [] if str(c).strip()]
    if cautions:
        L += ['## 買う前に確かめておきたいこと', ''] + [f'- {c}' for c in cautions] + ['']
    if str(art.get('honest') or '').strip():
        L += ['## たこちゃんの本音', '', _paragraphs(art['honest']), '']
    L += [rakuten_button(item, found, amazon_tag), '']
    L += ['## 出典', '', f'- [{source["title"]}]({source["url"]})', '']
    if related:
        L += ['## 関連記事', ''] + [f'- [{t}]({u})' for t, u in related] + ['']
    return '\n'.join(L).strip() + '\n'


# ──────────────── 記事ID・カテゴリー ────────────────

def make_id(now: datetime, category: str, product: str) -> str:
    return f'{now:%Y%m%d-%H%M%S}-f:{category}#{product}'


def product_of(article_id: str) -> str:
    return article_id.split('-f:', 1)[1].split('#', 1)[-1] if '-f:' in (article_id or '') else ''


def categories_for(article_id: str) -> list[str]:
    from .product_writer import CATEGORY_GROUPS
    cat = article_id.split('-f:', 1)[1].split('#', 1)[0] if '-f:' in (article_id or '') else ''
    return ['製品解説'] + ([cat] if cat in CATEGORY_GROUPS else [])


def related_articles(category: str, posted: list[dict], k: int = 3) -> list[tuple[str, str]]:
    from .product_writer import categories_for as product_categories
    arts = [a for a in posted if a.get('url') and ('-f:' in a.get('id', '') or 'p:' in a.get('id', ''))]
    arts.sort(key=lambda a: a.get('posted_at', ''), reverse=True)

    def cat_of(a):
        return categories_for(a['id'])[1:] if '-f:' in a['id'] else product_categories(a['id'])[1:]
    same = [a for a in arts if category and cat_of(a) == [category]]
    rest = [a for a in arts if a not in same]
    out = []
    for a in same + rest:
        if len(out) >= k:
            break
        if _is_live(a['url']):  # 消した記事・下書きに戻した記事へのリンクは載せない
            out.append((a['title'], a['url']))
    return out


def _is_live(url: str) -> bool:
    import requests
    try:
        return requests.head(url, timeout=10, allow_redirects=True).status_code == 200
    except Exception:
        return False


# ──────────────── 本体 ────────────────

def write_one(item: dict, now: datetime, posted: list[dict]) -> str | None:
    source = fetch_source(item)
    if not source:
        log.info('"%s": article body not available', item['product'])
        return None
    art = _write(item, source)
    issues = problems(art, item, source)
    if issues:
        log.info('"%s": rewriting once: %s', item['product'], issues)
        art = _write(item, source, fix_note='\n'.join(f'- {i}' for i in issues))
        issues = problems(art, item, source)
    if issues:
        log.warning('"%s": still has problems, skipping: %s', item['product'], issues)
        return None
    found = rakuten_item(item['product'])
    body = assemble(item, source, art, found, related_articles(item.get('category', ''), posted),
                    amazon_tag=os.environ.get('AMAZON_AFFILIATE_TAG', ''))
    title = str(art['title']).strip()
    sheets.append_queue_article(article_id=make_id(now, item.get('category', ''), item['product']),
                                created_at=now.strftime('%Y-%m-%d %H:%M:%S'), title=title, body_md=body)
    log.info('queued: %s (%s, rakuten=%s, %d chars)', title, item['product'], bool(found), len(body))
    return title


def run() -> list[str]:
    """1日 DAILY_ARTICLES 本まで書いて③に追加する。2本目は1本目と別のカテゴリーにする。
    書ける製品が無い日は書かない (無理に薄い記事を出さない)。"""
    sheets.ensure_headers()
    ids = [i for i in sheets.list_queue_ids() if '-f:' in i]
    used = [product_of(i) for i in ids]
    recent_categories = [c for i in ids[-6:] for c in categories_for(i)[1:]]
    try:
        posted = sheets.list_posted_articles()
    except Exception as e:
        log.info('posted list failed: %s', e)
        posted = []
    headlines = fetch_headlines()
    log.info('headlines: %d', len(headlines))
    now = datetime.now(JST)
    titles: list[str] = []
    done_categories: set[str] = set()
    done_names: set[str] = set()
    for item in pick_products(headlines, used, recent_categories=recent_categories):
        if len(titles) >= DAILY_ARTICLES:
            break
        if item.get('category') and item['category'] in done_categories:
            continue
        if _norm(short_name(item['product'])) in done_names:
            continue
        try:
            title = write_one(item, now + timedelta(seconds=len(titles)), posted)
        except Exception as e:
            log.warning('"%s" failed: %s', item['product'], e)
            continue
        if title:
            titles.append(title)
            done_categories.add(item.get('category') or '')
            done_names.add(_norm(short_name(item['product'])))
    if not titles:
        log.warning('no product article written today')
    return titles
