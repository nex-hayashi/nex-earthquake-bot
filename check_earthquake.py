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


def load_state():
    """
    状態ファイルの形式:
    {
      "notified": {
        "2026/11/27 13:40:00": {"location_sent": true},
        ...
      }
    }
    """
    if not os.path.exists(STATE_FILE):
        print("状態ファイルがありません（初回起動時は正常です）")
        return {"notified": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "notified" not in data:
            data["notified"] = {}
        return data
    except Exception as e:
        print("状態の読み込みに失敗:", e)
        return {"notified": {}}


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def prune_old_entries(state: dict, now: datetime):
    notified = state.get("notified", {})
    kept = {}
    for time_str, info in notified.items():
        try:
            occurred_at = parse_jst(time_str)
        except ValueError:
            continue
        if (now - occurred_at).total_seconds() <= MAX_LOOKBACK_SECONDS:
            kept[time_str] = info
    state["notified"] = kept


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

    state = load_state()
    now = datetime.now(JST)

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

    sent_count = 0

    for time_str, info in sorted(groups.items(), key=lambda kv: kv[0]):
        if info["max_scale"] < THRESHOLD_SCALE:
            continue
        try:
            occurred_at = parse_jst(time_str)
        except ValueError:
            continue
        if (now - occurred_at).total_seconds() > MAX_LOOKBACK_SECONDS:
            continue

        place = info["place"]
        scale_label = scale_to_label(info["max_scale"])
        already = state["notified"].get(time_str)

        if already is None:
            place_text = place or "震源地情報を確認中"
            message = (
                "🚨地震発生🚨\n"
                f"震源地: {place_text}\n"
                f"最大震度: {scale_label}\n"
                f"発生時刻: {time_str}\n\n"
                "各自、安否をこのグループに報告してください。"
            )
            if send_line_message(message):
                state["notified"][time_str] = {"location_sent": bool(place)}
                sent_count += 1

        elif not already.get("location_sent") and place:
            message = (
                "📍震源地が判明しました📍\n"
                f"発生時刻: {time_str}\n"
                f"震源地: {place}\n"
                f"最大震度: {scale_label}"
            )
            if send_line_message(message):
                state["notified"][time_str]["location_sent"] = True
                sent_count += 1

    prune_old_entries(state, now)
    save_state(state)

    print(f"checked. sent={sent_count}")


if __name__ == "__main__":
    main()
