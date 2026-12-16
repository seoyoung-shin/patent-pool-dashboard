import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

KST = timezone(timedelta(hours=9))
now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")

def fetch_daily_news(max_items=15):
    queries = [
        '"Access Advance" AND (HEVC OR VVC OR patent OR licensing OR pool OR video) when:7d',
        '("AV1" OR "AV2" OR "HEVC" OR "VVC") AND ("video codec" OR AOMedia OR JVET OR patent OR licensing OR royalty) when:7d'
    ]
    keywords_to_tag = ["Access Advance", "AV1", "AV2", "HEVC", "VVC"]
    keywords_to_tag = ["Access Advance", "MPEG LA", "Via LA", "AV1", "AV2", "HEVC", "VVC"]
    collected = []
    seen_titles = set()

    for q in queries:
        encoded_q = urllib.parse.quote(q)
        rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-US&gl=US&ceid=US:en"
        try:
            req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)

            for item in root.findall(".//item"):
                title_raw = item.findtext("title") or ""
                link = item.findtext("link") or ""
                pub_date_raw = item.findtext("pubDate") or ""
                source_name = item.findtext("source") or "Google News"

                clean_title = title_raw.rsplit(" - ", 1)[0].strip() if " - " in title_raw else title_raw.strip()
                norm_title = clean_title.lower()
                if not clean_title or norm_title in seen_titles:
                    continue
                seen_titles.add(norm_title)

                matched_tags = [kw for kw in keywords_to_tag if kw.lower() in norm_title]
                if not matched_tags:
                    matched_tags = ["Industry News"]

                try:
                    dt = parsedate_to_datetime(pub_date_raw)
                    pub_date_str = dt.strftime("%Y-%m-%d")
                    timestamp = dt.timestamp()
                except Exception:
                    pub_date_str = pub_date_raw[:16]
                    timestamp = 0

                collected.append({
                    "title": clean_title,
                    "link": link,
                    "source": source_name,
                    "date": pub_date_str,
                    "timestamp": timestamp,
                    "tags": matched_tags
                })
        except Exception as e:
            print(f"뉴스 수집 오류 ({q}): {e}")

    collected.sort(key=lambda x: x["timestamp"], reverse=True)
    return collected[:max_items]

if __name__ == "__main__":
    news_list = fetch_daily_news(max_items=15)
    output = {
        "updated_at": now_str,
        "articles": news_list
    }
    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"[{now_str}] news.json 갱신 완료 ({len(news_list)}건)")