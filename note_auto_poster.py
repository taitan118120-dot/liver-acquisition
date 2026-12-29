#!/usr/bin/env python3
"""
Note.com 自動投稿（API方式）
================================
生成済みのMarkdown記事をNote.comに自動投稿する。
非公式APIを使用してreCAPTCHA問題を回避。

使い方:
  python3 note_auto_poster.py --post-latest            # 最新未投稿記事を投稿
  python3 note_auto_poster.py --post 27                 # 指定番号の記事を投稿
  python3 note_auto_poster.py --post-latest --dry-run   # 投稿せず確認のみ
  python3 note_auto_poster.py --update 27 28            # 公開中の記事を in-place 更新
  python3 note_auto_poster.py --update-all              # 公開中の全記事を in-place 更新
  python3 note_auto_poster.py --update 3 --accept-fuzzy # タイトル変更済み記事も候補1件なら更新
  python3 note_auto_poster.py --link 3 nXXXXXXXX        # 番号→note key を台帳に手動登録

環境変数:
  NOTE_EMAIL          - Note.comログインメール（--post 用）
  NOTE_PASSWORD       - Note.comログインパスワード（--post 用）
  NOTE_COOKIES_JSON   - ログインcookie配列（--update 系のCI実行用。ローカルはChrome cookie自動）

必要:
  pip install requests playwright   # --update 系は playwright(chromium) が必須
"""

import os
import re
import sys
import csv
import glob
import json
import time
import argparse
import requests
from urllib.parse import unquote
from datetime import datetime

# 公開の3段（draft_save → reCAPTCHA verifications → PUT）は全スクリプト共通。
# note_publish_core は browser_cookie3 に依存しないので GitHub Actions でも import できる。
from note_publish_core import (NOTE_API_BASE, NOTE_UA, matched_ua,
                               NotePublishError, editor_browser, publish_via_editor)

# 公開キー台帳 data/published_note_keys.json の読み書き。標準ライブラリだけで動くので
# GitHub Actions からも import できる（browser_cookie3 等の重い依存を持ち込まない）。
import note_keys_registry

# ─── パス設定 ─────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARTICLES_DIR = os.path.join(BASE_DIR, "blog", "articles_note")
DATA_DIR = os.path.join(BASE_DIR, "data")
TRACKER_FILE = os.path.join(DATA_DIR, "note_keyword_tracker.json")
LOG_FILE = os.path.join(DATA_DIR, "note_auto_post_log.csv")

NOTE_CREATOR = "taitan_118"
# NOTE_API_BASE / NOTE_UA は note_publish_core が正本（上で import 済み）

# ─── ユーティリティ ───────────────────────────────────

def get_credentials():
    email = os.environ.get("NOTE_EMAIL", "")
    password = os.environ.get("NOTE_PASSWORD", "")
    if not email or not password:
        print("NOTE_EMAIL と NOTE_PASSWORD を設定してください")
        sys.exit(1)
    return email, password


def parse_article(filepath):
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()
    lines = content.split("\n")
    title = ""
    body_start = 0
    for i, line in enumerate(lines):
        if line.startswith("# "):
            title = line.lstrip("# ").strip()
            body_start = i + 1
            break
    body = "\n".join(lines[body_start:]).strip()
    return title, body


def get_hashtags_for_article(article_num):
    """記事ごとのハッシュタグを返す。
    Note露出を伸ばすため、固有タグ＋母集団の大きい汎用タグを混ぜて10個枠を埋める。
    """
    base_tags = None

    if os.path.exists(TRACKER_FILE):
        with open(TRACKER_FILE, "r", encoding="utf-8") as f:
            tracker = json.load(f)
        for item in tracker.get("used", []):
            if item.get("article_number") == article_num:
                try:
                    from note_article_generator import SEO_KEYWORDS
                    for cat_keywords in SEO_KEYWORDS.values():
                        for kw in cat_keywords:
                            if kw["slug"] == item.get("slug"):
                                base_tags = list(kw["hashtags"])
                                break
                        if base_tags:
                            break
                except ImportError:
                    pass

    if base_tags is None:
        try:
            from note_publisher import HASHTAG_MAP, DEFAULT_HASHTAGS
            basename = os.path.splitext(os.path.basename(get_article_file(article_num) or ""))[0]
            base_tags = list(HASHTAG_MAP.get(basename, DEFAULT_HASHTAGS))
        except ImportError:
            base_tags = ["ライバー", "ライブ配信", "副業", "Pococha"]

    return mix_native_tags(base_tags, seed=article_num)


# noteのスキは「公開から1時間以内」に44%が付く＝新着タグフィードを回っている
# note利用者（副業・仕事・学び系の書き手）が押している（2026-09-30 実測・直近75日66本）。
# その人たちが見ているのは下のタグで、配信の内輪タグ（配信のコツ/継続/マネジメント…）ではない。
# 以前は「10本に満たない分だけ」汎用タグで埋めていたので、HASHTAG_MAP を10本
# 書き切った記事（#171以降）にはこの枠が1本も入らなくなっていた。
#
# 2026-12-09 再測定（直近110本・JST 9〜13時台に公開した93本だけで比較＝時刻の影響を除いた値。
# 数字は公開24時間以内の外部スキ平均、カッコ内はそのタグが無い記事の平均）:
#   最近の学び 1.46(0.95) / 在宅ワーク 1.68(1.08) / お金の勉強 1.75(1.16) / キャリア 1.60(1.10) /
#   スマホ副業 1.60(1.19) / 仕事について話そう 1.33(1.17)
#   稼ぎ方 0.64(1.34) / コミュニケーション 0.40 / ポコチャ 0.29 / 話し方 0.50 / 配信のコツ 0.70
# → 最近の学び（ライバー記事は 在宅ワーク も）は母数が大きく差も大きいので毎回固定。
#   回遊枠を3→4本に広げ、残りは次点グループから記事番号seedで選ぶ。
#   記事側（HASHTAG_MAP）に 仕事について話そう が書いてあると以前はそれが枠を取り、
#   ほぼ全記事で最弱の回遊タグが入っていた。今は記事側の指定より実測の強さを優先する。
#   9月時点で強かったが今回逆転した 稼ぎ方 はプールから外して低価値側へ回した。
NATIVE_TAG_SLOTS = 4
NATIVE_TAGS_FIXED = ["最近の学び"]
NATIVE_TAGS_FIXED_LIVER = ["在宅ワーク"]            # 代理店記事には合わないので分ける
NATIVE_TAGS_TIER2 = ["お金の勉強", "キャリア"]
NATIVE_TAGS_TIER2_LIVER = ["スマホ副業"]
NATIVE_TAGS_TIER2_AGENCY = ["仕事について話そう"]
# 枠を空けるときに先に落とす固有タグ（外部スキが平均を下回ったもの。左ほど先に落とす）
LOW_VALUE_TAGS = ["毎日note", "継続", "配信のコツ", "独立", "マネジメント",
                  "稼ぎ方", "コミュニケーション", "ポコチャ",
                  "働き方", "ビジネス", "話し方", "メンタル", "初心者"]


def mix_native_tags(tags, seed=None):
    """固有タグ（検索・分類用）を先頭に残しつつ、NATIVE_TAG_SLOTS 本は必ず
    note利用者が回遊しているタグにする（固定枠＋次点グループからseedで選択）。
    seed（記事番号）で選択を固定し、poster と ensure_tags が同じ記事に
    別のタグを付けないようにする。"""
    import random as _random
    tags = [t for i, t in enumerate(tags) if t and t not in tags[:i]]
    agency = any("代理店" in t for t in tags)
    native = list(NATIVE_TAGS_FIXED) + ([] if agency else list(NATIVE_TAGS_FIXED_LIVER))
    tier2 = list(NATIVE_TAGS_TIER2) + (NATIVE_TAGS_TIER2_AGENCY if agency else NATIVE_TAGS_TIER2_LIVER)
    _random.Random(seed).shuffle(tier2)
    native += tier2[:NATIVE_TAG_SLOTS - len(native)]
    topical = [t for t in tags if t not in native]

    room = 10 - len(native)
    for low in LOW_VALUE_TAGS:
        if len(topical) <= room:
            break
        if low in topical:
            topical.remove(low)
    return topical[:room] + native


def get_article_file(article_num):
    pattern = os.path.join(ARTICLES_DIR, f"{article_num:02d}_*.md")
    files = glob.glob(pattern)
    return files[0] if files else None


def get_latest_unpublished():
    """未投稿の最新記事番号を返す。全て投稿済みならNone。"""
    published = get_published_article_nums()

    # trackerファイルがあればそこから未投稿を探す
    if os.path.exists(TRACKER_FILE):
        try:
            with open(TRACKER_FILE, "r", encoding="utf-8") as f:
                tracker = json.load(f)
            for item in reversed(tracker.get("used", [])):
                num = item.get("article_number")
                if num and not item.get("published", False) and num not in published:
                    return num
        except (json.JSONDecodeError, KeyError):
            pass

    # trackerがない/見つからない場合、ファイルから探す
    pattern = os.path.join(ARTICLES_DIR, "*.md")
    files = sorted(glob.glob(pattern))
    # 未投稿の記事を新しい順に探す
    for filepath in reversed(files):
        match = re.match(r"(\d+)_", os.path.basename(filepath))
        if match:
            num = int(match.group(1))
            if num not in published:
                return num
    return None


def get_unpublished_queue():
    """未投稿の記事番号を投稿優先順（get_latest_unpublishedと同じ走査順）で全部返す。"""
    published = get_published_article_nums()
    queue = []

    if os.path.exists(TRACKER_FILE):
        try:
            with open(TRACKER_FILE, "r", encoding="utf-8") as f:
                tracker = json.load(f)
            for item in reversed(tracker.get("used", [])):
                num = item.get("article_number")
                if num and not item.get("published", False) and num not in published:
                    queue.append(num)
        except (json.JSONDecodeError, KeyError):
            pass

    pattern = os.path.join(ARTICLES_DIR, "*.md")
    for filepath in reversed(sorted(glob.glob(pattern))):
        match = re.match(r"(\d+)_", os.path.basename(filepath))
        if match:
            num = int(match.group(1))
            if num not in published and num not in queue:
                queue.append(num)
    return queue


# 記事末のフォロー依頼。2026-10-02時点でフォロワー30人・173本で、本文のどこにも
# フォローを頼む一文が無かった。外部スキの主はnote利用者（新着タグ経由）なので、
# 読み終えたその人にフォローを頼む。LINE導線が主なのでLINE CTAの後ろ＝最末尾に置く。
FOLLOW_ASK_MARK = "noteのフォロー"
FOLLOW_ASK = (
    "---\n\n"
    "📝 この記事が役に立ったら、**noteのフォロー**をお願いします。"
    "ライブ配信で伸びるためのコツと、事務所運営の現場の話を続けて書いていきます。"
    "フォローしておくと、新しい記事がタイムラインに届きます。"
)


