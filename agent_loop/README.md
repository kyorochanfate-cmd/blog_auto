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
GEMINI_MODEL=gemini-3.8-flash

# Sheets / GA4
GOOGLE_APPLICATION_CREDENTIALS=google_creds.json   # Cloud Run では不要 (ジョブのサービスアカウントを使う)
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

## 定期実行: Google Cloud (Cloud Run ジョブ + Cloud Scheduler)

2026年12月から、GitHub Actions の定期実行は止めて Google Cloud で動かしている (GitHub の定期実行は数時間遅れたり、作られなかったりしたため)。

- Cloud Scheduler が毎朝 07:00 JST に Cloud Run ジョブ `agent-loop` を起動し、`--scheduled` を実行する (月曜は週1回の分析 → URLの復旧 `--restore-urls` → 記事作成 `--all` の順)
  - 月曜は先に `--weekly-review`、そのあと毎日 `--all`
- 鍵 (Gemini・はてな・楽天) は Secret Manager。Google のサービス (Sheets / GA4 / Search Console) には、ジョブのサービスアカウント `agent-loop-sa` として接続する (鍵ファイル不要。`gauth.py`)
- `--max-retries=0`: 失敗しても再実行しない (同じ日に2本投稿しないため)
- 無料枠に収まる見込み (1日数分しか動かない)

設定 (Cloud Shell で一度だけ。何度実行しても大丈夫):

```
git clone https://github.com/kyorochanfate-cmd/blog_auto && cd blog_auto
SPREADSHEET_ID=... GA4_PROPERTY_ID=... HATENA_USER_ID=... HATENA_BLOG_ID=... GSC_SITE_URL=... \
  bash deploy/setup_cloud_run.sh
```

プログラムを直した後は、Cloud Shell で `git pull` してから同じコマンドをもう一度実行すると反映される。

ジョブは毎回 `agent_loop/bootstrap.py` が GitHub の master の最新コードを取ってきて実行する。コードの変更はマージするだけで次の実行から反映され、`setup_cloud_run.sh` をやり直す必要はない (取れない時はイメージ内のコードで動く。`requirements.txt` が変わった時はその場で入れ直す)。2回目以降の `setup_cloud_run.sh` は値を付けなくても今のジョブの設定を引き継ぐ。

1回だけ動かす: `bash deploy/run_once.sh all` (モードは all / weekly-review / gsc-token / gsc-verify / cleanup-drafts など)。

`.github/workflows/agent-loop.yml` は手動で動かす予備としてだけ残している。

## 2026年12月〜: 商品紹介記事への切り替え

毎日 07:00 JST の `--all` は、ニュース解説記事ではなく **楽天の人気商品の紹介記事** を書いて公開する。

1. `product_writer.THEMES` から、季節に合い直近30本で使っていないテーマを Python 側でランダムに選ぶ
2. 楽天でレビュー20件以上・評価4.0以上の本体商品を探し、テーマの商品そのものだけを Gemini で選別 (最大3件、2件未満なら次のテーマ)
3. 商品データ (商品名・価格・説明文・レビュー) だけを材料に Gemini が紹介文を書く。比較表と価格・レビュー件数はデータから Python が作る
4. 本文の「数字+単位」が商品データに無ければ1回書き直し、それでも残れば投稿しない
5. 各商品の紹介文の直後に、その商品そのもののカード (楽天アフィリエイトリンク + Amazon検索リンク) を置く
6. 3日以上前に作られて残っていた投稿待ち記事は公開しない

