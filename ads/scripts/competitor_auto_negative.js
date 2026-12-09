/**
 * 他社事務所名の自動除外（TAITAN PRO / Google広告スクリプト）
 *
 * 置き場所：Google広告 → ツール → 一括操作 → スクリプト に貼り付け、毎日1回で実行。
 * 正本：このファイル（ads/scripts/competitor_auto_negative.js）。手順は ads/scripts/README.md。
 *
 * やること（毎回）
 *  1. これまでの除外キーワード（対象キャンペーン・その広告グループ・アカウント内の共有除外リスト）を読み、
 *     「他社名らしい部分」（ローマ字・数字・カタカナを含み、一般語を除いた連続部分）を取り出す。
 *  2. 直近 LOOKBACK_DAYS 日の検索語句のうち、まだ追加も除外もしていないものから同じく他社名部分を取り出す。
 *  3. 取り出した社名を「語レベル」のフレーズ一致除外 "社名" としてキャンペーン単位に追加する。
 *     → 過去に [kirinz ライバー 事務 所] を完全一致で除外していても、"kirinz" を入れることで
 *       「kirinz 評判」「kirinz 事務所」など表記違いもまとめて止まる。
 *
 * 安全装置（1つでも当たれば追加しない）
 *  - 対象キャンペーンの登録キーワード（停止中も含む）を1つでも止めてしまう語
 *  - 過去 CONV_GUARD_DAYS 日にコンバージョンが出た検索語句を1つでも止めてしまう語
 *  - 一般語（GENERIC_WORDS）・ALLOW に入っている語だけでできている語、短すぎる語（3文字未満）
 *  - 漢字・ひらがなだけの語（地名や「怪しい」「開業」などの一般語を誤って止めないため）
 *  - 1回の追加が MAX_ADD_PER_RUN を超えたら、何も追加せずに止まる（暴走防止）
 */

var CONFIG = {
  // 自動除外をかけるキャンペーン（完全一致の名前）。A（ライバー募集）は地名・事務所探しが正しい客なので入れない。
  CAMPAIGNS: ['TAITANPRO_代理店パートナー'],
  // true のあいだは「追加する予定の語」をログに出すだけで、何も変更しない。
  DRY_RUN: false,
  LOOKBACK_DAYS: 30,
  CONV_GUARD_DAYS: 365,
  MAX_ADD_PER_RUN: 400,
  // アカウント内の共有除外リスト（TAITANPRO_共通除外 など）からも社名を学習する。
  LEARN_FROM_SHARED_LISTS: true,
  // 絶対に除外しない語（社名判定から外したい語を足す）。
  ALLOW: ['taitan', 'タイタン', 'taitanpro', 'エンターファンズ', 'エンター', 'ファンズ', 'enterfunds'],
  // 追加があった日に結果を送るメールアドレス（空なら送らない。実行履歴のログでは常に見られる）。
  EMAIL: ''
};