def add_follow_ask(body):
    if FOLLOW_ASK_MARK in body:
        return body
    return body.rstrip() + "\n\n" + FOLLOW_ASK


def format_body_for_note(body):
    try:
        sys.path.insert(0, BASE_DIR)
        from note_publisher import convert_table_to_list, format_for_note
        body = convert_table_to_list(body)
        body = format_for_note(body)
    except ImportError:
        pass
    return add_follow_ask(body.strip())


def log_result(article_num, title, url, success, error_msg=""):
    os.makedirs(DATA_DIR, exist_ok=True)
    file_exists = os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["article_num", "title", "url", "success", "error", "posted_at"])
        # エラー文は1行に潰す。複数行のまま書くと、.gitattributes の merge=union
        # （auto_retry の2回目と1回目の追記を両方残す）が行単位で合成するため、
        # 引用符の閉じ側だけが重複してCSVが壊れる（2026-11-26 #284で発生）。
        error_one_line = " / ".join(
            ln.strip() for ln in str(error_msg or "").splitlines() if ln.strip()
        )
        writer.writerow([article_num, title[:50], url or "", success, error_one_line, datetime.now().isoformat()])


def mark_as_published(article_num):
    if not os.path.exists(TRACKER_FILE):
        return
    with open(TRACKER_FILE, "r", encoding="utf-8") as f:
        tracker = json.load(f)
    for item in tracker.get("used", []):
        if item.get("article_number") == article_num:
            item["published"] = True
            item["published_at"] = datetime.now().isoformat()
    with open(TRACKER_FILE, "w", encoding="utf-8") as f:
        json.dump(tracker, f, ensure_ascii=False, indent=2)


# 箇条書きの行頭記号。`format_body_for_note` が Markdown テーブルを
# 「・ラベル: 値 ／ ラベル: 値」の行に変換して渡してくるので「・」も拾う。
# `*` は後ろの空白必須（「*この記事は…」のような注釈と区別するため。
# note_geo_structure.BULLET_RE と同じ判定にしてある）。
BULLET_LINE_RE = re.compile(r"^(?:・|[-*＊][ 　\t])")
QUOTE_LINE_RE = re.compile(r"^(?:&gt;|＞|>)[ 　\t]?")


def markdown_to_html(body_text):
    """MarkdownをNote.com用HTMLに変換

    箇条書きは `<p>・…</p>` ではなく本物の `<ul><li>` にする。
    2026-09-04 の実測では、全期間PV上位30本のうち29本が本文の `<ul>` を1個も持たず
    （唯一の `<ul>` は「あわせて読みたい」の内部リンク）、箇条書きも比較表も全部 `<p>` で
    書かれていた。読者には箇条書きに見えるが、検索エンジンとAIには段落の壁にしか見えない。
    公開済み記事は note_geo_structure.py で直したが、**投稿元がここで `<p>・` を作り続けて
    いた**ので、新記事は毎回この欠陥を持って公開されていた。
    `<ul><li>` と `<blockquote>` は note の保存を生き残る（`<table>` は捨てられるので作らない）。
    """
    lines = body_text.split("\n")
    html = ""
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if BULLET_LINE_RE.match(stripped) and not stripped.startswith("---"):
            items = []
            while i < len(lines):
                s = lines[i].strip()
                if not BULLET_LINE_RE.match(s) or s.startswith("---"):
                    break
                items.append(convert_inline_markdown(BULLET_LINE_RE.sub("", s).strip()))
                i += 1
            html += "<ul>" + "".join(f"<li>{t}</li>" for t in items) + "</ul>"
            continue
        if QUOTE_LINE_RE.match(stripped):
            items = []
            while i < len(lines) and QUOTE_LINE_RE.match(lines[i].strip()):
                items.append(convert_inline_markdown(
                    QUOTE_LINE_RE.sub("", lines[i].strip()).strip()))
                i += 1
            html += "<blockquote>" + "<br>".join(items) + "</blockquote>"
            continue

        i += 1
        if not stripped:
            html += "<br>"
        elif stripped.startswith("## "):
            html += f"<h2>{convert_heading_markdown(stripped[3:].strip())}</h2>"
        elif stripped.startswith("### "):
            html += f"<h3>{convert_heading_markdown(stripped[4:].strip())}</h3>"
        elif stripped.startswith("■ "):
            # format_for_note が `### 見出し` を `■ 見出し` に落としてから渡してくる。
            # 素の <p> のままだと見出しとして読まれないので h3 に戻す。
            html += f"<h3>{convert_heading_markdown(stripped[2:].strip())}</h3>"
        elif stripped.startswith("---"):
            html += "<hr>"
        elif re.match(r"<(figure|ol|ul|table)\b", stripped):
            # note独自の埋め込みカード(figure)や番号付きリストはMarkdownで表現できないため、
            # 原稿に生HTMLで置いてあるものはそのまま通す（--update でカードが消えるのを防ぐ）
            html += stripped
        else:
            converted = convert_inline_markdown(stripped)
            html += f"<p>{converted}</p>"
    return html


def convert_inline_markdown(text):
    """Markdownのインライン要素（太字・リンク）をHTMLに変換"""
    # 太字リンク: **[text](url)** → <a href="url"><strong>text</strong></a>
    text = re.sub(
        r"\*\*\[(.+?)\]\((.+?)\)\*\*",
        r'<a href="\2"><strong>\1</strong></a>',
        text,
    )
    # 通常リンク: [text](url) → <a href="url">text</a>
    text = re.sub(
        r"\[(.+?)\]\((.+?)\)",
        r'<a href="\2">\1</a>',
        text,
    )
    # ベアURL（https://...）→ <a href="url">url</a>
    text = re.sub(
        r'(?<!["\(])(?<!=)(https?://[^\s<>\)]+)',
        r'<a href="\1">\1</a>',
        text,
    )
    # 太字: **text** → <strong>text</strong>
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return text


def convert_heading_markdown(text):
    """見出し行のインラインMarkdownを変換する。
    見出しはnote側で既に太字表示されるため <strong> は残さず落とす。
    （これを通さないと `## 「**月20万円**」…` の ** が生のまま読者に見えてしまう）
    """
    text = convert_inline_markdown(text)
    return text.replace("<strong>", "").replace("</strong>", "")


# ─── Note.com API ────────────────────────────────────

class _HttpCsrfFailed(Exception):
    """HTTP経由で CSRF/422 によって下書き作成が不可能だったことを示す。
    post_article 側で捕まえて Playwright フォールバックへ切り替える。"""


def setup_xsrf_token(session):
    """Cookie内のXSRF-TOKENをリクエストヘッダーに設定"""
    for cookie in session.cookies:
        if cookie.name == "XSRF-TOKEN":
            token = unquote(cookie.value)
            session.headers["X-XSRF-TOKEN"] = token
            session.headers["X-CSRF-Token"] = token
            print(f"  X-XSRF-TOKEN設定済み")
            return True
    return False


def _acquire_csrf_token(session, verbose=True):
    """CSRFトークンが取れれば設定する（取れなくても投稿は通る。名残の関数）。

    (1) Cookie内の XSRF-TOKEN → (2) HTMLページの <meta name="csrf-token">
    の順に探すが、note.com は 2026-08-05 時点でどちらも配っていない。
    トップ・editor.note.com/new・既存記事の編集画面のどれを開いても XSRF-TOKEN Cookie は
    セットされず、書き込み系API（POST /api/v1/text_notes、draft_save、
    PUT /api/v1/text_notes/{id} の status=published）は CSRF トークン無しで 2xx を返す。
    通す条件は `X-Requested-With: XMLHttpRequest` ヘッダで（_session_from_cookies が
    常に付けている）、これが無いと PUT が 422 Unprocessable Entity になる。

    したがって本関数は「取れたら付ける」以上の意味を持たない。呼ばれるのは api_login の
    Playwright UIログイン経路（ローカル専用のフォールバック）だけで、CI の Cookie 経路
    （_http_full_post）は通らない。note が将来 CSRF を復活させたときのために残してある
    が、取得できなくても異常ではない。
    """
    if setup_xsrf_token(session):
        if verbose:
            print("  CSRF: Cookie由来のXSRF-TOKENを使用")
        return True

    # HTML系ページを順に訪問してCSRF取得を試みる（現状の note では全部空振りする。
    # Accept: text/html を明示してJSONでなくHTMLを受け取る）
    html_pages = [
        "https://note.com/",
        "https://editor.note.com/new",
        "https://note.com/settings/account",
        "https://note.com/notes",
    ]
    meta_re = re.compile(
        r'<meta[^>]*\bname\s*=\s*["\']csrf-token["\'][^>]*\bcontent\s*=\s*["\']([^"\']+)["\']',
        re.IGNORECASE,
    )
    for url in html_pages:
        try:
            r = session.get(
                url,
                timeout=20,
                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
                allow_redirects=True,
            )
        except Exception as e:
            if verbose:
                print(f"  CSRF取得試行失敗 ({url}): {e}")
            continue

        # (a) レスポンスで XSRF-TOKEN cookie が発行されたか確認
        if setup_xsrf_token(session):
            if verbose:
                print(f"  CSRF: XSRF-TOKEN cookie 取得（{url}）")
            return True

        # (b) HTMLから <meta name="csrf-token"> をパース
        content_type = r.headers.get("Content-Type", "").lower()
        if "text/html" in content_type and r.text:
            m = meta_re.search(r.text)
            if m:
                token = m.group(1)
                session.headers["X-CSRF-Token"] = token
                session.headers["X-XSRF-TOKEN"] = token
                if verbose:
                    print(f"  CSRF: <meta csrf-token>から取得（{url}）")
                return True

    if verbose:
        cookie_names = sorted({c.name for c in session.cookies})
        print(f"  CSRFトークンなし（noteが発行しない仕様。X-Requested-With で通るため問題なし）"
              f" 現Cookie: {cookie_names}")
    return False


