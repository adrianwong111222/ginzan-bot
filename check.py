"""銀山溫泉空房檢查：15 間旅館（13 間銀山 + 越後湯沢 松泉閣花月、Constellation），2 大人 1 晚，入住 2027-01-14 至 2027-01-18。
（Constellation 最少要住 2 晚，所以佢查 2 晚，入住 1/14–1/17。）

每間旅館查兩個地方（如果有）：
  協會網：銀山温泉観光協会嘅聯合訂房 nj-yoyaku.net
  官網：旅館自己官網「予約」掣用嘅訂房系統
兩邊房數唔一樣，所以兩邊都查。

有新空房就 send Telegram；每日 send 一次「仲喺度行緊」。
用法：
  python check.py                       正常跑
  python check.py --dry-run             唔 send，只 print
  python check.py --dates 2026-11-03    用其他日子測試（唔讀唔寫 state）
"""
import argparse
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

HKT = timezone(timedelta(hours=8))
DATES = [date(2027, 1, d) for d in range(14, 19)]  # 入住日，19 號退房
ADULTS = 2
HEARTBEAT_HOUR = 9  # 香港時間朝早 9 點後 send 每日報告
ERROR_ALERT_RUNS = 3  # 連續幾次出錯就即刻通知
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

# 協會網：https://www.ginzanonsen.jp/yado/ 每間嘅「予約」都用 nj-yoyaku.net
NJ_HOTELS = [
    ("仙峡の宿 銀山荘", "ginzanso"),
    ("古勢起屋別館", "kosekiya"),
    ("本館古勢起屋", "kosekikan"),
    ("滝と蕎麦の宿 瀧見館", "takimikan"),
    ("能登屋旅館", "notoya"),
    ("味とまごころの宿 昭和館", "showakan"),
    ("旅館 永澤平八", "nagasawa"),
    ("旅籠 いとうや", "itouya"),
    ("御宿 やなだ屋", "yanadaya"),
    ("藤屋", "fujiya"),
    ("旅館 松本", "matsumoto"),
]

# 官網：各旅館自己網站嘅訂房系統
BAN489_HOTELS = [  # reserve.489ban.net
    ("仙峡の宿 銀山荘", "ginzanso"),
    ("古勢起屋別館", "kosekiya"),
    ("本館古勢起屋", "kosekikan"),
    ("滝と蕎麦の宿 瀧見館", "takimikan"),
    ("能登屋旅館", "notoyaryokan"),
    ("御宿 やなだ屋", "yanadaya"),
    ("松泉閣 花月（越後湯沢）", "kagetu"),  # 唔係銀山溫泉，但同樣用 489ban
]
YS_BASE = "https://www.yado-sagashi.net/yoyaku/plan/"
YS_HOTELS = [  # yado-sagashi.net：(名, yid)；古山閣嘅新館 plan 當蔵の場
    ("古山閣", "0046353751453"),
    ("旅籠 いとうや", "4116550506152"),
]
HPDSP_HEIHACHI = ("旅館 永澤平八", "https://www.hpdsp.net/heihachi/hw/hwp3100/hww3101.do", "319755")
TABICHAT_FUJIYA = ("藤屋", "fujiyaginzan")
LIBERTY_SHOWAKAN = ("味とまごころの宿 昭和館", "cc5f559e549f4f2fac443b9673014a37",
                    "facility-db690034-b45f-46b5-84d1-3f8ba4b8f522")
# 旅館 松本 官網用 rwiths.net，連唔到，所以淨係查協會網
# 越後湯沢 Constellation：官網自己嘅 API；呢段日子最少住 2 晚，所以查 2 晚
CONSTELLATION = ("Constellation（越後湯沢）", "https://constellation-yuzawa.com/")
CONSTELLATION_NIGHTS = 2
CONSTELLATION_ROOMS = {"905016144": ("洋室・雪景色ツイン", 2), "905016143": ("和室・雪景色の畳の間", 3)}  # 房名、最多人數
HOTEL_COUNT = 15

WEEKDAY = "一二三四五六日"
OPEN_MARKS = {"○", "◎", "△"}