// 社名ではない一般語。検索語句は Google が分かち書きした形（例：「事務 所」「代理 店」）で来るので、分かれた形も入れる。
var GENERIC_WORDS = (
  // 業界の一般語
  'ライバー ライバ ライブ 配信 配信者 ライブ配信 事務 所 事務所 代理 店 代理店 一次 二次 一次代理店 二次代理店 ' +
  'スカウト スカウトマン マネージャー マネジャー マネジメント プロデューサー プロデュース エージェント エージェンシー ' +
  'プロダクション プロ グループ パートナー パートナーズ スタッフ オーナー キャスト タレント アイドル ストリーマー ' +
  'agent agency production management manager liver live streamer partner group official inc co ltd llc corp ' +
  // 会社の種類
  '会社 株式 株式会社 合同 合同会社 有限 有限会社 法人 個人 ' +
  // 自社が扱う配信アプリ（Pococha・TikTok LIVE）と汎用SNS。社名ではない。
  // 扱っていないアプリ（17LIVE・ミラティブ・SHOWROOM・IRIAM・BIGO 等）はここに入れない＝社名と同じく除外対象にする（2026-12-09）
  'ポコチャ ぽこちゃ ポコ チャ チャライ バー pococha tiktok tik tok ティック トック ティックトック トッ カー トッカー ' +
  'ティックトッカー tiktoker ティクトク 17 youtube ユーチューブ instagram インスタ sns line ライン ' +
  'vtuber ブイチューバー バーチャル ライブコマース ' +
  // 意図・条件を表すカタカナ／英字（社名判定で誤爆しやすいもの）
  'ビジネス サポート ノウハウ コツ メリット デメリット リスク ノルマ ボーナス ダイヤ ランク ランキング リスト ' +
  'アルバイト バイト パート リモート オンライン スマホ アプリ ブログ サイト イベント オーディション セミナー ' +
  'スクール ツール システム テンプレ テンプレート ガイド マニュアル レベル フォロワー リスナー ファン ギフト ' +
  'ポイント キャンペーン フランチャイズ コンサル コンサルタント サービス プラン ニュース ' +
  'おすすめ オススメ レビュー トラブル ワーク ネット ウェブ web pc ok ng faq pdf ' +
  'ジャパン japan メディア media エンタメ エンターテイメント エンターテインメント entertainment ' +
  // 2026-12-08 試運転で社名と誤判定された一般語
  'エイジェンシー マネージメント クリエイト クリエイター チューバー ブイ オフィス office プロジェクト project ' +
  'ショップ shop ストア store スタジオ studio バリュー value ファイブ five ワン one スター star キング king ' +
  'プライム prime ライズ rise ネオン neon ノバ nova ズー zoo デュオ duo with ウィズ 1st 123 口コミ ' +
  'ライバーズ livers tiktoklive ティックトックライブ wifi top トップ'
).split(/\s+/);

/* ---------------- 判定ロジック（Google広告に依存しない部分） ---------------- */

var BRAND_CHARS = /[a-z0-9ァ-ヺー]/; // ローマ字・数字・カタカナ