- 商品の選別は2段階: 商品名で選び (`_filter_on_theme`)、説明文も見て確かめ直す (`_verify_on_theme`)。両方で「テーマの商品そのもの」とされたものだけ載せる
- モデル: すべて GEMINI_MODEL (gemini-3.8-flash、無料枠)。GEMINI_WRITER_MODEL を設定した時だけ本文をそのモデルで書く
- リンク: 楽天のみ。Amazon アソシエイトは売上不足で停止中のため、AMAZON_AFFILIATE_TAG が空の時は Amazon ボタンを出さない。再登録したら `AMAZON_AFFILIATE_TAG=xxx-22` を付けて setup をもう一度実行すれば戻る
- 公開/下書き: 既定は公開。下書き止めにするなら setup を `HATENA_DRAFT=1` を付けて実行し直す
- 過去の下書きの削除: `bash deploy/run_once.sh cleanup-drafts` で対象一覧だけ表示。`CONFIRM=1` を付けると実際に削除 (③で status=posted のもの = このシステムが送った下書きだけが対象)
- 薄い記事を下書きに戻す (削除はしない、**2026-12-19 から自動では行わない**。検索から読まれていた記事まで外してしまったため): `agent_loop/tidy.py`。公開中の全記事を「⑩記事の整理」に書き出し、商品比較記事とたこちゃんが手で投稿した記事は残し、テスト記事・ニュース解説記事・商品比較に切り替える前 (2026-12-06 より前) の以前のツールの記事を下書きに戻す。シートの「判断」を「残す」に直すと次から対象外。下書きに戻した記事は ③ の status が `unpublished` になり、週報・リンク点検・下書き削除の対象から外れる。はてなの仕様書に「公開→下書き」の記載がないため、1記事ごとに読み直して確かめ、失敗したらそこで止まる。手動: `tidy-list` / `CONFIRM=1 … tidy-run`
- 検索語の切り口 (ロングテール): テーマを選んだ後、Google の検索候補 (`テーマ `・`テーマ おすすめ `) から条件付きの語を集め、さらにその語の検索候補も掘って (「加湿器 おすすめ 寝室」→「加湿器 おすすめ 寝室 静か」)、条件が2つ以上重なった具体的な語を優先して Gemini に1つ選ばせ、その語で楽天を検索し、その読者向けに書く。商品が2つ未満ならテーマ全体で書く。数字入りの語は使わない (商品データで裏付けられないため)。③の記事IDは `…-p:テーマ#検索語` (同じ検索語は使い回さない)


## 2026-12-19〜: 1記事1製品の解説記事 (`focus_writer.py`)

毎日の `--all` は、商品比較 (`--write-products`、手動でのみ実行) ではなく **1つの製品の解説記事** を書く。
このブログで検索から読まれていたのは「具体的な製品名 + 読者の疑問」の記事 (彩速ナビ MDV-L613、reMarkable Paper Pure など) で、「〇〇おすすめ3選」はほぼ検索に出なかったため。

1. 家電Watch・AV Watch・ケータイWatch・PC Watch・ITmedia の見出し (直近3日) から、個人が買える具体的な製品の発表を Gemini が選ぶ (書いた製品は選ばない)
2. そのニュース記事の本文を材料にする。数字は材料にあるものだけ (「生活での意味」の欄の目安計算を除く)
3. 形 (Google の「良いレビューの書き方」に沿う): 書き出し → 買いな人 / やめておきたい人 → 楽天ボタン → 製品の概要 → スペックをざっくり言うと (スペック → つまり… の表) → 前モデル・競合との違い (材料にある時だけ) → 電気代の目安 (消費電力が分かる時、31円/kWh で Python が計算) → 読者が気になるところの小見出し → 買う前に確かめておきたいこと → たこちゃんの本音 → 出典 → 関連記事。文体は話し言葉まじりで本音とツッコミを入れ、AIっぽい定型句 (徹底解説・〜と言えるでしょう・非常に など) を使ったら書き直させる。「よくある質問」は検索候補に無関係な語が混ざって意味不明になったのでやめた
4. 楽天で同じ製品が見つかれば商品カード、無ければ楽天の検索リンク
5. 確認: タイトルに製品名 (型番) が入っているか、材料に無い数字、材料との20文字以上の一致 (3か所以上で書き直し)。通らなければ1回書き直し、それでもだめならその製品は書かない。書ける製品が無い日は記事を出さない
- 体験したふりはしない。冒頭に「発表内容と仕様をもとに整理した、実機は試していない」と書く
- ③の記事IDは `…-f:カテゴリー#製品名`。はてなのカテゴリーは「製品解説」と、そのカテゴリー

