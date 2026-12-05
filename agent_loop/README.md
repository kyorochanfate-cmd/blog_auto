# agent_loop — Hatena 自律型エージェントループ

Claude Pro / Gemini Advanced の Web UI（Routines / Scheduled Actions）と
Google スプレッドシートを介してバトンを繋ぐ自律ループの Python 側実装。
Python は **A（GA4 → Sheets 追記）** と **D（Sheets → Hatena 投稿）** のみ担当。

## データフロー

```
[A] GA4 ─► analytics_hub.py ─► ①現状データ シート
                                    │
                                    ▼
                       [B] Claude Pro (Web UI Routines)
                       読者傾向を分析 → ②新テイスト方針指示書 シート更新
                                    │
                                    ▼
                       [C] Gemini Advanced (Web UI Scheduled Actions)
                       方針に従い記事を執筆 → ③投稿待ち記事 シートに追加
                                    │
                                    ▼
[D] hatena_publisher.py ◄────── ③投稿待ち記事 シート
        │
        ▼  Hatena AtomPub
   ブログに公開 / 下書き保存
```

## シート構成（同一 SPREADSHEET_ID 内の3タブ）

| タブ名 | 列 | 書き手 | 読み手 |
| --- | --- | --- | --- |
| ①現状データ | ts / date / page_path / page_title / views / avg_engagement_sec / gemini_summary | A (Python) | B (Claude Pro) |
| ②新テイスト方針指示書 | （自由形式） | B (Claude Pro) | C (Gemini Adv.) |
| ③投稿待ち記事 | id / created_at / title / body_md / status / hatena_url / posted_at / error | C (Gemini Adv.) | D (Python) |

ヘッダ行と必要タブは `sheets.ensure_headers()` が初回実行時に自動作成する。

## 環境変数

```
# Hatena AtomPub
HATENA_USER_ID=your_hatena_id
HATENA_BLOG_ID=your_blog_id.hatenablog.com
HATENA_API_KEY=your_atompub_api_key
HATENA_DRAFT=0                       # 1 で下書き保存

# Gemini (整形サマリ用)
GEMINI_API_KEY=...
GEMINI_MODEL=gemini-3.1-flash-lite-preview

# Sheets / GA4
GOOGLE_APPLICATION_CREDENTIALS=google_creds.json
SPREADSHEET_ID=your_spreadsheet_id
GA4_PROPERTY_ID=123456789
GA4_LOOKBACK_DAYS=7
```

サービスアカウントには以下を付与し、対象スプレッドシートにも編集権限で共有しておく:
- GA4 プロパティ閲覧権限（Google Analytics 側で `xxx@xxx.iam.gserviceaccount.com` を追加）
- Google Sheets API 有効化

## 実行

```
python -m agent_loop.main --fetch-data    # A: GA4 を集計してシート追記
python -m agent_loop.main --publish       # D: シートから Hatena 投稿
python -m agent_loop.main --all           # A → D を一気に
```

## GitHub Actions による定期実行（無料枠）

`.github/workflows/agent-loop.yml` 参照。
secrets に `.env` の中身（GEMINI_API_KEY / HATENA_*  / SPREADSHEET_ID / GA4_PROPERTY_ID / GCP_SA_KEY）を登録すれば、
朝晩で `--fetch-data` / `--publish` を分けて回せる。

## 2026年12月〜: 商品紹介記事への切り替え

毎日 07:00 JST の `--all` は、ニュース解説記事ではなく **楽天の人気商品の紹介記事** を書いて公開する。

1. `product_writer.THEMES` から、季節に合い直近30本で使っていないテーマを Python 側でランダムに選ぶ
2. 楽天でレビュー20件以上・評価4.0以上の本体商品を探し、テーマの商品そのものだけを Gemini で選別 (最大3件、2件未満なら次のテーマ)
3. 商品データ (商品名・価格・説明文・レビュー) だけを材料に Gemini が紹介文を書く。比較表と価格・レビュー件数はデータから Python が作る
4. 本文の「数字+単位」が商品データに無ければ1回書き直し、それでも残れば投稿しない
5. 各商品の紹介文の直後に、その商品そのもののカード (楽天アフィリエイトリンク + Amazon検索リンク) を置く
6. 3日以上前に作られて残っていた投稿待ち記事は公開しない

- 公開/下書き: 既定は公開。下書き止めに戻すなら Actions の Variables に `HATENA_DRAFT=1`
- 過去の下書きの削除: Actions で mode=`cleanup-drafts` を実行すると対象一覧だけ表示。`confirm_delete=yes` で実際に削除 (③で status=posted のもの = このシステムが送った下書きだけが対象)
- 定期実行の自動停止対策: 最後のコミットから45日たつと空コミットを1つ入れる
