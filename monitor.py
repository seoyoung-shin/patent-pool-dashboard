import json
import os
import re
import smtplib
from difflib import SequenceMatcher
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart


# 한국 시간(KST) 설정
KST = timezone(timedelta(hours=9))
today_str = datetime.now(KST).strftime("%Y-%m-%d")
now_time_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")

# ==========================================
# 1. 모니터링할 특허풀 설정 (특허풀 단위 그룹화)
# ==========================================
POOLS = [
    {
        "pool_id": "aa_vdp",
        "pool_name": "AA VDP",
        "org": "Access Advance",
        "targets": {
            "licensors": {
                "label": "Licensors",
                "type": "wp_list",
                "url": "https://accessadvance.com/vdp-pool-licensors/",
                "selector": "div.entry-content ol.wp-block-list > li"
            },
            "licensees": {
                "label": "Licensees",
                "type": "wp_list",
                "url": "https://accessadvance.com/vdp-pool-licensees/",
                "selector": "div.entry-content ol.wp-block-list > li"
            }
        }
    },
    {
        "pool_id": "aa_hevc",
        "pool_name": "AA HEVC",
        "org": "Access Advance",
        "targets": {
            "licensors": {
                "label": "Licensors",
                "type": "wp_list",
                "url": "https://accessadvance.com/hevc-advance-patent-pool-licensors/",
                "selector": "div.entry-content ol.wp-block-list > li"
            },
            "licensees": {
                "label": "Licensees",
                "type": "wp_list",
                "url": "https://accessadvance.com/hevc-advance-patent-pool-licensees/",
                "selector": "div.entry-content ol.wp-block-list > li"
            }
        }
    },
    {
        "pool_id": "aa_vvc",
        "pool_name": "AA VVC",
        "org": "Access Advance",
        "targets": {
            "licensors": {
                "label": "Licensors",
                "type": "wp_list",
                "url": "https://accessadvance.com/vvc-advance-patent-pool-list-of-licensors/",
                "selector": "div.entry-content ol.wp-block-list > li"
            },
            "licensees": {
                "label": "Licensees",
                "type": "wp_list",
                "url": "https://accessadvance.com/vvc-advance-patent-pool-licensees/",
                "selector": "div.entry-content ol.wp-block-list > li"
            }
        }
    },
    {
        "pool_id": "aa_vcl",
        "pool_name": "AA VCL",
        "org": "(MPEG LA/VIA LA)",
        "targets": {
            "licensors": {
                "label": "Licensors",
                "type": "viala_licensors",
                "url": "https://www.via-la.com/licensing-programs/hevc-vvc/#licensors",
                "selector": "div#licensors ul li"
            },
            "licensees": {
                "label": "Licensees",
                "type": "viala_licensees",
                "url": "https://www.via-la.com/licensing-programs/hevc-vvc/#licensees",
                "selector": "div#licensees ul li"
            }
        }
    },
    {
        "pool_id": "avanci_video",
        "pool_name": "Avanci Video",
        "org": "Avanci",
        "targets": {
            "licensors": {
                "label": "Licensors",
                "type": "img_alt",
                "url": "https://www.avanci.com/video/",
                "selector": "div.logos-licensor img"
            }
        }
    }
]

# ==========================================
# 표기 변경(Rename / Formatting) 감지 유틸리티
# ==========================================
def strip_meta_tag(text):
    """내부 뱃지 표기([[HEVC]])를 제외한 순수 회사명 추출"""
    if "[[" in text and text.endswith("]]"):
        return text.split(" [[", 1)[0].strip()
    return text.strip()

def normalize_company_name(name):
    """대소문자, 구두점, 일반 법인격 접미사를 제거해 핵심 사명 비교용 문자열 생성"""
    base = strip_meta_tag(name).lower()
    # 모회사 표기 제거
    base = re.sub(r'\(모회사:.*?\)', '', base)
    # 구두점/특수문자 공백 치환
    base = re.sub(r'[.,&/()\-–—\'\"’]+', ' ', base)
    # 흔한 법인격 접미사 제거
    suffixes = r'\b(inc|incorporated|corp|corporation|co|ltd|limited|llc|plc|gmbh|ag|sa|s a|nv|bv|ab|oy|kk|pte|srl|spa|sas|kg|kgaa)\b'
    base = re.sub(suffixes, ' ', base)
    return re.sub(r'\s+', ' ', base).strip()

def detect_renames(added_list, removed_list):
    """
    삭제된 항목과 추가된 항목을 비교하여 단순 표기 변경(예: KT CORP -> KT Corp.)이나
    유사 사명 변경을 자동 감지하여 분리함.
    반환: (순수 추가 리스트, 순수 삭제 리스트, 표기 변경 리스트 [{"from": ..., "to": ...}])
    """
    if not added_list or not removed_list:
        return sorted(added_list), sorted(removed_list), []

    unmatched_added = list(added_list)
    unmatched_removed = list(removed_list)
    renamed = []

    # 1단계: 정규화된 핵심 사명이 완전히 일치하는 경우 (예: KT CORP <-> KT Corp., Inc <-> Inc.)
    for rem in list(unmatched_removed):
        norm_rem = normalize_company_name(rem)
        if not norm_rem:
            continue
        for add in list(unmatched_added):
            if norm_rem == normalize_company_name(add):
                renamed.append({"from": rem, "to": add})
                unmatched_removed.remove(rem)
                unmatched_added.remove(add)
                break

    # 2단계: 한쪽이 다른 쪽을 포함하거나 문자열 유사도가 매우 높은 경우 (0.72 이상)
    for rem in list(unmatched_removed):
        norm_rem = normalize_company_name(rem)
        if len(norm_rem) < 3:
            continue
        best_match = None
        best_score = 0.0

        for add in unmatched_added:
            norm_add = normalize_company_name(add)
            if len(norm_add) < 3:
                continue

            # 앞부분 핵심 단어가 같거나 포함 관계인지 체크
            if norm_rem in norm_add or norm_add in norm_rem:
                score = 0.85
            else:
                score = SequenceMatcher(None, norm_rem, norm_add).ratio()

            if score > best_score:
                best_score = score
                best_match = add

        if best_match and best_score >= 0.72:
            renamed.append({"from": rem, "to": best_match})
            unmatched_removed.remove(rem)
            unmatched_added.remove(best_match)

    renamed.sort(key=lambda x: x["to"])
    return sorted(unmatched_added), sorted(unmatched_removed), renamed

