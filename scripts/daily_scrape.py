import argparse
import datetime
import html
import json
import os
import random
import re
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
TZ8 = datetime.timezone(datetime.timedelta(hours=8))

ANCHOR_HID = 814086
ANCHOR_TS_MS = 1798645000000  # ~2026-12-30 23:36 UTC+8

SUIT_MAP = {
    "s": ("♠", "suit-black"),
    "c": ("♣", "suit-black"),
    "h": ("♥", "suit-red"),
    "d": ("♦", "suit-red"),
}


def fetch_page(hid, max_retries=5):
    url = f"https://pokerbankrolltracker.net/replayer/{hid}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    retries = 0
    rate_limit_hits = 0
    other_errors = 0
    while retries < max_retries:
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = r.read().decode("utf-8", errors="replace")
                return "OK", body, rate_limit_hits, other_errors
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                rate_limit_hits += 1
                wait = 5 * (2 ** retries)
                print(f"[{hid}] HTTP {e.code} rate limit, sleeping {wait}s...", flush=True)
                time.sleep(wait)
                retries += 1
            elif e.code == 404:
                return "HTTP_404", "", rate_limit_hits, other_errors
            else:
                other_errors += 1
                wait = 3 * (retries + 1)
                print(f"[{hid}] HTTP {e.code}, retrying in {wait}s...", flush=True)
                time.sleep(wait)
                retries += 1
        except Exception as e:
            other_errors += 1
            wait = 3 * (retries + 1)
            print(f"[{hid}] Error {e}, retrying in {wait}s...", flush=True)
            time.sleep(wait)
            retries += 1
    return "FAILED", "", rate_limit_hits, other_errors


def parse_rpstart(body):
    m = re.search(r"rpStart\(\s*(\d+)\s*,\s*'(\{.*?\})'\s*,\s*(\d+)\s*,", body, re.DOTALL)
    if not m:
        return None
    hid = int(m.group(1))
    raw_json = m.group(2)
    ts_ms = int(m.group(3))
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        data = json.loads(raw_json.replace("\\'", "'"))
    return hid, data, ts_ms


def probe_hand_dt(hid):
    status, body, _, _ = fetch_page(hid, max_retries=3)
    time.sleep(0.35)
    if status != "OK":
        return status, None
    if "This replay was set to private by the creator." in body:
        return "PRIVATE", None
    parsed = parse_rpstart(body)
    if not parsed:
        return "NO_RPSTART", None
    _, _, ts_ms = parsed
    dt = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=TZ8)
    return "OK", dt


def find_nearby_public(center_hid, max_offset=120):
    """Find a valid public hand near center_hid."""
    for step in range(0, max_offset + 1):
        for candidate in ([center_hid] if step == 0 else [center_hid + step, center_hid - step]):
            if candidate < 1:
                continue
            st, dt = probe_hand_dt(candidate)
            if st == "OK":
                return candidate, dt
    return None, None


def find_scan_start(target_start_dt, hint_hid=None):
    """Locate a HandID safely before target_start_dt using stepping + binary search."""
    cur_hid = hint_hid or ANCHOR_HID
    hid, dt = find_nearby_public(cur_hid)
    if hid is None:
        hid, dt = find_nearby_public(ANCHOR_HID)
    if hid is None:
        raise RuntimeError("Failed to find any valid public hand near anchor")

    print(f"Probe anchor: hid={hid}, dt={dt}", flush=True)

    # Step backward if we are after target_start_dt
    low_hid, low_dt = hid, dt
    high_hid, high_dt = None, None
    step = 200
    while low_dt >= target_start_dt:
        high_hid, high_dt = low_hid, low_dt
        next_guess = max(1, low_hid - step)
        n_hid, n_dt = find_nearby_public(next_guess, max_offset=150)
        if n_hid is None:
            break
        low_hid, low_dt = n_hid, n_dt
        print(f"Step back: hid={low_hid}, dt={low_dt}", flush=True)
        step = min(step * 2, 2000)

    # Step forward if we are way before target_start_dt
    if high_hid is None:
        step = 300
        while low_dt < target_start_dt:
            next_guess = low_hid + step
            n_hid, n_dt = find_nearby_public(next_guess, max_offset=150)
            if n_hid is None:
                # Reached end of existing hands
                break
            print(f"Step forward: hid={n_hid}, dt={n_dt}", flush=True)
            if n_dt >= target_start_dt:
                high_hid, high_dt = n_hid, n_dt
                break
            low_hid, low_dt = n_hid, n_dt
            step = min(step * 2, 2000)

    # Binary search between low_hid and high_hid to narrow start
    if high_hid is not None and high_hid - low_hid > 150:
        lo, hi = low_hid, high_hid
        while hi - lo > 120:
            mid = (lo + hi) // 2
            m_hid, m_dt = find_nearby_public(mid, max_offset=60)
            if m_hid is None:
                break
            print(f"Binary search: mid={m_hid}, dt={m_dt}", flush=True)
            if m_dt < target_start_dt:
                lo = m_hid
            else:
                hi = m_hid
        low_hid = max(1, lo - 30)

    return max(1, low_hid - 20)


