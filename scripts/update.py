#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取 Steam / Epic 的免费游戏与热门折扣，生成：

    site/data.json        看板数据（index.html 读取）
    site/card.svg         帖内卡片（论坛里用 <img> 引用）
    post-snippet.html     可直接粘贴到论坛帖子的代码

用法：
    python scripts/update.py

数据来源都是公开接口，不需要任何 API Key：
    - Epic  : store-site-backend-static.ak.epicgames.com/freeGamesPromotions
    - Steam : store.steampowered.com/api/featuredcategories
              store.steampowered.com/search/results（限时免费）
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import requests

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # 很旧的 Python 没有 tzdata
    TZ = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})

EPIC_API = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=zh-CN&country=CN&allowCountries=CN"
)
STEAM_CATEGORIES_API = "https://store.steampowered.com/api/featuredcategories?cc=cn&l=schinese"
STEAM_FREE_API = (
    "https://store.steampowered.com/search/results/?query&start=0&count=100"
    "&maxprice=free&specials=1&infinite=1&cc=cn&l=schinese"
)


# --------------------------------------------------------------------------
# 网络
# --------------------------------------------------------------------------


def _fetch(url: str, as_json: bool = True, timeout: int = 30, retries: int = 4):
    last = None
    for attempt in range(retries):
        try:
            resp = SESSION.get(url, timeout=timeout)
            resp.raise_for_status()
            return resp.json() if as_json else resp.text
        except Exception as exc:  # noqa: BLE001 - 失败就重试，最后抛出
            last = exc
            time.sleep(min(8, 1.5 * (attempt + 1) ** 1.6))
    raise RuntimeError(f"请求失败 {url}：{last}")


# --------------------------------------------------------------------------
# 时间 / 钱
# --------------------------------------------------------------------------


def parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def cn_datetime(dt: datetime) -> str:
    """把 UTC 时间转成北京时间显示。"""
    return dt.astimezone(TZ).strftime("%m-%d %H:%M")


def now_cn() -> datetime:
    return datetime.now(TZ)


def money(cents: int | None) -> str:
    if cents is None:
        return ""
    value = cents / 100
    text = f"{value:.2f}"
    if text.endswith(".00"):
        text = text[:-3]
    return "¥" + text