function normalize(s) {
  return String(s || '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\[\]"+]/g, ' ')
    .replace(/[　\s]+/g, ' ')
    .trim();
}

function tokens(s) {
  var n = normalize(s);
  return n ? n.split(' ') : [];
}

function buildGeneric(extra) {
  var set = {};
  GENERIC_WORDS.concat(extra || []).forEach(function (w) {
    tokens(w).forEach(function (t) { set[t] = true; });
  });
  return set;
}

// 社名になり得る連続部分か（3文字以上・ローマ字/数字/カタカナを含む）
function looksLikeBrand(run) {
  var compact = run.replace(/ /g, '');
  if (compact.length < 3) return false;
  if (!BRAND_CHARS.test(compact)) return false;
  // カタカナ1語で3文字以下（「ウィズ」「プラス」など）は一般語と区別できないので対象外
  if (run.indexOf(' ') === -1 && /^[\u30a1-\u30fa\u30fc]+$/.test(compact) && compact.length <= 3) return false;
  // 「40代」「50代」などの年代は社名ではない
  if (/^\d+代$/.test(compact)) return false;
  return true;
}

/**
 * 語句から「一般語ではない連続部分」を取り出し、社名らしいものだけ返す。
 * 漢字・ひらがなだけの語（「評判」「怪しい」「とは」「福岡」）は区切りとして扱う。
 * 例：「ライバー 事務 所 kirinz」→ ["kirinz"]、「タイム チケット プロダクション 評判」→ ["タイム チケット"]
 */
function extractBrands(text, generic) {
  var runs = [];
  var cur = [];
  tokens(text).forEach(function (t) {
    if (generic[t] || !BRAND_CHARS.test(t)) {
      if (cur.length) runs.push(cur.join(' '));
      cur = [];
    } else {
      cur.push(t);
    }
  });
  if (cur.length) runs.push(cur.join(' '));
  return runs.filter(looksLikeBrand);
}

// 語の並び p が t の中に連続して含まれるか
function containsSeq(t, p) {
  if (!p.length) return false;
  for (var i = 0; i + p.length <= t.length; i++) {
    var ok = true;
    for (var j = 0; j < p.length; j++) {
      if (t[i + j] !== p[j]) { ok = false; break; }
    }
    if (ok) return true;
  }
  return false;
}

// フレーズ一致の除外 "phrase" が、語句 text を止めうるか
function phraseBlocks(phrase, text) {
  if (!tokens(phrase).length) return false;
  if (containsSeq(tokens(text), tokens(phrase))) return true;
  // 分かち書きの違い（「ライバー事務所」と「ライバー 事務 所」）でも当たりうるので、空白抜きでも見る（安全側）
  return normalize(text).replace(/ /g, '').indexOf(normalize(phrase).replace(/ /g, '')) !== -1;
}

/**
 * 追加候補を決める。
 * input = { pastNegatives:[text], newTerms:[{term}], positives:[text], convertedTerms:[text], existing:{phrase:true} }
 * 戻り値 = { add:[{phrase, source, examples}], skipped:[{phrase, reason}] }
 */
function decide(input, allowWords) {
  var generic = buildGeneric(allowWords);
  var cand = {};
  function addCand(phrase, source, example) {
    var key = normalize(phrase);
    if (!cand[key]) cand[key] = { phrase: key, source: source, examples: [] };
    if (cand[key].examples.length < 3 && cand[key].examples.indexOf(example) === -1) cand[key].examples.push(example);
    if (source === 'search_term') cand[key].source = 'search_term';
  }
  (input.pastNegatives || []).forEach(function (n) {
    extractBrands(n, generic).forEach(function (b) { addCand(b, 'past_negative', n); });
  });
  (input.newTerms || []).forEach(function (st) {
    extractBrands(st.term, generic).forEach(function (b) { addCand(b, 'search_term', st.term); });
  });

  var add = [];
  var skipped = [];
  Object.keys(cand).sort().forEach(function (k) {
    if (input.existing && input.existing[k]) return; // もう同じフレーズ/部分一致の除外がある
    var hitKw = (input.positives || []).filter(function (kw) { return phraseBlocks(k, kw); })[0];
    if (hitKw) { skipped.push({ phrase: k, reason: '登録キーワードを止める: ' + hitKw }); return; }
    var hitConv = (input.convertedTerms || []).filter(function (t) { return phraseBlocks(k, t); })[0];
    if (hitConv) { skipped.push({ phrase: k, reason: 'CVが出た検索語句を止める: ' + hitConv }); return; }
    add.push(cand[k]);
  });
  // 「115」があれば「115 スタジオ」は不要（短いほうが長いほうを含めて止める）
  add = add.filter(function (c) {
    return !add.some(function (o) { return o !== c && containsSeq(tokens(c.phrase), tokens(o.phrase)); });
  });
  return { add: add, skipped: skipped };
}

/* ---------------- Google広告とのやりとり ---------------- */

function main() {
  CONFIG.CAMPAIGNS.forEach(function (name) { runForCampaign(name); });
}

function runForCampaign(campaignName) {
  var q = "'" + campaignName.replace(/'/g, "\\'") + "'";
  var it = AdsApp.campaigns().withCondition('campaign.name = ' + q).get();
  if (!it.hasNext()) { Logger.log('キャンペーンが見つからない: ' + campaignName); return; }
  var campaign = it.next();

  // これまでの除外
  var pastNegatives = [];
  var existing = {};
  var negIt = campaign.negativeKeywords().get();
  while (negIt.hasNext()) {
    var nk = negIt.next();
    pastNegatives.push(nk.getText());
    if (nk.getMatchType() !== 'EXACT') existing[normalize(nk.getText())] = true;
  }
  var agIt = campaign.adGroups().get();
  while (agIt.hasNext()) {
    var ng = agIt.next().negativeKeywords().get();
    while (ng.hasNext()) pastNegatives.push(ng.next().getText());
  }
  if (CONFIG.LEARN_FROM_SHARED_LISTS) {
    var lists = AdsApp.negativeKeywordLists().get();
    while (lists.hasNext()) {
      var ln = lists.next().negativeKeywords().get();
      while (ln.hasNext()) pastNegatives.push(ln.next().getText());
    }
  }
  var attached = campaign.negativeKeywordLists().get();
  while (attached.hasNext()) {
    var an = attached.next().negativeKeywords().get();
    while (an.hasNext()) {
      var a = an.next();
      if (a.getMatchType() !== 'EXACT') existing[normalize(a.getText())] = true;
    }
  }

  // 登録キーワード（停止中も含む）
  var positives = [];
  var kwRows = AdsApp.search(
    'SELECT ad_group_criterion.keyword.text FROM keyword_view ' +
    'WHERE campaign.name = ' + q + " AND ad_group_criterion.status != 'REMOVED' " +
    // keyword_view には広告グループ単位の除外キーワードも入るので、除外を外す（入れると全部「登録キーワード」扱いになる）
    'AND ad_group_criterion.negative = FALSE');
  while (kwRows.hasNext()) positives.push(kwRows.next().adGroupCriterion.keyword.text);

  // CVが出た検索語句（全キャンペーン横断で守る）
  var convertedTerms = [];
  var convRows = AdsApp.search(
    'SELECT search_term_view.search_term, metrics.conversions FROM search_term_view ' +
    "WHERE segments.date BETWEEN '" + ymd(daysAgo(CONFIG.CONV_GUARD_DAYS)) + "' AND '" + ymd(daysAgo(0)) + "' " +
    'AND metrics.conversions > 0');
  while (convRows.hasNext()) convertedTerms.push(convRows.next().searchTermView.searchTerm);

  // 直近の検索語句（未追加・未除外のもの）
  var newTerms = [];
  var seen = {};
  var stRows = AdsApp.search(
    'SELECT search_term_view.search_term, search_term_view.status, metrics.impressions, metrics.clicks, ' +
    'metrics.cost_micros, metrics.conversions FROM search_term_view ' +
    'WHERE campaign.name = ' + q + ' ' +
    "AND segments.date BETWEEN '" + ymd(daysAgo(CONFIG.LOOKBACK_DAYS)) + "' AND '" + ymd(daysAgo(0)) + "'");
  while (stRows.hasNext()) {
    var r = stRows.next();
    var term = r.searchTermView.searchTerm;
    if (r.searchTermView.status !== 'NONE') continue;
    if (Number(r.metrics.conversions) > 0) continue;
    if (seen[term]) continue;
    seen[term] = true;
    newTerms.push({ term: term });
  }

  var result = decide({ pastNegatives: pastNegatives, newTerms: newTerms, positives: positives,
                        convertedTerms: convertedTerms, existing: existing }, CONFIG.ALLOW);

  Logger.log('[' + campaignName + '] 学習元の除外 ' + pastNegatives.length + ' 件 / 新しい検索語句 ' + newTerms.length +
             ' 件 / 登録キーワード ' + positives.length + ' 件 / CV語句 ' + convertedTerms.length + ' 件');
  Logger.log('追加予定 ' + result.add.length + ' 語 / 安全装置で見送り ' + result.skipped.length + ' 語' +
             (CONFIG.DRY_RUN ? '（試運転：変更しない）' : ''));
  result.skipped.forEach(function (s) { Logger.log('  見送り "' + s.phrase + '" … ' + s.reason); });

  if (result.add.length > CONFIG.MAX_ADD_PER_RUN) {
    Logger.log('⚠️ 追加予定が上限 ' + CONFIG.MAX_ADD_PER_RUN + ' を超えたので、今回は何も追加しない。');
    result.add.forEach(function (c) { Logger.log('  候補 "' + c.phrase + '"'); });
    return;
  }

  var lines = [];
  result.add.forEach(function (c) {
    var line = '"' + c.phrase + '"  ← ' + (c.source === 'search_term' ? '検索語句' : '過去の除外') + ': ' + c.examples.join(' / ');
    lines.push(line);
    Logger.log((CONFIG.DRY_RUN ? '  [試運転] ' : '  追加 ') + line);
    if (!CONFIG.DRY_RUN) campaign.createNegativeKeyword('"' + c.phrase + '"');
  });

  if (!CONFIG.DRY_RUN && lines.length && CONFIG.EMAIL) {
    MailApp.sendEmail(CONFIG.EMAIL, '[Google広告] 他社名を ' + lines.length + ' 語 自動除外しました（' + campaignName + '）',
                      lines.join('\n'));
  }
}

function daysAgo(n) { var d = new Date(); d.setDate(d.getDate() - n); return d; }
function ymd(d) { return Utilities.formatDate(d, AdsApp.currentAccount().getTimeZone(), 'yyyy-MM-dd'); }

// ローカル検証用（Google広告上では module が無いので何もしない）
if (typeof module !== 'undefined') {
  module.exports = { normalize: normalize, tokens: tokens, extractBrands: extractBrands, buildGeneric: buildGeneric,
                     phraseBlocks: phraseBlocks, decide: decide, CONFIG: CONFIG };
}