def format_cards_html(cards_str):
    if not cards_str:
        return '<span class="muted">-</span>'
    parts = []
    i = 0
    s = cards_str.strip()
    while i < len(s):
        if i + 1 < len(s) and s[i + 1].lower() in SUIT_MAP:
            rank = html.escape(s[i].upper())
            suit_sym, suit_cls = SUIT_MAP[s[i + 1].lower()]
            parts.append(f'<span class="card {suit_cls}">{rank}{suit_sym}</span>')
            i += 2
        else:
            parts.append(f'<span class="card">{html.escape(s[i])}</span>')
            i += 1
    return " ".join(parts) if parts else '<span class="muted">-</span>'


def format_pot(pot):
    try:
        val = int(round(float(pot)))
        return f"{val:,}"
    except Exception:
        return html.escape(str(pot))


def build_hand_page_html(title, stakes_label, stakes_key, date_str, hands, private_skipped, show_blinds=False):
    hands_sorted = sorted(hands, key=lambda x: (x["ts_ms"], x["hid"]))
    total = len(hands_sorted)
    storage_key = f"pbt_progress_{stakes_key}_{date_str}"

    rows_html = []
    for idx, h in enumerate(hands_sorted, start=1):
        hid = h["hid"]
        url = f"https://pokerbankrolltracker.net/replayer/{hid}"
        time_hm = html.escape(h["time_hm"])
        g_type = html.escape(h["game_type"] or "-")
        seats = h["seats"]
        type_seats = f"{g_type} · {seats}人" if seats else g_type
        if show_blinds and h.get("sb") is not None and h.get("bb") is not None:
            type_seats = f"[{h['sb']}/{h['bb']}] {type_seats}"
        cards_html = format_cards_html(h.get("hero_cards", ""))
        pot_str = format_pot(h.get("pot", 0))

        row = f"""        <tr class="hand-row" data-hid="{hid}" data-url="{url}">
          <td class="col-idx" data-label="序号">#{idx}</td>
          <td class="col-time" data-label="时间">{time_hm}</td>
          <td class="col-hid" data-label="Hand-ID"><code>{hid}</code></td>
          <td class="col-type" data-label="类型/人数">{type_seats}</td>
          <td class="col-cards" data-label="Hero 底牌">{cards_html}</td>
          <td class="col-pot" data-label="Pot 底池">{pot_str}</td>
          <td class="col-seen js-only" data-label="已看">
            <label class="seen-wrap" title="标记已看">
              <input type="checkbox" class="seen-cb" data-hid="{hid}">
            </label>
          </td>
          <td class="col-fav js-only" data-label="收藏">
            <button type="button" class="fav-btn" data-hid="{hid}" title="收藏此局">☆</button>
          </td>
          <td class="col-open">
            <a href="{url}" target="_blank" rel="noopener" class="open-btn" data-hid="{hid}">打开</a>
          </td>
        </tr>"""
        rows_html.append(row)

    rows_joined = "\n".join(rows_html) if rows_html else (
        '<tr><td colspan="9" class="empty-msg">当日该级别暂无公开牌局</td></tr>'
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(title)}</title>
  <script>document.documentElement.classList.add('js-enabled');</script>
  <style>
    :root {{
      --bg: #f8fafc;
      --card-bg: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #2563eb;
      --primary-hover: #1d4ed8;
      --accent: #f59e0b;
      --seen-bg: #f1f5f9;
      --seen-text: #94a3b8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, "PingFang SC", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    .container {{ max-width: 1080px; margin: 0 auto; }}
    .nav-back {{
      display: inline-block;
      margin-bottom: 10px;
      color: var(--primary);
      text-decoration: none;
      font-size: 14px;
      font-weight: 500;
    }}
    .nav-back:hover {{ text-decoration: underline; }}
    .header {{
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 20px;
      margin-bottom: 14px;
      box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    }}
    .header h1 {{ margin: 0 0 6px 0; font-size: 20px; font-weight: 700; }}
    .summary-meta {{ color: var(--muted); font-size: 14px; }}
    .summary-meta strong {{ color: var(--text); }}

    .js-only {{ display: none; }}
    .js-enabled .js-only {{ display: revert; }}
    .js-enabled .toolbar.js-only {{ display: flex; }}

    .toolbar {{
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 16px;
      margin-bottom: 14px;
      position: sticky;
      top: 8px;
      z-index: 20;
      box-shadow: 0 2px 6px rgba(0,0,0,0.06);
    }}
    .toolbar-left, .toolbar-right {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .btn-next {{
      background: var(--primary);
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 10px 16px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-next:hover {{ background: var(--primary-hover); }}
    .filter-group {{
      display: inline-flex;
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
    }}
    .filter-btn {{
      background: #fff;
      border: none;
      border-right: 1px solid var(--border);
      padding: 7px 12px;
      font-size: 13px;
      cursor: pointer;
      color: var(--text);
    }}
    .filter-btn:last-child {{ border-right: none; }}
    .filter-btn.active {{ background: #eff6ff; color: var(--primary); font-weight: 600; }}
    .btn-reset {{
      background: #fff;
      color: #ef4444;
      border: 1px solid #fecaca;
      border-radius: 8px;
      padding: 7px 12px;
      font-size: 13px;
      cursor: pointer;
    }}
    .btn-reset:hover {{ background: #fef2f2; }}
    .stats-badge {{
      font-size: 14px;
      font-weight: 600;
      background: #f1f5f9;
      padding: 6px 12px;
      border-radius: 8px;
    }}

    .table-wrap {{
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow-x: auto;
      box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      white-space: nowrap;
    }}
    th {{ background: #f8fafc; color: var(--muted); font-weight: 600; font-size: 13px; }}
    tr:last-child td {{ border-bottom: none; }}
    tr.hand-row:hover {{ background: #f8fafc; }}
    tr.hand-row.is-seen {{ background: var(--seen-bg); color: var(--seen-text); }}
    tr.hand-row.is-seen .card {{ opacity: 0.65; }}
    tr.hand-row.is-hidden {{ display: none; }}

    .card {{
      display: inline-block;
      padding: 1px 5px;
      border: 1px solid #cbd5e1;
      border-radius: 4px;
      background: #fff;
      font-weight: 700;
      font-size: 13px;
      margin-right: 2px;
    }}
    .suit-black {{ color: #0f172a; }}
    .suit-red {{ color: #dc2626; }}
    .muted {{ color: var(--muted); }}
    .seen-cb {{ width: 18px; height: 18px; cursor: pointer; accent-color: var(--primary); }}
    .fav-btn {{
      background: none; border: none; font-size: 18px; cursor: pointer;
      color: #94a3b8; padding: 2px 6px; line-height: 1;
    }}
    .fav-btn.is-fav {{ color: var(--accent); }}
    .open-btn {{
      display: inline-block; padding: 5px 12px; background: var(--primary); color: #fff;
      text-decoration: none; border-radius: 6px; font-size: 13px; font-weight: 500;
    }}
    .open-btn:hover {{ background: var(--primary-hover); }}
    .empty-msg {{ text-align: center; color: var(--muted); padding: 32px 16px; }}

    @media (max-width: 720px) {{
      body {{ padding: 10px; }}
      th {{ display: none; }}
      table, tbody, tr, td {{ display: block; width: 100%; }}
      tr.hand-row {{
        padding: 10px 12px; border-bottom: 1px solid var(--border);
        display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px;
      }}
      td {{ border: none; padding: 2px 0; width: auto; white-space: normal; }}
      .col-idx {{ font-weight: 700; }}
      .col-type {{ flex-basis: 100%; color: var(--muted); font-size: 13px; }}
      .col-pot {{ margin-right: auto; font-weight: 600; }}
      .col-open {{ margin-left: auto; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <a href="index.html" class="nav-back">← 返回每日汇总目录</a>
    <div class="header">
      <h1>{html.escape(title)}</h1>
      <div class="summary-meta">
        日期：<strong>{date_str} (UTC+8)</strong> ·
        级别：<strong>{html.escape(stakes_label)}</strong> ·
        公开牌局：<strong>{total}</strong> 局 ·
        当日区间跳过私密牌局：<strong>{private_skipped}</strong> 局（私密页不显示盲注级别）
      </div>
    </div>

    <div class="toolbar js-only" id="toolbar">
      <div class="toolbar-left">
        <button type="button" class="btn-next" id="btnNextUnseen">▶ 打开下一局未看</button>
        <div class="filter-group" id="filterGroup">
          <button type="button" class="filter-btn active" data-filter="all">全部</button>
          <button type="button" class="filter-btn" data-filter="unseen">只看未看</button>
          <button type="button" class="filter-btn" data-filter="fav">⭐ 只看收藏</button>
        </div>
      </div>
      <div class="toolbar-right">
        <span class="stats-badge" id="statsBadge">已看 0 / {total} · 收藏 0</span>
        <button type="button" class="btn-reset" id="btnReset">重置进度</button>
      </div>
    </div>

    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>时间 (UTC+8)</th>
            <th>Hand-ID</th>
            <th>游戏类型与人数</th>
            <th>Hero 底牌</th>
            <th>Pot 底池</th>
            <th class="js-only">已看</th>
            <th class="js-only">收藏</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody id="handList">
{rows_joined}
        </tbody>
      </table>
    </div>
  </div>

  <script>
    (function () {{
      var STORAGE_KEY = {json.dumps(storage_key)};
      var totalHands = {total};
      var currentFilter = "all";

      function loadState() {{
        try {{
          var raw = localStorage.getItem(STORAGE_KEY);
          if (!raw) return {{ seen: {{}}, fav: {{}} }};
          var parsed = JSON.parse(raw);
          return {{ seen: parsed.seen || {{}}, fav: parsed.fav || {{}} }};
        }} catch (e) {{
          return {{ seen: {{}}, fav: {{}} }};
        }}
      }}

      function saveState(state) {{
        try {{ localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); }} catch (e) {{}}
      }}

      var state = loadState();
      var rows = Array.prototype.slice.call(document.querySelectorAll("tr.hand-row"));
      var statsBadge = document.getElementById("statsBadge");

      function render() {{
        var seenCount = 0;
        var favCount = 0;
        rows.forEach(function (row) {{
          var hid = row.getAttribute("data-hid");
          var isSeen = !!state.seen[hid];
          var isFav = !!state.fav[hid];
          if (isSeen) seenCount++;
          if (isFav) favCount++;
          row.classList.toggle("is-seen", isSeen);
          var cb = row.querySelector(".seen-cb");
          if (cb) cb.checked = isSeen;
          var favBtn = row.querySelector(".fav-btn");
          if (favBtn) {{
            favBtn.classList.toggle("is-fav", isFav);
            favBtn.textContent = isFav ? "★" : "☆";
          }}
          var visible = true;
          if (currentFilter === "unseen" && isSeen) visible = false;
          if (currentFilter === "fav" && !isFav) visible = false;
          row.classList.toggle("is-hidden", !visible);
        }});
        if (statsBadge) {{
          statsBadge.textContent = "已看 " + seenCount + " / " + totalHands + " · 收藏 " + favCount;
        }}
      }}

      document.getElementById("handList").addEventListener("change", function (e) {{
        if (e.target && e.target.classList.contains("seen-cb")) {{
          var hid = e.target.getAttribute("data-hid");
          if (e.target.checked) state.seen[hid] = true;
          else delete state.seen[hid];
          saveState(state);
          render();
        }}
      }});

      document.getElementById("handList").addEventListener("click", function (e) {{
        var favBtn = e.target.closest ? e.target.closest(".fav-btn") : null;
        if (favBtn) {{
          var hid = favBtn.getAttribute("data-hid");
          if (state.fav[hid]) delete state.fav[hid];
          else state.fav[hid] = true;
          saveState(state);
          render();
          return;
        }}
        var openBtn = e.target.closest ? e.target.closest(".open-btn") : null;
        if (openBtn) {{
          var ohid = openBtn.getAttribute("data-hid");
          state.seen[ohid] = true;
          saveState(state);
          render();
        }}
      }});

      document.getElementById("filterGroup").addEventListener("click", function (e) {{
        var btn = e.target.closest ? e.target.closest(".filter-btn") : null;
        if (!btn) return;
        currentFilter = btn.getAttribute("data-filter") || "all";
        Array.prototype.forEach.call(
          document.querySelectorAll(".filter-btn"),
          function (b) {{ b.classList.toggle("active", b === btn); }}
        );
        render();
      }});

      document.getElementById("btnNextUnseen").addEventListener("click", function () {{
        for (var i = 0; i < rows.length; i++) {{
          var row = rows[i];
          var hid = row.getAttribute("data-hid");
          if (!state.seen[hid]) {{
            var url = row.getAttribute("data-url");
            state.seen[hid] = true;
            saveState(state);
            render();
            row.scrollIntoView({{ behavior: "smooth", block: "center" }});
            window.open(url, "_blank", "noopener");
            return;
          }}
        }}
        alert("太棒了，当前列表所有牌局都已看过！");
      }});

      document.getElementById("btnReset").addEventListener("click", function () {{
        if (confirm("确定要重置本设备上的已看和收藏进度吗？")) {{
          state = {{ seen: {{}}, fav: {{}} }};
          saveState(state);
          render();
        }}
      }});

      render();
    }})();
  </script>
</body>
</html>
"""


def build_index_html(manifest):
    items = sorted(manifest.get("days", []), key=lambda x: x["date"], reverse=True)
    cards = []
    for item in items:
        d = item["date"]
        c50 = item.get("count_50_100", 0)
        c100 = item.get("count_100_200", 0)
        c200 = item.get("count_200_400_plus", 0)
        priv = item.get("private_skipped", 0)
        f50 = f"poker_50_100_{d}.html"
        f100 = f"poker_100_200_{d}.html"
        f200 = f"poker_200_400_plus_{d}.html"
        cards.append(f"""      <div class="day-card">
        <div class="day-title">{html.escape(d)} <span class="tz-tag">UTC+8</span></div>
        <div class="day-meta">跳过私密牌局：{priv} 局</div>
        <div class="day-links">
          <a href="{f50}" class="stake-btn">50/100 级别 <span>({c50} 局)</span></a>
          <a href="{f100}" class="stake-btn stake-high">100/200 级别 <span>({c100} 局)</span></a>
          <a href="{f200}" class="stake-btn stake-ultra">200/400+ 级别 <span>({c200} 局)</span></a>
        </div>
      </div>""")

    cards_html = "\n".join(cards) if cards else '<p class="empty">暂无抓取记录</p>'
    updated_at = html.escape(manifest.get("updated_at", ""))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>PokerBankrollTracker 每日公开牌局汇总</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #2563eb;
      --high: #0f766e;
      --ultra: #7c3aed;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 20px 14px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
    }}
    .container {{ max-width: 760px; margin: 0 auto; }}
    .hero {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px;
      margin-bottom: 16px;
    }}
    .hero h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
    .hero p {{ margin: 0; color: var(--muted); font-size: 14px; }}
    .day-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 18px;
      margin-bottom: 12px;
      box-shadow: 0 1px 2px rgba(0,0,0,0.03);
    }}
    .day-title {{ font-size: 18px; font-weight: 700; margin-bottom: 4px; }}
    .tz-tag {{
      font-size: 12px; font-weight: 500; color: var(--muted);
      background: #f1f5f9; padding: 2px 6px; border-radius: 6px; vertical-align: middle;
    }}
    .day-meta {{ color: var(--muted); font-size: 13px; margin-bottom: 12px; }}
    .day-links {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .stake-btn {{
      display: inline-block;
      padding: 9px 16px;
      background: var(--primary);
      color: #fff;
      text-decoration: none;
      border-radius: 8px;
      font-size: 14px;
      font-weight: 600;
    }}
    .stake-btn.stake-high {{ background: var(--high); }}
    .stake-btn.stake-ultra {{ background: var(--ultra); }}
    .stake-btn span {{ opacity: 0.9; font-weight: 400; }}
    .footer {{ text-align: center; color: var(--muted); font-size: 12px; margin-top: 24px; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="hero">
      <h1>PokerBankrollTracker 每日公开牌局汇总</h1>
      <p>每天北京时间 00:30 自动抓取前一日 50/100、100/200 及 200/400+ 级别公开牌局</p>
    </div>
    <div class="days-list">
{cards_html}
    </div>
    <div class="footer">最近更新：{updated_at}</div>
  </div>
</body>
</html>
"""


def run_scrape_for_date(target_date, docs_dir, data_dir):
    dt_date = datetime.datetime.strptime(target_date, "%Y-%m-%d")
    start_dt = datetime.datetime(dt_date.year, dt_date.month, dt_date.day, 0, 0, 0, tzinfo=TZ8)
    end_dt = datetime.datetime(dt_date.year, dt_date.month, dt_date.day, 23, 59, 59, 999999, tzinfo=TZ8)

    state_path = os.path.join(data_dir, "state.json")
    hint_hid = ANCHOR_HID
    if os.path.exists(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
            hint_hid = st.get("last_hid", ANCHOR_HID)

    scan_start_hid = find_scan_start(start_dt, hint_hid=hint_hid)
    print(f"Scanning {target_date} starting from HandID {scan_start_hid}...", flush=True)

    seen_target_started = False
    private_during_target = 0
    private_pending = 0
    consecutive_after = 0
    last_valid_hid = scan_start_hid
    hands_50_100 = []
    hands_100_200 = []
    hands_200_400_plus = []
    high_stakes_set = {(200, 400), (300, 600), (500, 1000), (1000, 2000)}
    consecutive_empty = 0

    hid = scan_start_hid
    while True:
        status, body, _, _ = fetch_page(hid)
        if status == "OK":
            if "This replay was set to private by the creator." in body:
                consecutive_empty = 0
                if seen_target_started:
                    private_during_target += 1
                    private_pending += 1
            else:
                parsed = parse_rpstart(body)
                if not parsed:
                    consecutive_empty += 1
                    if consecutive_empty >= 150:
                        print(f"[{hid}] 150 consecutive empty pages, stopping.", flush=True)
                        break
                else:
                    consecutive_empty = 0
                    _, data, ts_ms = parsed
                    last_valid_hid = hid
                    dt = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=TZ8)
                    if start_dt <= dt <= end_dt:
                        seen_target_started = True
                        private_pending = 0
                        consecutive_after = 0

                        game = data.get("game", {})
                        sb = game.get("sb")
                        bb = game.get("bb")
                        g_type = f"{game.get('g', '')} {game.get('t', '')}".strip()
                        seats = game.get("seats", "")
                        hero_cards = ""
                        for pl in data.get("players", []):
                            if pl.get("n") == "Hero":
                                hero_cards = pl.get("c", "") or ""
                                break
                        won_vals = [
                            act.get("v", 0)
                            for act in data.get("actions", [])
                            if act.get("a") == "won" and isinstance(act.get("v"), (int, float))
                        ]
                        pot = max(won_vals) if won_vals else 0

                        rec = {
                            "hid": hid,
                            "ts_ms": ts_ms,
                            "time_hm": dt.strftime("%H:%M"),
                            "sb": sb,
                            "bb": bb,
                            "game_type": g_type,
                            "seats": seats,
                            "hero_cards": hero_cards,
                            "pot": pot,
                        }
                        if sb == 50 and bb == 100:
                            hands_50_100.append(rec)
                        elif sb == 100 and bb == 200:
                            hands_100_200.append(rec)
                        elif (sb, bb) in high_stakes_set:
                            hands_200_400_plus.append(rec)
                    elif dt > end_dt:
                        consecutive_after += 1
                        if consecutive_after >= 10:
                            print(f"[{hid}] 10 consecutive hands after {target_date}, stopping.", flush=True)
                            break
                    else:
                        consecutive_after = 0
        else:
            consecutive_empty += 1
            if consecutive_empty >= 150:
                print(f"[{hid}] 150 consecutive errors/404s, stopping.", flush=True)
                break

        hid += 1
        time.sleep(random.uniform(0.32, 0.45))

    private_skipped = max(0, private_during_target - private_pending)

    os.makedirs(docs_dir, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)

    html_50 = build_hand_page_html(
        f"PokerBankrollTracker 公开牌局汇总 · 50/100 ({target_date})",
        "50/100",
        "50_100",
        target_date,
        hands_50_100,
        private_skipped,
    )
    html_100 = build_hand_page_html(
        f"PokerBankrollTracker 公开牌局汇总 · 100/200 ({target_date})",
        "100/200",
        "100_200",
        target_date,
        hands_100_200,
        private_skipped,
    )
    html_200 = build_hand_page_html(
        f"PokerBankrollTracker 公开牌局汇总 · 200/400+ ({target_date})",
        "200/400+ (含 200/400、300/600、500/1000、1000/2000)",
        "200_400_plus",
        target_date,
        hands_200_400_plus,
        private_skipped,
        show_blinds=True,
    )

    with open(os.path.join(docs_dir, f"poker_50_100_{target_date}.html"), "w", encoding="utf-8") as f:
        f.write(html_50)
    with open(os.path.join(docs_dir, f"poker_100_200_{target_date}.html"), "w", encoding="utf-8") as f:
        f.write(html_100)
    with open(os.path.join(docs_dir, f"poker_200_400_plus_{target_date}.html"), "w", encoding="utf-8") as f:
        f.write(html_200)

    # Update state.json
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"last_hid": last_valid_hid, "last_date": target_date}, f, indent=2)

    # Update manifest.json and index.html
    manifest_path = os.path.join(data_dir, "manifest.json")
    manifest = {"days": [], "updated_at": ""}
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

    days = [d for d in manifest.get("days", []) if d["date"] != target_date]
    days.append({
        "date": target_date,
        "count_50_100": len(hands_50_100),
        "count_100_200": len(hands_100_200),
        "count_200_400_plus": len(hands_200_400_plus),
        "private_skipped": private_skipped,
    })
    manifest["days"] = sorted(days, key=lambda x: x["date"], reverse=True)
    manifest["updated_at"] = datetime.datetime.now(TZ8).strftime("%Y-%m-%d %H:%M:%S UTC+8")

    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    with open(os.path.join(docs_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(build_index_html(manifest))

    print(
        f"Done {target_date}: 50/100={len(hands_50_100)}, 100/200={len(hands_100_200)}, 200/400+={len(hands_200_400_plus)}, priv={private_skipped}",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="Target date YYYY-MM-DD in UTC+8 (default: yesterday)")
    parser.add_argument("--docs-dir", default="docs")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--rebuild-index-only", action="store_true")
    args = parser.parse_args()

    if args.rebuild_index_only:
        manifest_path = os.path.join(args.data_dir, "manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        with open(os.path.join(args.docs_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(build_index_html(manifest))
        return

    target_date = args.date
    if not target_date:
        target_date = (datetime.datetime.now(TZ8) - datetime.timedelta(days=1)).strftime("%Y-%m-%d")

    run_scrape_for_date(target_date, args.docs_dir, args.data_dir)


if __name__ == "__main__":
    main()
