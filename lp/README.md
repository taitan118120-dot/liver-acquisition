# LP 運用メモ

公開URL: https://taitan-pro-lp.netlify.app/ （main に push すると Netlify が自動デプロイ）

## 画像・CSS・JS のキャッシュルール（重要）

netlify.toml で `/shared/*` と `/beginner/*.css|*.js` に `max-age=604800`（7日）を
付けている。表示速度のためキャッシュ自体は維持し、**更新は参照URL側で反映させる**。

**ファイルを差し替え・更新したら、必ずどちらかを行うこと:**

1. **ファイル名を変える**（推奨・画像向け）
   例: `hero-liver.jpg` → `hero-liver-photo.jpg`（2026-07-21 に実施した実例。旧ファイルは
   現在 `illust-sofa-phone.jpg`）。参照側（HTML の `src` / `og:image` /
   CSS の `url()`）も全て新ファイル名に更新する。
2. **参照側の `?v=` を更新する**（CSS/JS や、名前を変えたくない場合）
   例: `style.css?v=20260720` → `style.css?v=20260801`。日付ベースで付ける。

これを忘れると、再訪ユーザーには最長7日間古いファイルが表示され続ける
（2026-07-20 に beginner の hero 画像で実際に発生）。

### 参照箇所の一覧（?v= 付与済み: 2026-07-20 時点）

- `beginner/index.html` — `../shared/img/*.jpg`（本文16箇所 + og:image）、
  `../shared/logo.jpg` ×2、`../shared/taitan.jpg` ×1。
  CSS/JS は自前（`style.css?v=` / `script.js?v=`）。
- `agency/liver/sidejob` の各 `index.html` — `../shared/style.css?v=`、
  `../shared/script.js?v=`、`../shared/logo.jpg`。
- `shared/style.css` 内 — `url("taitan.jpg?v=...")`。

### 注意

- `shared/style.css` の中身を変えたら、それを参照する agency/liver/sidejob の
  `<link>` の `?v=` を3ファイルとも更新する（beginner は対象外）。
- `shared/liver_starter_guide.pdf`（LINE特典PDF）も同じ7日キャッシュ対象。
  差し替え時はファイル名を変えるのが安全。
- 新しい画像参照を追加するときも最初から `?v=YYYYMMDD` を付けておく。

## デプロイが動いているかの確認（重要）

main に push すると Netlify が `lp/` を自動デプロイする——**が、netlify.toml の `ignore`
コマンドが効きすぎて無言でスキップされることがある**。2026-08-24〜09-11 のビルド40件は
全部 `Canceled build due to no content change` でキャンセルされていて、`lp/` を実際に
変更したコミットまで公開されなかった（原因：`$CACHED_COMMIT_REF` が空だと
`git diff --quiet $COMMIT_REF -- .` に退化し、常に「差分なし」になる。2026-09-11 に
ref のガードを追加して修正）。

2026-12-23 にも再発：ビルドキャッシュが消えていると Netlify は `$CACHED_COMMIT_REF` に
`$COMMIT_REF` と同じ値を入れるため、同じ版どうしの比較で「差分なし」になる。10/26 以来
正常ビルドが無くキャッシュが切れていて、`lp/` を変えたコミットがスキップされた。
「2つが同じ値ならビルドする」ガードを追加して修正。

**LP を変更したら、公開URLで実物を見るまで完了にしない**。詰まっていないかの確認:

```sh
TOKEN=$(cat ~/.netlify_token)
SITE=3661f380-0fae-4e63-b1f8-1089c470b1d0   # taitan-pro-lp
curl -s -H "Authorization: Bearer $TOKEN" \
  "https://api.netlify.com/api/v1/sites/$SITE/deploys?per_page=5" \
  | python3 -c "import json,sys;[print(d['state'],(d.get('commit_ref') or '')[:8],d['created_at'],(d.get('error_message') or '')[:60]) for d in json.load(sys.stdin)]"
```

スキップされていたら、キャッシュを消して強制ビルド:

```sh
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"clear_cache": true}' "https://api.netlify.com/api/v1/sites/$SITE/builds"
```

## 旧 -targets サイト（2026-10-14 削除）

