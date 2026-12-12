#!/usr/bin/env python3
"""#32 n84121e6b7eab（ライバー事務所の移籍・変更方法）から根拠のない数字を外して再公開する（2026-12-13・ユーザー承認）。

  ・「移籍を考える主な理由」の割合（TAITAN PRO調べ 35%/25%/20%/10%/10%）→ 実データではないので数字を外し、理由だけ残す
  ・「最も多いのは『サポート不足』」→ 割合を外すので「中でもよく聞くのが」に
  ・競業避止の「一般的な期間: 1〜3ヶ月」→ 裏付けがないので行ごと削除
  ・「多くの事務所では…競業避止条項が設けられています」→ 他社一般の断定をやめ、「事務所によっては・期間は契約書で確認」に
#301（ポコチャ移籍）からリンクしているので、AI が読む前に直す（data/geo_measurement_2026-12-11.md の流れ）。

使い方:
  python3 note_32_fact_fix_20261213.py --dry-run
  NOTE_COOKIES_JSON="$(cat note_cookies.json)" python3 note_32_fact_fix_20261213.py --publish
  python3 note_32_fact_fix_20261213.py --verify
"""
import os
import re
import sys
import time

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from facts_patterns import common_violations  # noqa: E402

KEY = "n84121e6b7eab"
MD_FILE = os.path.join(BASE_DIR, "blog", "articles_note", "32_ライバー事務所移籍変更方法.md")
GONE = ["TAITAN PRO調べ", "一般的な期間", "最も多いのは", "多くの事務所では"]
NEW_KYOGYO = "事務所によっては、退所後に<strong>一定期間、他の事務所に所属できない決まり（競業避止条項）</strong>があります。期間は契約ごとに違うので、契約書で確認してください。"

PUBLIC_API = "https://note.com/api/v3/notes/{key}"
PUBLIC_HEADERS = {"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache", "Pragma": "no-cache"}


def fix(text, html=True):
    t = re.sub(r"理由: (.*?) ／ 割合（TAITAN PRO調べ）: \d+%", r"\1", text)
    t = t.replace("最も多いのは「サポート不足」です。", "中でもよく聞くのが「サポート不足」です。")
    if html:
        t = re.sub(r"<li><p[^>]*>一般的な期間: 1〜3ヶ月</p></li>", "", t)
        t = t.replace("多くの事務所では、退所後に<strong>一定期間の競業避止条項</strong>が設けられています。", NEW_KYOGYO)
    else:
        # 原稿の該当行はHTMLの<ul>が1行に詰まっている（他の2項目も同じ行）ので、項目単位で消す
        t = re.sub(r"<li><p[^>]*>一般的な期間: 1〜3ヶ月</p></li>", "", t)
        t = re.sub(r"^- 一般的な期間: 1〜3ヶ月\n", "", t, flags=re.M)
        t = t.replace("多くの事務所では、退所後に**一定期間の競業避止条項**が設けられています。",
                      NEW_KYOGYO.replace("<strong>", "**").replace("</strong>", "**"))
    return t


def transform(key, html):
    if not any(g in html for g in GONE):
        return None
    out = fix(html)
    left = [g for g in GONE if g in out]
    if left:
        raise ValueError(f"置換しきれない: {left}")
    return out


def update_md():
    s = open(MD_FILE, encoding="utf-8").read()
    t = fix(s, html=False)
    if t != s:
        open(MD_FILE, "w", encoding="utf-8").write(t)
        print("  原稿更新:", os.path.basename(MD_FILE), "残り:", [g for g in GONE if g in t])


def fetch_public():
    r = requests.get(PUBLIC_API.format(key=KEY), headers=PUBLIC_HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()["data"]


def dry_run():
    d = fetch_public()
    nb = transform(KEY, d["body"])
    if nb is None:
        print("変更なし（反映済み）")
        return
    print(f"[BODY] {len(d['body'])} -> {len(nb)}")
    print("前:", common_violations(d["name"] + d["body"]))
    print("後:", common_violations(d["name"] + nb))


def publish():
    from note_leadmagnet_publish import publish_one
    update_md()
    publish_one(KEY, transform, expect_marker=None)


def verify():
    for _ in range(4):
        d = fetch_public()
        left = [g for g in GONE if g in d["body"]]
        if not left and "中でもよく聞くのが" in d["body"]:
            break
        time.sleep(6)
    tags = len(d.get("hashtag_notes", []))
    ok = not left and tags > 0 and bool(d.get("eyecatch"))
    print(f"{'OK' if ok else 'NG'} {KEY} tags={tags} eyecatch={'OK' if d.get('eyecatch') else 'MISSING'} 残り={left}")
    return ok


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--dry-run":
        dry_run()
    elif arg == "--publish":
        publish()
    elif arg == "--verify":
        raise SystemExit(0 if verify() else 1)
    else:
        print(__doc__)
        raise SystemExit(1)