def fetch(url, data=None, headers=None, opener=None, tries=2):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={
                "User-Agent": UA, "Accept-Language": "ja", **(headers or {})})
            with (opener or urllib.request.build_opener()).open(req, timeout=30) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001 - 網絡錯誤重試
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"fetch failed: {url.split('?')[0]}: {last}")


def months_of(dates):
    out = {}
    for d in dates:
        out.setdefault((d.year, d.month), []).append(d)
    return out


def slot(hotel, source, d, info, url, room="", price=None):
    """price = 2 大人 1 晚嘅總價（円），唔知就 None。"""
    return {"hotel": hotel, "source": source, "date": d.isoformat(), "room": room,
            "info": info, "url": url, "price": price}


def yen(text):
    return int(re.sub(r"\D", "", text))


def room_slots(hotel, source, d, info, url, rooms):
    """rooms = {房型: 總價}；攞唔到房型就照報有房，房型留空。"""
    if not rooms:
        return [slot(hotel, source, d, info, url)]
    return [slot(hotel, source, d, info, url, room, price) for room, price in rooms.items()]


def add_room(rooms, room, price):
    """同一款房有幾個 plan，記最平嗰個。"""
    room = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", room)).strip()
    if room and (rooms.get(room) is None or (price is not None and price < rooms[room])):
        rooms[room] = price


def detail_rooms(label, fn, *args):
    """攞房型同價錢；失敗唔當出錯，照報有房。"""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001
        print(f"room detail failed for {label}: {e}", file=sys.stderr)
        return {}


def nj_rooms(code, d):
    h = fetch(f"https://www.nj-yoyaku.net/{code}/plan.aspx?TDT={d:%Y%m%d}&NZ={ADULTS}")
    rooms = {}
    for room, block in re.findall(r"<div class='pcont'><h4>(.*?)</h4>(.*?)(?=<div class='pcont'>|<div class='pfoot'>)",
                                  h, re.S):
        p = re.search(rf"{ADULTS}名利用時\s*([\d,]+)円", block)
        add_room(rooms, room, yen(p.group(1)) * ADULTS if p else None)
    if not rooms:  # 得一個 plan 嗰日會直接出 plan 詳細頁：標題係「plan 名 - 房型」
        title = re.search(r"<h\d[^>]*>[^<]* - ([^<]+)</h\d>", h)
        p = re.search(rf"{ADULTS}名利用時</div>\s*<div>([\d,]+)円", h)
        if title:
            add_room(rooms, title.group(1), yen(p.group(1)) * ADULTS if p else None)
    return rooms


def check_nj(name, code, dates):
    """協會網 nj-yoyaku：月曆每格 ○/△/×，有 onclick 即係可以訂。"""
    slots = []
    for (y, m), ds in months_of(dates).items():
        h = fetch(f"https://www.nj-yoyaku.net/{code}/re_calendar.ashx?TDT={y}{m:02d}01&NZ={ADULTS}")
        head = re.search(r"<h5>(\d{4})年(\d{1,2})月</h5>", h)
        if not head or (int(head.group(1)), int(head.group(2))) != (y, m):
            raise RuntimeError(f"calendar header not found for {y}-{m}")
        cells = {int(day): (attrs, mark.strip())
                 for attrs, day, mark in re.findall(r"<td class='\w+'([^>]*)>(\d+)<br />([^<]*)</td>", h)}
        for d in ds:
            if d.day not in cells:
                raise RuntimeError(f"day {d} missing from calendar")
            attrs, mark = cells[d.day]
            if "onclick" in attrs or mark in OPEN_MARKS:  # ※ 等冇得撳嘅格 = 未開放
                url = f"https://www.nj-yoyaku.net/{code}/plan.aspx?TDT={d:%Y%m%d}&NZ={ADULTS}"
                slots += room_slots(name, "協會網", d, mark, url, detail_rooms(name, nj_rooms, code, d))
                time.sleep(1)
    return slots


