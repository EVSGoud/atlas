"""Builds the web app's icons from two icon packages (run again after adding apps or icons):

    app logos   Simple Icons (CC0): frontend/public/icons/apps/<app>.svg, a rounded tile in the brand's
                colour, plus js/apps.js (display names, and which apps have a logo; the rest get a
                lettered tile drawn by the page)
    UI icons    Lucide (ISC): js/icons.js, inline SVG strings for the navigation and buttons

    npm pack simple-icons@16.35.0 lucide-static@1.59.0     # in an empty folder, then extract both
    python frontend/tools/build_icons.py <simple-icons/package> <lucide-static/package> APP [APP ...]

APP is every app id in the tool catalog (GET /v1/tools gives them). Brand logos identify the app a tool
belongs to; the brands themselves remain their owners' trademarks.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PUBLIC = Path(__file__).resolve().parents[1] / "public"
ALIASES = {"gcal": "googlecalendar", "cal": "caldotcom", "hackernews": "ycombinator", "x": "x",
           "brave_search": "brave", "google_analytics_admin": "googleanalytics", "zoho_desk": "zoho",
           "baidu_map": "baidu", "eleven_labs": "elevenlabs", "exa_ai": "", "one_page_crm": "",
           "api_template": "", "all_images": "", "anchor_browser": "", "agent_mail": "", "aero_workflow": ""}
NAMES = {"gcal": "Google Calendar", "gmail": "Gmail", "flights": "Flights", "laptop": "This computer",
         "library": "Your files", "x": "X", "cal": "Cal.com", "hackernews": "Hacker News", "github": "GitHub",
         "gitlab": "GitLab", "youtube": "YouTube", "posthog": "PostHog", "coin_gecko": "CoinGecko",
         "microsoft_onedrive": "OneDrive", "share_point": "SharePoint", "one_signal": "OneSignal",
         "baidu_map": "Baidu Maps", "zoho_desk": "Zoho Desk", "brave_search": "Brave Search",
         "google_analytics_admin": "Google Analytics", "factorial_hr": "Factorial HR", "one_page_crm": "OnePageCRM",
         "exa_ai": "Exa", "api_template": "APITemplate", "ultra_msg": "UltraMsg", "rocketreach": "RocketReach",
         "serpapi": "SerpApi", "sendgrid": "SendGrid", "zenrows": "ZenRows", "lmnt": "LMNT", "goco": "GoCo",
         "open_weather_map": "OpenWeatherMap", "active_campaign": "ActiveCampaign", "eleven_labs": "ElevenLabs",
         "agent_mail": "AgentMail", "aero_workflow": "AeroWorkflow", "all_images": "All-Images",
         "anchor_browser": "Anchor Browser", "cognito_forms": "Cognito Forms", "mem0": "Mem0",
         "dexscreener": "DEX Screener", "microsoft_calendar": "Outlook Calendar"}
UI = {  # name used by the page -> Lucide icon
    "chat": "message-square", "history": "history", "tools": "blocks", "library": "library-big",
    "vault": "key-round", "models": "cpu", "account": "user-round", "setup": "sparkles", "lock": "lock",
    "search": "search", "send": "arrow-up", "check": "check", "x": "x", "undo": "undo-2", "pause": "pause",
    "play": "play", "stop": "square", "folder": "folder", "plus": "plus", "trash": "trash-2",
    "external": "external-link", "chevron": "chevron-right", "alert": "triangle-alert", "shield": "shield-check",
    "laptop": "laptop", "plane": "plane", "files": "file-search", "spark": "zap", "clock": "clock",
    "refresh": "refresh-cw",
}
NATIVE = {"laptop": "laptop", "library": "files", "flights": "plane"}   # built-in apps use a UI icon


def slug_for(app: str, slugs: set[str]) -> str | None:
    if app in ALIASES:
        return ALIASES[app] or None
    parts = app.split("_")
    for n in range(len(parts), 0, -1):                     # google_analytics_admin -> googleanalytics
        if "".join(parts[:n]) in slugs:
            return "".join(parts[:n])
    return None


def light(hex_: str) -> bool:
    r, g, b = (int(hex_[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.6


def tile(path_d: str, hex_: str, title: str) -> str:
    ink = "#111111" if light(hex_) else "#ffffff"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" role="img"><title>{title}</title>'
            f'<rect width="32" height="32" rx="8" fill="#{hex_}"/>'
            f'<g transform="translate(7 7) scale(.75)" fill="{ink}"><path d="{path_d}"/></g></svg>\n')


def main(si: Path, lucide: Path, apps: list[str]) -> None:
    data = {d["slug"]: d for d in json.loads((si / "data" / "simple-icons.json").read_text(encoding="utf-8"))}
    out = PUBLIC / "icons" / "apps"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.svg"):
        old.unlink()
    table: dict[str, dict[str, object]] = {}
    for app in sorted(set(apps)):
        slug = None if app in NATIVE else slug_for(app, set(data))
        name = NAMES.get(app) or (data[slug]["title"] if slug else app.replace("_", " ").title())
        entry: dict[str, object] = {"name": name}
        if app in NATIVE:
            entry["ui"] = NATIVE[app]
        elif slug:
            svg = (si / "icons" / f"{slug}.svg").read_text(encoding="utf-8")
            d = re.search(r'<path d="([^"]+)"', svg)
            if d:
                (out / f"{app}.svg").write_text(tile(d.group(1), data[slug]["hex"], name), encoding="utf-8")
                entry["logo"] = True
        table[app] = entry
        print(f"{app:24} {slug or '-':20} {name}")
    js = PUBLIC / "js"
    (js / "apps.js").write_text(
        "// Generated by frontend/tools/build_icons.py: display names, and which apps have a logo in icons/apps/\n"
        "// (Simple Icons, CC0; brands are their owners' trademarks). Others get a lettered tile.\n"
        f"export const APPS = {json.dumps(table, indent=0, sort_keys=True)};\n", encoding="utf-8")
    icons = {}
    for key, name in UI.items():
        svg = (lucide / "icons" / f"{name}.svg").read_text(encoding="utf-8")
        body = re.sub(r"\s+", " ", svg[svg.index(">", svg.index("<svg")) + 1:svg.rindex("</svg>")]).strip()
        icons[key] = body.replace(" />", "/>")
    (js / "icons.js").write_text(
        "// Generated by frontend/tools/build_icons.py from Lucide (ISC licence, https://lucide.dev).\n"
        f"const PATHS = {json.dumps(icons, indent=0)};\n\n"
        "// An inline icon: stroke follows the text colour; decorative unless given a label.\n"
        "export function icon(name, label = \"\") {\n"
        "  const a11y = label ? `role=\"img\" aria-label=\"${label}\"` : 'aria-hidden=\"true\"';\n"
        "  return `<svg class=\"icon\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" "
        "stroke-linecap=\"round\" stroke-linejoin=\"round\" ${a11y}>${PATHS[name] || \"\"}</svg>`;\n"
        "}\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
