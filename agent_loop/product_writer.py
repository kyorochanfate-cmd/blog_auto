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

import html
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
    # 2026-12 追加: 大手サイトが手薄な、用途の絞れた商品
    {'kw': 'イヤホン 寝ながら', 'name': '寝ながら使えるイヤホン'},
    {'kw': 'テレビ 手元スピーカー', 'name': 'テレビ用の手元スピーカー'},
    {'kw': 'ネックライト 読書', 'name': 'ネックライト'},
    {'kw': 'センサーライト 室内 充電式', 'name': '充電式センサーライト'},
    {'kw': 'ワイヤレスチャイム', 'name': 'ワイヤレスチャイム'},
    {'kw': '温湿度計 スマホ', 'name': 'スマホ連携の温湿度計'},
    {'kw': 'ペットカメラ', 'name': 'ペット見守りカメラ'},
    {'kw': '自動給餌器 猫', 'name': '自動給餌器'},
    {'kw': 'スマホスタンド 卓上', 'name': 'スマホスタンド'},
    {'kw': 'リングライト 卓上', 'name': '卓上リングライト'},
    {'kw': 'フットマッサージャー', 'name': 'フットマッサージャー'},
    {'kw': 'ホットアイマスク 充電式', 'name': '充電式ホットアイマスク'},
    {'kw': '電動爪切り', 'name': '電動爪切り'},
    {'kw': 'シャワーヘッド 節水', 'name': '節水シャワーヘッド'},
    {'kw': 'デスクヒーター 足元', 'name': '足元ヒーター', 'months': [10, 11, 12, 1, 2]},
]

# 本文中で「商品データにある数字か」を確認する単位
_UNIT_RE = re.compile(
    r'(\d[\d,]*(?:\.\d+)?)\s*(円|mAh|Wh|W|kg|g|mm|cm|m|時間|分|秒|インチ|GB|TB|Hz|dB|V|A|ml|mL|L|段階|ポート|台|個)',
)

_PROMPT = """あなたはガジェット・便利グッズのブログ「たこちゃん、今日もガジェットに絡まる。」の書き手です。
「{theme}」を探している読者向けに、下の商品データだけを材料にして、
楽天で人気の{n}商品を紹介する記事を書いてください。

{angle_section}{hints_section}# 絶対のルール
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
- top_pick: 迷った人に1つ勧めるならどれか。{"index": 番号, "reason": "選ぶ理由 (50字以内。商品データとレビューの多さ・評価から言えること)"}
- conclusion: まとめ (150〜250字)。どんな人にどれが合うか
- faq: よくある質問を2〜3つ。{faq_note}答えは商品データから言えることだけ。言えない時は「商品ページで要確認」と書く
- title: 記事タイトル（32字前後。「{theme}」を含める。誇張しない）
- description: 検索結果に出る説明文 (80〜110字)

# 商品データ
{products}

# 出力 (JSONのみ。コードフェンス不要)
{{"title": "...", "description": "...", "intro": "...", "products": [{{"index": 1, "short_name": "...", "heading": "...", "body": "...", "good_for": ["...", "..."], "caution": "..."}}], "top_pick": {{"index": 1, "reason": "..."}}, "conclusion": "...", "faq": [{{"q": "...", "a": "..."}}]}}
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


# 1件売れた時の報酬が大きい (価格の高い) テーマは、少し選ばれやすくする
HIGH_PRICE_THEMES = {
    'ロボット掃除機', '軽量コードレス掃除機', 'ポータブル電源', 'スマートウォッチ', 'ノイキャン付きワイヤレスイヤホン',
    '速乾ヘアドライヤー', '電動シェーバー', '電動歯ブラシ', '前後2カメラのドライブレコーダー', '布団乾燥機',
    'ポータブルSSD', 'ブレンダー', 'モニターアーム', 'ペット見守りカメラ', '自動給餌器', '口腔洗浄器',
    'マッサージガン', 'フットマッサージャー', '大容量モバイルバッテリー', 'Webカメラ',
}
HIGH_PRICE_WEIGHT = 1.4


def extra_themes() -> list[dict]:
    """毎週の学習で追加されたテーマ (⑫追加テーマ)。読めなければ空。"""
    out = []
    for r in sheets.read_rows_safe(sheets.SHEET_EXTRA_THEMES):
        kw, name = (r.get('キーワード') or '').strip(), (r.get('呼び名') or '').strip()
        if kw and name and not any(t['kw'] == kw for t in THEMES):
            out.append({'kw': kw, 'name': name, 'category': (r.get('カテゴリー') or '').strip()})
    return out


def all_themes() -> list[dict]:
    return THEMES + extra_themes()


def load_hints() -> dict:
    """伸びた記事 (⑪) と他ブログの人気記事 (⑬) から、記事づくりの参考を作る。"""
    wins = sheets.read_rows_safe(sheets.SHEET_WINNERS)

    def num(r, k):
        try:
            return float(r.get(k) or 0)
        except ValueError:
            return 0.0
    good = [r for r in wins if num(r, '検索表示') > 0 or num(r, 'PV') >= 3]
    queries = [r['検索語'] for r in good if r.get('検索語')][:10]
    titles = [r['タイトル'] for r in good if r.get('タイトル')][:5]
    others = sorted(sheets.read_rows_safe(sheets.SHEET_OTHERS), key=lambda r: -num(r, 'ブックマーク数'))
    other_titles = list(dict.fromkeys(r['タイトル'] for r in others if r.get('タイトル')))[:8]
    return {'queries': queries, 'titles': titles, 'other_titles': other_titles}


_HINTS_SECTION = """# 参考 (形だけ。言い回しや内容を写さない)
{lines}
- 上の例のうち「読者の悩み→解決」「選ぶ基準がはっきり」の形は取り入れてよい
- タイトルをそのまま、またはほぼ同じ形で使うのは禁止。体験談の形 (「〇〇した私が」「買ってよかった」) は使わない