# ==========================================
# 크롤링 함수
# ==========================================
def scrape_target(page, tinfo):
    url = tinfo["url"]
    selector = tinfo["selector"]
    scrape_type = tinfo.get("type", "wp_list")

    page.goto(url, wait_until="networkidle", timeout=60000)

    if scrape_type == "viala_licensees":
        try:
            tab_btn = page.locator("a[href='#licensees'], [data-tab='licensees']").first
            if tab_btn.count() > 0:
                tab_btn.click(force=True)
                page.wait_for_timeout(1500)
        except Exception:
            pass

    page.wait_for_selector(selector, state="attached", timeout=15000)

    if scrape_type == "wp_list":
        return page.evaluate("""(sel) => {
            const items = document.querySelectorAll(sel);
            const companies = [];
            const sub_entries = [];

            items.forEach(li => {
                const clone = li.cloneNode(true);
                clone.querySelectorAll('ul, ol').forEach(sub => sub.remove());
                const mainText = clone.innerText.replace(/\\s+/g, ' ').trim();

                if (mainText) {
                    companies.push(mainText);
                    li.querySelectorAll('ul > li, ol > li').forEach(sub => {
                        const subTxt = sub.innerText.replace(/\\s+/g, ' ').trim();
                        if (subTxt) {
                            sub_entries.push(`${subTxt} (모회사: ${mainText})`);
                        }
                    });
                }
            });
            return { companies, sub_entries, sub_type: "affiliate" };
        }""", selector)

    elif scrape_type == "viala_licensors":
        return page.evaluate("""(sel) => {
            const items = document.querySelectorAll(sel);
            const companies = [];
            const sub_entries = [];

            items.forEach(li => {
                const fullRawText = li.innerText.replace(/\\s+/g, ' ').trim();
                if (!fullRawText) return;
                const isTerminated = fullRawText.includes('*');

                const supEl = li.querySelector('sup');
                const supText = supEl ? supEl.innerText.trim() : '';

                const clone = li.cloneNode(true);
                clone.querySelectorAll('sup').forEach(s => s.remove());
                let name = clone.innerText.replace(/\\s+/g, ' ').replace(/[*†]+$/g, '').trim();
                if (!name) return;

                const metaSource = supText + fullRawText.slice(name.length);
                const badges = [];
                if (metaSource.includes('1')) badges.push('HEVC/VVC');
                if (metaSource.includes('2')) badges.push('HEVC');
                if (metaSource.includes('3')) badges.push('VVC');
                if (metaSource.includes('†')) badges.push('특허만료');

                const labelStr = badges.length > 0 ? `${name} [[${badges.join('|')}]]` : name;

                if (isTerminated) {
                    sub_entries.push(labelStr);
                } else {
                    companies.push(labelStr);
                }
            });
            return { companies, sub_entries, sub_type: "terminated" };
        }""", selector)

    elif scrape_type == "viala_licensees":
        return page.evaluate("""(sel) => {
            const items = document.querySelectorAll(sel);
            const companies = [];
            items.forEach(li => {
                const clone = li.cloneNode(true);
                clone.querySelectorAll('sup').forEach(s => s.remove());
                const name = clone.innerText.replace(/\\s+/g, ' ').replace(/[*†]+$/g, '').trim();
                if (name) companies.push(name);
            });
            return { companies, sub_entries: [], sub_type: "none" };
        }""", selector)

    elif scrape_type == "img_alt":
        return page.evaluate("""(sel) => {
            const imgs = document.querySelectorAll(sel);
            const companies = [];
            imgs.forEach(img => {
                let name = (img.getAttribute('alt') || '').replace(/\\s+/g, ' ').trim();
                if (!name) {
                    const src = img.getAttribute('src') || '';
                    const file = src.split('/').pop().split('.')[0];
                    name = file.replace(/^logo[-_]/i, '').replace(/[-_]/g, ' ').trim();
                }
                if (name) companies.push(name);
            });
            return { companies, sub_entries: [], sub_type: "none" };
        }""", selector)

# ==========================================
# 2. 과거 스냅샷(history.json) & 영구 변동이력(change_logs.json) 로드
# ==========================================
history_file = "history.json"
if os.path.exists(history_file):
    with open(history_file, "r", encoding="utf-8") as f:
        history = json.load(f)
else:
    history = {}

logs_file = "change_logs.json"
if os.path.exists(logs_file):
    with open(logs_file, "r", encoding="utf-8") as f:
        persistent_logs = json.load(f)
else:
    persistent_logs = {}