### 2026-12-23 の改善
- **1日2本まで**: 製品名で検索される入り口を増やすため。2本目は1本目と別のカテゴリーにし、題材選びでも「最近続いているカテゴリー」を Gemini に伝えて、オーディオばかりにならないようにする
- **書き出しを本文の先頭に**: はてなは本文の頭から検索結果・SNS用の説明文を作るので、広告表示の1行が説明文の頭に出ていた。書き出し (製品名入り) を先に置き、広告表示はその直後・最初の商品リンクより前に置く
- **メーカー / 発売 / 価格の1行**: 「製品名 発売日」「製品名 価格」で探す人向け。日付・金額が材料と合わない項目は載せない
- **発売後の更新** (`release_update.py`、週1回): 発表直後で楽天に無かった製品が売られ始めたら、検索ボタンを商品カード (写真・価格つき) に差し替え、追記を1行入れる
- **Google 登録の確認** (`index_status.py`、週1回): URL 検査 API で記事が Google に登録されているかを調べ、件数と未登録の理由を⑥週報に書く。サイトマップも Search Console に送る

## URLの復旧 (`--restore-urls`、毎朝)

12/18 に下書きから公開に戻した記事は、はてな側でURLが変わり、Google に載っていた元のURLが 404 になった。
⑩記事の整理の結果に「URL変更: 新URL」とある記事を、はてなのカスタムURL (AtomPub の `hatenablog:custom-url`) で元のURLに戻す。
戻せたら結果に「URL復旧済み」と書く (2回目以降は対象外)。1本目で戻らなければ、そこで止める。

## 週1回の分析と改善 (`--weekly-review`、毎週月曜 06:30 JST)

記事ごとに直近28日の数値 (Search Console: 検索表示・クリック・順位 / GA4: PV・滞在時間・楽天/Amazonリンクのクリック) を集め、詰まっている段階を判定する。

| 段階 | 判定 | 自動でやること |
|---|---|---|
| ①検索で上位に出ていない | 検索表示30未満 or 平均20位より下 | テーマの選ばれやすさに反映 |
| ②タイトルが弱い | 20位以内なのに CTR 1.5%未満 | 表示100以上なら、検索語を踏まえてタイトルを書き直す (週2本まで、4週間後に CTR が下がっていれば元に戻す) |
| ③すぐ帰られる | PV20以上で平均滞在20秒未満 | 週報に記録 |
| ④リンクが押されない | PV30以上でリンククリック率2%未満 | テーマの選ばれやすさに反映 |

- 公開から21日未満の記事は判定しない。判定できる記事15本・PV300に届くまでテーマ調整はしない
- テーマの重みは 0.3〜3.0 倍。3回に1回は重みを無視して選び、新しいテーマも試し続ける
- 結果は ⑥週報・⑦テーマ評価・⑨改善ログ に残る。売上は ⑧売上 に月1回手入力 (自動取得できないため)
- 商品リンクの点検 (`link_check.py`): 公開済み記事の楽天リンクがまだ買えるかを確かめ、販売終了なら同じ商品名の楽天検索リンクに直す (別の商品には差し替えない。本文とずれるため)。調べた商品の半分以上が販売終了と出た週は、楽天側の異常とみなして書き換えない
- 楽天リンクのクリックが28日で30回を超えたら、週報に「Amazon アソシエイトを再登録する時期です」と出す

### Search Console の接続 (一度だけ)

サービスアカウントを画面からユーザー追加すると弾かれるので、サービスアカウント自身が所有権を確認する。

1. Cloud Shell: `bash deploy/run_once.sh gsc-token` → 出てきた `<meta>` タグを、はてなブログの 設定 → 詳細設定 → 「headに要素を追加」に貼る
2. Cloud Shell: `bash deploy/run_once.sh gsc-verify`