"""


def _hints_section(hints: dict | None) -> str:
    if not hints:
        return ''
    lines = []
    if hints.get('titles'):
        lines.append('- このブログで読まれた記事のタイトル: ' + ' / '.join(hints['titles']))
    if hints.get('other_titles'):
        lines.append('- 他のブログで人気の記事タイトル: ' + ' / '.join(hints['other_titles']))
    return _HINTS_SECTION.replace('{lines}', '\n'.join(lines)) if lines else ''


_QUESTION_RE = re.compile(r'(うるさい|音|静か|壊れ|寿命|電気代|手入れ|カビ|違い|どっち|デメリット|メリット|'
                          r'選び方|何年|洗える|重い|熱い|充電|使い方|置き場所|安全)')


def question_suggestions(theme: dict, limit: int = 6) -> list[str]:
    """テーマについて検索されている疑問 (「加湿器 うるさい」など)。FAQ の題材にする。"""
    out = []
    for q in (f'{theme["name"]} ', f'{theme["kw"]} '):
        for sgt in google_suggestions(q):
            sgt = _nfkc(sgt).strip()
            if _QUESTION_RE.search(sgt) and sgt not in out:
                out.append(sgt)
    return out[:limit]


def _pick_themes(used: list[str], month: int, k: int = 5,
                 weights: dict[str, float] | None = None) -> list[dict]:
    """今の季節に合い、直近で使っていないテーマを k 個選ぶ。

    weights (週1回の分析が出す「選ばれやすさ」) があれば、成績の良いテーマほど
    選ばれやすくする。ただし偏りすぎないよう、3回に1回は重みを無視して選ぶ。
    """
    themes = all_themes()
    recent = set(used[-30:])
    pool = [t for t in themes if month in t.get('months', range(1, 13)) and t['kw'] not in recent]
    if not pool:
        pool = [t for t in themes if month in t.get('months', range(1, 13))]
    weights = weights or {}

    def w(t: dict) -> float:
        return weights.get(t['kw'], 1.0) * (HIGH_PRICE_WEIGHT if t['name'] in HIGH_PRICE_THEMES else 1.0)
    picked = []
    while pool and len(picked) < k:
        if random.random() < 1 / 3:
            t = random.choice(pool)
        else:
            t = random.choices(pool, weights=[w(x) for x in pool])[0]
        picked.append(t)
        pool.remove(t)
    return picked


# ──────────── 検索語の切り口 (ロングテール) ────────────
# 「加湿器」のような大きな語は大手サイトが上位を占めるので、Google の検索候補から
# 「加湿器 おすすめ 寝室」のような、使う場面まで絞った語を選んで記事を書く。

_SUGGEST_URL = 'https://suggestqueries.google.com/complete/search'
_GENERIC_WORDS = {'おすすめ', '人気', 'ランキング', '比較', '最強', 'コスパ'}


_SUGGEST_CACHE: dict[str, list[str]] = {}


def google_suggestions(query: str) -> list[str]:
    """Google の検索候補 (日本)。取れなければ空。同じ実行中は同じ語を2回取りに行かない。"""
    if query in _SUGGEST_CACHE:
        return _SUGGEST_CACHE[query]
    _SUGGEST_CACHE[query] = _fetch_suggestions(query)
    return _SUGGEST_CACHE[query]


def _fetch_suggestions(query: str) -> list[str]:
    import requests
    try:
        r = requests.get(_SUGGEST_URL, timeout=10, params={
            'client': 'firefox', 'hl': 'ja', 'gl': 'jp', 'ie': 'utf-8', 'oe': 'utf-8', 'q': query})
        r.raise_for_status()
        data = r.json()
        return [str(x) for x in data[1]] if isinstance(data, list) and len(data) > 1 else []
    except Exception as e:
        log.info('suggest failed for %r: %s', query, e)
        return []


_ANGLE_PROMPT = """「{name}」の商品比較記事を書きます。下は Google で実際に検索されている語です。
この中から、記事のテーマにする語を1つ選んでください。