def _playwright_ui_login(email, password, headless=True):
    """Playwright で note.com/login に UI ログインしCookieリストを返す。
    /api/v1/sessions/sign_in が 422 を返す問題への恒久回避策。
    """
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        ctx = browser.new_context(
            viewport={"width": 1400, "height": 900},
            user_agent=matched_ua(browser),
            locale="ja-JP",
        )
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        page = ctx.new_page()
        page.goto("https://note.com/login", wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)

        # メール入力
        email_sel_list = [
            'input[name="login"]', 'input[type="email"]',
            'input#email', 'input[placeholder*="メール"]', 'input[placeholder*="mail"]',
        ]
        filled_email = False
        for sel in email_sel_list:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.fill(email)
                    filled_email = True
                    break
            except Exception:
                continue
        if not filled_email:
            browser.close()
            raise Exception("メール入力欄が見つかりません（ログイン画面の仕様変更？）")

        # パスワード入力
        try:
            page.fill('input[type="password"]', password)
        except Exception as e:
            browser.close()
            raise Exception(f"パスワード入力欄が見つかりません: {e}")

        # 送信
        submitted = False
        for sel in ['button[type="submit"]',
                    'button:has-text("ログイン")',
                    'button:has-text("Login")']:
            try:
                btn = page.locator(sel).first
                if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
                    btn.click()
                    submitted = True
                    break
            except Exception:
                continue
        if not submitted:
            page.keyboard.press("Enter")

        # ログイン後の遷移を待つ
        try:
            page.wait_for_url(lambda u: "/login" not in u, timeout=30000)
        except Exception:
            # URLが遷移しない場合 = エラー表示 or 2FA / CAPTCHA
            time.sleep(5)
            if "/login" in page.url:
                # 診断情報を保存（GitHub Actionsのartifactで回収可能）
                try:
                    diag_dir = os.path.join(BASE_DIR, "data", "login_diag")
                    os.makedirs(diag_dir, exist_ok=True)
                    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                    page.screenshot(path=os.path.join(diag_dir, f"login_fail_{ts}.png"), full_page=True)
                    with open(os.path.join(diag_dir, f"login_fail_{ts}.html"), "w", encoding="utf-8") as f:
                        f.write(page.content())
                    # ページ内のエラーメッセージらしき要素を抽出
                    err_texts = page.evaluate("""
                        () => {
                            const selectors = ['[class*=error]','[class*=Error]','[class*=alert]','.o-loginForm__message','p.error'];
                            const found = [];
                            for (const s of selectors) {
                                document.querySelectorAll(s).forEach(el => {
                                    const t = el.innerText?.trim();
                                    if (t) found.push(s + ': ' + t.slice(0,200));
                                });
                            }
                            return found.slice(0,5);
                        }
                    """)
                    print(f"  [診断] ページ内エラー要素: {err_texts}")
                    print(f"  [診断] スクショ保存: {diag_dir}/login_fail_{ts}.png")
                except Exception as diag_e:
                    print(f"  [診断] 診断保存失敗: {diag_e}")
                browser.close()
                raise Exception("ログイン後の遷移が確認できません（CAPTCHA/2FA/認証情報エラーの可能性。data/login_diag/ のスクショで確認）")

        time.sleep(3)
        cookies = ctx.cookies()
        browser.close()
    return cookies


def _session_from_cookies(cookies):
    """cookiesリスト(Playwright形式)をrequests.Sessionに注入して返す。"""
    session = requests.Session()
    session.headers.update({
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Referer": "https://note.com/",
        "Origin": "https://note.com",
        # note.com は XHR 判定（X-Requested-With）があれば CSRF トークン無しでも
        # 書き込み系APIを通す。これが無いと POST /v1/text_notes が 422 になる。
        "X-Requested-With": "XMLHttpRequest",
    })
    for c in cookies:
        session.cookies.set(c["name"], c["value"], domain=c.get("domain", ".note.com"))
    cookie_names = sorted({c.name for c in session.cookies})
    print(f"  注入済みCookie: {cookie_names}")
    return session


def _try_login_from_env_cookies():
    """環境変数 NOTE_COOKIES_JSON からCookieを読んでセッションを構築する。
    成功すれば requests.Session、失敗/未設定なら None を返す。
    ローカル環境では `python note_export_cookies.py` で生成したJSONを
    GitHub Secret `NOTE_COOKIES_JSON` に登録する運用。
    認証検証には /api/v2/current_user を使う。my_page は公開APIで
    常に 200 を返すため認証チェックにならない。
    """
    raw = os.environ.get("NOTE_COOKIES_JSON", "").strip()
    if not raw:
        return None
    try:
        cookies = json.loads(raw)
        if not isinstance(cookies, list) or not cookies:
            print("  NOTE_COOKIES_JSONの形式が不正（リストではない/空）")
            return None
    except json.JSONDecodeError as e:
        print(f"  NOTE_COOKIES_JSONのJSONパース失敗: {e}")
        return None

    print(f"  Cookie認証を試行中... ({len(cookies)}個のCookie)")
    session = _session_from_cookies(cookies)
    try:
        verify = session.get(f"{NOTE_API_BASE}/v2/current_user", timeout=15)
        if verify.status_code == 200:
            try:
                udata = verify.json().get("data", {})
                urlname = udata.get("urlname") or udata.get("url_name") or "?"
                print(f"  Cookieログイン成功 (urlname={urlname})")
            except Exception:
                print("  Cookieログイン成功")
            return session
        print(f"  Cookie認証失敗: HTTP {verify.status_code} - {verify.text[:200]}")
        print(f"  → Cookieが失効しています。ローカルで `python note_export_cookies.py`")
        print(f"     を実行して NOTE_COOKIES_JSON を再登録してください。")
    except Exception as e:
        print(f"  Cookie認証確認失敗: {e}")
    return None


def api_login(email, password, max_retries=3):
    """ログイン。NOTE_COOKIES_JSON があればCookie注入を優先、
    無ければPlaywright UIログインにフォールバック（ローカルのみ）。
    APIの /v1/sessions/sign_in が 422 を返すため、UI 経由に切替（2026-04）。
    """
    # 1) Cookie方式（推奨：GitHub Actions上で確実に動作）
    session = _try_login_from_env_cookies()
    if session is not None:
        return session

    # CI環境ではPlaywright UIログインがreCAPTCHAで必ず失敗する。
    # 3回リトライで3分浪費＋診断ファイルでリポジトリが汚染されるため、
    # Cookie未設定/失効時は即座に中断し、明確な手順を提示する。
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI") == "true":
        raw = os.environ.get("NOTE_COOKIES_JSON", "").strip()
        hint = (
            "\n  対処手順:\n"
            "  1. ローカルで `python note_export_cookies.py` を実行\n"
            "  2. ブラウザが開くので手動ログイン（CAPTCHAがあれば解く）\n"
            "  3. 出力されたJSONをコピー\n"
            "  4. GitHub → Settings → Secrets and variables → Actions →\n"
            "     `NOTE_COOKIES_JSON` を New/Update で登録"
        )
        if not raw:
            raise Exception(f"NOTE_COOKIES_JSONが未設定のためログイン不可（CIでのUIログインはCAPTCHAで必ず失敗）{hint}")
        raise Exception(f"NOTE_COOKIES_JSONが無効または失効（Cookieは通常1〜3ヶ月で失効）{hint}")

    # 2) Playwright UIログイン（フォールバック：ローカル実行や初回時用）
    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            print(f"  Playwright UIログイン中... (試行 {attempt}/{max_retries})")
            cookies = _playwright_ui_login(email, password, headless=True)
            if not cookies:
                raise Exception("Cookieが取得できませんでした")

            session = requests.Session()
            session.headers.update({
                "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Referer": "https://note.com/",
                "Origin": "https://note.com",
            })
            for c in cookies:
                session.cookies.set(c["name"], c["value"], domain=c.get("domain", ".note.com"))
            print(f"  Cookies注入: {[c['name'] for c in cookies][:8]}...")

            # CSRFトークンをヘッダーに設定（Cookie/HTMLどちらからでも取得）
            _acquire_csrf_token(session)

            # ログイン確認(my_page へのGETで200が返ることを確認)
            verify = session.get(f"{NOTE_API_BASE}/v2/creators/my_page", timeout=15)
            if verify.status_code != 200:
                raise Exception(f"ログイン確認失敗: HTTP {verify.status_code}")

            print("  UIログイン成功")
            return session

        except Exception as e:
            last_error = e
            print(f"  ログイン試行{attempt}失敗: {e}")
            if attempt < max_retries:
                wait = 5 * attempt
                print(f"  {wait}秒後にリトライ...")
                time.sleep(wait)

    raise Exception(f"ログイン{max_retries}回失敗: {last_error}")