def check_489ban(name, code, dates):
    """官網 489ban：空室カレンダー JSON，一次俾 6 個月；每格有 icon：
    fa-circle 空室あり、fa-xmark 満室、fa-square-phone 要打電話、fa-minus 受付できません。"""
    base = f"https://reserve.489ban.net/client/{code}/0/plan/availability/"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    page = fetch(base + "daily", opener=opener, tries=1)  # 攞 session cookie
    first = min(dates)
    raw = fetch(f"{base}dailycalendar?year={first.year}&month={first.month}&planType=1",
                headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
                opener=opener, tries=1)
    try:
        data = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"not JSON: {raw[:150]!r}") from None
    cells = {}
    for i in range(12):
        month = data.get(str(i)) if isinstance(data, dict) else (data[i] if i < len(data) else None)
        if not month:
            break
        cap = re.search(r"(\d{4})\D+(\d{1,2})", str(month.get("calendarCaption", "")))
        if not cap:
            raise RuntimeError(f"bad caption: {str(month)[:150]!r}")
        y, m = int(cap.group(1)), int(cap.group(2))
        for week in month.get("data", []):
            for html in (week.values() if isinstance(week, dict) else week):
                html = str(html or "")
                day = re.search(r"\d+", re.sub(r"<[^>]+>", " ", html))
                if day:
                    cells[(y, m, int(day.group()))] = html
    slots = []
    for d in dates:
        html = cells.get((d.year, d.month, d.day))
        if html is None:
            raise RuntimeError(f"day {d} missing; sample cell: {next(iter(cells.values()), '')[:150]!r}")
        if re.search(r"fa-(circle|triangle)", html) and "fa-circle-xmark" not in html:
            rooms = detail_rooms(name, ban489_rooms, code, d, opener, page)
            slots += room_slots(name, "官網", d, "空室あり", base + "daily", rooms)
            time.sleep(2)
    return slots


def ban489_rooms(code, d, opener, page):
    """489ban plan 一覽（網頁用 AJAX 攞）：每款有得訂嘅房 + 「2名様1室利用時」每人價錢。"""
    plan_url = f"https://reserve.489ban.net/client/{code}/0/plan"
    adults = re.findall(r'name="guests\[(\d+)\]\[adult\]"', page)
    if not adults:  # 有啲頁冇人數揀，就去 plan 頁攞
        page = fetch(plan_url, opener=opener, tries=1)
        adults = re.findall(r'name="guests\[(\d+)\]\[adult\]"', page)
    csrf = re.search(r'name="csrf-token" content="([^"]+)"', page)
    if not adults or not csrf:
        raise RuntimeError("guest types / csrf token not found")
    split = [ADULTS - ADULTS // 2, ADULTS // 2] if len(adults) > 1 else [ADULTS]  # 男女各一
    q = [("date", d.isoformat()), ("checkout", (d + timedelta(days=1)).isoformat()), ("roomCount", 1)]
    q += [(f"guests[{gid}][adult]", n) for gid, n in zip(adults, split) if n]
    raw = fetch(f"https://reserve.489ban.net/client/{code}/0/planlist/search?{urllib.parse.urlencode(q)}",
                data=b"", opener=opener, tries=1,
                headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json",
                         "X-CSRF-TOKEN": csrf.group(1)})
    h = json.loads(raw).get("planList", "")
    rooms = {}
    for block in re.split(r'<dl class="webc_inner_single plan_room', h)[1:]:
        room = re.search(r"<dt>\s*<span>(.*?)</span>", block, re.S)
        p = re.search(r"利用時\s*\)\s*(?:<[^>]+>\s*)*([\d,]+)円", block)
        if room:
            add_room(rooms, room.group(1), yen(p.group(1)) * ADULTS if p else None)
    return rooms


def ys_rooms(yid):
    """yado-sagashi 計劃一覽：每個 plan/房 嘅 p 值同房名；冇 plan 就俾空 dict。"""
    h = fetch(f"{YS_BASE}index2.jsp?beg&all&yid={yid}")
    rooms, unknown = {}, set()
    plans = list(re.finditer(r"open2\('(\d+)',(\d+),'[^']*','(\d+)'", h))
    for mt in plans:
        p = int(mt.group(2))
        text = re.sub(r"<[^>]+>", "|", h[max(0, mt.start() - 1500):mt.start()])
        found = re.findall(r"([^|()（）]+?)\s*[(（](\d+)名～(\d+)名[)）]", text)
        if not found:
            unknown.add(p)
            continue
        room, lo, hi = found[-1]
        unknown.discard(p)
        if int(lo) <= ADULTS <= int(hi):
            rooms[p] = re.sub(r"\s+", " ", room).strip()
    for p in unknown - rooms.keys():  # 冇寫人數：照查，月曆用 pe=2 會話俾我哋知訂唔訂到
        rooms[p] = f"plan {p}"
    if not plans and "見つかりませんでした" not in h and "open2('" in h:
        raise RuntimeError("plan list changed: rooms not parsed")
    return rooms