以前は同じ `lp/` を手動zipで `taitan-pro-lp-targets.netlify.app` にも配っていたが、
遷移元が未掲載の求人原稿（Indeed・Wantedly・engage）だけで誰も来ていなかったため、
求人原稿・`job_generator.py`・`scripts/lp_targets_deploy.sh` と一緒に **Netlify のサイトごと削除した**。
Google広告・公式LINE・Note・SNS はすべて `taitan-pro-lp.netlify.app` を指す。**公開先はメイン1つだけ**。

2つのサイトを突合していた `lp_drift_guard.py`（LPドリフト番犬）も撤去した。

### 番犬（LP表示番犬）

`lp_asset_guard.py`（`.github/workflows/lp_asset_guard.yml` で毎日 JST 9:35）が、
`/` と各ページについて**リダイレクト追従後の最終URL基準で**同一オリジンの CSS/JS/画像 が
全部 200（かつ正しい Content-Type）かを見る。旧LPドリフト番犬の素材チェック（2026-10-08 追加）を
メイン1サイト向けに切り出したもの。
`netlify.toml` で status=200 の書き換えを入れると、URLが元のまま別ディレクトリのHTMLが返り、
相対パスの素材が404になる（2026-07-20〜10-08 にトップがCSSなしで表示されていた原因）。
壊れると Issue「LP表示素材の404検知（LP表示番犬）」で鳴き、素材が200に戻ると自動クローズする。

```sh
python3 lp_asset_guard.py
```

## shared/img 素材一覧（写真 / イラストの区別）

**命名ルール：`illust-` プレフィックス付き = イラスト。プレフィックスなし = 実写（写真風）。**

LP のビジュアル方針は「イラストでなく実写人物写真」なので、**LP・広告に新しく使うのは
プレフィックスなしの方だけ**。`illust-*` は 2026-07-21 の写真化より前の旧素材で、
現在どの LP からも参照していない（残してあるだけ）。

| 実写（LP で使用中） | イラスト（未参照・使わない） |
| --- | --- |
| `hero-liver-photo.jpg` / `mechanism.jpg` / `setup.jpg` / `safety.jpg` / `meeting.jpg` | `illust-phone-lookback.jpg`（後ろ姿で振り返る女性・**横顔あり**・スマホ） |
| `worry-start.jpg` / `worry-skill.jpg` / `worry-time.jpg` | `illust-desk-noperson.jpg`（机とタブレットのみ・**人物なし**） |
| `step-stream.jpg` / `step-talk.jpg` / `step-reward.jpg` | `illust-women-group.jpg`（女性4人・スマホ） |
| `agency-hero.jpg` / `agency-mechanism.jpg` / `agency-setup.jpg` | `illust-phone-hearts.jpg`（巨大スマホとハート） |
| `liver-muu.jpg` / `liver-hayato.jpg` / `liver-housewife.jpg` | `illust-notebook-writing.jpg`（ノートに書く女性） |
| | `illust-sofa-phone.jpg`（旧 hero・ソファでスマホ） |
| | `illust-kitchen-phone.jpg`（キッチンでスマホ） |
| | `illust-student-phone.jpg`（床座りの学生・スマホ） |

2026-09-11 に改名（旧名 → 新名）：`no-face.jpg` → `illust-phone-lookback.jpg` /
`desk.jpg` → `illust-desk-noperson.jpg` / `age.jpg` → `illust-women-group.jpg` /
`fans.jpg` → `illust-phone-hearts.jpg` / `prepare.jpg` → `illust-notebook-writing.jpg` /
`hero-liver.jpg` → `illust-sofa-phone.jpg` / `case-housewife.jpg` → `illust-kitchen-phone.jpg` /
`case-student.jpg` → `illust-student-phone.jpg`。
旧 `no-face.jpg` は「顔なし」という名前なのに人物の横顔が大きく写っていて、
Google 広告の「人物なしカット」素材探しで実際に誤選定した（`ads/google_ads_設計書.md` §0-42 ⑤）。
新しい素材を置くときも、イラストなら `illust-` を付けること。

## 洗い出しコマンド

?v= なしの画像参照が残っていないか確認:

```sh
grep -rn '\.jpg"' lp --include="*.html" | grep -v "?v="
grep -rn 'url(' lp --include="*.css" | grep -v 'data:\|fonts.googleapis\|?v='
```
