ObjC.import('Foundation');
function readFile(p){return $.NSString.stringWithContentsOfFileEncodingError(p,$.NSUTF8StringEncoding,null).js;}
eval(readFile('ads/scripts/competitor_auto_negative.js'));
// 2026-12-01〜07 の D の検索語句（未処理分）＋代表的な除外・登録キーワードで判定を確認する
var terms = ['ライバー 事務 所 代理 店 募集','ライバー 代理 店 儲かる','115 事務 所','115studio','boom ライバー 事務 所','genectbox ライバー','kirinz ライバー 事務 所','mirrativ 事務 所','ojkp','qooo 事務 所','rouge ライバー 事務 所','si 株式 会社 ライバー','キリン ズ ライバー','サイバー プレイ','ストフォ','タイム チケット プロダクション 評判','タイム チケット ライバー 事務 所','ティック トッ カー 事務 所','ティック トック ライブ 事務 所','ネオブラ 事務 所','ピカプロ ライバー','ファニー バニー 事務 所','ポコ チャライ バー 事務 所','ミラミラ 事務 所','ライバー エージェント と は','ライバー ジャパン 事務 所','ライバー 事務 所 2face','ライバー 事務 所 dag','ライバー 事務 所 noigrit','ライバー 事務 所 きりん','ライバー 事務 所 タイム チケット','ライバー 事務 所 ティック トック','ライバー 事務 所 リ スタート','ライバー 事務 所 福岡','ライブ な う v','リアネクト','株式 会社 activation ライバー','株式 会社 tolance ライバー','配信 ライバー 事務 所','ガオー プラス マネージャー','concha スカウト','tiktok ライブ マネージャー','ライバー スカウト 基準','ライバー 事務 所 設立 する に は','ライバー マネージャー 副業','ライバー マネージャー アルバイト','ライバー 代理 店 メリット','ポコチャ ライバー 事務 所'];
var past = ['[115 スタジオ]','[kirinz ライバー 事務 所]','[ibg メディア 株式 会社 ライバー]','[joker\'s 株式 会社 ライバー]','utip','ライブウィズ','"ライブ ウィズ"','開業','代理店','起業','作り方','男性','一覧','怪しい','321','アルファ','ベガ','red','nic','"n グループ"','yui','[17 ライブ 代理 店]','[2nice official]','エンターファンズ','"エンター ファンズ"'];
var positives = ['ライバー スカウト','ポコチャ スカウト','ライブ配信 代理店','ライブ配信 マネージャー','ライバー事務所 立ち上げ','ライバー事務所 設立','ポコチャ 代理店','ライバー 代理店','tiktok 代理店','ライバー プロデューサー','ライバー マネジメント','ライバー事務所 代理店','ライバー事務所 経営','ライバー事務所 設立 費用','ライバー マネージャー','ライバー事務所 マネージャー','ライブ配信 事務所 立ち上げ','ライバー スカウト 副業','ライバー事務所 フランチャイズ','ライバー事務所 立ち上げ ポコチャ','ライバー事務所 開業','ポコチャ マネージャー','配信者 マネージャー','ポコチャ ライバー 紹介','ライバー マネージャー 副業','ライバー 代理店 募集','17live 代理店','イチナナ 代理店','tiktok ライブ 代理店','ライバー マネージャー 募集','ライバー事務所 独立','ライバー事務所 加盟','ライバー 紹介 報酬','ポコチャ 事務所 開業','配信者 事務所 立ち上げ'];
var conv = ['ライバー スカウト','ライバー 事務 所 マネージャー'];
var res = decide({pastNegatives:past, newTerms:terms.map(function(t){return {term:t};}), positives:positives, convertedTerms:conv, existing:{'utip':true}}, CONFIG.ALLOW);
var out = ['ADD '+res.add.length]; res.add.forEach(function(c){out.push('  "'+c.phrase+'"  <- '+c.source+': '+c.examples.join(' / '));});
out.push('SKIP '+res.skipped.length); res.skipped.forEach(function(s){out.push('  "'+s.phrase+'" '+s.reason);});
var g = buildGeneric(CONFIG.ALLOW); out.push('NO-BRAND terms:'); terms.forEach(function(t){ if(!extractBrands(t,g).length) out.push('  '+t);});
out.join('\n');
// 実行：osascript -l JavaScript ads/scripts/test_competitor_auto_negative.js （リポジトリ直下で）