def check_yado_sagashi(name, yid, dates):
    slots = []
    for p, room in ys_rooms(yid).items():
        hotel = "蔵の場（古山閣新館）" if ("新館" in room or "オーベルジュ" in room) else name
        for (y, m), ds in months_of(dates).items():
            h = fetch(f"{YS_BASE}plcal.jsp?y={yid}&p={p}&pe={ADULTS}&in={ds[0]:%Y/%m/%d}&cmfrm=1")
            if f"{y}年{m}月" not in h:
                raise RuntimeError(f"plan {p}: calendar {y}-{m} not shown")
            cells = {}
            for c in re.findall(r'<div class="callink">(.*?)</div>\s*</td>', h, re.S):
                day = re.search(r'cal_p_day">(\d+)<', c)
                if day:
                    cells[int(day.group(1))] = c
            for d in ds:
                c = cells.get(d.day)
                if c is None:
                    raise RuntimeError(f"plan {p}: day {d} missing")
                bg = re.search(r'cal_bg">([^<]*)<', c)
                bg = bg.group(1).strip() if bg else ""
                price = re.search(r"<b>([^<]*)</b>", c)
                if "openpl(" in c or re.search(r"\d+\s*室", bg):
                    each = re.sub(r"[^\d,]", "", price.group(1)) if price else ""
                    slots.append(slot(hotel, "官網", d, bg,
                                      f"{YS_BASE}plcal.jsp?y={yid}&p={p}&pe={ADULTS}&in={d:%Y/%m/%d}&cmfrm=1",
                                      room, yen(each) * ADULTS if each.strip(",") else None))  # 月曆價錢係每人
            time.sleep(1)
    return slots


def check_hpdsp(name, url, yad_no, dates):
    """官網 hpdsp（Jalan 官網系統）：用日子同人數搜尋，有 plan 即係有房。"""
    slots = []
    for d in dates:
        q = urllib.parse.urlencode({"yadNo": yad_no, "stayYear": d.year, "stayMonth": d.month,
                                    "stayDay": d.day, "stayCount": 1, "roomCount": 1,
                                    "adultNum": ADULTS, "roomCrack": f"{ADULTS}00000", "dateUndecided": 0})
        for attempt in range(2):  # 間中會俾一版唔完整嘅頁，再試一次
            h = fetch(f"{url}?{q}")
            none = "ご利用できるプランがない" in h
            n = len(re.findall(r"このプランの詳細・予約", h))
            if none or n:
                break
            time.sleep(5)
        else:
            raise RuntimeError(f"{d}: page format changed")
        if none:
            continue
        rooms = {}
        for link in re.findall(r'<a class="plan_list-detail_link".*?</a>', h, re.S):
            room = re.search(r'<p class="plan_list-title">(.*?)</p>', link, re.S)
            total = re.search(r'plan_list-price__sp-sum">\s*[￥¥]?\s*([\d,]+)', link)  # 合計（2 人）
            if room:
                add_room(rooms, room.group(1), yen(total.group(1)) if total else None)
        slots += room_slots(name, "官網", d, f"{n} 個 plan", f"{url}?{q}", rooms)
        time.sleep(1)
    return slots


def check_tabichat(name, code, dates):
    """官網 tabichat：calendar.json 淨係列出有得訂嘅日子。"""
    q = urllib.parse.urlencode({"from_date": min(dates).isoformat(), "to_date": max(dates).isoformat(),
                                "adults": ADULTS})
    data = json.loads(fetch(f"https://tabichat.jp/engine/api/v1/hotels/{code}/calendar.json?{q}",
                            headers={"Accept": "application/json"}))
    if "rates" not in data:
        raise RuntimeError(f"unexpected reply: {str(data)[:150]}")
    open_days = {r["date"]: r for r in data["rates"]}
    slots = []
    for d in dates:
        if d.isoformat() not in open_days:
            continue
        rooms = detail_rooms(name, tabichat_rooms, code, d)
        slots += room_slots(name, "官網", d, "", f"https://tabichat.jp/engine/hotels/{code}", rooms)
        time.sleep(1)
    return slots