選ぶ語:
- 使う場面・置き場所・使う人・重視する点など、商品選びの条件が入った語
  (例: 「加湿器 おすすめ 寝室 静か」「モバイルバッテリー 軽量 小型」「ワイヤレスイヤホン 寝ながら 痛くない」)
- 条件が2つ以上重なった、より具体的な語を優先する (条件1つの語は大手サイトが上位を占めていて勝てない)
- 楽天の商品名・説明文から答えられる条件であること
選ばない語:
- 条件の無い語 (「〇〇 おすすめ」「〇〇 ランキング」「〇〇 人気」だけのもの)
- 店名・通販サイト名・1つのメーカー名が入った語、英語・海外の話、知恵袋
- 使い方・掃除・捨て方・故障・意味・危険・レンタル・いらないなど、商品選びではない調べもの
- 次の語 (以前の記事で使った): {used}
{wins}
{items}

出力 (JSONのみ): {{"index": 番号 (合う語が無ければ 0), "search": "楽天で商品を探すキーワード (2〜3語。例: 加湿器 寝室)", "reader": "どんな読者か (25字以内)"}}
"""


def pick_angle(theme: dict, used_angles: set[str], won_queries: list[str] | None = None) -> dict | None:
    """テーマの検索候補から、記事の切り口を1つ選ぶ。選べなければ None (従来どおりテーマ全体で書く)。"""
    # 「おすすめ」付きの語 (買う前の人の検索) を先に集め、2段目もそちらから掘る
    queries = [f'{theme["name"]} おすすめ ', f'{theme["kw"]} おすすめ ', f'{theme["kw"]} ']

    theme_words = set(_nfkc(theme['kw']).lower().split()) | {_nfkc(theme['name']).lower()}

    def usable(sgt: str) -> bool:
        # テーマ以外の語に数字が入ったもの (「100wh」「6畳」など) は、商品データで裏付けられない
        # ことが多いので使わない。テーマ自体の数字 (「65W」など) は問題ない
        extra = [w for w in sgt.lower().split() if w not in theme_words]
        return (bool(sgt) and sgt not in cands and sgt not in used_angles
                and len(sgt.split()) >= 2 and not any(re.search(r'\d', w) for w in extra))

    cands: list[str] = []
    for q in queries:
        for sgt in google_suggestions(q):
            sgt = _nfkc(sgt).strip()
            if usable(sgt):
                cands.append(sgt)
    # 2段目: 条件が入った語をさらに掘る (「加湿器 おすすめ 寝室」→「加湿器 おすすめ 寝室 静か」)。
    # 条件が2つ以上重なった語ほど、大手サイトと競合しにくい
    base = theme_words | _GENERIC_WORDS
    seeds = [c for c in cands if any(w.lower() not in base for w in c.split())][:8]
    for c in seeds:
        for sgt in google_suggestions(c + ' '):
            sgt = _nfkc(sgt).strip()
            if usable(sgt):
                cands.append(sgt)
    if not cands:
        return None
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    model = os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')
    items = '\n'.join(f'{i}. {c}' for i, c in enumerate(cands, 1))
    prompt = (_ANGLE_PROMPT.replace('{name}', theme['name'])
              .replace('{used}', '、'.join(sorted(used_angles)[-30:]) or 'なし')
              .replace('{wins}', ('参考: このブログで検索に表示された語 (似た種類の語を優先してよい): '
                                  + '、'.join(won_queries) + '\n') if won_queries else '')
              .replace('{{', '{').replace('}}', '}').replace('{items}', items))
    try:
        resp = client.models.generate_content(model=model, contents=prompt)
        res = json.loads(_strip_fences(resp.text or '{}'))
    except Exception as e:
        log.info('angle pick failed: %s', e)
        return None
    i = res.get('index')
    if not str(i).isdigit() or not 1 <= int(i) <= len(cands):
        return None
    angle = cands[int(i) - 1]
    search = _nfkc(str(res.get('search') or '')).strip()
    if not search or len(search) > 40:
        search = ' '.join(w for w in angle.split() if w not in ('おすすめ', '人気', 'ランキング'))
    return {'query': angle, 'search': search, 'reader': str(res.get('reader') or '')[:40]}


def theme_kw_of(article_id: str) -> str:
    """③の記事ID (…-p:テーマ#切り口) からテーマのキーワードを取り出す。"""
    if 'p:' not in (article_id or ''):
        return ''
    return article_id.split('p:', 1)[1].split('#', 1)[0]


def angle_of(article_id: str) -> str:
    if 'p:' not in (article_id or '') or '#' not in article_id:
        return ''
    return article_id.split('p:', 1)[1].split('#', 1)[1]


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


_ANGLE_SECTION = """# 今回の読者 (最優先)
Google で「{query}」と検索した人 ({reader}) に向けて書く。
- タイトルには「{query}」の語 (「おすすめ」以外) をすべて自然に含める
- 導入・小見出し・まとめを、この条件で選ぶ人の目線で書く (どの商品がその条件に合うか・合わないか)
- 商品データから言えない性能 (静かさ・軽さなど) は断定しない。データに無ければ「商品ページで要確認」と書く

"""


def _generate(theme: dict, products: list[dict], fix_note: str = '', angle: dict | None = None,
              hints: dict | None = None, questions: list[str] | None = None) -> dict:
    """紹介文を書く。普段は GEMINI_MODEL (無料枠の Flash)。
    GEMINI_WRITER_MODEL を設定した時だけ本文をそのモデルで書き、使えなければ GEMINI_MODEL で書く。"""
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    # 商品説明文に { } が入ることがあるので str.format は使わない
    angle_section = (_ANGLE_SECTION.replace('{query}', angle['query'])
                     .replace('{reader}', angle.get('reader') or '条件を絞って探している人')) if angle else ''
    faq_note = ('次の「実際に検索されている疑問」のうち、商品データで答えられるものを優先する: '
                + '、'.join(questions) + '。') if questions else ''
    prompt = (_PROMPT.replace('{angle_section}', angle_section)
              .replace('{hints_section}', _hints_section(hints))
              .replace('{faq_note}', faq_note)
              .replace('{theme}', theme['name'])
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
    top = art.get('top_pick')
    if isinstance(top, dict):
        parts.append(str(top.get('reason', '')))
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
                     'ネックスピーカー', '防水Bluetoothスピーカー', '寝ながら使えるイヤホン', 'テレビ用の手元スピーカー'],
    'スマートデバイス': ['スマートウォッチ', '紛失防止タグ', 'スマートプラグ', 'スマートリモコン', 'スマホ連携の体組成計',
                 'スマホ連携の温湿度計'],
    'パソコン・デスク周り': ['モニターライト', 'LEDデスクライト', 'ノートパソコンスタンド', 'モニターアーム',
                     '静音ワイヤレスマウス', 'ワイヤレスキーボード', 'USB-Cハブ', 'ポータブルSSD', 'Webカメラ',
                     'スマホスタンド', '卓上リングライト'],
    '掃除・家事': ['ロボット掃除機', '軽量コードレス掃除機', 'ハンディクリーナー', 'ハンディスチーマー', '布団乾燥機'],
    '美容・健康': ['電動歯ブラシ', '口腔洗浄器', '電動シェーバー', '速乾ヘアドライヤー', 'マッサージガン', 'アイマッサージャー',
              'フットマッサージャー', '充電式ホットアイマスク', '電動爪切り', '節水シャワーヘッド'],
    'キッチン': ['キッチンスケール', '温度調節つき電気ケトル', 'ホットサンドメーカー', 'ブレンダー'],
    '季節家電': ['ネッククーラー', 'ハンディファン', 'サーキュレーター', '加湿器', '電気毛布', '電気ひざ掛け',
             '小型セラミックヒーター', '充電式カイロ', '足元ヒーター'],
    '照明・住まい': ['ネックライト', '充電式センサーライト', 'ワイヤレスチャイム'],
    'ペット': ['ペット見守りカメラ', '自動給餌器'],
    '車・アウトドア・DIY': ['前後2カメラのドライブレコーダー', 'スマホ車載ホルダー', '充電式LEDランタン', '電動ドライバー'],
}


