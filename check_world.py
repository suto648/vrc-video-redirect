#!/usr/bin/env python3
"""
ワールドごとの「動画URL許可リスト」を調べる。

VRChat のワールドは、全体の許可リストとは別に最大10ホスト……と説明されているが、
実際の API では もっと多く 載っていることがある(カラオケワールドJPは22ホスト)。
このリストは認証なしで読める。ここに載っていないドメインを動画プレイヤーに入れると、
そのワールドの利用者は「信頼されていないURL」を自分でONにしない限り再生できない。

使い方:
    python check_world.py wrld_2054fa71-8e72-4c93-9040-f174f71fab2e
    python check_world.py <world_id> --host myserver.example.com
"""

import argparse
import json
import sys
import urllib.request

# Windows の既定コンソールは CP932。UTF-8 で書くと文字化けするので端末に合わせる。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

API = "https://api.vrchat.cloud/api/1"
UA = "vrc-video-redirect/1.0 (allowlist checker)"


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def matches(host, pattern):
    """VRChat の許可リストは *.example.com 形式のワイルドカードを使う。"""
    host = host.lower().lstrip(".")
    pattern = pattern.lower()
    if pattern.startswith("*."):
        suffix = pattern[2:]
        return host == suffix or host.endswith("." + suffix)
    return host == pattern


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("world_id")
    ap.add_argument("--host", help="このホストが許可されているか判定する")
    a = ap.parse_args()

    world = get(f"{API}/worlds/{a.world_id}")
    cfg = get(f"{API}/config")

    world_list = world.get("urlList") or []
    global_list = cfg.get("urlList") or []

    print(f"world  : {world.get('name')}  (by {world.get('authorName')})")
    print(f"visits : {world.get('visits'):,}")
    print()
    print(f"--- このワールド固有の許可リスト ({len(world_list)}) ---")
    for h in world_list:
        print("  " + h)
    print()
    print(f"--- VRChat 全体の許可リスト: {len(global_list)} ホスト ---")
    print("  (*.googlevideo.com 収録: "
          f"{'あり' if any('googlevideo' in h for h in global_list) else 'なし'})")

    if a.host:
        print()
        hits = [p for p in world_list + global_list if matches(a.host, p)]
        if hits:
            print(f"[OK] {a.host} は許可されている (一致: {', '.join(hits)})")
        else:
            print(f"[NG] {a.host} はどちらの許可リストにも無い。")
            print("     → 直接貼ると、各自が設定で「信頼されていないURL」をONに")
            print("       していない限り再生されない。")
            openredir = [h for h in world_list
                         if h.endswith("0cm.org") or "krnk" in h or "nicovrc" in h]
            if openredir:
                print(f"     → ただしこのワールドには {', '.join(openredir)} が載っている。")
                print("       オープンリダイレクタなら、そこを入口にして経由できる。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
