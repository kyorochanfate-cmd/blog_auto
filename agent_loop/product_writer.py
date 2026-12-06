"""商品起点の紹介記事を書く → ③投稿待ち に追加。

ニュースの言い直し記事をやめ、「実際に売れていて評価の高い商品」を先に選び、
その商品データ (商品名・価格・説明文・レビュー件数/平均) だけを材料に紹介記事を書く。

- 題材の選び方: テーマ一覧から Python 側で選ぶ (Gemini に選ばせると毎回同じ定番に偏る)
- 商品の選び方: 楽天でレビューが多く評価4.0以上の本体商品を最大3件
- 商品リンク: 選んだ商品そのもののカードを、その商品の紹介文の直後に置く
  (Gemini に商品名を書かせて検索し直す方式をやめたので、無関係なリンクにならない)
- 事実チェック: 本文中の「数字+単位」(円・mAh・W・g など) が商品データに
  無ければ1回書き直し、それでも残れば投稿しない
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google import genai

from . import sheets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import product_search  # noqa: E402

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))

# 楽天で検索するテーマ。(検索キーワード, 記事で使う呼び名)
# 季節ものは months で出す月を限定する。
THEMES: list[dict] = [
    {'kw': 'モバイルバッテリー 10000mAh', 'name': 'モバイルバッテリー'},
    {'kw': 'モバイルバッテリー 20000mAh', 'name': '大容量モバイルバッテリー'},
    {'kw': 'USB-C 充電器 65W', 'name': '65W USB-C充電器'},
    {'kw': 'USB-C 充電器 30W 小型', 'name': '小型USB-C充電器'},
    {'kw': 'ワイヤレス充電器 3in1', 'name': '3in1ワイヤレス充電器'},
    {'kw': 'ワイヤレスイヤホン ノイズキャンセリング', 'name': 'ノイキャン付きワイヤレスイヤホン'},
    {'kw': 'オープンイヤー イヤホン', 'name': 'オープンイヤー型イヤホン'},
    {'kw': '骨伝導イヤホン', 'name': '骨伝導イヤホン'},
    {'kw': 'ネックスピーカー', 'name': 'ネックスピーカー'},
    {'kw': 'Bluetooth スピーカー 防水', 'name': '防水Bluetoothスピーカー'},
    {'kw': 'スマートウォッチ', 'name': 'スマートウォッチ'},
    {'kw': 'スマートタグ 紛失防止', 'name': '紛失防止タグ'},
    {'kw': 'スマートプラグ', 'name': 'スマートプラグ'},
    {'kw': 'スマートリモコン', 'name': 'スマートリモコン'},
    {'kw': 'ロボット掃除機', 'name': 'ロボット掃除機'},
    {'kw': 'コードレス掃除機 軽量', 'name': '軽量コードレス掃除機'},
    {'kw': 'ハンディクリーナー', 'name': 'ハンディクリーナー'},
    {'kw': '電動歯ブラシ', 'name': '電動歯ブラシ'},
    {'kw': '口腔洗浄器', 'name': '口腔洗浄器'},
    {'kw': '電動シェーバー', 'name': '電動シェーバー'},
    {'kw': 'ヘアドライヤー 速乾', 'name': '速乾ヘアドライヤー'},
    {'kw': 'マッサージガン', 'name': 'マッサージガン'},
    {'kw': 'アイマッサージャー', 'name': 'アイマッサージャー'},
    {'kw': '体組成計 スマホ連携', 'name': 'スマホ連携の体組成計'},
    {'kw': 'モニターライト', 'name': 'モニターライト'},
    {'kw': 'デスクライト LED', 'name': 'LEDデスクライト'},
    {'kw': 'ノートパソコンスタンド', 'name': 'ノートパソコンスタンド'},
    {'kw': 'モニターアーム', 'name': 'モニターアーム'},
    {'kw': 'ワイヤレスマウス 静音', 'name': '静音ワイヤレスマウス'},
    {'kw': 'ワイヤレスキーボード', 'name': 'ワイヤレスキーボード'},
    {'kw': 'USB-C ハブ', 'name': 'USB-Cハブ'},
    {'kw': 'ポータブルSSD', 'name': 'ポータブルSSD'},
    {'kw': 'Webカメラ フルHD', 'name': 'Webカメラ'},
    {'kw': 'ドライブレコーダー 前後', 'name': '前後2カメラのドライブレコーダー'},
    {'kw': 'スマホ 車載ホルダー', 'name': 'スマホ車載ホルダー'},
    {'kw': 'ポータブル電源', 'name': 'ポータブル電源'},
    {'kw': 'LEDランタン 充電式', 'name': '充電式LEDランタン'},
    {'kw': '電動ドライバー', 'name': '電動ドライバー'},
    {'kw': 'キッチンスケール', 'name': 'キッチンスケール'},
    {'kw': '電気ケトル 温度調節', 'name': '温度調節つき電気ケトル'},
    {'kw': 'ホットサンドメーカー', 'name': 'ホットサンドメーカー'},
    {'kw': 'ブレンダー', 'name': 'ブレンダー'},
    {'kw': 'ハンディスチーマー', 'name': 'ハンディスチーマー'},
    {'kw': 'ネッククーラー', 'name': 'ネッククーラー', 'months': [5, 6, 7, 8, 9]},
    {'kw': 'ハンディファン', 'name': 'ハンディファン', 'months': [5, 6, 7, 8, 9]},
    {'kw': 'サーキュレーター', 'name': 'サーキュレーター', 'months': [4, 5, 6, 7, 8, 9]},
    {'kw': '加湿器 超音波', 'name': '加湿器', 'months': [10, 11, 12, 1, 2, 3]},
    {'kw': '電気毛布', 'name': '電気毛布', 'months': [10, 11, 12, 1, 2]},
    {'kw': '電気ひざ掛け', 'name': '電気ひざ掛け', 'months': [10, 11, 12, 1, 2]},
    {'kw': 'セラミックファンヒーター 小型', 'name': '小型セラミックヒーター', 'months': [10, 11, 12, 1, 2]},
    {'kw': '充電式カイロ', 'name': '充電式カイロ', 'months': [10, 11, 12, 1, 2]},
    {'kw': '布団乾燥機', 'name': '布団乾燥機', 'months': [10, 11, 12, 1, 2, 3]},
]

# 本文中で「商品データにある数字か」を確認する単位
_UNIT_RE = re.compile(
    r'(\d[\d,]*(?:\.\d+)?)\s*(円|mAh|Wh|W|kg|g|mm|cm|m|時間|分|秒|インチ|GB|TB|Hz|dB|V|A|ml|mL|L|段階|ポート|台|個)',
)

_PROMPT = """あなたはガジェット・便利グッズのブログ「たこちゃん、今日もガジェットに絡まる。」の書き手です。
「{theme}」を探している読者向けに、下の商品データだけを材料にして、
楽天で人気の{n}商品を紹介する記事を書いてください。