def tabichat_rooms(code, d):
    """availabilities：rates 每個 = 一個有得訂嘅 plan + 房，total_price 係成間房嘅價。"""
    q = urllib.parse.urlencode({"checkin_date": f"{d:%Y/%m/%d}",
                                "checkout_date": f"{d + timedelta(days=1):%Y/%m/%d}",
                                "guests[][adults]": ADULTS})
    hotel = json.loads(fetch(f"https://tabichat.jp/engine/api/v1/hotels/{code}/availabilities?{q}",
                             headers={"Accept": "application/json"}))["hotel"]
    names = {r["id"]: r["name"] for r in hotel.get("hotel_rooms", [])}
    rooms = {}
    for r in hotel.get("rates", []):
        add_room(rooms, names.get(r.get("hotel_room_id"), f"room {r.get('hotel_room_id')}"),
                 r.get("total_price_cents") or None)
    return rooms


def check_liberty(name, site, facility, dates):
    """官網 liberty（新版 yado-sagashi）：搜尋 API，房嘅 status.isAvailable 已計埋人數。"""
    headers = {"X-Site-Code": site, "X-Facility-Code": facility, "Time-Zone-Offset": "-540",
               "Content-Type": "application/json-patch+json", "Accept": "application/json"}
    info = json.loads(fetch("https://webapi.site.reservation.liberty-service.com/api/booking/facility?api-version=1",
                            headers=headers))
    adult_id = next(t["id"] for t in info["personAgeTypes"] if t.get("isMain"))
    page = f"https://site.reservation.liberty-service.com/{site}/{facility}/search"
    slots = []
    for d in dates:
        n, o = int(f"{d:%Y%m%d}"), int(f"{d + timedelta(days=1):%Y%m%d}")
        body = {"checkInDate": n, "checkOutDate": o, "restNumber": 1, "roomNumber": 1,
                "guestsPerRoom": [{"personAgeTypeId": adult_id, "appDateId": n, "restIndex": 0,
                                   "roomGroupIndex": 0, "persons": ADULTS, "femalePersons": 1,
                                   "malePersons": ADULTS - 1}],
                "optionItems": [], "displayCheckInDate": n, "displayCheckOutDate": o, "dayUse": None}
        plans = json.loads(fetch(
            "https://webapi.site.reservation.liberty-service.com/api/booking/search"
            "?api-version=1&page=1&size=50&enabled=true",
            data=json.dumps(body).encode(), headers=headers))
        if not isinstance(plans, list):
            raise RuntimeError(f"unexpected reply: {str(plans)[:150]}")
        # 淨係查 1 晚，所以每款房得一格；appDateId 會係退房日（n+1），唔好用佢對日子
        rooms = {}
        for p in plans:
            for rm in p.get("rooms", []):
                for a in rm.get("appDatePrices", []):
                    if (a.get("status") or {}).get("isAvailable"):
                        total = a.get("totalPrice") or a.get("price")
                        add_room(rooms, rm["name"], int(total) if total else None)
        for room, price in sorted(rooms.items()):
            slots.append(slot(name, "官網", d, "", page, room, price))
        time.sleep(1)
    return slots


