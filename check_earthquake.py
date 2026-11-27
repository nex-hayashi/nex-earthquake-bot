import os
import sys
import json
import time as time_module
from datetime import datetime, timezone, timedelta

import requests

CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_GROUP_ID = os.environ.get("LINE_GROUP_ID", "")

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
P2P_QUAKE_URL = "https://api.p2pquake.net/v2/history"
STATE_FILE = os.path.join(os.path.dirname(__file__), "state.json")

# 震度階級コード（P2P地震情報の scale 値） 45 = 震度5弱
THRESHOLD_SCALE = 45

# 初回稼働時などに、あまりに古い地震まで遡って通知しないための安全装置（24時間）
MAX_LOOKBACK_SECONDS = 24 * 60 * 60

JST = timezone(timedelta(hours=9))


def parse_jst(time_str: str):
    dt = datetime.strptime(time_str, "%Y/%m/%d %H:%M:%S")
    return dt.replace(tzinfo=JST)


def send_line_message(text: str) -> bool:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "to": LINE_GROUP_ID,
        "messages": [{"type": "text", "text": text}],
    }
    res = requests.post(LINE_PUSH_URL, headers=headers, data=json.dumps(payload))
    print("LINE push status:", res.status_code, res.text)
    return res.status_code == 200


def fetch_recent_earthquakes():
    params = {"codes": 551, "limit": 20}
    res = requests.get(P2P_QUAKE_URL, params=params, timeout=10)
    res.raise_for_status()
    return res.json()


def fetch_recent_earthquakes_with_retry(max_attempts=3, wait_seconds=3):
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fetch_recent_earthquakes()
        except Exception as e:
            last_error = e
            print(f"地震情報の取得に失敗（{attempt}/{max_attempts}回目）: {e}")
            if attempt < max_attempts:
                time_module.sleep(wait_seconds)
    raise last_error


def load_last_notified_time():
    if not os.path.exists(STATE_FILE):
        print("状態ファイルがありません（初回起動時は正常です）")
        return None
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return parse_jst(data["last_notified_time"])
    except Exception as e:
        print("状態の読み込みに失敗:", e)
        return None


def save_last_notified_time(time_str: str):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_notified_time": time_str}, f, ensure_ascii=False)


def scale_to_label(scale: int) -> str:
    mapping = {
        10: "震度1", 20: "震度2", 30: "震度3", 40: "震度4",
        45: "震度5弱", 50: "震度5強", 55: "震度6弱",
        60: "震度6強", 70: "震度7",
    }
    return mapping.get(scale, f"scale={scale}")


def main():
    if not CHANNEL_ACCESS_TOKEN or not LINE_GROUP_ID:
        print("LINE_CHANNEL_ACCESS_TOKEN または LINE_GROUP_ID が設定されていません")
        sys.exit(1)

    try:
        quakes = fetch_recent_earthquakes_with_retry()
    except Exception as e:
        print("地震情報の取得に最終的に失敗:", e)
        sys.exit(1)

    last_notified = load_last_notified_time()
    now = datetime.now(JST)

    # 同じ発生時刻の地震について、震度情報と震源地情報が別々のレコードで
    # 届くことがあるため、発生時刻ごとにグループ化して情報を合成する
    groups = {}
    for quake in quakes:
        eq = quake.get("earthquake", {})
        time_str = eq.get("time")
        if not time_str:
            continue
        groups.setdefault(time_str, {"max_scale": -1, "place": None})
        scale = eq.get("maxScale", -1)
        if scale is not None and scale > groups[time_str]["max_scale"]:
            groups[time_str]["max_scale"] = scale
        place = eq.get("hypocenter", {}).get("name")
        if place and not groups[time_str]["place"]:
            groups[time_str]["place"] = place

    candidates = []
    for time_str, info in groups.items():
        if info["max_scale"] < THRESHOLD_SCALE:
            continue
        try:
            occurred_at = parse_jst(time_str)
        except ValueError:
            continue

        if last_notified is not None and occurred_at <= last_notified:
            continue
        if (now - occurred_at).total_seconds() > MAX_LOOKBACK_SECONDS:
            continue

        candidates.append((occurred_at, time_str, info))

    candidates.sort(key=lambda c: c[0])

    notified = 0
    latest_time_str = None
    for occurred_at, time_str, info in candidates:
        place = info["place"] or "震源地情報を確認中"
        scale_label = scale_to_label(info["max_scale"])
        message = (
            "🚨地震発生🚨\n"
            f"震源地: {place}\n"
            f"最大震度: {scale_label}\n"
            f"発生時刻: {time_str}\n\n"
            "各自、安否をこのグループに報告してください。"
        )
        if send_line_message(message):
            notified += 1
            latest_time_str = time_str

    if latest_time_str:
        save_last_notified_time(latest_time_str)

    print(f"checked. notified={notified}")


if __name__ == "__main__":
    main()