# 絶対のルール
- 書いてよい事実は、下の商品データ（商品名・価格・説明文・レビュー件数・評価）に書かれていることだけ
- 容量・出力・重さ・サイズ・時間などの数字は、商品データにあるものだけを書く。無ければ数字を出さない
- 実際に使った・持っているという書き方は禁止（「使ってみた」「届いた」「私の家では」など）
- 説明文にある誇大な宣伝文句（「最強」「No.1」「楽天1位」など）や、クーポン・ポイント・期間限定セールの話は書かない（すぐ変わるため）
- 価格は「記事作成時点で約〇円」のように、商品データの価格だけを使う
- 「おすすめです」「便利です」で終わらせず、どんな人・どんな場面に合うかを具体的に書く

# 構成
- 読者の多くはスマホで読む。1段落は2〜3文 (120字以内) にし、段落の間は空行 (\n\n) で区切る
- 価格・レビュー件数・評価は比較表と商品カードに載せるので、本文では繰り返さない
- intro: 導入 (200〜300字、2段落)。このテーマの商品を選ぶときに見るべき点を2〜3個
- products: 各商品について
  - short_name: 比較表に載せる短い商品名（メーカー名+シリーズ名/型番。商品名に実際に含まれる語だけで作る）
  - heading: 小見出し（例: 「軽さ重視なら：〇〇」）
  - body: 特徴の紹介 (200〜350字、2〜3段落)
  - good_for: 向いている人・場面を2つ (各40字以内)
  - caution: 気になる点を1つ (60字以内。商品データから言えることだけ)
