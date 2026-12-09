"""
Note 自動投稿の「着弾時刻」ゲート

■ なぜ必要か（2026-12-09 に判明した実害）
note_daily_post.yml は JST 8:03 の cron 1本で動かしていた。2026-09 時点の着弾は
JST 9:48〜10:46 だったので「着弾時刻はリーチをほぼ左右しない・窓方式は欠品を作る」
として据え置いていたが、その前提が2つとも崩れた。

1) GitHub の schedule 遅延が4〜24時間に伸びた。12月の実着弾（JST）:
   12/01 20:40 / 12/03 03:06（12/02分が翌日に）/ 12/04 07:02 / 12/04 20:29（1日2本）/
   12/05 13:12 / 12/06 12:50 / 12/07 13:08 / 12/08 17:06 / 12/09 16:36
   → 12/02 は0本・12/04 は2本。ワークフローのコメントに書いてあった
     「日付をまたぎ始めたら変える」条件にそのまま当たった。
2) スキは時刻で決まっていた。外部スキ（自分のスキを除く）の公開24時間以内平均、
   直近110本（2026-08-20〜12-09）:
     8時台0.5 / 9時台2.1 / 10時台1.11 / 11時台1.15 / 12時台1.42 / 13時台1.0 /
     14時台0.33 / 15時以降0（6本すべて0）/ 0〜7時0
   外部スキは新着タグフィードを回る note の書き手が公開直後に押す
   （[[project-note-likes]]）。夕方・深夜に出すとその人たちの目に入らない。
   12月の9本は6本が窓の外に落ちて全部0スキだった。

■ 対策
Threads と同じ型（threads/threads_slot.py）。cron は30分おきに終日打ち、投稿するかは
このモジュールが JST の実時刻で決める。窓の手前に起動した回は窓の頭まで待つ。
GitHub は高頻度 schedule を間引いて1日4〜7回しか起動しないが、待ちを入れれば
窓（5時間）を素通りする日はほぼ無い。

「今日もう出したか」は note の公開API（creators/taitan_118/contents）の最新記事の
publishAt で見る。手動投稿も数えられ、ログCSVの書き戻し遅れにも影響されない。
API が取れないときだけ data/note_auto_post_log.csv の成功行で代用する。

それでも窓を外し続けたとき（最後の公開から STALE_HOURS 超）は、窓の外でも出す。
スキは付かないが、PVの95%以上は既存記事の検索流入なので、記事自体は出たほうが得。

標準ライブラリだけで動くので setup-python / pip install より前に置ける。
  python3 note_slot.py --check
"""

import argparse
import csv
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE_DIR, "data", "note_auto_post_log.csv")
CREATOR = "taitan_118"

# 投稿してよい JST の時間帯。9〜13時台が外部スキ1.0〜2.1、14時台で0.33に落ちる。
WINDOW = ("09:00", "13:59")
# 窓の手前に起動した回はここまで待つ（9時台がいちばん強い）。
WAIT_TARGET = "09:20"
# ホストランナーのジョブ上限は6時間。待ちは5時間半までに抑える。
WAIT_LOOKAHEAD_MIN = 330
# 最後の公開からこれ以上空いたら、窓の外でも出す（2日続けて0本を作らない）。
STALE_HOURS = 44


def jst_now():
    return datetime.now(timezone.utc).astimezone(JST)


def _to_jst(value):
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        # log_result は datetime.now().isoformat()（naive）で書く。CI ランナーは UTC。
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(JST)


def last_publish_from_api(timeout=20):
    url = f"https://note.com/api/v2/creators/{CREATOR}/contents?kind=note&page=1"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)["data"]
    times = [_to_jst(c.get("publishAt")) for c in data.get("contents", [])]
    times = [t for t in times if t]
    return max(times) if times else None


def last_publish_from_log(path=LOG_FILE):
    if not os.path.exists(path):
        return None
    latest = None
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if str(row.get("success")).strip() != "True" or not row.get("url"):
                continue
            t = _to_jst(row.get("posted_at"))
            if t and (latest is None or t > latest):
                latest = t
    return latest


def last_publish():
    try:
        t = last_publish_from_api()
        if t:
            return t, "note公開API"
    except Exception as e:  # noqa: BLE001 — 取れなければログで代用するだけ
        print(f"[GATE] 公開APIが取れない（{type(e).__name__}: {e}）→ 投稿ログで代用")
    return last_publish_from_log(), "投稿ログ"


def in_window(now_jst):
    hm = now_jst.strftime("%H:%M")
    return WINDOW[0] <= hm <= WINDOW[1]


def decide(last_pub, now_jst):
    """(should_post, wait_sec, reason) を返す。"""
    stamp = now_jst.strftime("%Y-%m-%d %H:%M JST")
    if last_pub and last_pub.date() == now_jst.date():
        return False, 0, f"本日は {last_pub:%H:%M} に公開済み"

    if in_window(now_jst):
        return True, 0, f"{stamp} は投稿窓（{WINDOW[0]}-{WINDOW[1]}）"

    hh, mm = map(int, WAIT_TARGET.split(":"))
    target = now_jst.replace(hour=hh, minute=mm, second=0, microsecond=0)
    wait = (target - now_jst).total_seconds()
    if 0 < wait <= WAIT_LOOKAHEAD_MIN * 60:
        return True, int(wait), f"{stamp} は窓の手前 → {WAIT_TARGET} まで {int(wait) // 60}分待って投稿"

    gap_h = (now_jst - last_pub).total_seconds() / 3600 if last_pub else None
    if now_jst.strftime("%H:%M") > WINDOW[1] and (gap_h is None or gap_h >= STALE_HOURS):
        gap = f"{gap_h:.0f}時間" if gap_h is not None else "不明"
        return True, 0, f"{stamp} は窓の外だが最後の公開から{gap}空いた → 欠品を避けて投稿"

    return False, 0, f"{stamp} は投稿窓（{WINDOW[0]}-{WINDOW[1]}）の外"


def main():
    ap = argparse.ArgumentParser(description="Note 投稿ウィンドウ判定")
    ap.add_argument("--check", action="store_true", help="判定結果を表示")
    ap.parse_args()

    now = jst_now()
    last_pub, src = last_publish()
    should, wait_sec, reason = decide(last_pub, now)
    last = f"{last_pub:%m/%d %H:%M}（{src}）" if last_pub else f"不明（{src}）"
    print(f"[GATE] should_post={str(should).lower()} wait_sec={wait_sec} 最終公開={last} :: {reason}")

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"should_post={str(should).lower()}\n")
            f.write(f"wait_sec={wait_sec}\n")
            f.write(f"reason={reason}\n")


if __name__ == "__main__":
    main()