def until_text(value: str) -> str:
    """把 '12-30 00:00' 变成更口语的剩余时间。"""
    try:
        target = datetime.strptime(f"{now_cn().year}-{value}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    except ValueError:
        return value
    delta = target - now_cn()
    seconds = delta.total_seconds()
    if seconds <= 0:
        return "已结束"
    if seconds < 3600:
        return f"剩 {max(1, int(seconds // 60))} 分钟"
    if seconds < 86400:
        return f"剩 {int(seconds // 3600)} 小时"
    return f"剩 {int(seconds // 86400)} 天"


# --------------------------------------------------------------------------
# Epic
# --------------------------------------------------------------------------


def _epic_image(el: dict) -> str:
    images = el.get("keyImages") or []
    for want in ("DieselStoreFrontWide", "OfferImageWide", "OfferImageTall", "Thumbnail"):
        for img in images:
            if img.get("type") == want and img.get("url"):
                return img["url"]
    return ""


def _epic_url(el: dict) -> str:
    slug = (el.get("productSlug") or "").strip()
    if slug and slug != "[]" and not slug.startswith("["):
        return f"https://store.epicgames.com/zh-CN/p/{slug}"
    return "https://store.epicgames.com/zh-CN/free-games"


def _epic_item(el: dict, end: datetime) -> dict:
    title = (el.get("title") or "").strip() or "未知游戏"
    desc = (el.get("description") or "").strip()
    if desc == title:
        desc = ""
    return {
        "title": title,
        "desc": desc,
        "url": _epic_url(el),
        "image": _epic_image(el),
        "until": cn_datetime(end),
        "until_iso": end.isoformat(),
        "left": until_text(cn_datetime(end)),
    }


def fetch_epic() -> tuple[list[dict], list[dict]]:
    data = _fetch(EPIC_API)
    elements = (
        ((data.get("data") or {}).get("Catalog") or {})
        .get("searchStore", {})
        .get("elements")
        or []
    )
    now = datetime.now(timezone.utc)
    current: list[dict] = []
    upcoming: list[dict] = []
    seen: set[str] = set()

    for el in elements:
        promos = el.get("promotions") or {}
        for group in promos.get("promotionalOffers") or []:
            for offer in group.get("promotionalOffers") or []:
                start = parse_iso(offer.get("startDate"))
                end = parse_iso(offer.get("endDate"))
                pct = (offer.get("discountSetting") or {}).get("discountPercentage", 0)
                if not (start and end):
                    continue
                if start <= now < end and int(pct) == 0:
                    key = el.get("id") or el.get("title") or ""
                    if key in seen:
                        continue
                    seen.add(key)
                    current.append(_epic_item(el, end))

        for group in promos.get("upcomingPromotionalOffers") or []:
            for offer in group.get("promotionalOffers") or []:
                start = parse_iso(offer.get("startDate"))
                end = parse_iso(offer.get("endDate"))
                pct = (offer.get("discountSetting") or {}).get("discountPercentage", 0)
                if not (start and end) or start <= now or int(pct) != 0:
                    continue
                if start > now + timedelta(days=14):
                    continue  # 太远的先不管
                key = "up:" + (el.get("id") or el.get("title") or "")
                if key in seen:
                    continue
                seen.add(key)
                item = _epic_item(el, end)
                item["starts"] = cn_datetime(start)
                upcoming.append(item)

    current.sort(key=lambda x: x["until_iso"])
    upcoming.sort(key=lambda x: x["starts"])
    return current, upcoming


# --------------------------------------------------------------------------
# Steam
# --------------------------------------------------------------------------


def fetch_steam_free() -> list[dict]:
    """Steam 限时免费（-100%，原价 > 0），也就是“免费领取”。"""
    data = _fetch(STEAM_FREE_API)
    raw = data.get("results_html") or ""
    rows = re.split(r'(?=<a href="https://store\.steampowered\.com/app/)', raw)
    items: list[dict] = []
    seen: set[str] = set()

    for row in rows:
        m_id = re.search(r'data-ds-appid="(\d+)"', row)
        m_title = re.search(r'<span class="title">(.*?)</span>', row, re.S)
        m_disc = re.search(r'data-discount="(\d+)"', row)
        m_final = re.search(r'data-price-final="(\d+)"', row)
        if not (m_id and m_title and m_disc and m_final):
            continue
        if int(m_disc.group(1)) < 100 or int(m_final.group(1)) != 0:
            continue
        appid = m_id.group(1)
        if appid in seen:
            continue
        seen.add(appid)
        title = html.unescape(re.sub(r"<.*?>", "", m_title.group(1))).strip()
        m_img = re.search(r'<img src="([^"]+)"', row)
        items.append(
            {
                "id": appid,
                "title": title,
                "url": f"https://store.steampowered.com/app/{appid}/",
                "image": html.unescape(m_img.group(1)) if m_img else "",
                "until": "",
                "left": "限时免费",
            }
        )
    return items


def fetch_steam_deals(limit: int = 8) -> list[dict]:
    data = _fetch(STEAM_CATEGORIES_API)
    raw = ((data.get("specials") or {}).get("items")) or []
    items: list[dict] = []
    seen: set[int] = set()

    for it in raw:
        appid = it.get("id")
        if not appid or appid in seen:
            continue
        pct = int(it.get("discount_percent") or 0)
        final_cents = it.get("final_price")
        if pct <= 0 or final_cents is None or int(final_cents) <= 0:
            continue
        seen.add(appid)
        expires = it.get("discount_expiration")
        until = ""
        if expires:
            try:
                until = cn_datetime(datetime.fromtimestamp(int(expires), TZ))
            except (ValueError, OSError):
                until = ""
        items.append(
            {
                "id": appid,
                "title": (it.get("name") or "").strip(),
                "url": f"https://store.steampowered.com/app/{appid}/",
                "image": it.get("header_image") or it.get("large_capsule_image") or "",
                "discount": pct,
                "original": money(it.get("original_price")),
                "final": money(int(final_cents)),
                "until": until,
            }
        )
        if len(items) >= limit:
            break
    return items


# --------------------------------------------------------------------------
# SVG 卡片
# --------------------------------------------------------------------------

FONT = (
    "-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',"
    "'Hiragino Sans GB','Microsoft YaHei','Noto Sans SC',sans-serif"
)

CARD_W = 560  # 画布宽度：手机上缩到 ~360 显示时字号还算能看清


def text_width(value: str, size: float, weight: int = 400) -> float:
    width = 0.0
    for ch in value:
        code = ord(ch)
        if code < 128:
            width += size * (0.34 if ch in "il.,:;'|![]()" else 0.56)
        elif 0x2E80 <= code <= 0xA4CF or 0xFF00 <= code <= 0xFF60 or 0x3000 <= code <= 0x303F:
            width += size
        else:
            width += size * 0.62
    if weight >= 600:
        width *= 1.04  # 粗体略宽一点
    return width


def fit(value: str, size: float, max_width: float, weight: int = 400) -> str:
    if text_width(value, size, weight) <= max_width:
        return value
    out = ""
    for ch in value:
        if text_width(out + ch + "…", size, weight) > max_width:
            break
        out += ch
    return out + "…"


def svg_text(
    x: float,
    y: float,
    value: str,
    size: float,
    fill: str,
    weight: int = 400,
    anchor: str = "start",
    extra: str = "",
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
        f'font-weight="{weight}" text-anchor="{anchor}"{extra}>{escape(value)}</text>'
    )


def build_card(data: dict) -> str:
    W = CARD_W
    PAD = 24
    RIGHT = W - PAD
    BAR = 42  # 窗口标题栏高度
    body: list[str] = []
    y = BAR + 30

    def rule(yy: float, color: str = "#1d2534") -> None:
        body.append(
            f'<line x1="{PAD}" y1="{yy:.1f}" x2="{RIGHT}" y2="{yy:.1f}" '
            f'stroke="{color}" stroke-width="1"/>'
        )

    # ---- 窗口标题栏 ----
    body.append(f'<rect x="0" y="0" width="{W}" height="{BAR}" fill="#10141d"/>')
    for i, c in enumerate(("#ff5f57", "#febc2e", "#28c840")):
        body.append(f'<circle cx="{22 + i * 16}" cy="{BAR / 2}" r="4.5" fill="{c}"/>')
    body.append(svg_text(W / 2, BAR / 2 + 4, "steam · epic 每日速报", 12.5, "#7b869a", anchor="middle"))
    body.append(svg_text(RIGHT, BAR / 2 + 4, data["updated_text"], 12, "#5f6a7d", anchor="end"))
    body.append(f'<line x1="0" y1="{BAR}" x2="{W}" y2="{BAR}" stroke="#1f2736"/>')

    # ---- 大标题 ----
    body.append(svg_text(PAD, y + 2, "今天送什么", 26, "#f4f7fc", weight=700))
    body.append(svg_text(PAD + text_width("今天送什么", 26, 700) + 10, y + 2, "免费领取 & 热门折扣", 14, "#7b869a"))
    body.append(svg_text(RIGHT, y + 2, data["date_text"], 13.5, "#8d98ac", anchor="end"))
    y += 24

    def section(yy: float, zh: str, en: str, color: str) -> float:
        body.append(f'<rect x="{PAD}" y="{yy:.1f}" width="4" height="17" rx="2" fill="{color}"/>')
        body.append(svg_text(PAD + 12, yy + 14, zh, 16, "#e8edf6", weight=700))
        en_x = PAD + 12 + text_width(zh, 16, 700) + 10
        body.append(svg_text(en_x, yy + 14, en, 11.5, "#5e6a7e", weight=600))
        return yy + 27

    # ---- EPIC 免费 ----
    y += 12
    y = section(y, "EPIC 每周免费", "EPIC GAMES", "#a78bfa")
    if data["epic_current"]:
        for it in data["epic_current"]:
            body.append(svg_text(PAD, y + 20, fit(it["title"], 18, 380, 650), 18, "#f7f9fd", weight=650))
            body.append(svg_text(RIGHT, y + 20, f'{it["until"]} 截止', 12.5, "#8d98ac", anchor="end"))
            if it.get("desc"):
                body.append(svg_text(PAD, y + 41, fit(it["desc"], 13.5, 500), 13.5, "#7b869a"))
                y += 60
            else:
                y += 46
            rule(y)
    else:
        msg = "这周 Epic 没有免费游戏" if data["ok"]["epic"] else "Epic 数据这次没抓到，稍后再看"
        body.append(svg_text(PAD, y + 18, msg, 14, "#6b7689"))
        y += 40
    for it in data["epic_upcoming"]:
        body.append(
            svg_text(
                PAD,
                y + 18,
                fit(f'即将免费：{it["title"]}（{it["starts"]} 开始）', 13.5, 500),
                13.5,
                "#8d98ac",
            )
        )
        y += 32

    # ---- STEAM 限时免费 ----
    y += 14
    y = section(y, "STEAM 限时免费", "FREE TO KEEP", "#4da3ff")
    if data["steam_free"]:
        for it in data["steam_free"]:
            label = "免费领取"
            lw = text_width(label, 12.5) + 22
            body.append(
                svg_text(PAD, y + 21, fit(it["title"], 17.5, RIGHT - PAD - lw - 14, 650), 17.5, "#f7f9fd", weight=650)
            )
            body.append(
                f'<rect x="{RIGHT - lw:.1f}" y="{y + 5:.1f}" width="{lw:.1f}" height="23" rx="11.5" '
                f'fill="#12324f" stroke="#2a5c8f" stroke-width="1"/>'
            )
            body.append(
                svg_text(RIGHT - lw / 2, y + 21.5, label, 12.5, "#7cc4ff", weight=600, anchor="middle")
            )
            y += 44
            rule(y)
    else:
        msg = (
            "今天 Steam 没有限时免费，蹲一下明天"
            if data["ok"]["steam_free"]
            else "Steam 限免这次没抓到，稍后再看"
        )
        body.append(svg_text(PAD, y + 18, msg, 14, "#6b7689"))
        y += 40

    # ---- STEAM 热门折扣 ----
    y += 16
    y = section(y, "STEAM 热门折扣", "TOP DEALS", "#7ee787")
    if data["steam_deals"]:
        for it in data["steam_deals"]:
            body.append(svg_text(PAD, y + 20, fit(it["title"], 17.5, 300, 650), 17.5, "#f7f9fd", weight=650))
            orig = it["original"]
            if orig:
                ow = text_width(orig, 12)
                body.append(svg_text(PAD, y + 39, orig, 12, "#69748a"))
                body.append(
                    f'<line x1="{PAD}" y1="{y + 35.2:.1f}" x2="{PAD + ow:.1f}" y2="{y + 35.2:.1f}" '
                    f'stroke="#69748a" stroke-width="1"/>'
                )
            badge = f'-{it["discount"]}%'
            bw = max(46.0, text_width(badge, 12.5, 700) + 16)
            final_w = text_width(it["final"], 18.5, 700)
            bx = RIGHT - final_w - 10 - bw
            body.append(
                f'<rect x="{bx:.1f}" y="{y + 8:.1f}" width="{bw:.1f}" height="25" rx="6" '
                f'fill="#173a24" stroke="#2d6a41" stroke-width="1"/>'
            )
            body.append(
                svg_text(bx + bw / 2, y + 25.5, badge, 12.5, "#8be09a", weight=700, anchor="middle")
            )
            body.append(svg_text(RIGHT, y + 25, it["final"], 18.5, "#8be09a", weight=700, anchor="end"))
            y += 52
            rule(y)
    else:
        msg = "暂时没有特价" if data["ok"]["steam_deals"] else "Steam 折扣这次没抓到，稍后再看"
        body.append(svg_text(PAD, y + 18, msg, 14, "#6b7689"))
        y += 40

    # ---- 页脚 ----
    y += 10
    rule(y)
    body.append(svg_text(PAD, y + 26, "数据来源：Steam 商店 · Epic Games Store", 11.5, "#5b6679"))
    body.append(svg_text(RIGHT, y + 26, "每天 07:00 自动更新", 11.5, "#5b6679", anchor="end"))
    y += 46

    H = int(round(y))

    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="{FONT}">'
        "<defs>"
        '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#151b27"/>'
        '<stop offset="1" stop-color="#0c1017"/>'
        "</linearGradient>"
        f'<clipPath id="round"><rect x="0" y="0" width="{W}" height="{H}" rx="16"/></clipPath>'
        "</defs>"
        '<g clip-path="url(#round)">'
        f'<rect x="0" y="0" width="{W}" height="{H}" fill="url(#bg)"/>'
    )
    tail = (
        "</g>"
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="15.5" '
        'fill="none" stroke="#253044"/>'
        "</svg>"
    )
    return head + "".join(body) + tail


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------