# ==========================================
# 3. 크롤링 실행 및 변동 분석
# ==========================================
dashboard_data = []
alert_items = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    page = context.new_page()

    for pool in POOLS:
        pid = pool["pool_id"]
        pname = pool["pool_name"]
        pool_result = {
            "pool_id": pid,
            "pool_name": pname,
            "org": pool["org"],
            "has_any_change": False,
            "targets": {}
        }

        for tkey, tinfo in pool["targets"].items():
            full_key = f"{pid}_{tkey}"
            if full_key not in history:
                history[full_key] = []
            if full_key not in persistent_logs:
                persistent_logs[full_key] = []

            print(f"수집 중: [{pname}] {tinfo['label']}...")
            try:
                scraped = scrape_target(page, tinfo)
                current_companies = scraped["companies"]
                current_subs = scraped["sub_entries"]
                sub_type = scraped["sub_type"]
            except Exception as e:
                print(f"  -> 오류 발생: {e}")
                last_rec = history[full_key][-1] if history[full_key] else {}
                current_companies = last_rec.get("companies", [])
                current_subs = last_rec.get("sub_entries", last_rec.get("affiliates", []))
                sub_type = "terminated" if tinfo.get("type") == "viala_licensors" else "affiliate"

            sub_tag_prefix = "[탈퇴]" if sub_type == "terminated" else "[계열사]"
            sub_short_name = "탈퇴" if sub_type == "terminated" else "계열사"

            # 오늘 날짜 스냅샷 저장 (같은 날 재실행 시 덮어쓰기)
            new_record = {
                "date": today_str,
                "companies": current_companies,
                "sub_entries": current_subs
            }
            if history[full_key] and history[full_key][-1]["date"] == today_str:
                history[full_key][-1] = new_record
            else:
                history[full_key].append(new_record)

            # 스냅샷은 최근 52주(1년)만 유지 (용량 관리)
            history[full_key] = history[full_key][-52:]

            # 직전 수집일 대비 원시 차이 계산
            if len(history[full_key]) >= 2:
                prev_rec = history[full_key][-2]
                prev_companies = prev_rec.get("companies", [])
                prev_subs = prev_rec.get("sub_entries", prev_rec.get("affiliates", []))
                prev_date = prev_rec["date"]
            else:
                prev_companies = current_companies
                prev_subs = current_subs
                prev_date = "최초 수집"

            raw_added_comp = list(set(current_companies) - set(prev_companies))
            raw_removed_comp = list(set(prev_companies) - set(current_companies))

            raw_added_sub = list(set(current_subs) - set(prev_subs))
            raw_removed_sub = list(set(prev_subs) - set(current_subs))

            # 표기/사명 변경 스마트 감지 분리
            added_comp, removed_comp, renamed_comp = detect_renames(raw_added_comp, raw_removed_comp)
            added_sub, removed_sub, renamed_sub = detect_renames(raw_added_sub, raw_removed_sub)

            net_diff = len(current_companies) - len(prev_companies)
            has_change = bool(added_comp or removed_comp or renamed_comp or added_sub or removed_sub or renamed_sub)

            # 영구 변동 이력(change_logs.json) 업데이트
            # 같은 날짜의 기존 로그가 있으면 먼저 제거 후, 오늘 변동이 있을 때만 최신 상태로 기록
            persistent_logs[full_key] = [log for log in persistent_logs[full_key] if log.get("date") != today_str]

            if has_change:
                pool_result["has_any_change"] = True
                persistent_logs[full_key].append({
                    "date": today_str,
                    "added_comp": added_comp,
                    "removed_comp": removed_comp,
                    "renamed_comp": renamed_comp,
                    "added_sub": added_sub,
                    "removed_sub": removed_sub,
                    "renamed_sub": renamed_sub,
                    "total": len(current_companies)
                })

                summary_parts = []
                if added_comp or removed_comp:
                    summary_parts.append(f"가입사 +{len(added_comp)} / -{len(removed_comp)}")
                if renamed_comp:
                    summary_parts.append(f"표기변경 {len(renamed_comp)}건")
                if added_sub or removed_sub or renamed_sub:
                    sub_cnt = len(added_sub) + len(removed_sub) + len(renamed_sub)
                    summary_parts.append(f"{sub_short_name} 변동 {sub_cnt}건")
                alert_items.append(
                    f"<li><strong>[{pname}] {tinfo['label']}</strong>: {' · '.join(summary_parts)}</li>"
                )

            # 대시보드 표시용 최신순 정렬 (영구 보존된 전체 이력)
            display_logs = list(reversed(persistent_logs[full_key]))

            pool_result["targets"][tkey] = {
                "label": tinfo["label"],
                "url": tinfo["url"],
                "count": len(current_companies),
                "sub_count": len(current_subs),
                "sub_type": sub_type,
                "sub_tag_prefix": sub_tag_prefix,
                "sub_short_name": sub_short_name,
                "prev_count": len(prev_companies),
                "prev_date": prev_date,
                "net_diff": net_diff,
                "has_change": has_change,
                "added_comp": added_comp,
                "removed_comp": removed_comp,
                "renamed_comp": renamed_comp,
                "added_sub": added_sub,
                "removed_sub": removed_sub,
                "renamed_sub": renamed_sub,
                "companies": current_companies,
                "sub_entries": current_subs,
                "change_logs": display_logs
            }

        dashboard_data.append(pool_result)

    browser.close()

# 스냅샷 & 영구 변동이력 파일 저장
with open(history_file, "w", encoding="utf-8") as f:
    json.dump(history, f, ensure_ascii=False, indent=2)

with open(logs_file, "w", encoding="utf-8") as f:
    json.dump(persistent_logs, f, ensure_ascii=False, indent=2)

# ==========================================
# 4. 대시보드 웹페이지(index.html) 생성
# ==========================================
def clean_display_text(text):
    if "[[" in text and text.endswith("]]"):
        base, meta = text.split(" [[", 1)
        tags = meta[:-2].split("|")
        return f"{base} ({', '.join(tags)})"
    return text