def categories_for(article_id: str) -> list[str]:
    """③の記事ID (…-p:テーマのキーワード) から、はてなブログのカテゴリーを決める。"""
    if 'p:' not in (article_id or ''):
        return []
    kw = theme_kw_of(article_id)
    theme = next((t for t in THEMES if t['kw'] == kw), None)
    if not theme:
        extra = next((t for t in extra_themes() if t['kw'] == kw), None)
        group = extra.get('category') if extra else ''
        return ['商品比較'] + ([group] if group in CATEGORY_GROUPS else [])
    group = next((g for g, names in CATEGORY_GROUPS.items() if theme['name'] in names), '')
    return ['商品比較'] + ([group] if group else [])


def _top_pick(products: list[dict], art: dict) -> tuple[int, str]:
    """「迷ったらこれ」の商品番号 (1始まり) と理由。Gemini の指定が無効なら、レビュー件数が最多のもの。"""
    top = art.get('top_pick') if isinstance(art.get('top_pick'), dict) else {}
    idx = top.get('index')
    reason = str(top.get('reason') or '').strip()
    if str(idx).isdigit() and 1 <= int(idx) <= len(products):
        return int(idx), reason
    best = max(range(len(products)), key=lambda i: products[i]['review_count'])
    return best + 1, ''


