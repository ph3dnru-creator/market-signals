"""Discover recent uploads from the YouTube channels watched by Capital.

Prints JSON. This module never sends notifications or changes portfolio rules.
"""

import json
import re
import urllib.request


CHANNELS = {
    "SvyatoslavKonenkov": "Святослав Коненков",
    "TheRichestDee": "Богатейший Ди",
    "k-zyry": "Константин Зырянов",
}
USER_AGENT = "Mozilla/5.0 (Capital video monitor)"


def recent_videos(handle, limit=10):
    url = f"https://www.youtube.com/@{handle}/videos"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        page = response.read().decode("utf-8", "replace")
    durations = {}
    try:
        # Match only uploads, excluding recommendation links and channel trailers.
        data = json.JSONDecoder().raw_decode(page.split("var ytInitialData = ", 1)[1])[0]
        tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
        tab = next(t["tabRenderer"] for t in tabs if t.get("tabRenderer", {}).get("selected"))
        cards = tab["content"]["richGridRenderer"]["contents"]
        for card in cards:
            content = card.get("richItemRenderer", {}).get("content", {})
            video = content.get("lockupViewModel") or content.get("videoRenderer", {})
            vid = video.get("contentId") or video.get("videoId", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                continue
            stamp = re.search(r'"(?:text|simpleText)": "([0-9]+(?::[0-9]{2}){1,2})"', json.dumps(video))
            if stamp:
                durations[vid] = sum(int(t)*60**n for n,t in enumerate(reversed(stamp[1].split(":"))))
    except (ValueError, KeyError, IndexError, StopIteration, TypeError):
        durations.clear()
    ids = list(durations) or list(dict.fromkeys(re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', page)))
    if not ids:
        raise RuntimeError(f"No videos found for @{handle}; YouTube markup may have changed")
    return [{"id": video_id, "duration": durations.get(video_id, 0), "channel": CHANNELS[handle],
             "url": f"https://www.youtube.com/watch?v={video_id}"}
            for video_id in ids[:limit]]


def main():
    print(json.dumps({handle: recent_videos(handle) for handle in CHANNELS}, ensure_ascii=False))


if __name__ == "__main__":
    main()