def format_badges(text):
    if "[[" in text and text.endswith("]]"):
        base, meta = text.split(" [[", 1)
        tags = meta[:-2].split("|")
        badge_html = ""
        for t in tags:
            if t == "HEVC/VVC":
                badge_html += "<span class='badge b-both'>HEVC/VVC</span>"
            elif t == "HEVC":
                badge_html += "<span class='badge b-hevc'>HEVC</span>"
            elif t == "VVC":
                badge_html += "<span class='badge b-vvc'>VVC</span>"
            elif t == "특허만료":
                badge_html += "<span class='badge b-exp'>특허만료</span>"
        return f"{base} {badge_html}"
    return text

alert_html = (
    f"<ul class='alert-list'>{''.join(alert_items)}</ul>"
    if alert_items
    else "<p style='margin:0; font-size:14px; color:#334155;'>전주 대비 신규 추가, 삭제 또는 표기 변경된 기업이 없습니다.</p>"
)

main_tabs_html = f"<button class='tab-btn active' onclick=\"openMainTab('overview', this)\">전체 요약 ({len(dashboard_data)})</button>"
for pdata in dashboard_data:
    dot = "<span class='dot-alert'></span>" if pdata["has_any_change"] else ""
    main_tabs_html += f"<button class='tab-btn' onclick=\"openMainTab('{pdata['pool_id']}', this)\">[{pdata['pool_name']}] {dot}</button>"

summary_cards_html = ""
for pdata in dashboard_data:
    rows = ""
    for tkey, tdata in pdata["targets"].items():
        diff_sign = "+" if tdata["net_diff"] > 0 else ""
        if tdata["net_diff"] != 0:
            pill_cls = "pill-up" if tdata["net_diff"] > 0 else "pill-down"
            pill_txt = f"{diff_sign}{tdata['net_diff']}"
        elif tdata["renamed_comp"]:
            pill_cls = "pill-ren"
            pill_txt = f"표기변경 {len(tdata['renamed_comp'])}"
        elif tdata["has_change"]:
            pill_cls = "pill-up"
            pill_txt = f"{tdata['sub_short_name']} 변동"
        else:
            pill_cls = "pill-same"
            pill_txt = "변동 없음"

        sub_note = f"<span style='font-size:12px; color:#64748b; margin-left:4px;'>({tdata['sub_short_name']} {tdata['sub_count']})</span>" if tdata["sub_count"] > 0 else ""
        rows += f"""
        <div class="s-row">
          <span class="s-label">{tdata['label']}</span>
          <div>
            <strong style="font-size:18px;">{tdata['count']}개사</strong>{sub_note}
            <span class="pill {pill_cls}" style="margin-left:6px;">{pill_txt}</span>
          </div>
        </div>
        """

    dot = "<span class='dot-alert'></span>" if pdata["has_any_change"] else ""
    summary_cards_html += f"""
    <div class="summary-card" onclick="openMainTabById('{pdata['pool_id']}')">
      <div class="s-top">
        <span class="s-name">[{pdata['pool_name']}] {dot}</span>
        <span style="font-size:12px; color:#64748b;">{pdata['org']}</span>
      </div>
      {rows}
      <div style="margin-top:14px; font-size:12px; color:#2563eb; text-align:right; font-weight:600;">상세 명단 및 이력 보기 →</div>
    </div>
    """