def _top_pick_box(short: str, reason: str, product: dict) -> str:
    """導入のすぐ後に置く「迷ったらこれ」の枠と楽天ボタン (スマホで最後まで読まない人向け)。"""
    url = product.get('affiliate_url') or ''
    if not url:
        return ''
    reason = reason or f'楽天でレビュー{product["review_count"]:,}件・平均{product["review_average"]:.2f}と、多くの人に選ばれています。'
    return (
        '<div style="border:2px solid #bf0000;border-radius:10px;padding:12px 14px;margin:16px 0;background:#fff8f8;">'
        f'<p style="margin:0 0 6px;font-weight:700;font-size:15px;">迷ったらこれ：{html.escape(short)}</p>'
        f'<p style="margin:0 0 10px;font-size:14px;line-height:1.6;">{html.escape(reason)}</p>'
        f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="nofollow sponsored noopener" '
        'style="display:block;text-align:center;background:#bf0000;color:#fff;padding:10px;border-radius:8px;'
        'font-weight:700;text-decoration:none;">楽天市場で見る</a></div>'
    )


def _table_marks(products: list[dict]) -> dict[int, str]:
    """比較表の商品名の後ろに付ける印 (レビュー数が最多・評価が最高)。"""
    marks: dict[int, list[str]] = {}
    most = max(range(len(products)), key=lambda i: products[i]['review_count'])
    marks.setdefault(most, []).append('レビュー数が最多')
    best = max(range(len(products)), key=lambda i: products[i]['review_average'])
    if products[best]['review_average'] > products[most]['review_average']:
        marks.setdefault(best, []).append('評価が最高')
    return {i + 1: '（' + '・'.join(m) + '）' for i, m in marks.items()}


def related_articles(article_id_theme_kw: str, posted: list[dict], k: int = 3) -> list[tuple[str, str]]:
    """同じカテゴリーの公開済み記事 (新しい順)。足りなければほかの商品比較記事で埋める。"""
    mine = categories_for(f'x-p:{article_id_theme_kw}')[1:]
    prods = [a for a in posted if 'p:' in a.get('id', '') and a.get('url')]
    prods.sort(key=lambda a: a.get('posted_at', ''), reverse=True)
    same = [a for a in prods if mine and categories_for(a['id'])[1:] == mine]
    rest = [a for a in prods if a not in same]
    return [(a['title'], a['url']) for a in (same + rest)[:k]]