- conclusion: まとめ (150〜250字)。どんな人にどれが合うか
- faq: よくある質問を2つ（答えは商品データから言えることだけ）
- title: 記事タイトル（32字前後。「{theme}」を含める。誇張しない）
- description: 検索結果に出る説明文 (80〜110字)

# 商品データ
{products}

# 出力 (JSONのみ。コードフェンス不要)
{{"title": "...", "description": "...", "intro": "...", "products": [{{"index": 1, "short_name": "...", "heading": "...", "body": "...", "good_for": ["...", "..."], "caution": "..."}}], "conclusion": "...", "faq": [{{"q": "...", "a": "..."}}]}}
"""


def _nfkc(s: str) -> str:
    return unicodedata.normalize('NFKC', s or '')


_FILTER_PROMPT = """次の商品リストから、「{theme}」そのものに当たる商品だけを選んでください。
- 付属品・ケーブル・ケース・交換部品は除外
- 別の種類の商品は除外（例: 「モバイルバッテリー」のテーマで、電池を内蔵したカイロや扇風機は除外）
- テーマに仕様（65W、10000mAh など）が書かれていれば、商品名からその仕様だと分かるものだけ残す
商品名だけで判断し、迷うものは除外してください。

{items}

出力 (JSONのみ): {{"keep": [番号, ...]}}
"""


def _filter_on_theme(theme: dict, products: list[dict]) -> list[dict]:
    """テーマの商品そのものではないもの (カイロ・ケーブル等) を Gemini に除いてもらう。"""
    if not products:
        return []
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    model = os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')
    items = '\n'.join(f'{i}. {p["name"][:120]}' for i, p in enumerate(products, 1))
    prompt = (_FILTER_PROMPT.replace('{theme}', theme['name'])
              .replace('{{', '{').replace('}}', '}').replace('{items}', items))
    try:
        resp = client.models.generate_content(model=model, contents=prompt)
        keep = json.loads(_strip_fences(resp.text or '{}')).get('keep') or []
    except Exception as e:
        log.warning('theme filter failed: %s', e)
        return []
    idx = [int(k) for k in keep if str(k).isdigit() and 1 <= int(k) <= len(products)]
    return [products[i - 1] for i in dict.fromkeys(idx)]


_VERIFY_PROMPT = """次の商品が「{theme}」の本体かどうかを、商品名と説明文から判断してください。
付属品・交換部品・セット売りのおまけ・別の種類の商品（例: モバイルバッテリー機能付きのカイロ）は「いいえ」。
少しでも迷うものも「いいえ」にしてください。

{items}