def _playwright_full_post(title, body_html, hashtags, publish=True):
    """Playwright で editor.note.com を使って完結させる。
    1. /new にアクセス → 自動で空下書き作成 → /notes/{key}/edit へ自動リダイレクト
    2. editor ページ内で XSRF-TOKEN が issue されるのを待つ
    3. page.evaluate で fetch() を叩いて draft_save
    4. PUT で公開（publish=True のとき）。非2xxなら NotePublishError。
    戻り値: {"key": ..., "id": ..., "url": ..., "draft_only": bool}
    draft_only は publish=False を指定したときだけ True になる。
    publish=True で公開できなかった場合は例外を投げる（下書きURLを success として
    返さない）。返してしまうと呼び出し側が投稿済みとして台帳に記録し、記事が
    非公開のまま永久にキューから消える。
    """
    from playwright.sync_api import sync_playwright

    raw = os.environ.get("NOTE_COOKIES_JSON", "").strip()
    if not raw:
        raise Exception("NOTE_COOKIES_JSONが未設定のためPlaywrightフォールバック不可")
    cookies = json.loads(raw)

    pw_cookies = []
    for c in cookies:
        pw_cookies.append({
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain", ".note.com"),
            "path": c.get("path", "/"),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", True)),
            "sameSite": (c.get("sameSite") or "Lax").capitalize(),
        })

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        ctx = browser.new_context(
            user_agent=matched_ua(browser),
            locale="ja-JP",
            viewport={"width": 1400, "height": 900},
        )
        ctx.add_cookies(pw_cookies)
        page = ctx.new_page()

        # Step1: /new を開く → 自動で /notes/{key}/edit にリダイレクト
        print(f"  [PW] editor.note.com/new を開く...")
        page.goto("https://editor.note.com/new", wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_url(re.compile(r"/notes/[^/]+/edit"), timeout=30000)
        except Exception as e:
            browser.close()
            raise Exception(f"editor.note.com/new からのリダイレクトが起きず。ログイン状態を確認してください: {e}. URL={page.url}")

        cur_url = page.url
        m = re.search(r"/notes/([^/]+)/edit", cur_url)
        if not m:
            browser.close()
            raise Exception(f"note_keyの抽出失敗。URL={cur_url}")
        note_key = m.group(1)
        print(f"  [PW] 空下書き作成成功: key={note_key}, url={cur_url}")

        # Editor が XSRF-TOKEN を issue するのを待つ
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        time.sleep(3)

        browser_cookies = ctx.cookies()
        cookie_names = sorted({c["name"] for c in browser_cookies})
        print(f"  [PW] editor読込後のCookie: {cookie_names}")

        # Step1.5: GET /v3/notes/{key} で numeric id を取得（draft_save は id 必須）
        note_id = None
        try:
            get_url = f"{NOTE_API_BASE}/v3/notes/{note_key}?draft=true&draft_reedit=false&ts={int(time.time()*1000)}"
            id_result = page.evaluate(
                """async (url) => {
                    const resp = await fetch(url, {
                        method: "GET",
                        headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
                        credentials: "include",
                    });
                    return {status: resp.status, body: await resp.text()};
                }""",
                get_url
            )
            if id_result["status"] == 200:
                nd = json.loads(id_result["body"]).get("data", {})
                note_id = nd.get("id") or nd.get("note", {}).get("id")
                print(f"  [PW] note取得: id={note_id}")
        except Exception as e:
            print(f"  [PW] note詳細取得失敗: {e}")

        if not note_id:
            browser.close()
            raise Exception(f"note_id取得失敗 key={note_key}")

        # Step2〜4: draft_save → reCAPTCHA verifications → PUT。
        # 既に自前で編集画面まで来ているので goto_edit=False。
        # publish=True で PUT が非2xxなら「公開できていない」ので必ず例外にする。
        # 以前はここで draft_only=True にして編集画面URLを返すだけだったため、
        # 呼び出し側が success として記録し、記事が非公開のまま投稿済み扱いになっていた。
        target_status = "published" if publish else "draft"
        print(f"  [PW] draft_save → publish (status={target_status})...")
        try:
            steps = publish_via_editor(
                page, note_id, note_key, title, body_html, hashtags,
                status=target_status, recaptcha=publish, send_notifications=True,
                goto_edit=False, raise_on_put_error=False, log_prefix="  [PW] ")
        except NotePublishError:
            browser.close()
            raise
        put_result = steps["put"]

        article_url = None
        draft_only = False
        if put_result is None:
            # publish=False。draft_save だけで下書きは保存済み（PUTは打たない）。
            draft_only = True
            article_url = f"https://note.com/notes/{note_key}/edit"
        elif put_result["status"] in (200, 201):
            print(f"  [PW] xsrf={put_result['xsrf']}")
            try:
                pdata = json.loads(put_result["body"]).get("data", {})
                urlname = pdata.get("user", {}).get("urlname", "") if isinstance(pdata.get("user"), dict) else ""
                key_ret = pdata.get("key", note_key)
                article_url = (f"https://note.com/{urlname}/n/{key_ret}" if urlname
                               else f"https://note.com/n/{key_ret}")
            except Exception:
                article_url = f"https://note.com/n/{note_key}"
        else:
            # 公開失敗。下書きは note 上に残るので、key を添えて例外にする
            # （黙って success 扱いにすると記事が永久に未公開のまま台帳から消える）。
            browser.close()
            raise NotePublishError(
                f"PUT公開失敗 HTTP {put_result['status']}: {put_result['body'][:300]} "
                f"（下書きは残っています: https://note.com/notes/{note_key}/edit / "
                f"id={note_id}。公開するか削除してください）")

        browser.close()

    return {
        "id": note_id,
        "key": note_key,
        "url": article_url,
        "draft_only": draft_only,
    }


def _http_full_post(session, title, body_html, hashtags, publish=True):
    """純HTTP（requests）で投稿を完結させる本命経路。
    editor の挙動を再現: 空下書き作成 → draft_save → PUT で公開。
    成功の鍵:
      - セッションに X-Requested-With: XMLHttpRequest（CSRF不要で書込API通過）
      - PUT の前に draft_save を通す（無いと PUT が 422 invalid params）
    いずれかが非2xxなら _HttpCsrfFailed を投げ、Playwright経路へフォールバックさせる。
    戻り値: {"id","key","url","draft_only"}
    draft_only は publish=False のときだけ True。publish=True なら公開できたときしか返らない。
    """
    # 1) 空下書き作成
    r = session.post(f"{NOTE_API_BASE}/v1/text_notes", json={"note": {"status": "draft"}}, timeout=30)
    if r.status_code not in (200, 201):
        raise _HttpCsrfFailed(f"create失敗 HTTP {r.status_code}: {r.text[:200]}")
    d = r.json().get("data", {})
    note_id, note_key = d.get("id"), d.get("key")
    if not note_id or not note_key:
        raise _HttpCsrfFailed(f"create応答にid/key無し: {json.dumps(d, ensure_ascii=False)[:200]}")
    print(f"  [HTTP] 空下書き作成: id={note_id}, key={note_key}")

    # 2) draft_save（本文を確定。PUT公開の前提条件）
    r = session.post(
        f"{NOTE_API_BASE}/v1/text_notes/draft_save?id={note_id}",
        json={"body": body_html, "body_length": len(body_html), "name": title},
        timeout=30,
    )
    if r.status_code not in (200, 201):
        raise _HttpCsrfFailed(f"draft_save失敗 HTTP {r.status_code}: {r.text[:200]}")
    print(f"  [HTTP] draft_save: {r.status_code}")

    # 3) PUT で公開。publish=False のときは draft_save で既に下書きが確定しているので
    #    PUT は打たない（status="draft" の PUT は必ず422。note_publish_core の
    #    PUBLISH_STATUSES 参照）。
    if not publish:
        print(f"  [HTTP] 下書き保存のみ（PUTスキップ）")
        return {"id": note_id, "key": note_key,
                "url": f"https://note.com/notes/{note_key}/edit", "draft_only": True}

    target_status = "published"
    put_payload = {
        "status": target_status,
        "name": title,
        "free_body": body_html,
        "pay_body": "",
        "body_length": len(body_html),
        "price": 0,
        "hashtags": hashtags[:10],
        "disable_comment": False,
        "send_notifications_flag": True,
        "limited": False,
    }
    r = session.put(f"{NOTE_API_BASE}/v1/text_notes/{note_id}", json=put_payload, timeout=30)
    if r.status_code not in (200, 201):
        raise _HttpCsrfFailed(f"PUT公開失敗 HTTP {r.status_code}: {r.text[:200]}")
    print(f"  [HTTP] PUT (status={target_status}): {r.status_code}")

    data = r.json().get("data", {})
    urlname = ""
    user = data.get("user")
    if isinstance(user, dict):
        urlname = user.get("urlname", "") or ""
    if not urlname:
        try:
            cu = session.get(f"{NOTE_API_BASE}/v2/current_user", timeout=15)
            urlname = cu.json().get("data", {}).get("urlname", "") or ""
        except Exception:
            pass

    url = f"https://note.com/{urlname}/n/{note_key}" if urlname else f"https://note.com/n/{note_key}"
    return {"id": note_id, "key": note_key, "url": url, "draft_only": False}


# ─── 投稿済み記事のキーマッピング ─────────────────────
# ⚠ これは post 時の「二重投稿スキップ用の記事番号台帳」であって、更新には使わない。
#    #1〜24 は実keyが無いダミー値（"published"）で、退役済み記事も混在する。
#    更新（--update / --update-all）の key 解決は fetch_published_title_key_map()
#    （公開中の記事のみを返す creator contents API）でタイトル突合して行うため、
#    ここに退役済み記事が残っていても再公開事故は起きない。
PUBLISHED_KEYS = {
    1: "published", 2: "published", 3: "published", 4: "published",
    5: "published", 6: "published", 7: "published", 8: "published",
    9: "published", 10: "published", 11: "published", 12: "published",
    13: "published", 14: "published", 15: "published", 16: "published",
    17: "published", 18: "published", 19: "published", 20: "published",
    21: "published", 22: "published", 23: "published", 24: "published",
    25: "ne7911c5b9ce9", 26: "n9197ae57ed8a", 27: "ncf76e2e16aff",
    28: "n86c0f997ca68", 29: "na737000db46a", 30: "n7d6b128296e8",
    31: "n04dff5a7bd9c", 32: "n84121e6b7eab", 33: "ne57e6ea14042",
    34: "n6b2f4704cdcc", 35: "n699ef655effb", 36: "nc02030acfe75",
    37: "n17dbf76c743e", 38: "nplaceholder38",
    39: "n9b5e9d5abc25", 40: "n9bf9cb3baed8", 41: "n4857a2f79084",
    42: "n2a16d2f925ce", 43: "n01815f0e5285",
}


def get_published_article_nums():
    """投稿済み記事番号をPUBLISHED_KEYS・ログ・key台帳から収集。

    key台帳(note_key_map.json)は「公開中の記事」からしか引けない（fetch_published_title_key_map
    参照）ので、載っている番号は公開済みとみなしてよい。これを見ないと、
    公開済みなのにローカルmdが後から復元された記事（2026-07-30の #133/#134）が
    永久に未投稿キューに残り、カバー画像なしスキップ→exit 3 で毎日CIが赤くなる。
    """
    published = set(PUBLISHED_KEYS.keys())
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("success") == "True" and row.get("url"):
                    try:
                        published.add(int(row["article_num"]))
                    except (ValueError, KeyError):
                        pass
    for num, info in load_key_map_file().items():
        if (info or {}).get("key"):
            published.add(num)
    return published


def _note_session():
    """GET用のrequestsセッション（CI=NOTE_COOKIES_JSON / ローカル=Chrome cookie 両対応）。
    note_tag_guard.make_session が両環境のcookie読み込みを既に解決しているので流用する。"""
    import note_tag_guard
    return note_tag_guard.make_session()


def fetch_published_title_key_map():
    """公開中の全記事の {タイトル: key} を返す。
    creator contents API は「公開中」の記事しか返さないため、退役済み（非公開）記事は
    自然に載らない＝更新対象から除外される（これが再公開事故の再発防止の要）。"""
    key_map = {}
    # 1ページ6件。以前は range(1, 30)＝最大174本で打ち切っていて、公開が174本を超えた
    # 2026-10以降、古い記事の --update が「公開一覧に無い＝退役済み」として黙ってスキップ
    # されていた（2026-12-15 #46/#49/#72 で発覚）。isLastPage まで読む。
    for page in range(1, 1000):
        try:
            r = requests.get(
                f"{NOTE_API_BASE}/v2/creators/{NOTE_CREATOR}/contents",
                params={"kind": "note", "page": page},
                headers={"User-Agent": NOTE_UA}, timeout=25)
        except Exception as e:
            print(f"  ⚠ 公開一覧取得失敗（page={page}）: {e}")
            break
        if r.status_code != 200:
            print(f"  ⚠ 公開一覧取得失敗: HTTP {r.status_code}")
            break
        d = r.json().get("data", {})
        for it in d.get("contents", []):
            name = (it.get("name") or "").strip()
            if name and it.get("key"):
                key_map.setdefault(name, it["key"])  # 同名重複は先頭（新しい方）を採用
        if d.get("isLastPage", True) or not d.get("contents"):
            break
    return key_map


# ─── key の解決（タイトル完全一致に依存しない経路） ───────────
# 2026-07-22の一括更新（107本指定→91本更新）で、note側でタイトルが微修正された記事
# （例: ローカル「…7つのチェックポイント【2026年版】」 vs 公開側「…7つのチェックポイント」）が
# 「同タイトルなし＝退役済み」として黙って除外され、禁止表現・旧ファクトが残った。
# → ①番号→key の台帳（KEYMAP_FILE）を正とし、②無い場合のみタイトル突合、
#   ③完全一致しなければ正規化・類似度で候補を出して「候補あり」として警告する。
KEYMAP_FILE = os.path.join(DATA_DIR, "note_key_map.json")

# 候補とみなす正規化後の類似度（これ未満は無関係とみなす）
FUZZY_THRESHOLD = 0.82


def load_key_map_file():
    """{記事番号(int): {"key":…, "title":…, "linked_at":…}} を返す。"""
    if not os.path.exists(KEYMAP_FILE):
        return {}
    try:
        with open(KEYMAP_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"  ⚠ key台帳の読み込み失敗（無視して続行）: {e}")
        return {}
    out = {}
    for k, v in (raw or {}).items():
        try:
            num = int(k)
        except (TypeError, ValueError):
            continue
        out[num] = v if isinstance(v, dict) else {"key": v}
    return out


def save_key_link(article_num, key, title="", how=""):
    """番号→key を台帳に記録する。次回以降タイトル突合なしで解決できるようにする。"""
    data = load_key_map_file()
    prev = data.get(article_num, {})
    if prev.get("key") == key:
        return False
    data[article_num] = {
        "key": key,
        "title": (title or "").strip(),
        "linked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "linked_by": how or "auto",
    }
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(KEYMAP_FILE, "w", encoding="utf-8") as f:
        json.dump({str(n): v for n, v in sorted(data.items())},
                  f, ensure_ascii=False, indent=2)
        f.write("\n")
    return True


def _register_published(article_num, key, title="", how="post"):
    """公開に成功した記事を「番号→key台帳」と「公開キー台帳」の両方へ登録する。

    2026-07-24〜08-18に公開した24本が両台帳から丸ごと抜けていたのは、公開成功パスが
    ログCSVとtrackerしか書いていなかったため（登録は人が --link / --fix を叩いたときだけ）。
    台帳に無い記事は note_leadmagnet_publish.py --all などの一括処理が黙って飛ばすので、
    公開の直後にここで必ず登録する。どちらも冪等なので再実行しても増えない。

    台帳の書き込み失敗で公開そのものを失敗扱いにはしない（記事はもう公開されている）。
    ただし黙って落とすと今回と同じ取りこぼしになるので、必ずWARNを出す。
    """
    if not key:
        print("  [台帳] ⚠️ keyが取れなかったため登録できません（--link で手当てしてください）")
        return False
    ok = True
    try:
        save_key_link(article_num, key, title, how=how)
    except Exception as e:
        ok = False
        print(f"  [台帳] ⚠️ note_key_map.json への登録失敗: {e}")
    try:
        note_keys_registry.add(key)
    except Exception as e:
        ok = False
        print(f"  [台帳] ⚠️ published_note_keys.json への登録失敗: {e}")
    if ok:
        print(f"  [台帳] 登録: #{article_num} → {key}")
    return ok


def _key_from_note_url(url):
    """https://note.com/<creator>/n/<key> や /notes/<key>/edit から key を取り出す。"""
    m = re.search(r"/(?:n|notes)/(n[0-9a-zA-Z]+)", url or "")
    return m.group(1) if m else ""


def _normalize_title(t):
    """タイトルのゆれを吸収する。【】等の注釈括弧を落とし、記号・空白・全半角を潰す。
    長音符「ー」は語の一部（ライバー等）なので残す。"""
    import unicodedata
    s = unicodedata.normalize("NFKC", t or "")
    s = re.sub(r"[【\[（(〔《].*?[】\]）)〕》]", "", s)   # 【2026年版】などの注釈を除去
    s = s.lower()
    s = re.sub(r"[\s|｜/／:：・,、。.!！?？~〜\-–—_'\"“”‘’＆&+＋]+", "", s)
    return s


def find_title_candidates(title, key_map, limit=3):
    """完全一致しなかったタイトルについて、正規化一致・前方一致・類似度で候補を返す。
    戻り値: [{"title":…, "key":…, "how":…, "score":…}]（scoreの高い順）"""
    import difflib
    norm = _normalize_title(title)
    if not norm:
        return []
    cands = []
    for name, key in key_map.items():
        n = _normalize_title(name)
        if not n:
            continue
        if n == norm:
            how, score = "正規化一致", 1.0
        elif n.startswith(norm) or norm.startswith(n):
            how, score = "前方一致", 0.99
        else:
            score = difflib.SequenceMatcher(None, norm, n).ratio()
            if score < FUZZY_THRESHOLD:
                continue
            how = "類似"
        cands.append({"title": name, "key": key, "how": how, "score": score})
    cands.sort(key=lambda c: -c["score"])
    return cands[:limit]


def resolve_article_key(article_num, title, key_map, accept_fuzzy=False):
    """記事番号＋タイトルから公開中記事の key を解決する。
    戻り値 {"key":…|None, "how":…, "candidates":[…], "note":…}
    how: mapfile / exact / fuzzy(採用) / なし（key=None）"""
    published_keys = set(key_map.values())
    linked = load_key_map_file().get(article_num) or {}
    note = ""

    if linked.get("key"):
        if linked["key"] in published_keys:
            return {"key": linked["key"], "how": "mapfile", "candidates": []}
        note = (f"台帳のkey={linked['key']}は公開一覧に無い"
                "（退役/非公開、またはkeyが古い）。タイトル突合に切り替え")

    # key_map は fetch_published_title_key_map()＝公開中の記事しか返さないので、
    # ここで解決できた key は「いま公開中」が確定している。番号→key台帳だけでなく
    # 公開キー台帳にも入れて、--update-all が台帳の取りこぼしを自己修復するようにする。
    key = key_map.get((title or "").strip())
    if key:
        _register_published(article_num, key, title, how="exact")
        return {"key": key, "how": "exact", "candidates": [], "note": note}

    cands = find_title_candidates(title, key_map)
    if cands and accept_fuzzy and (len(cands) == 1 or cands[0]["score"] >= 0.999):
        c = cands[0]
        _register_published(article_num, c["key"], c["title"], how=f"fuzzy:{c['how']}")
        return {"key": c["key"], "how": f"fuzzy:{c['how']}",
                "candidates": cands, "note": note}
    return {"key": None, "how": "", "candidates": cands, "note": note}


def _get_note_id(key):
    """公開key から数値id を取得（draft_save / PUT に必須）。"""
    try:
        s = _note_session()
        r = s.get(f"{NOTE_API_BASE}/v3/notes/{key}", timeout=25)
        if r.status_code != 200:
            return None
        return r.json().get("data", {}).get("id")
    except Exception as e:
        print(f"  ⚠ note_id取得失敗（key={key}）: {e}")
        return None


def _inplace_update_note(key, note_id, title, body_html):
    """公開中の note (key/id) を新本文で in-place 更新する。新規再投稿はしない。
    editor.note.com を開き draft_save → reCAPTCHA v3 → PUT status=published。
    フォロワーへの更新通知はOFF。タグ復元とeyecatchは呼び出し元が担当する。
    参考: note_leadmagnet_publish.publish_one / project_note_remote_update。"""
    import note_tag_guard

    note_tag_guard.refresh_cookies()          # CIではno-op、ローカルではChrome cookieを最新化
    pw_cookies = note_tag_guard._load_pw_cookies()

    # PUT の hashtags は note.com に無視されるため空で渡す（タグ復元は ensure_tags が担う）。
    # eyecatch は触らない。
    with editor_browser(pw_cookies, user_agent=NOTE_UA, bypass_csp=True) as page:
        publish_via_editor(page, note_id, key, title, body_html, log_prefix="  [PW] ")
    return True


def _sync_ledger_title(article_num, title):
    """改題して更新した記事の台帳タイトルを合わせる（同じなら何もしない）。

    save_key_link() は key が同じだと何も書かないので、--update で改題しても台帳だけ
    旧タイトルのまま残り、台帳番犬が title_drift で赤くなっていた（2026-12-28の#9/#33/#72）。
    台帳の書き込み失敗で更新そのものは失敗扱いにしない（記事はもう公開されている）。
    """
    try:
        if note_keys_registry.save_keymap_titles(
                [{"num": str(article_num), "live": title.strip()}]):
            print(f"  [台帳] タイトル更新: #{article_num}")
    except Exception as e:
        print(f"  [台帳] ⚠️ タイトル更新に失敗: {e}")


def update_article(article_num, key_map=None, dry_run=False, accept_fuzzy=False):
    """既存の公開記事を in-place で更新する（新規再投稿しない）。
    ローカルMarkdownの最新本文を、公開中の記事の note id に対して
    draft_save→PUT で上書きし、タグをensure_tagsで復元、eyecatchを検証・修復する。
    key解決は 台帳(data/note_key_map.json) → タイトル完全一致 → 曖昧一致（候補提示のみ）。
    公開一覧に無い記事（退役済み/非公開）は触らずスキップして再公開事故を防ぐ。"""
    filepath = get_article_file(article_num)
    if not filepath:
        print(f"  記事ファイルが見つかりません: #{article_num}")
        return {"success": False, "error": "file_not_found"}

    title, body = parse_article(filepath)
    formatted_body = format_body_for_note(body)
    body_html = markdown_to_html(formatted_body)

    if key_map is None:
        key_map = fetch_published_title_key_map()

    print(f"  #{article_num:02d} {title[:50]}")
    res = resolve_article_key(article_num, title, key_map, accept_fuzzy=accept_fuzzy)
    if res.get("note"):
        print(f"  ⚠ {res['note']}")
    key = res["key"]

    if not key:
        cands = res["candidates"]
        if cands:
            # 公開中だがタイトルが変わっている可能性が高い。黙って落とすと
            # 禁止表現・旧ファクトが残るので、必ず候補を表示して手当てを促す。
            print("  → ⚠️ タイトル完全一致なし。ただし公開中に候補あり（自動更新はしない）:")
            for c in cands:
                print(f"       [{c['how']} {c['score']:.2f}] {c['title']}  key={c['key']}")
            top = cands[0]
            print(f"     採用するなら: python3 note_auto_poster.py "
                  f"--link {article_num} {top['key']}   # 台帳に登録して次回から自動解決")
            print(f"     一括で採用するなら --accept-fuzzy を付けて再実行")
            return {"success": True, "skipped": True, "reason": "ambiguous_title",
                    "candidates": cands}
        print("  → 公開中に同タイトル記事なし。スキップ（退役済み/非公開の可能性）")
        return {"success": True, "skipped": True, "reason": "not_published"}

    if res["how"].startswith("fuzzy"):
        print(f"  ⚠ 曖昧一致を採用（{res['how']}）: 公開側タイトル「{res['candidates'][0]['title']}」")
    print(f"  key={key} ({res['how']})  文字数: {len(formatted_body)} / HTML: {len(body_html)}")

    if dry_run:
        print("  [dry-run] 更新スキップ")
        return {"success": True, "dry_run": True, "key": key}

    try:
        note_id = _get_note_id(key)
        if not note_id:
            return {"success": False, "error": "note_id_not_found", "key": key}

        # ローカルMarkdownには「あわせて読みたい」が無いので、そのまま上書きすると
        # 公開側に入っていたブロックを毎回消してしまう（2026-08-28の実測で、
        # boost済み17本がこの経路の一括更新で剥がれていた）。更新時も組み直す。
        body_html = _with_early_cta(title, body_html)
        body_html, _related_keys = _with_internal_links(title, body_html, key=key)

        _inplace_update_note(key, note_id, title, body_html)
        url = f"https://note.com/{NOTE_CREATOR}/n/{key}"
        print(f"  更新成功（in-place）: {url}")
        _sync_ledger_title(article_num, title)

        # 公開PUTはタグを消すため必ずUIで復元し、eyecatchも検証・修復する
        tags_ok = _guard_tags_after_publish(url, article_num, title)
        eyecatch_ok = _ensure_eyecatch_after_publish(url, article_num)
        return {"success": True, "url": url, "key": key,
                "tags_ok": tags_ok, "eyecatch_ok": eyecatch_ok}
    except Exception as e:
        print(f"  更新失敗: {e}")
        return {"success": False, "error": str(e), "key": key}


def _print_update_summary(key_map, results):
    """公開記事数 / 更新 / スキップ内訳（退役済み・候補あり）を明示する。
    「退役済み」と「タイトル不一致だが公開中」は対処が正反対なので必ず分けて出す。"""
    amb = results.get("ambiguous", [])
    print(f"\n{'='*50}")
    print(f"  公開記事数 {len(key_map)} / 更新 {results['success']} / 失敗 {results['fail']}"
          f" / スキップ {results['skip']}")
    print(f"    スキップ内訳: 退役済み（公開一覧に無い） {results.get('skip_retired', 0)}本"
          f" / タイトル不一致の候補あり {len(amb)}本")
    if amb:
        print("    ⚠️ 以下は公開中の可能性が高い（放置すると旧本文が残ります）:")
        for a in amb:
            top = a["candidates"][0]
            print(f"      #{a['num']:02d} ローカル「{a['title'][:40]}」")
            print(f"           → 公開側候補「{top['title'][:40]}」 key={top['key']} "
                  f"({top['how']} {top['score']:.2f})")
        nums = " ".join(str(a["num"]) for a in amb)
        print(f"    採用するなら: python3 note_auto_poster.py --update {nums} --accept-fuzzy")
    print(f"{'='*50}")


def _tally_update_result(results, result, num=None, title=None):
    # dry-run は key が解決できた＝更新対象なので「更新」側に数える（本番と同じ内訳を出す）
    if result.get("skipped"):
        results["skip"] += 1
        if result.get("reason") == "ambiguous_title":
            results.setdefault("ambiguous", []).append(
                {"num": num, "title": title or "", "candidates": result["candidates"]})
        elif result.get("reason") == "not_published":
            results["skip_retired"] = results.get("skip_retired", 0) + 1
    elif result.get("success"):
        results["success"] += 1
    else:
        results["fail"] += 1
        print(f"  エラー: {result.get('error')}")
    return results


def update_all_articles(dry_run=False, accept_fuzzy=False):
    """公開中の全記事を、対応するローカルMarkdownで in-place 更新する。
    退役済み（非公開）記事は公開一覧に載らないので自動的にスキップされる。"""
    key_map = fetch_published_title_key_map()
    files = sorted(glob.glob(os.path.join(ARTICLES_DIR, "*.md")))

    results = {"success": 0, "fail": 0, "skip": 0, "skip_retired": 0, "ambiguous": []}
    total = len(files)

    print(f"\n{'='*50}")
    print(f"  Note.com 記事一括更新（in-place方式）")
    print(f"  公開中: {len(key_map)}記事 / ローカル: {total}ファイル")
    print(f"{'='*50}\n")

    for i, filepath in enumerate(files, 1):
        m = re.match(r"(\d+)_", os.path.basename(filepath))
        if not m:
            continue
        num = int(m.group(1))
        print(f"── {i}/{total} #{num} ──────────────────────────")
        result = update_article(num, key_map=key_map, dry_run=dry_run,
                                accept_fuzzy=accept_fuzzy)
        title, _ = parse_article(filepath)
        _tally_update_result(results, result, num=num, title=title)

        # 連投検知を避ける（実更新した記事の後だけ待つ）
        if i < total and not dry_run and not result.get("skipped"):
            time.sleep(8)

    _print_update_summary(key_map, results)
    return results


# ─── メイン投稿処理 ──────────────────────────────────

def _guard_tags_after_publish(url, article_num=None, title=None):
    """公開後にタグ抜けを検証し、不足なら publish ページUIで自動付与する。
    公開PUTの `hashtags` フィールドは note.com に無視されタグ0になるため、
    ここで確実に塞ぐ（project_note_remote_update メモ参照）。
    失敗しても投稿自体は成功扱いのまま（例外を握り潰す）。戻り値はタグ確保の成否。"""
    try:
        m = re.search(r"/n/(n[0-9a-f]+)", url or "")
        if not m:
            return False
        key = m.group(1)
        import note_tag_guard
        res = note_tag_guard.ensure_tags(key, article_num=article_num, title=title)
        if res.get("already"):
            print(f"  [tag-guard] タグOK（{res['already']}個）")
            return True
        elif res.get("ok"):
            print(f"  [tag-guard] タグ自動付与: {res.get('before')}→{res.get('after')}個")
            return True
        else:
            print(f"  [tag-guard] ⚠️ タグ付与に失敗: {res}")
            return False
    except Exception as e:
        print(f"  [tag-guard] スキップ（例外）: {e}")
        return False


# ─── 内部リンク「あわせて読みたい」 ─────────────────────
# 2026-08-28まで、このブロックを入れるのは note_boost_publish.py の手動実行だけだった。
# poster は入れないので、公開した新記事は必ず内部リンク0で世に出て、次に誰かが boost を
# 回すまで行き止まりのまま残っていた（実測: 8/8以降に公開した23本が全部リンク0。
# 全期間PV1位のTikTokLIVE記事も代理店1位のスカウト術も繋がっていなかった。
# data/note_pv_analysis_20260828.md §4）。公開の一部としてここで入れる。
#
# 選定（クラスタ＋タイトル類似＋代理店ブリッジ）・HTML組み立て・挿入位置の判定は
# note_internal_links_publish / note_boost_publish が正本。ここでは呼ぶだけにする。

def _links_modules():
    """内部リンク挿入に要る関数一式。import 自体が失敗しても投稿は止めない。"""
    from note_boost_publish import has_related_block, insert_related
    from note_cta_publish import req_session
    from note_internal_links_publish import (RELATED_MARK, add_entry,
                                             build_catalog_light, find_insert_pos,
                                             pick_related)
    return dict(has_related_block=has_related_block, insert_related=insert_related,
                req_session=req_session, RELATED_MARK=RELATED_MARK, add_entry=add_entry,
                build_catalog_light=build_catalog_light, find_insert_pos=find_insert_pos,
                pick_related=pick_related)


_links_catalog_cache = None


def _links_catalog(m):
    """公開記事カタログ。プロセス内で1回だけ構築し、以後はコピーを配る。

    --update-all は100本以上を回すので、記事ごとに作り直すと公開一覧とPVのGETだけで
    ワークフローの制限時間を食い潰す。呼び出し側は自分の記事を足したり同タイトルを
    落としたりするので、共有ベースを壊さないよう毎回シャローコピーを返す
    （中の dict は読むだけ）。構築に失敗したら空を覚えて、記事ごとの再試行で
    時間を溶かさない（抜けは note_funnel_guard.py が拾う）。
    """
    global _links_catalog_cache
    if _links_catalog_cache is None:
        try:
            _links_catalog_cache = m["build_catalog_light"](m["req_session"]())
            print(f"  [links] 公開記事カタログ {len(_links_catalog_cache)}本")
        except Exception as e:
            print(f"  [links] カタログ構築に失敗（このランでは内部リンクを入れません）: "
                  f"{type(e).__name__}: {e}")
            _links_catalog_cache = {}
    return dict(_links_catalog_cache)


def _with_early_cta(title, body_html):
    """冒頭CTA（🎁 先に特典だけ受け取るのもOK）が原稿に無ければ、最初の見出しの直前に入れる。

    冒頭CTAは原稿mdに書く運用だったが、2026-12-12に #299-304 の6本が原稿ごと
    抜けたまま在庫に入り、公開した #304 を導線番犬が赤で拾った。原稿の書き忘れで
    公開物から導線が欠けないよう、公開の一部としてここでも保証する。
    ⚠️ 内部リンク（_with_internal_links）より先に呼ぶこと。関連ブロックの <h3> が
       「最初の見出し」になると CTA が末尾寄りに入る（note_funnel_guard.py の実測）。
    文面・判定（代理店記事は代理店向け特典）は note_early_cta_publish が正本。
    失敗しても公開は止めない（抜けは note_funnel_guard.py が拾う）。
    """
    try:
        from note_early_cta_publish import EARLY_MARK, early_html_for
    except Exception as e:
        print(f"  [early-cta] モジュール読み込み失敗のためスキップ: {type(e).__name__}: {e}")
        return body_html
    if EARLY_MARK in body_html:
        return body_html
    m = re.search(r"<h[1-4][\s>]", body_html)
    if not m:
        print("  [early-cta] 見出しが無く挿入位置を決められないためスキップ")
        return body_html
    print("  [early-cta] 原稿に冒頭CTAが無いため挿入")
    return body_html[:m.start()] + early_html_for(title) + body_html[m.start():]


def _with_internal_links(title, body_html, key=None):
    """公開/更新する本文HTMLに「あわせて読みたい」を差し込んで返す。

    key: 更新時は対象記事の key（自分自身を関連記事に選ばないために渡す）。
         新規公開はまだ key が無いので None。
    戻り値: (body_html, 選んだkeyのリスト)。失敗時は本文をそのまま返す
    （公開・更新自体は止めない。抜けは _ensure_internal_links_after_publish と
     note_funnel_guard.py が拾う）。
    """
    try:
        m = _links_modules()
    except Exception as e:
        print(f"  [links] モジュール読み込み失敗のためスキップ: {type(e).__name__}: {e}")
        return body_html, []

    if m["has_related_block"](body_html):
        return body_html, []
    try:
        catalog = _links_catalog(m)
        # 新規公開（key=None）では自分自身がまだカタログに無いはずだが、ログの
        # push漏れ等で同タイトルが既に公開されていると自分へのリンクを選んでしまう。
        # 重複ガードの後段なので実際には来ないが、念のためタイトルでも弾く。
        for k in [k for k, v in catalog.items()
                  if _normalize_title(v["title"]) == _normalize_title(title)]:
            del catalog[k]
        me = m["add_entry"](catalog, title, body_html, key)
        rel = m["pick_related"](me, catalog)
        if not rel:
            print("  [links] 関連記事の候補が無くスキップ（公開記事が取れていない可能性）")
            return body_html, []
        out = m["insert_related"](rel, catalog, me, body_html)
        if out is None:
            return body_html, []
        print(f"  [links] あわせて読みたい {len(rel)}本を挿入:")
        for k in rel:
            print(f"      → {catalog[k]['title'][:46]}")
        return out, rel
    except Exception as e:
        print(f"  [links] 挿入に失敗（公開は続行）: {type(e).__name__}: {e}")
        return body_html, []


def _published_body(note_key, attempts=2):
    """公開中の本文を非ログインAPIで読む（番犬が見るのと同じ経路）。"""
    body = ""
    for i in range(attempts):
        if i:
            time.sleep(5)  # 公開直後は反映ラグがあるので一度だけ待って読み直す
        try:
            r = requests.get(f"{NOTE_API_BASE}/v3/notes/{note_key}",
                             headers={"User-Agent": NOTE_UA, "Accept": "application/json",
                                      "Cache-Control": "no-cache"}, timeout=25)
            if r.status_code == 200:
                body = r.json().get("data", {}).get("body", "") or ""
                if body:
                    return body
        except Exception as e:
            print(f"  [links] 本文の確認に失敗（試行{i + 1}）: {type(e).__name__}: {e}")
    return body


def _ensure_internal_links_after_publish(url, title):
    """公開後に「あわせて読みたい」が本文にあるか確認し、無ければ再公開で入れ直す。

    通常は公開前に _with_internal_links が入れているので GET 1〜2回で終わる。
    ここが効くのは (a) カタログが取れず入れられなかったとき (b) 重複ガードで
    既存記事を再利用したとき (c) note側が本文から落としたとき。
    再公開は note_leadmagnet_publish.publish_one に任せる（公開PUTがタグを0にする
    既知問題の復元込み。本文検証が失敗してもタグ復元は必ず走る実装）。
    投稿自体は成功扱いのまま。呼び出し元が exit code で可視化する。
    """
    try:
        mm = re.search(r"/n/(n[0-9a-f]+)", url or "")
        if not mm:
            print("  [links] URLからnote_keyを取れずスキップ")
            return False
        key = mm.group(1)
        m = _links_modules()

        body = _published_body(key)
        if not body:
            print("  [links] ⚠️ 公開本文を取得できず確認できませんでした")
            return False
        if m["has_related_block"](body):
            print("  [links] あわせて読みたいブロックを確認")
            return True
        if m["find_insert_pos"](body) is None:
            print("  [links] ⚠️ 挿入位置（TAITAN PRO見出し/特典段落）が本文に無く入れられません")
            return False

        print("  [links] ブロックが無いので再公開で入れ直します")
        catalog = _links_catalog(m)
        # 公開直後は公開一覧APIにまだ載っていないことがあるので必ず自分で入れる。
        # 本文を渡すと pick_related が「本文に既にリンク済みの記事」を候補から外す。
        m["add_entry"](catalog, title, body, key)
        rel = m["pick_related"](key, catalog)
        if not rel:
            print("  [links] ⚠️ 関連記事の候補が見つかりませんでした")
            return False

        from note_leadmagnet_publish import publish_one
        res = publish_one(key, lambda k, html: m["insert_related"](rel, catalog, k, html),
                          expect_marker=m["RELATED_MARK"])
        if res == "ok":
            print("  [links] 再公開で挿入しました")
            return True
        if res == "skip":
            # publish_one は「本文に既にブロックがある」ときも skip を返す。
            # 公開APIの反映ラグでこちらが見落としていただけなら正常なので、
            # skip を即失敗にはせず本文をもう一度読んで判定する。
            if m["has_related_block"](_published_body(key)):
                print("  [links] 既に入っていました（公開APIの反映ラグ）")
                return True
        print(f"  [links] ⚠️ 再公開の結果が ok ではありません: {res}")
        return False
    except Exception as e:
        print(f"  [links] ⚠️ 例外: {type(e).__name__}: {e}")
        return False


def _resolve_cover_image(article_num):
    """カバー画像 blog/images/{num}_*.png のパスを返す（無ければNone）。"""
    import note_set_eyecatch
    return note_set_eyecatch.resolve_image(article_num)


def _find_published_by_title(title):
    """note.com上に同タイトルの公開記事が既にないか公開APIで確認（重複投稿ガード）。
    auto_retryやrunの再実行は同一コミットで走るため、ログCSV上は「未投稿」に見えても
    実際は公開済みのことがある。git状態に依存しないこのチェックが最後の砦。"""
    try:
        import requests
        title = (title or "").strip()
        for page in range(1, 4):  # 直近数十本を見れば十分
            r = requests.get(
                f"https://note.com/api/v2/creators/taitan_118/contents?kind=note&page={page}",
                headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            if r.status_code != 200:
                return None
            d = r.json().get("data", {})
            for it in d.get("contents", []):
                if (it.get("name") or "").strip() == title:
                    return f"https://note.com/taitan_118/n/{it.get('key')}"
            if d.get("isLastPage", True) or not d.get("contents"):
                break
    except Exception as e:
        print(f"  [dup-guard] 確認失敗（続行）: {e}")
    return None


def _eyecatch_already_set(note_key):
    """公開APIでカバー画像が既に付いているか見る（冪等チェック用）。"""
    try:
        import requests
        r = requests.get(f"https://note.com/api/v3/notes/{note_key}",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
        ec = (r.json().get("data", {}).get("eyecatch") or "") if r.status_code == 200 else ""
        return "uploads/images" in ec
    except Exception:
        return False


# 公開直後のカバー設定に使ってよい時間の上限（秒）。
# ワークフローの timeout-minutes: 15 に対して、投稿本体・依存インストール・
# ログpushの分を残すためここで頭打ちにする。
_EYECATCH_BUDGET_SEC = 8 * 60


def _ensure_eyecatch_after_publish(url, article_num, attempts=3):
    """公開直後にカバー画像（アイキャッチ）を自動設定する。
    失敗しても投稿自体は成功扱いのまま。呼び出し元がexit codeで可視化する。

    同一ラン内で複数回リトライする。以前はここが一発勝負だったため、editorの
    描画遅延やnote側の反映ラグで落ちるたびに exit 4 → auto_retry.yml が
    ワークフローを丸ごと再実行、という形で毎日2ラン消費していた。
    先頭の「既に設定済み」チェックが効くので、実際にアップロードが通っていた
    場合のリトライはHTTP GET 1回で終わる（二重アップロードにならない）。"""
    try:
        m = re.search(r"/n/(n[0-9a-f]+)", url or "")
        if not m:
            print("  [eyecatch] URLからnote_keyを取れずスキップ")
            return False
        note_key = m.group(1)
        import note_set_eyecatch
        deadline = time.time() + _EYECATCH_BUDGET_SEC
        last = None
        for attempt in range(1, attempts + 1):
            # 既に設定済みなら何もしない（冪等。リトライ時の二重アップロード防止）
            if _eyecatch_already_set(note_key):
                print(f"  [eyecatch] 設定済みを確認（attempt {attempt}）")
                return True
            if attempt > 1 and time.time() >= deadline:
                print(f"  [eyecatch] 時間切れのため打ち切り（attempt {attempt - 1}まで）")
                break
            if attempt > 1:
                print(f"  [eyecatch] リトライ {attempt}/{attempts}")
            time.sleep(5)  # 公開直後はeditorへの反映を少し待つ
            try:
                res = note_set_eyecatch.set_eyecatch(article_num, note_key)
            except Exception as e:
                res = {"ok": False, "reason": f"例外: {str(e)[:120]}"}
            if res.get("ok") and res.get("eyecatch_url"):
                print(f"  [eyecatch] 設定OK: {res['eyecatch_url'][:80]}")
                return True
            last = res.get("reason") or res
            print(f"  [eyecatch] ⚠️ 設定失敗/未確認 (attempt {attempt}): {last}")
        # 最後にもう一度だけ公開APIを見る（反映ラグで取りこぼしていないか）
        if _eyecatch_already_set(note_key):
            print("  [eyecatch] 最終確認で設定済みを確認")
            return True
        print(f"  [eyecatch] ⚠️ {attempts}回試行しても設定できず: {last}")
        return False
    except Exception as e:
        print(f"  [eyecatch] ⚠️ 例外: {e}")
        return False


def post_article(article_num, dry_run=False):
    filepath = get_article_file(article_num)
    if not filepath:
        print(f"記事ファイルが見つかりません: #{article_num}")
        return {"success": False, "error": "file_not_found"}

    title, body = parse_article(filepath)
    hashtags = get_hashtags_for_article(article_num)
    formatted_body = format_body_for_note(body)
    body_html = markdown_to_html(formatted_body)
    cover = _resolve_cover_image(article_num)

    print(f"\n{'='*50}")
    print(f"  Note.com 自動投稿（API方式）")
    print(f"{'='*50}")
    print(f"  記事: #{article_num}")
    print(f"  タイトル: {title}")
    print(f"  文字数: {len(formatted_body)}文字")
    print(f"  ハッシュタグ: {' '.join('#' + t for t in hashtags[:10])}")
    print(f"  カバー画像: {os.path.basename(cover) if cover else '⚠️ なし'}")

    if dry_run:
        print("\n  [dry-run] 投稿スキップ")
        return {"success": True, "dry_run": True}

    # カバー画像なしの記事は公開しない（付け忘れ防止ガード）。
    # blog/images/ に {num}_*.png を追加すれば次回実行で投稿される。
    if not cover:
        msg = f"カバー画像なし: blog/images/{article_num}_*.png を追加してください（公開中止）"
        print(f"\n  ⚠️ {msg}")
        log_result(article_num, title, "", False, msg)
        return {"success": False, "error": msg, "no_cover": True}

    # 重複投稿ガード: 同タイトルが既に公開済みなら投稿せず、既存記事を修復して終わる
    dup_url = _find_published_by_title(title)
    if dup_url:
        print(f"\n  ⚠️ 同タイトルの公開記事が既に存在: {dup_url}")
        print("  → 重複投稿を回避し、既存記事のタグ/カバーを検証・修復します")
        mark_as_published(article_num)
        _register_published(article_num, _key_from_note_url(dup_url), title, how="dup-guard")
        tags_ok = _guard_tags_after_publish(dup_url, article_num, title)
        eyecatch_ok = _ensure_eyecatch_after_publish(dup_url, article_num)
        links_ok = _ensure_internal_links_after_publish(dup_url, title)
        log_result(article_num, title, dup_url, True, "重複ガード: 既存記事を再利用")
        return {"success": True, "url": dup_url, "tags_ok": tags_ok,
                "eyecatch_ok": eyecatch_ok, "links_ok": links_ok,
                "duplicate_skipped": True}

    # 内部リンクは「公開してから後付け」ではなく、公開する本文そのものに入れる。
    # 後付けにすると記事が一度リンク0で世に出るうえ、PUTが1回増える。
    # カバー・重複ガードを抜けた＝実際に投稿する時点まで来てから組む
    # （dry-run や公開中止のためにPV APIを叩かない）。
    body_html = _with_early_cta(title, body_html)
    body_html, _related_keys = _with_internal_links(title, body_html)

    email, password = get_credentials()

    try:
        # APIでログイン
        session = api_login(email, password)

        # 本命: 純HTTP経路（create→draft_save→PUT公開）。
        # 失敗時のみ _HttpCsrfFailed を捕まえて Playwright 経路へフォールバック。
        #
        # ⚠ どちらの経路でも「下書きになっただけ」を success として記録してはいけない。
        #    log_result(success=True, url=...) と mark_as_published() は
        #    get_published_article_nums() / tracker の両方で恒久的に投稿済み扱いになるため、
        #    非公開のまま記事がキューから永久に消える（CIは緑のまま）。公開できなければ
        #    例外にしてキューに残し、CIを赤くする。
        try:
            result = _http_full_post(session, title, body_html, hashtags, publish=True)
            via = "HTTP経由で公開"
        except _HttpCsrfFailed as http_e:
            print(f"\n  HTTP経路失敗 → Playwright経路に切替: {http_e}")
            result = _playwright_full_post(title, body_html, hashtags, publish=True)
            via = "Playwright経由で公開"

        if not result.get("url") or result.get("draft_only"):
            # publish=True では到達しないはずの防衛線（到達＝どちらかの経路の退行）
            raise Exception(
                f"公開されず下書きのまま終了しました（{via}）。"
                f"下書き: https://note.com/notes/{result.get('key')}/edit "
                f"id={result.get('id')}。公開するか削除してください")

        log_result(article_num, title, result["url"], True, via)
        mark_as_published(article_num)
        _register_published(article_num,
                            result.get("key") or _key_from_note_url(result["url"]),
                            title, how="post")
        tags_ok = _guard_tags_after_publish(result["url"], article_num, title)
        eyecatch_ok = _ensure_eyecatch_after_publish(result["url"], article_num)
        # 本文に入れたブロックが実際に公開側へ載っているかを見る（載っていなければ再公開）。
        # タグ復元より後に置く: 再公開のPUTはタグを0にするので、復元済みのタグを
        # publish_one が読み取って戻せる状態になっている必要がある。
        links_ok = _ensure_internal_links_after_publish(result["url"], title)
        return {"success": True, "url": result["url"], "tags_ok": tags_ok,
                "eyecatch_ok": eyecatch_ok, "links_ok": links_ok}

    except Exception as e:
        error_msg = str(e)
        print(f"\n  エラー: {error_msg}")
        log_result(article_num, title, "", False, error_msg)
        return {"success": False, "error": error_msg}


# ─── CLI ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Note.com 自動投稿・更新（API方式）")
    parser.add_argument("--post", type=int, help="指定番号の記事を投稿")
    parser.add_argument("--post-latest", action="store_true", help="最新未投稿記事を投稿")
    parser.add_argument("--update", type=int, nargs="+", help="指定番号の記事を更新")
    parser.add_argument("--update-all", action="store_true", help="全投稿済み記事を更新")
    parser.add_argument("--dry-run", action="store_true", help="投稿/更新せず確認のみ")
    parser.add_argument("--accept-fuzzy", action="store_true",
                        help="タイトル曖昧一致の候補が1件なら採用して更新（既定は候補表示のみ）")
    parser.add_argument("--link", nargs=2, metavar=("NUM", "KEY"),
                        help="記事番号→note keyを台帳(data/note_key_map.json)に手動登録")
    args = parser.parse_args()

    if args.link:
        num, key = int(args.link[0]), args.link[1].strip()
        fp = get_article_file(num)
        title = parse_article(fp)[0] if fp else ""
        _register_published(num, key, title, how="manual")
        print(f"台帳に登録: #{num} → {key}  ({title[:40]})")
        return

    if args.update_all:
        res = update_all_articles(dry_run=args.dry_run, accept_fuzzy=args.accept_fuzzy)
        if res.get("fail"):
            sys.exit(1)  # 一部失敗はCIで赤くして気づけるようにする
        if res.get("ambiguous"):
            sys.exit(6)  # 「公開中なのに更新されていない」を見逃さないよう赤くする
        return

    if args.update:
        key_map = fetch_published_title_key_map()
        results = {"success": 0, "fail": 0, "skip": 0, "skip_retired": 0, "ambiguous": []}
        for num in args.update:
            result = update_article(num, key_map=key_map, dry_run=args.dry_run,
                                    accept_fuzzy=args.accept_fuzzy)
            fp = get_article_file(num)
            _tally_update_result(results, result, num=num,
                                 title=parse_article(fp)[0] if fp else "")
            if len(args.update) > 1 and not args.dry_run and not result.get("skipped"):
                time.sleep(8)
        _print_update_summary(key_map, results)
        if results["fail"]:
            sys.exit(1)
        if results["ambiguous"]:
            sys.exit(6)
        return

    skipped_no_cover = []

    if args.post:
        article_num = args.post
        # 既に投稿済みの場合は警告して正常終了
        if article_num in get_published_article_nums():
            print(f"記事 #{article_num} は既に投稿済みです。スキップします。")
            sys.exit(0)
    elif args.post_latest:
        queue = get_unpublished_queue()
        if not queue:
            # 在庫切れは exit 0 にしない。緑successのまま何日も投稿ゼロが続いて
            # 気づけなかった事故（2026-07-25〜29に5日間停止）があるため、
            # CIを赤くして通知を飛ばす。
            print("❌ 未投稿の記事がありません（全て投稿済み）"
                  " → blog/articles_note/ に新しい記事を追加してください")
            sys.exit(3)
        # 在庫警告は「カバー画像があって実際に投稿できる本数」で数える。
        # 生のqueueで数えるとカバー欠落記事が本数を水増しし、実質あと2本まで
        # 減っても警告が出なかった（2026-08-05: queue 11本中、投稿可能は2本だけ）。
        postable = [n for n in queue if args.dry_run or _resolve_cover_image(n)]
        if len(postable) <= 3:
            print(f"⚠️ 投稿できる記事の残りが少なくなっています"
                  f"（あと{len(postable)}本: {postable}）。"
                  f"1日1本ペースなのであと{len(postable)}日分です")
        # カバー画像のある記事を優先して投稿（無い記事は飛ばしてキューを止めない）
        article_num = None
        for num in queue:
            if args.dry_run or _resolve_cover_image(num):
                article_num = num
                break
            skipped_no_cover.append(num)
        if skipped_no_cover:
            print(f"⚠️ カバー画像なしでスキップ: {skipped_no_cover} "
                  f"（blog/images/ に {{番号}}_*.png を追加してください）")
        if article_num is None:
            print("投稿できる記事がありません（未投稿は全てカバー画像なし）")
            sys.exit(3)
    else:
        parser.print_help()
        return

    result = post_article(article_num, dry_run=args.dry_run)
    if result.get("success"):
        if result.get("draft_only"):
            # post_article は publish=True なので本来ここには来ない。来たら
            # 「公開されていない」＝失敗なので必ず赤くする。exit 0 で緑のまま
            # 終わらせると、非公開の記事を投稿済みとして見落とす。
            print("\n❌ 下書きのまま終了しました（公開されていません）。"
                  f"note上の下書きを確認してください: {result.get('url')}")
            sys.exit(7)
        print("\n投稿完了!")
        if not args.dry_run and not result.get("eyecatch_ok"):
            print("⚠️ カバー画像の自動設定に失敗（記事は公開済み）。"
                  "python3 note_set_eyecatch.py <番号> <note_key> でリカバリしてください。")
            sys.exit(4)
        if (not args.dry_run and not result.get("tags_ok", True)):
            # 記事は公開済み。auto_retryの再実行が重複ガード経由でタグを再付与する
            print("⚠️ タグ自動付与に失敗（記事は公開済み）。再実行で修復されます。")
            sys.exit(5)
        if not args.dry_run and not result.get("links_ok", True):
            # 記事は公開済みだが「あわせて読みたい」が入っていない＝回遊の行き止まり。
            # 黙って緑にすると、まさに2026-08-28まで23本溜めた穴が再発する。
            # auto_retryの再実行が重複ガード経由で入れ直す。
            print("⚠️ 内部リンク（あわせて読みたい）の挿入に失敗（記事は公開済み）。"
                  "再実行で修復されます。手動なら python3 note_boost_publish.py <key>")
            sys.exit(8)
        if skipped_no_cover:
            # 投稿自体は成功。カバー無し記事の放置に気づけるようexit 3で赤くする
            sys.exit(3)
    else:
        print(f"\n投稿失敗: {result.get('error', 'unknown')}")
        sys.exit(1)


if __name__ == "__main__":
    main()