def _assemble(theme: dict, products: list[dict], art: dict, amazon_tag: str,
              related: list[tuple[str, str]] | None = None) -> str:
    by_index = {int(p.get('index', 0)): p for p in art.get('products', []) if str(p.get('index', '')).isdigit()}
    shops = '楽天市場・Amazon' if (amazon_tag or '').strip() else '楽天市場'
    lines = [f'※本記事にはアフィリエイト広告（{shops}）が含まれます。', '',
             _paragraphs(art.get('intro', '')), '']
    ti, reason = _top_pick(products, art)
    box = _top_pick_box(_short_name(by_index.get(ti, {}).get('short_name', ''), products[ti - 1]['name']),
                        reason, products[ti - 1])
    if box:
        lines += [box, '']
    # 比較表は Gemini ではなくデータから作る (数字の書き間違いを防ぐ)
    marks = _table_marks(products)
    lines += ['## 比較表', '', '| 商品 | 価格 | レビュー |', '|---|---|---|']
    for i, p in enumerate(products, 1):
        sec = by_index.get(i, {})
        label = _short_name(sec.get('short_name', ''), p['name']) + marks.get(i, '')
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
    if related:
        lines += ['## 関連記事', ''] + [f'- [{t}]({u})' for t, u in related] + ['']
    return '\n'.join(lines).strip() + '\n'


def _products_for(theme: dict, query: str, blog: dict) -> list[dict]:
    products = _filter_on_theme(theme, product_search.search_popular(query, blog, limit=8))[:5]
    return _verify_on_theme(theme, products)[:3]


def _write_one(theme: dict, angle: dict | None, products: list[dict], blog: dict, now,
               hints: dict | None = None, posted: list[dict] | None = None) -> str | None:
    """記事を書いて事実チェックを通ったら③に追加し、タイトルを返す。"""
    questions = question_suggestions(theme)
    art = _generate(theme, products, angle=angle, hints=hints, questions=questions)
    bad = unverified_numbers(_all_text(art), products)
    if bad:
        log.info('theme "%s": unverified numbers %s, rewriting once', theme['kw'], bad)
        note = ('次の数字は商品データに無いので削除するか、商品データにある数字に直してください: '
                + '、'.join(bad))
        art = _generate(theme, products, fix_note=note, angle=angle, hints=hints, questions=questions)
        bad = unverified_numbers(_all_text(art), products)
    if bad:
        log.warning('theme "%s": still unverified %s, skipping', theme['kw'], bad)
        return None
    title = (art.get('title') or '').strip()
    if not title or len(art.get('products') or []) < len(products):
        log.warning('theme "%s": incomplete article, skipping', theme['kw'])
        return None
    body = _assemble(theme, products, art, blog['amazon_affiliate_tag'],
                     related=related_articles(theme['kw'], posted or []))
    sheets.append_queue_article(
        article_id=f'{now:%Y%m%d-%H%M%S}-p:{theme["kw"]}' + (f'#{angle["query"]}' if angle else ''),
        created_at=now.strftime('%Y-%m-%d %H:%M:%S'),
        title=title,
        body_md=body,
    )
    log.info('queued: %s (angle %r, %d products, %d chars)',
             title, angle and angle['query'], len(products), len(body))
    return title


def run() -> str | None:
    """1本書いて③に追加する。題材が見つからない/事実チェックに通らない日は何もしない。

    まず「条件を絞った検索語」で書けるテーマを探す (大きな語は大手サイトに勝てないため)。
    候補のテーマすべてで検索語が見つからなかった日だけ、テーマ全体向けに書く。
    """
    sheets.ensure_headers()
    ids = sheets.list_queue_ids()
    used = [theme_kw_of(i) for i in ids if 'p:' in i]
    used_angles = {angle_of(i) for i in ids if angle_of(i)}
    now = datetime.now(JST)
    blog = _rakuten_blog()

    from .performance import load_theme_weights
    themes = _pick_themes(used, now.month, weights=load_theme_weights())
    hints = load_hints()
    try:
        posted = sheets.list_posted_articles()
    except Exception as e:
        log.info('posted list failed: %s', e)
        posted = []

    # 1回目: 条件を絞った検索語で書けるテーマだけ
    for theme in themes:
        angle = pick_angle(theme, used_angles, hints.get('queries'))
        if not angle:
            log.info('theme "%s": no long-tail query, trying the next theme', theme['kw'])
            continue
        products = _products_for(theme, angle['search'], blog)
        if len(products) < 2:
            log.info('angle "%s": not enough products (%d)', angle['query'], len(products))
            continue
        title = _write_one(theme, angle, products, blog, now, hints, posted)
        if title:
            return title

    # 2回目: どのテーマでも書けなかった日だけ、テーマ全体向けに書く
    log.info('no theme worked with a long-tail query; writing for a whole theme')
    for theme in themes:
        products = _products_for(theme, theme['kw'], blog)
        if len(products) < 2:
            log.info('theme "%s": not enough products (%d)', theme['kw'], len(products))
            continue
        title = _write_one(theme, None, products, blog, now, hints, posted)
        if title:
            return title
    log.warning('no article written today')
    return None