detail_panels_html = ""
for pdata in dashboard_data:
    pid = pdata["pool_id"]
    sub_btns_html = ""
    sub_panels_html = ""

    for idx, (tkey, tdata) in enumerate(pdata["targets"].items()):
        is_first = (idx == 0)
        active_cls = "active" if is_first else ""
        sub_dot = "<span class='dot-alert'></span>" if tdata["has_change"] else ""
        diff_sign = "+" if tdata["net_diff"] > 0 else ""
        pill_cls = "pill-up" if tdata["net_diff"] > 0 else ("pill-down" if tdata["net_diff"] < 0 else "pill-same")
        prefix = tdata["sub_tag_prefix"]

        sub_btns_html += f"""
        <button class="sub-btn {active_cls}" onclick="openSubTab('{pid}', '{pid}_{tkey}', this)">
          {tdata['label']} ({tdata['count']}개사) {sub_dot}
        </button>
        """

        added_tags = [f"<span class='tag tag-add'>+ {clean_display_text(c)}</span>" for c in tdata["added_comp"]] + \
                     [f"<span class='tag tag-aff-add'>+ {prefix} {clean_display_text(s)}</span>" for s in tdata["added_sub"]]
        added_html = "".join(added_tags) or "<span class='empty-txt'>신규 추가 기업 없음</span>"

        removed_tags = [f"<span class='tag tag-rem'>- {clean_display_text(c)}</span>" for c in tdata["removed_comp"]] + \
                       [f"<span class='tag tag-aff-rem'>- {prefix} {clean_display_text(s)}</span>" for s in tdata["removed_sub"]]
        removed_html = "".join(removed_tags) or "<span class='empty-txt'>목록 삭제 기업 없음</span>"

        renamed_tags = [f"<span class='tag tag-ren'>🔄 {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</span>" for r in tdata["renamed_comp"]] + \
                       [f"<span class='tag tag-ren'>🔄 {prefix} {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</span>" for r in tdata["renamed_sub"]]
        renamed_html = "".join(renamed_tags) or "<span class='empty-txt'>표기·사명 변경 없음</span>"

        if tdata["change_logs"]:
            log_rows = ""
            for log in tdata["change_logs"]:
                badges = "".join([f"<span class='tag tag-add'>+ {clean_display_text(c)}</span>" for c in log.get("added_comp", [])]) + \
                         "".join([f"<span class='tag tag-aff-add'>+ {prefix} {clean_display_text(s)}</span>" for s in log.get("added_sub", [])]) + \
                         "".join([f"<span class='tag tag-rem'>- {clean_display_text(c)}</span>" for c in log.get("removed_comp", [])]) + \
                         "".join([f"<span class='tag tag-aff-rem'>- {prefix} {clean_display_text(s)}</span>" for s in log.get("removed_sub", [])]) + \
                         "".join([f"<span class='tag tag-ren'>🔄 {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</span>" for r in log.get("renamed_comp", [])]) + \
                         "".join([f"<span class='tag tag-ren'>🔄 {prefix} {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</span>" for r in log.get("renamed_sub", [])])
                log_rows += f"<tr><td style='white-space:nowrap; font-weight:600;'>{log['date']}</td><td>{badges}</td><td style='white-space:nowrap;'>{log['total']}개사</td></tr>"
            history_table_html = f"""
            <div style="max-height: 280px; overflow-y: auto; border: 1px solid var(--border); border-radius: 10px; margin-bottom: 24px;">
              <table class="history-table" style="margin-bottom: 0;">
                <thead style="position: sticky; top: 0; z-index: 1;"><tr><th>수집일</th><th>변동 내역 (영구 누적)</th><th>정식 가입사 수</th></tr></thead>
                <tbody>{log_rows}</tbody>
              </table>
            </div>
            """
        else:
            history_table_html = "<p class='empty-txt' style='margin-bottom:24px;'>아직 기록된 주간 변동 이력이 없습니다. (다음 주 수집부터 영구 누적됩니다)</p>"

        company_items_html = "".join([
            f"<div class='company-item'><span style='color:#94a3b8; margin-right:6px;'>{i+1}.</span>{format_badges(c)}</div>"
            for i, c in enumerate(tdata["companies"])
        ])

        if tdata["sub_entries"]:
            if tdata["sub_type"] == "terminated":
                sub_section_title = f"🚫 탈퇴한 {tdata['label']} (Terminated · {tdata['sub_count']}개사 · 전체 카운트 제외)"
                sub_placeholder = "탈퇴 기업명 검색..."
                sub_bullet = "✕"
                sub_bullet_color = "#dc2626"
                sub_item_cls = "term-item"
            else:
                sub_section_title = f"🏢 계열사(Affiliates) 별도 목록 ({tdata['sub_count']}건 · 전체 카운트 제외)"
                sub_placeholder = "계열사 또는 모회사 검색..."
                sub_bullet = "◦"
                sub_bullet_color = "#2563eb"
                sub_item_cls = "aff-item"

            sub_items_html = "".join([
                f"<div class='company-item {sub_item_cls}'><span style='color:{sub_bullet_color}; margin-right:6px; font-weight:700;'>{sub_bullet}</span>{format_badges(s)}</div>"
                for s in tdata["sub_entries"]
            ])
            sub_section_html = f"""
            <div style="margin-top: 24px;">
              <div class="section-title">
                <span>{sub_section_title}</span>
                <input type="text" class="search-input" placeholder="{sub_placeholder}" onkeyup="filterList(this, 'sub_{pid}_{tkey}')">
              </div>
              <div class="company-grid" id="sub_{pid}_{tkey}" style="max-height: 260px;">
                {sub_items_html}
              </div>
            </div>
            """
        else:
            sub_section_html = ""

        sub_note_header = f" · {tdata['sub_short_name']} {tdata['sub_count']}건 별도" if tdata["sub_count"] > 0 else ""

        sub_panels_html += f"""
        <div id="{pid}_{tkey}" class="sub-panel-{pid} sub-panel {active_cls}">
          <div class="detail-header">
            <div>
              <h2 style="margin:0; font-size:20px;">[{pdata['pool_name']}] {tdata['label']}</h2>
              <a href="{tdata['url']}" target="_blank" style="font-size:12px; color:#2563eb; text-decoration:none;">원본 페이지 바로가기 ↗</a>
            </div>
            <div style="text-align:right;">
              <span style="font-size:26px; font-weight:800;">{tdata['count']}개사</span>
              <span class="pill {pill_cls}" style="margin-left:6px;">{diff_sign}{tdata['net_diff']}</span>
              <div style="font-size:12px; color:#64748b;">비교 기준: {tdata['prev_date']} ({tdata['prev_count']}개사{sub_note_header})</div>
            </div>
          </div>

          <div class="diff-grid-3">
            <div class="diff-box">
              <h4 style="color:var(--green-txt);">🟢 신규 추가 ({len(tdata['added_comp']) + len(tdata['added_sub'])}건)</h4>
              <div>{added_html}</div>
            </div>
            <div class="diff-box">
              <h4 style="color:var(--red-txt);">🔴 목록 삭제 ({len(tdata['removed_comp']) + len(tdata['removed_sub'])}건)</h4>
              <div>{removed_html}</div>
            </div>
            <div class="diff-box">
              <h4 style="color:#92400e;">🔄 표기·사명 변경 ({len(tdata['renamed_comp']) + len(tdata['renamed_sub'])}건)</h4>
              <div>{renamed_html}</div>
            </div>
          </div>

          <h3 class="section-title">📅 누적 주간 변동 이력 (영구 보관)</h3>
          {history_table_html}

          <div class="section-title">
            <span>📋 정식 {tdata['label']} 명단 ({tdata['count']}개사)</span>
            <input type="text" class="search-input" placeholder="정식 가입사 검색..." onkeyup="filterList(this, 'list_{pid}_{tkey}')">
          </div>
          <div class="company-grid" id="list_{pid}_{tkey}">
            {company_items_html}
          </div>

          {sub_section_html}
        </div>
        """

    detail_panels_html += f"""
    <div id="{pid}" class="tab-panel">
      <div class="detail-card">
        <div class="sub-tabs">{sub_btns_html}</div>
        {sub_panels_html}
      </div>
    </div>
    """