def site_url() -> str:
    """GitHub Actions 里会自动带 GITHUB_REPOSITORY=owner/repo，本地跑时用占位符。"""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if "/" in repo:
        owner, name = repo.split("/", 1)
        owner = owner.lower()  # Pages 主机名一律小写
        if name.lower() == f"{owner}.github.io":
            return f"https://{owner}.github.io/"
        return f"https://{owner}.github.io/{name}/"
    return "https://你的用户名.github.io/仓库名/"


def build_snippet(base_url: str) -> str:
    return (
        f'<a href="{base_url}" target="_blank" rel="noopener">'
        f'<img src="{base_url}card.svg" width="{CARD_W}" '
        'alt="Steam / Epic 每日免费与热门折扣"></a>\n'
        "点击图片看完整版 · 每天 07:00 自动更新"
    )


def collect() -> dict:
    errors: list[str] = []
    ok = {"epic": False, "steam_free": False, "steam_deals": False}
    epic_now: list[dict] = []
    epic_upcoming: list[dict] = []
    steam_free: list[dict] = []
    steam_deals: list[dict] = []

    try:
        epic_now, epic_upcoming = fetch_epic()
        ok["epic"] = True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Epic：{exc}")
    try:
        steam_free = fetch_steam_free()
        ok["steam_free"] = True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Steam 限免：{exc}")
    try:
        steam_deals = fetch_steam_deals()
        ok["steam_deals"] = True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Steam 折扣：{exc}")

    if errors and not (epic_now or steam_free or steam_deals):
        raise RuntimeError("；".join(errors))

    now = now_cn()
    data = {
        "updated_at": now.isoformat(timespec="seconds"),
        "updated_text": now.strftime("%m-%d %H:%M"),
        "date_text": f"{now.month} 月 {now.day} 日",
        "epic_current": epic_now,
        "epic_upcoming": epic_upcoming,
        "steam_free": steam_free,
        "steam_deals": steam_deals,
        "ok": ok,
        "errors": errors,
    }
    return data


def main() -> int:
    data = collect()
    SITE.mkdir(parents=True, exist_ok=True)

    (SITE / "data.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (SITE / "card.svg").write_text(build_card(data), encoding="utf-8")
    template = ROOT / "scripts" / "index.template.html"
    if template.exists():
        # 把数据直接内嵌进页面，打开就能看，不依赖 fetch
        blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
        page = template.read_text(encoding="utf-8").replace("__GAME_DATA__", blob)
        (SITE / "index.html").write_text(page, encoding="utf-8")
    (ROOT / "post-snippet.html").write_text(build_snippet(site_url()), encoding="utf-8")

    for line in data.get("errors", []):
        print("部分数据抓取失败：", line, file=sys.stderr)
    print(
        f"已更新 {data['updated_text']}：Epic {len(data['epic_current'])} 款、"
        f"Steam 限免 {len(data['steam_free'])} 款、Steam 折扣 {len(data['steam_deals'])} 款"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