出力 (JSONのみ): {{"results": [{{"index": 番号, "what": "この商品は何か (10字以内)", "is_theme": true/false}}, ...]}}
"""


def _verify_on_theme(theme: dict, products: list[dict]) -> list[dict]:
    """2回目の確認。商品名だけで選んだ _filter_on_theme の結果を、説明文も見て確かめ直す。
    両方で「テーマの商品そのもの」とされたものだけを記事に載せる。"""
    if not products:
        return []
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    model = os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')
    items = '\n\n'.join(f'{i}. 商品名: {p["name"][:120]}\n説明文: {p["caption"][:300]}'
                         for i, p in enumerate(products, 1))
    prompt = (_VERIFY_PROMPT.replace('{theme}', theme['name'])
              .replace('{{', '{').replace('}}', '}').replace('{items}', items))
    try:
        resp = client.models.generate_content(model=model, contents=prompt)
        results = json.loads(_strip_fences(resp.text or '{}')).get('results') or []
    except Exception as e:
        log.warning('theme verify failed: %s', e)
        return []
    ok = set()
    for res in results:
        i = res.get('index')
        if str(i).isdigit() and 1 <= int(i) <= len(products):
            if res.get('is_theme') is True:
                ok.add(int(i))
            else:
                log.info('theme "%s": excluded "%s" (%s)', theme['kw'],
                         products[int(i) - 1]['name'][:40], res.get('what', ''))
    return [p for i, p in enumerate(products, 1) if i in ok]


def _pick_themes(used: list[str], month: int, k: int = 5,
                 weights: dict[str, float] | None = None) -> list[dict]:
    """今の季節に合い、直近で使っていないテーマを k 個選ぶ。

    weights (週1回の分析が出す「選ばれやすさ」) があれば、成績の良いテーマほど
    選ばれやすくする。ただし偏りすぎないよう、3回に1回は重みを無視して選ぶ。
    """
    recent = set(used[-30:])
    pool = [t for t in THEMES if month in t.get('months', range(1, 13)) and t['kw'] not in recent]
    if not pool:
        pool = [t for t in THEMES if month in t.get('months', range(1, 13))]
    weights = weights or {}
    picked = []
    while pool and len(picked) < k:
        if random.random() < 1 / 3 or not weights:
            t = random.choice(pool)
        else:
            t = random.choices(pool, weights=[weights.get(x['kw'], 1.0) for x in pool])[0]
        picked.append(t)
        pool.remove(t)
    return picked


def _rakuten_blog() -> dict:
    return {
        'rakuten_app_id': os.environ.get('RAKUTEN_APP_ID', ''),
        'rakuten_access_key': os.environ.get('RAKUTEN_ACCESS_KEY', ''),
        'rakuten_affiliate_id': os.environ.get('RAKUTEN_AFFILIATE_ID', ''),
        'amazon_affiliate_tag': os.environ.get('AMAZON_AFFILIATE_TAG', ''),
    }


def _format_products(products: list[dict]) -> str:
    out = []
    for i, p in enumerate(products, 1):
        out.append(
            f'## 商品{i}\n商品名: {p["name"]}\n価格: {p["price"]:,}円（楽天市場）\n'
            f'レビュー: {p["review_count"]:,}件、平均{p["review_average"]:.2f}\n'
            f'ショップ: {p["shop"]}\n説明文:\n{p["caption"]}\n'
        )
    return '\n'.join(out)


def _source_text(products: list[dict]) -> str:
    parts = []
    for p in products:
        parts += [p['name'], p['caption'], f'{p["price"]}円', f'{p["price"]:,}円',
                  f'{p["review_count"]}件', f'{p["review_count"]:,}件']
    return _nfkc('\n'.join(parts)).replace(',', '')


def unverified_numbers(text: str, products: list[dict]) -> list[str]:
    """本文中の「数字+単位」のうち、商品データに見当たらないものを返す。"""
    src = _source_text(products)
    bad = []
    for num, unit in _UNIT_RE.findall(_nfkc(text)):
        n = num.replace(',', '')
        if f'{n}{unit}' not in src and f'{n} {unit}' not in src:
            bad.append(f'{num}{unit}')
    return sorted(set(bad))


def _strip_fences(s: str) -> str:
    s = s.strip()
    if s.startswith('```'):
        s = s.split('\n', 1)[1] if '\n' in s else ''
        s = s.rsplit('```', 1)[0]
    return s.strip()


def _generate(theme: dict, products: list[dict], fix_note: str = '') -> dict:
    """紹介文を書く。普段は GEMINI_MODEL (無料枠の Flash)。
    GEMINI_WRITER_MODEL を設定した時だけ本文をそのモデルで書き、使えなければ GEMINI_MODEL で書く。"""
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    # 商品説明文に { } が入ることがあるので str.format は使わない
    prompt = (_PROMPT.replace('{theme}', theme['name'])
              .replace('{n}', str(len(products)))
              .replace('{{', '{').replace('}}', '}')
              .replace('{products}', _format_products(products)))
    if fix_note:
        prompt += f'\n\n# 前回の下書きの問題（必ず直す）\n{fix_note}\n'
    models = [m for m in dict.fromkeys([os.environ.get('GEMINI_WRITER_MODEL', ''),
                                         os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')]) if m]
    last_err = None
    for model in models:
        try:
            resp = client.models.generate_content(model=model, contents=prompt)
            log.info('article written with %s', model)
            return json.loads(_strip_fences(resp.text or '{}'))
        except Exception as e:  # 課金なしで上位モデルが使えない時など
            last_err = e
            log.warning('model %s failed, falling back: %s', model, str(e)[:200])
    raise last_err


def _short_name(candidate: str, product_name: str) -> str:
    """比較表・カード用の短い名前。商品名に無い語が混ざっていたら商品名から作り直す。"""
    name_n = _nfkc(product_name).lower()
    words = [w for w in re.split(r'\s+', _nfkc(candidate).strip()) if w]
    if words and all(w.lower() in name_n for w in words):
        return ' '.join(words)[:60]
    return clean_listing_name(product_name)


_PROMO_RE = re.compile(r'(クーポン|楽天\d*位|ランキング|OFF|ポイント|P\d+倍|最安|SALE|セール|限定|送料無料|'
                       r'あす楽|レビュー|半額|期間|まで|即納|在庫|特典|プレゼント|当たる|エントリー|\d+%)', re.I)


def clean_listing_name(product_name: str, max_words: int = 5, max_len: int = 60) -> str:
    """楽天の出品名から 【】「」★…★ の宣伝部分やセール文言を取り除いた短い名前。"""
    t = _nfkc(product_name)
    t = re.sub(r'[【\[「『（(<＜].*?[】\]」』）)>＞]', ' ', t)
    t = re.sub(r'[★☆◆■●＼／!！]+', ' ', t)  # 半角の / は 1050MB/s などに使うので残す
    words = [w for w in t.split() if not _PROMO_RE.search(w)]
    return ' '.join(words[:max_words])[:max_len] or _nfkc(product_name)[:40]


def _all_text(art: dict) -> str:
    parts = [art.get('title', ''), art.get('intro', ''), art.get('conclusion', '')]
    parts += ['\n'.join([p.get('heading', ''), p.get('body', ''), *(p.get('good_for') or []), p.get('caution', '')])
              for p in art.get('products', [])]
    parts += [f.get('q', '') + '\n' + f.get('a', '') for f in art.get('faq', [])]
    return '\n'.join(parts)


def _paragraphs(text: str) -> str:
    """スマホで読みやすいよう、1行ずつの改行も段落 (空行) に直す。"""
    parts = [p.strip() for p in re.split(r'\n+', (text or '').strip()) if p.strip()]
    return '\n\n'.join(parts)


# はてなブログのカテゴリー (記事に「商品比較」と、下のどれか1つを付ける)
CATEGORY_GROUPS = {
    '充電・電源': ['モバイルバッテリー', '大容量モバイルバッテリー', '65W USB-C充電器', '小型USB-C充電器',
               '3in1ワイヤレス充電器', 'ポータブル電源'],
    'イヤホン・スピーカー': ['ノイキャン付きワイヤレスイヤホン', 'オープンイヤー型イヤホン', '骨伝導イヤホン',
                     'ネックスピーカー', '防水Bluetoothスピーカー'],
    'スマートデバイス': ['スマートウォッチ', '紛失防止タグ', 'スマートプラグ', 'スマートリモコン', 'スマホ連携の体組成計'],
    'パソコン・デスク周り': ['モニターライト', 'LEDデスクライト', 'ノートパソコンスタンド', 'モニターアーム',
                     '静音ワイヤレスマウス', 'ワイヤレスキーボード', 'USB-Cハブ', 'ポータブルSSD', 'Webカメラ'],
    '掃除・家事': ['ロボット掃除機', '軽量コードレス掃除機', 'ハンディクリーナー', 'ハンディスチーマー', '布団乾燥機'],
    '美容・健康': ['電動歯ブラシ', '口腔洗浄器', '電動シェーバー', '速乾ヘアドライヤー', 'マッサージガン', 'アイマッサージャー'],
    'キッチン': ['キッチンスケール', '温度調節つき電気ケトル', 'ホットサンドメーカー', 'ブレンダー'],
    '季節家電': ['ネッククーラー', 'ハンディファン', 'サーキュレーター', '加湿器', '電気毛布', '電気ひざ掛け',
             '小型セラミックヒーター', '充電式カイロ'],
    '車・アウトドア・DIY': ['前後2カメラのドライブレコーダー', 'スマホ車載ホルダー', '充電式LEDランタン', '電動ドライバー'],
}


def categories_for(article_id: str) -> list[str]:
    """③の記事ID (…-p:テーマのキーワード) から、はてなブログのカテゴリーを決める。"""
    if 'p:' not in (article_id or ''):
        return []
    kw = article_id.split('p:', 1)[1]
    theme = next((t for t in THEMES if t['kw'] == kw), None)
    if not theme:
        return ['商品比較']
    group = next((g for g, names in CATEGORY_GROUPS.items() if theme['name'] in names), '')
    return ['商品比較'] + ([group] if group else [])


def _assemble(theme: dict, products: list[dict], art: dict, amazon_tag: str) -> str:
    by_index = {int(p.get('index', 0)): p for p in art.get('products', [])}
    shops = '楽天市場・Amazon' if (amazon_tag or '').strip() else '楽天市場'
    lines = [f'※本記事にはアフィリエイト広告（{shops}）が含まれます。', '',
             _paragraphs(art.get('intro', '')), '']
    # 比較表は Gemini ではなくデータから作る (数字の書き間違いを防ぐ)
    lines += ['## 比較表', '', '| 商品 | 価格 | レビュー |', '|---|---|---|']
    for i, p in enumerate(products, 1):
        sec = by_index.get(i, {})
        label = _short_name(sec.get('short_name', ''), p['name'])
        lines.append(f'| {label} | {p["price"]:,}円 | {p["review_average"]:.2f}（{p["review_count"]:,}件） |')
    lines += ['', '※価格とレビューは記事作成時点の楽天市場の表示です。最新の価格は各ショップでご確認ください。', '']
    for i, p in enumerate(products, 1):
        sec = by_index.get(i, {})
        short = _short_name(sec.get('short_name', ''), p['name'])
        lines += [f'## {sec.get("heading") or short}', '', _paragraphs(sec.get('body', '')), '']
        good = [g.strip() for g in (sec.get('good_for') or []) if str(g).strip()]
        if good:
            lines += ['**こんな人に向いています**', ''] + [f'- {g}' for g in good] + ['']
        if (sec.get('caution') or '').strip():
            lines += [f'**気になる点**：{sec["caution"].strip()}', '']
        lines += [
                  # カードの商品名は、クーポン・ポイント・期限などの宣伝文句を除いたもの (すぐ古くなるため)
                  product_search.build_card_html(
                      short, {**p, 'name': clean_listing_name(p['name'], max_words=10, max_len=80)},
                      amazon_tag=amazon_tag), '']
    lines += ['## まとめ', '', _paragraphs(art.get('conclusion', '')), '']
    faq = art.get('faq') or []
    if faq:
        lines += ['## よくある質問', '']
        for f in faq:
            lines += [f'**Q. {f.get("q", "").strip()}**', '', f'A. {f.get("a", "").strip()}', '']
    return '\n'.join(lines).strip() + '\n'


def run() -> str | None:
    """1本書いて③に追加する。題材が見つからない/事実チェックに通らない日は何もしない。"""
    sheets.ensure_headers()
    used = [i.split('p:', 1)[1] for i in sheets.list_queue_ids() if 'p:' in i]
    now = datetime.now(JST)
    blog = _rakuten_blog()

    from .performance import load_theme_weights
    for theme in _pick_themes(used, now.month, weights=load_theme_weights()):
        products = _filter_on_theme(theme, product_search.search_popular(theme['kw'], blog, limit=8))[:5]
        products = _verify_on_theme(theme, products)[:3]
        if len(products) < 2:
            log.info('theme "%s": not enough products (%d)', theme['kw'], len(products))
            continue
        art = _generate(theme, products)
        bad = unverified_numbers(_all_text(art), products)
        if bad:
            log.info('theme "%s": unverified numbers %s, rewriting once', theme['kw'], bad)
            note = ('次の数字は商品データに無いので削除するか、商品データにある数字に直してください: '
                    + '、'.join(bad))
            art = _generate(theme, products, fix_note=note)
            bad = unverified_numbers(_all_text(art), products)
        if bad:
            log.warning('theme "%s": still unverified %s, skipping', theme['kw'], bad)
            continue
        title = (art.get('title') or '').strip()
        if not title or len(art.get('products') or []) < len(products):
            log.warning('theme "%s": incomplete article, skipping', theme['kw'])
            continue
        body = _assemble(theme, products, art, blog['amazon_affiliate_tag'])
        sheets.append_queue_article(
            article_id=f'{now:%Y%m%d-%H%M%S}-p:{theme["kw"]}',
            created_at=now.strftime('%Y-%m-%d %H:%M:%S'),
            title=title,
            body_md=body,
        )
        log.info('queued: %s (%d products, %d chars)', title, len(products), len(body))
        return title
    log.warning('no article written today')
    return None