def check_constellation(name, base, dates):
    """官網 API（網頁 booking.html 用嘅）：availability 俾每款房嘅剩餘房數同總價；
    calendar 話邊日可以入住、住幾多晚。網頁兩樣都要啱先俾訂，我哋都一樣。"""
    api = base + "constellation-smartorder-api.php?"
    n = CONSTELLATION_NIGHTS
    checkins = [d for d in dates if d + timedelta(days=n - 1) <= max(dates)] or dates[:1]
    stays = {}  # (roomId, 入住日) -> 呢晚數可唔可以
    for rid in CONSTELLATION_ROOMS:
        q = {"action": "calendar", "roomId": rid, "startDate": min(checkins).isoformat(),
             "endDate": max(checkins).isoformat(), "adultCount": "1"}
        cal = json.loads(fetch(api + urllib.parse.urlencode(q)))
        if not cal.get("ok"):
            raise RuntimeError(f"calendar: {str(cal)[:150]}")
        for day in cal.get("dailyAvails", []):
            stays[(rid, day["date"])] = day.get("status") == "Avail" and n in day.get("availableNights", [])
        time.sleep(1)
    slots = []
    for d in checkins:
        if not any(stays.get((rid, d.isoformat())) for rid in CONSTELLATION_ROOMS):
            continue
        q = {"action": "availability", "checkIn": d.isoformat(), "checkOut": (d + timedelta(days=n)).isoformat(),
             "adultCount": ADULTS, "childCount": 0}
        data = json.loads(fetch(api + urllib.parse.urlencode(q)))
        if not data.get("ok"):
            raise RuntimeError(f"availability: {str(data)[:150]}")
        rooms = {}
        for r in data.get("roomRates", []):
            rid = str(r.get("roomId"))
            room, most = CONSTELLATION_ROOMS.get(rid, (r.get("roomName", rid), ADULTS))
            if (stays.get((rid, d.isoformat())) and ADULTS <= most and r.get("inventoryVerified")
                    and int(r.get("roomCount") or 0) >= 1 and int(r.get("totalAmount") or 0) > 0):
                add_room(rooms, room, int(r["totalAmount"]))
        for room, price in rooms.items():
            slots.append(slot(name, "官網", d, f"住 {n} 晚（價錢係 {n} 晚總價）", base + "booking.html", room, price))
        time.sleep(1)
    return slots


def check_all(dates):
    jobs = [(f"{n}（協會網）", check_nj, (n, c)) for n, c in NJ_HOTELS]
    jobs += [(f"{n}（官網）", check_489ban, (n, c)) for n, c in BAN489_HOTELS]
    jobs += [(f"{n}（官網）", check_yado_sagashi, (n, y)) for n, y in YS_HOTELS]
    jobs += [(f"{HPDSP_HEIHACHI[0]}（官網）", check_hpdsp, HPDSP_HEIHACHI),
             (f"{TABICHAT_FUJIYA[0]}（官網）", check_tabichat, TABICHAT_FUJIYA),
             (f"{LIBERTY_SHOWAKAN[0]}（官網）", check_liberty, LIBERTY_SHOWAKAN),
             (f"{CONSTELLATION[0]}（官網）", check_constellation, CONSTELLATION)]
    slots, errors = [], []
    for label, fn, args in jobs:
        try:
            slots += fn(*args, dates)
        except Exception as e:  # noqa: BLE001 - 一個壞咗唔好影響其他
            errors.append(f"{label}: {e}")
        time.sleep(1)
    unique = {}
    for s in slots:  # 同一間同一日同一款房，唔同 plan 只報一次，報最平嗰個
        old = unique.get(slot_key(s))
        if old is None or (s["price"] is not None and (old["price"] is None or s["price"] < old["price"])):
            unique[slot_key(s)] = s
    return list(unique.values()), errors


def fmt_date(iso):
    d = date.fromisoformat(iso)
    return f"{d.month}/{d.day}({WEEKDAY[d.weekday()]})"


def slot_key(s):  # 房型係 key 嘅一部分：同一日多咗款房都會通知；價錢唔係
    return f"{s['hotel']}|{s.get('source', '')}|{s['date']}|{s['room']}"


def room_line(s):
    room = s["room"] or "房型查唔到"
    price = f"{s['price']:,}円" if s.get("price") else "價錢查唔到"
    return f"- {room}：{price}"