html_content = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>주간 특허풀 가입자 동향 대시보드</title>
  <style>
    :root {{
      --bg: #f1f5f9;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #2563eb;
      --green-bg: #dcfce7;
      --green-txt: #166534;
      --red-bg: #fee2e2;
      --red-txt: #991b1b;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      padding: 24px;
    }}
    .container {{ max-width: 1120px; margin: 0 auto; }}
    .header {{ display: flex; justify-content: space-between; align-items: flex-end; margin-bottom: 20px; flex-wrap: wrap; gap: 12px; }}
    .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; }}
    .header p {{ margin: 4px 0 0 0; font-size: 13px; color: var(--muted); }}
    .update-badge {{ background: var(--card); border: 1px solid var(--border); padding: 8px 14px; border-radius: 8px; font-size: 13px; color: #334155; }}

    .alert-banner {{ background: #eff6ff; border: 1px solid #bfdbfe; border-left: 5px solid var(--primary); border-radius: 10px; padding: 16px 20px; margin-bottom: 24px; }}
    .alert-title {{ font-weight: 700; font-size: 14px; color: #1e40af; margin-bottom: 6px; }}
    .alert-list {{ margin: 0; padding-left: 18px; font-size: 14px; color: #1e3a8a; line-height: 1.6; }}

    .tabs {{ display: flex; gap: 6px; overflow-x: auto; border-bottom: 2px solid var(--border); margin-bottom: 24px; }}
    .tab-btn {{
      background: transparent; border: none; padding: 12px 18px; font-size: 14px; font-weight: 600;
      color: var(--muted); cursor: pointer; border-bottom: 3px solid transparent; margin-bottom: -2px;
      white-space: nowrap; display: flex; align-items: center; gap: 6px; transition: all 0.15s;
    }}
    .tab-btn:hover {{ color: var(--text); background: rgba(255,255,255,0.6); border-radius: 8px 8px 0 0; }}
    .tab-btn.active {{ color: var(--primary); border-bottom-color: var(--primary); background: var(--card); border-radius: 8px 8px 0 0; }}
    .dot-alert {{ width: 7px; height: 7px; background: #ef4444; border-radius: 50%; display: inline-block; }}

    .tab-panel {{ display: none; }}
    .tab-panel.active {{ display: block; }}

    .sub-tabs {{ display: flex; gap: 8px; margin-bottom: 20px; background: #f1f5f9; padding: 6px; border-radius: 10px; width: fit-content; }}
    .sub-btn {{
      border: none; background: transparent; padding: 8px 16px; border-radius: 7px; font-size: 13px;
      font-weight: 700; color: var(--muted); cursor: pointer; display: flex; align-items: center; gap: 6px;
    }}
    .sub-btn.active {{ background: var(--card); color: var(--text); box-shadow: 0 1px 2px rgba(0,0,0,0.08); }}
    .sub-panel {{ display: none; }}
    .sub-panel.active {{ display: block; }}

    .summary-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); gap: 16px; }}
    .summary-card {{ background: var(--card); border-radius: 12px; padding: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.06); border: 1px solid var(--border); cursor: pointer; transition: transform 0.15s; }}
    .summary-card:hover {{ transform: translateY(-2px); box-shadow: 0 4px 12px rgba(0,0,0,0.08); }}
    .s-top {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 10px; margin-bottom: 12px; }}
    .s-name {{ font-weight: 800; font-size: 16px; display: flex; align-items: center; gap: 6px; }}
    .s-row {{ display: flex; justify-content: space-between; align-items: center; padding: 6px 0; }}
    .s-label {{ font-size: 14px; color: #475569; font-weight: 600; }}

    .pill {{ padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }}
    .pill-up {{ background: var(--green-bg); color: var(--green-txt); }}
    .pill-down {{ background: var(--red-bg); color: var(--red-txt); }}
    .pill-ren {{ background: #fef3c7; color: #92400e; }}
    .pill-same {{ background: #f1f5f9; color: var(--muted); }}

    .detail-card {{ background: var(--card); border-radius: 12px; padding: 24px; box-shadow: 0 1px 3px rgba(0,0,0,0.06); }}
    .detail-header {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 20px; flex-wrap: wrap; gap: 12px; }}
    .diff-grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 24px; }}
    .diff-box {{ background: #f8fafc; border: 1px solid var(--border); border-radius: 10px; padding: 14px; }}
    .diff-box h4 {{ margin: 0 0 10px 0; font-size: 14px; }}
    .tag {{ display: inline-block; padding: 5px 9px; border-radius: 6px; font-size: 12.5px; font-weight: 600; margin: 3px 4px 3px 0; line-height: 1.4; }}
    .tag-add {{ background: var(--green-bg); color: var(--green-txt); }}
    .tag-rem {{ background: var(--red-bg); color: var(--red-txt); }}
    .tag-ren {{ background: #fef3c7; color: #92400e; border: 1px solid #fde68a; }}
    .tag-aff-add {{ background: #ecfdf5; color: #047857; border: 1px dashed #34d399; }}
    .tag-aff-rem {{ background: #fff1f2; color: #be123c; border: 1px dashed #fb7185; }}
    .empty-txt {{ font-size: 13px; color: #94a3b8; }}

    .section-title {{ font-size: 15px; font-weight: 700; margin: 0 0 12px 0; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
    .history-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    .history-table th, .history-table td {{ padding: 10px 12px; text-align: left; border-bottom: 1px solid var(--border); }}
    .history-table th {{ background: #f8fafc; color: var(--muted); font-weight: 600; }}

    .search-input {{ padding: 8px 12px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 13px; width: 240px; }}
    .company-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 8px; background: #f8fafc; padding: 14px; border-radius: 10px; border: 1px solid var(--border); max-height: 400px; overflow-y: auto; }}
    .company-item {{ background: white; padding: 8px 10px; border-radius: 6px; font-size: 13px; border: 1px solid var(--border); line-height: 1.4; }}
    .aff-item {{ background: #f8fafc; border-style: dashed; color: #334155; }}
    .term-item {{ background: #fef2f2; border: 1px dashed #fca5a5; color: #7f1d1d; }}

    .badge {{ display: inline-block; font-size: 11px; font-weight: 700; padding: 1px 6px; border-radius: 4px; margin-left: 4px; vertical-align: middle; }}
    .b-both {{ background: #dbeafe; color: #1e40af; }}
    .b-hevc {{ background: #e0e7ff; color: #3730a3; }}
    .b-vvc {{ background: #f3e8ff; color: #6b21a8; }}
    .b-exp {{ background: #fef3c7; color: #92400e; }}

    @media (max-width: 820px) {{ .diff-grid-3 {{ grid-template-columns: 1fr; }} .search-input {{ width: 100%; }} }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1>📊 주간 특허풀 가입자 동향 대시보드</h1>
        <p>매주 월요일 오전 9시 자동 수집 · 전주 대비 신규 추가/삭제/표기변경 모니터링</p>
      </div>
      <div class="update-badge">최근 수집: <strong>{now_time_str}</strong></div>
    </div>

    <div class="alert-banner">
      <div class="alert-title">📢 금주 변동 발생 요약 (전주 대비)</div>
      {alert_html}
    </div>

    <div class="tabs">
      {main_tabs_html}
    </div>

    <div id="overview" class="tab-panel active">
      <div class="summary-grid">
        {summary_cards_html}
      </div>
    </div>

    {detail_panels_html}

    <!-- 일일 뉴스 섹션 -->
    <div style="background:#ffffff; border-radius:12px; padding:24px; box-shadow:0 1px 3px rgba(0,0,0,0.06); margin-top:24px; border:1px solid #e2e8f0;">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:12px;">
        <h2 style="margin:0; font-size:18px; color:#0f172a;">📰 최신 특허풀·코덱 뉴스 (매일 업데이트)</h2>
        <span id="news-updated-at" style="font-size:12px; color:#64748b;">뉴스 불러오는 중...</span>
      </div>
      <div id="news-container"></div>
    </div>
  </div>

  <script>
    function openMainTab(tabId, btn) {{
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.getElementById(tabId).classList.add('active');
      btn.classList.add('active');
    }}
    function openMainTabById(tabId) {{
      document.querySelectorAll('.tab-btn').forEach(btn => {{
        if (btn.getAttribute('onclick').includes("'" + tabId + "'")) openMainTab(tabId, btn);
      }});
    }}
    function openSubTab(poolId, subId, btn) {{
      document.querySelectorAll('.sub-panel-' + poolId).forEach(p => p.classList.remove('active'));
      btn.parentElement.querySelectorAll('.sub-btn').forEach(b => b.classList.remove('active'));
      document.getElementById(subId).classList.add('active');
      btn.classList.add('active');
    }}
    function filterList(input, listId) {{
      const keyword = input.value.toLowerCase();
      document.querySelectorAll('#' + listId + ' .company-item').forEach(item => {{
        item.style.display = item.innerText.toLowerCase().includes(keyword) ? '' : 'none';
      }});
    }}

    fetch('news.json?t=' + new Date().getTime())
      .then(res => res.json())
      .then(data => {{
        document.getElementById('news-updated-at').textContent = '기준: ' + data.updated_at;
        const container = document.getElementById('news-container');
        if (!data.articles || data.articles.length === 0) {{
          container.innerHTML = '<p style="color:#64748b; font-size:14px;">최근 7일간 수집된 관련 뉴스가 없습니다.</p>';
          return;
        }}
        container.innerHTML = data.articles.map(n => {{
          const tags = n.tags.map(t =>
            `<span style="display:inline-block; background:#eff6ff; color:#1d4ed8; font-size:11px; font-weight:600; padding:2px 8px; border-radius:999px; margin-right:6px;">#${{t}}</span>`
          ).join('');
          return `
            <div style="padding:14px 0; border-bottom:1px solid #e2e8f0;">
              <div style="margin-bottom:6px;">${{tags}}<span style="font-size:12px; color:#64748b;">${{n.source}} · ${{n.date}}</span></div>
              <a href="${{n.link}}" target="_blank" rel="noopener noreferrer" style="font-size:15px; font-weight:600; color:#0f172a; text-decoration:none; line-height:1.4;">${{n.title}} ↗</a>
            </div>
          `;
        }}).join('');
      }})
      .catch(() => {{
        document.getElementById('news-updated-at').textContent = '뉴스 데이터 준비 중';
      }});
  </script>
</body>
</html>
"""

with open("index.html", "w", encoding="utf-8") as f:
    f.write(html_content)

# ==========================================
# 5. 주간 현황 및 변동 내역 이메일 발송
# ==========================================
mail_sender = os.environ.get("MAIL_SENDER")
mail_password = os.environ.get("MAIL_PASSWORD")
mail_receiver = os.environ.get("MAIL_RECEIVER")

if mail_sender and mail_password and mail_receiver:
    print("이메일 리포트 발송 중...")
    
    # 1) 특허풀별 가입사 수 요약 테이블 생성
    summary_rows_html = ""
    for pdata in dashboard_data:
        for tkey, tdata in pdata["targets"].items():
            diff_val = tdata["net_diff"]
            if diff_val > 0:
                diff_str = f"<span style='color:#166534; font-weight:bold;'>+{diff_val}</span>"
            elif diff_val < 0:
                diff_str = f"<span style='color:#991b1b; font-weight:bold;'>{diff_val}</span>"
            elif tdata["has_change"]:
                diff_str = f"<span style='color:#92400e; font-weight:bold;'>변경</span>"
            else:
                diff_str = "<span style='color:#94a3b8;'>-</span>"

            sub_txt = f" ({tdata['sub_short_name']} {tdata['sub_count']})" if tdata["sub_count"] > 0 else ""
            summary_rows_html += f"""
            <tr>
              <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0;"><strong>[{pdata['pool_name']}]</strong> {tdata['label']}</td>
              <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; text-align:right;"><strong>{tdata['count']}개사</strong><span style="font-size:12px; color:#64748b;">{sub_txt}</span></td>
              <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; text-align:center;">{diff_str}</td>
            </tr>
            """

    # 2) 상세 변동 내역 섹션 생성
    detail_diff_html = ""
    for pdata in dashboard_data:
        for tkey, tdata in pdata["targets"].items():
            if tdata["has_change"]:
                prefix = tdata["sub_tag_prefix"]
                items = []
                for c in tdata["added_comp"]:
                    items.append(f"<li style='color:#166534;'>+ [신규] {clean_display_text(c)}</li>")
                for s in tdata["added_sub"]:
                    items.append(f"<li style='color:#047857;'>+ [신규] {prefix} {clean_display_text(s)}</li>")
                for c in tdata["removed_comp"]:
                    items.append(f"<li style='color:#991b1b;'>- [삭제] {clean_display_text(c)}</li>")
                for s in tdata["removed_sub"]:
                    items.append(f"<li style='color:#be123c;'>- [삭제] {prefix} {clean_display_text(s)}</li>")
                for r in tdata["renamed_comp"]:
                    items.append(f"<li style='color:#92400e;'>🔄 [변경] {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</li>")
                for r in tdata["renamed_sub"]:
                    items.append(f"<li style='color:#92400e;'>🔄 [변경] {prefix} {clean_display_text(r['from'])} → {clean_display_text(r['to'])}</li>")
                
                detail_diff_html += f"""
                <div style="margin-bottom:14px;">
                  <div style="font-weight:bold; font-size:14px; color:#1e293b; margin-bottom:4px;">[{pdata['pool_name']}] {tdata['label']}</div>
                  <ul style="margin:0; padding-left:18px; font-size:13px; line-height:1.6;">{''.join(items)}</ul>
                </div>
                """

    if not detail_diff_html:
        detail_diff_html = "<p style='font-size:13px; color:#64748b; margin:0;'>전주 대비 신규 추가, 삭제 또는 표기 변경된 기업이 없습니다.</p>"

    # 3) 이메일 본문 조립
    subject_tag = f"변동 {len(alert_items)}건 발생" if alert_items else "변동 없음"
    email_subject = f"[특허풀 동향] {today_str} 주간 가입자 현황 ({subject_tag})"
    dashboard_url = "https://seoyoung-shin.github.io/patent-pool-dashboard/"

    email_body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 640px; margin: 0 auto; color: #0f172a;">
      <h2 style="font-size: 18px; border-bottom: 2px solid #2563eb; padding-bottom: 10px;">📊 주간 특허풀 가입자 현황 리포트 ({today_str})</h2>
      
      <h3 style="font-size: 15px; margin-top: 20px; color: #1e40af;">1. 금주 변동 상세 내역</h3>
      <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px;">
        {detail_diff_html}
      </div>

      <h3 style="font-size: 15px; margin-top: 24px; color: #1e40af;">2. 특허풀별 가입사 현황 요약</h3>
      <table style="width: 100%; border-collapse: collapse; font-size: 13px; border: 1px solid #e2e8f0;">
        <thead>
          <tr style="background: #f1f5f9; color: #475569;">
            <th style="padding: 8px 12px; text-align: left; border-bottom: 1px solid #e2e8f0;">특허풀 / 구분</th>
            <th style="padding: 8px 12px; text-align: right; border-bottom: 1px solid #e2e8f0;">정식 가입사 수</th>
            <th style="padding: 8px 12px; text-align: center; border-bottom: 1px solid #e2e8f0;">전주 대비</th>
          </tr>
        </thead>
        <tbody>
          {summary_rows_html}
        </tbody>
      </table>

      <div style="margin-top: 24px; text-align: center;">
        <a href="{dashboard_url}" style="display: inline-block; background: #2563eb; color: #ffffff; text-decoration: none; padding: 10px 20px; border-radius: 6px; font-size: 13px; font-weight: bold;">대시보드에서 전체 명단 보기 →</a>
      </div>
      <p style="font-size: 11px; color: #94a3b8; margin-top: 20px; text-align: center;">수집 시각: {now_time_str}</p>
    </div>
    """

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = email_subject
        msg["From"] = mail_sender
        msg["To"] = mail_receiver
        msg.attach(MIMEText(email_body, "html", "utf-8"))

        receivers = [r.strip() for r in mail_receiver.split(",") if r.strip()]
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(mail_sender, mail_password)
            server.sendmail(mail_sender, receivers, msg.as_string())
        print("  -> 이메일 발송 성공!")
    except Exception as e:
        print(f"  -> 이메일 발송 실패: {e}")

print(f"[{today_str}] 완료: index.html, history.json, change_logs.json 갱신됨")