def alert_text(slots, new_keys):
    lines = [f"銀山溫泉有房！（{ADULTS} 大人；冇寫就係住 1 晚；價錢係 {ADULTS} 人總價、最平嗰個 plan）", ""]
    order = sorted(slots, key=lambda s: (s["date"], s["hotel"], s.get("source", ""), s.get("price") or 0))
    groups = {}
    for s in order:
        if slot_key(s) in new_keys:
            groups.setdefault((s["date"], s["hotel"], s.get("source", ""), s["url"]), []).append(s)
    for (d, hotel, source, url), ss in groups.items():
        info = " ".join(sorted({s["info"] for s in ss if s["info"]}))
        lines.append(f"[新] {hotel}（{source}）入住 {fmt_date(d)} {info}".rstrip())
        lines += [room_line(s) for s in ss] + [url, ""]
    old = [s for s in order if slot_key(s) not in new_keys]
    if old:
        lines.append("之前 send 過、仲有房：")
        lines += [f"- {s['hotel']}（{s.get('source', '')}）{fmt_date(s['date'])} {room_line(s)[2:]}"
                  for s in old] + [""]
    lines.append("快啲去訂。")
    return "\n".join(lines)


def heartbeat_text(slots, errors, dates):
    span = f"{fmt_date(dates[0].isoformat())}–{fmt_date(dates[-1].isoformat())}" if dates else "-"
    lines = [
        "銀山溫泉 bot 仲喺度行緊。",
        f"每 15 分鐘查 {HOTEL_COUNT} 間（協會網 + 官網），入住 {span}，{ADULTS} 大人 1 晚。",
        f"而家有房：{len(slots)} 個" + ("（之前已經 send 過）" if slots else ""),
    ]
    if errors:
        lines += ["", "今次查唔到："] + [f"- {e}" for e in errors]
    return "\n".join(lines)


def send(text, dry_run):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_IDS", "").split(",") if c.strip()]
    if dry_run or not token or not chat_ids:
        print("----- (not sent) -----\n" + text + "\n----------------------")
        return
    parts, cur = [], ""
    for line in text.split("\n"):  # Telegram 每段最多 4096 字，太長就分幾段 send
        if cur and len(cur) + len(line) + 1 > 4000:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line[:4000]
    parts.append(cur)
    for chat_id in chat_ids:
        for part in parts:
            body = urllib.parse.urlencode({"chat_id": chat_id, "text": part,
                                           "disable_web_page_preview": "true"}).encode()
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    r.read()
                print(f"sent to {chat_id}")
            except Exception as e:  # noqa: BLE001 - 一個 chat 失敗照 send 其他
                print(f"telegram send failed for {chat_id}: {e}", file=sys.stderr)


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="唔 send Telegram")
    ap.add_argument("--dates", help="測試用入住日，逗號分隔，例如 2026-11-03,2026-11-04")
    args = ap.parse_args()

    now = datetime.now(HKT)
    if args.dates:
        dates = [date.fromisoformat(x.strip()) for x in args.dates.split(",")]
    else:
        dates = [d for d in DATES if d >= now.date()]
        if not dates:
            print("所有入住日已經過咗，唔再查。")
            return

    slots, errors = check_all(dates)
    print(f"{now:%Y-%m-%d %H:%M} HKT  slots={len(slots)}  errors={len(errors)}")
    for e in errors:
        print("ERROR", e, file=sys.stderr)

    if args.dates:  # 測試模式：有就 send，唔郁 state
        msg = alert_text(slots, {slot_key(s) for s in slots}) if slots else f"測試：{args.dates} 冇房。"
        if errors:
            msg += "\n\n今次查唔到：\n" + "\n".join(f"- {e}" for e in errors)
        send(msg, args.dry_run)
        return

    state = load_state()
    current = {slot_key(s) for s in slots}
    new_keys = current - set(state.get("seen", []))
    if new_keys:
        send(alert_text(slots, new_keys), args.dry_run)
    state["seen"] = sorted(current)

    state["error_runs"] = state.get("error_runs", 0) + 1 if errors else 0
    if state["error_runs"] == ERROR_ALERT_RUNS:
        send("銀山溫泉 bot：連續 3 次查唔到部分旅館，可能個網改咗：\n"
             + "\n".join(f"- {e}" for e in errors), args.dry_run)

    today = now.date().isoformat()
    if now.hour >= HEARTBEAT_HOUR and state.get("last_heartbeat") != today:
        send(heartbeat_text(slots, errors, dates), args.dry_run)
        state["last_heartbeat"] = today

    if not args.dry_run:
        save_state(state)


if __name__ == "__main__":
    main()
