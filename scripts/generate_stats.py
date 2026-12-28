#!/usr/bin/env python3
"""Generate dynamic GitHub + problem-solving stat cards (SVG).

Runs daily in GitHub Actions (see .github/workflows/update-stats.yml).
Data sources (all public, no secrets beyond the Actions GITHUB_TOKEN):
  - GitHub REST API           -> repos, stars, forks, followers, languages
  - LeetCode GraphQL          -> solved by difficulty, contest rating/rank
  - Codeforces official API   -> rating, max rating, rank, solved, contests
  - CodeChef public profile   -> rating, highest, stars, solved (HTML parse)
  - GeeksforGeeks JSON APIs   -> coding score, solved by difficulty

If a source fails, the last known values from assets/stats.json are kept,
so a card never breaks or drops to zero because one site hiccuped.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
STATS_JSON = ASSETS / "stats.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

GH_USER = "krishna6431"
LC_USER = "krishna_6431"
CF_USER = "mr_krishna"
CC_USER = "mr_krishna"
GFG_USER = "krishna_6431"

LANG_COLORS = {
    "C++": "#f34b7d", "JavaScript": "#f1e05a", "Java": "#b07219",
    "Python": "#3572a5", "HTML": "#e34c26", "TypeScript": "#3178c6",
    "CSS": "#663399", "C": "#555555", "Jupyter Notebook": "#DA5B0B",
    "Shell": "#89e051", "Go": "#00ADD8", "Kotlin": "#A97BFF",
    "PHP": "#4F5D95", "Ruby": "#701516", "Rust": "#dea584",
}


def fetch(url, data=None, headers=None, timeout=60):
    h = dict(UA)
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_json(url, data=None, headers=None):
    return json.loads(fetch(url, data=data, headers=headers))


# ---------------------------------------------------------------- GitHub
def github_stats(prev):
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    user = fetch_json(f"https://api.github.com/users/{GH_USER}", headers=headers)
    repos, page = [], 1
    while True:
        batch = fetch_json(
            f"https://api.github.com/users/{GH_USER}/repos"
            f"?per_page=100&type=owner&page={page}", headers=headers)
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    owned = [r for r in repos if not r.get("fork")]
    lang_bytes = {}
    for r in owned:
        try:
            langs = fetch_json(r["languages_url"], headers=headers)
        except Exception:
            langs = {r["language"]: 1} if r.get("language") else {}
        for name, size in langs.items():
            lang_bytes[name] = lang_bytes.get(name, 0) + size
    total = sum(lang_bytes.values()) or 1
    top = sorted(lang_bytes.items(), key=lambda kv: -kv[1])[:6]
    stats = {
        "public_repos": user["public_repos"],
        "followers": user["followers"],
        "following": user["following"],
        "stars": sum(r["stargazers_count"] for r in owned),
        "forks": sum(r["forks_count"] for r in owned),
        "languages": [{"name": n, "pct": round(100 * s / total, 1)}
                      for n, s in top],
    }
    if token:  # contributions need GraphQL + auth; optional, never fatal
        try:
            q = {"query": "query($login:String!){user(login:$login){"
                          "contributionsCollection{contributionCalendar"
                          "{totalContributions}}}}",
                 "variables": {"login": GH_USER}}
            d = fetch_json("https://api.github.com/graphql", data=q,
                           headers=headers)
            stats["contributions"] = (d["data"]["user"]
                                      ["contributionsCollection"]
                                      ["contributionCalendar"]
                                      ["totalContributions"])
        except Exception as e:
            print(f"contributions skipped: {e}", file=sys.stderr)
            if prev.get("contributions"):
                stats["contributions"] = prev["contributions"]
    return stats


# -------------------------------------------------------------- LeetCode
def leetcode_stats(prev):
    query = """
    query($username:String!){
      matchedUser(username:$username){
        profile{ ranking }
        submitStatsGlobal{ acSubmissionNum{ difficulty count } }
      }
      userContestRanking(username:$username){
        attendedContestsCount rating globalRanking topPercentage
      }
    }"""
    d = fetch_json("https://leetcode.com/graphql",
                   data={"query": query, "variables": {"username": LC_USER}},
                   headers={"Referer": f"https://leetcode.com/{LC_USER}/"})
    mu = d["data"]["matchedUser"]
    solved = {x["difficulty"]: x["count"]
              for x in mu["submitStatsGlobal"]["acSubmissionNum"]}
    contest = d["data"].get("userContestRanking") or {}
    return {
        "solved": solved.get("All", 0),
        "easy": solved.get("Easy", 0),
        "medium": solved.get("Medium", 0),
        "hard": solved.get("Hard", 0),
        "rating": round(contest["rating"]) if contest.get("rating") else None,
        "global_rank": contest.get("globalRanking"),
        "top_pct": contest.get("topPercentage"),
        "contests": contest.get("attendedContestsCount"),
    }


# ------------------------------------------------------------ Codeforces
def codeforces_stats(prev):
    info = fetch_json(
        f"https://codeforces.com/api/user.info?handles={CF_USER}"
    )["result"][0]
    subs = fetch_json(
        f"https://codeforces.com/api/user.status?handle={CF_USER}"
    )["result"]
    solved = {(s["problem"].get("contestId"), s["problem"]["index"])
              for s in subs if s.get("verdict") == "OK"}
    contests = fetch_json(
        f"https://codeforces.com/api/user.rating?handle={CF_USER}"
    )["result"]
    return {
        "rating": info.get("rating"),
        "max_rating": info.get("maxRating"),
        "rank": (info.get("rank") or "").title() or None,
        "max_rank": (info.get("maxRank") or "").title() or None,
        "solved": len(solved),
        "contests": len(contests),
    }


# -------------------------------------------------------------- CodeChef
def codechef_stats(prev):
    html = fetch(f"https://www.codechef.com/users/{CC_USER}")
    def grab(pattern, cast=int):
        m = re.search(pattern, html, re.S)
        return cast(m.group(1).replace(",", "")) if m else None
    rating = grab(r'class="rating-number">\s*(\d+)')
    if rating is None:
        raise ValueError("rating not found in CodeChef profile")
    stars_m = re.search(r'class="rating-star"[^>]*>(.*?)</div>', html, re.S)
    stars = stars_m.group(1).count("★") if stars_m else None
    if not stars:  # CodeChef star bands by current rating
        stars = next((s for lo, s in [(2500, 7), (2200, 6), (2000, 5),
                                      (1800, 4), (1600, 3), (1400, 2)]
                      if rating >= lo), 1)
    return {
        "rating": rating,
        "highest": grab(r'Highest Rating\s*(\d+)'),
        "stars": stars or None,
        "solved": grab(r'Total Problems Solved:\s*(\d+)'),
        "global_rank": grab(r'Global Rank[^<]*<[^>]*>\s*(\d+)'),
    }


# --------------------------------------------------------- GeeksforGeeks
def gfg_stats(prev):
    info = fetch_json(
        "https://authapi.geeksforgeeks.org/api-get/user-profile-info/"
        f"?handle={GFG_USER}&article_count=false&redirect=true",
        headers={"Accept": "application/json"})
    data = info.get("data") or {}
    score = None
    for key in ("score", "codingScore", "coding_score", "totalScore"):
        if data.get(key) is not None:
            score = int(data[key])
            break
    subs = fetch_json(
        "https://practiceapi.geeksforgeeks.org/api/v1/user/problems/submissions/",
        data={"handle": GFG_USER, "requestType": "", "year": "", "month": ""},
        headers={"Accept": "application/json",
                 "Origin": "https://www.geeksforgeeks.org",
                 "Referer": "https://www.geeksforgeeks.org/"})
    result = subs.get("result") or {}
    by_diff = {}
    for diff, problems in result.items():
        if isinstance(problems, dict):
            by_diff[diff.lower()] = len(problems)
    solved = sum(by_diff.values())
    if not solved and score is None:
        raise ValueError("no GFG data returned")
    return {"score": score, "solved": solved or None, "by_difficulty": by_diff}


# ------------------------------------------------------------------- SVG
FONT = "Segoe UI,Helvetica,Arial,sans-serif"


def card_open(w, h, label):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}" role="img" aria-label="{escape(label)}">\n'
            f'  <rect width="{w}" height="{h}" rx="14" fill="#0d1117" '
            f'stroke="#30363d"/>\n')


def github_svg(g, updated):
    rows = [("⭐ Total stars earned", g.get("stars")),
            ("📦 Public repositories", g.get("public_repos")),
            ("🍴 Total forks", g.get("forks")),
            ("👥 Followers", g.get("followers"))]
    if g.get("contributions"):
        rows.append(("🗓 Contributions (last year)", g["contributions"]))
    h = 78 + 32 * len(rows) + 26
    out = [card_open(495, h, "GitHub stats for krishna6431"),
           '  <defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="0">'
           '<stop offset="0" stop-color="#22c55e"/>'
           '<stop offset="1" stop-color="#38bdf8"/></linearGradient></defs>',
           f'  <text x="28" y="42" font-family="{FONT}" font-size="21" '
           f'font-weight="700" fill="url(#a)">Krishna\'s GitHub Stats</text>',
           f'  <g font-family="{FONT}" font-size="16" fill="#e6edf3">']
    y = 82
    for label, value in rows:
        out.append(f'    <text x="34" y="{y}">{label}</text>'
                   f'<text x="440" y="{y}" text-anchor="end" '
                   f'font-weight="700">{value if value is not None else "-"}</text>')
        y += 32
    out += ['  </g>',
            f'  <text x="28" y="{h - 16}" font-family="{FONT}" font-size="11" '
            f'fill="#8b949e">Auto-updated daily via GitHub Actions · {updated}</text>',
            '</svg>']
    return "\n".join(out) + "\n"


def languages_svg(g, updated):
    langs = g.get("languages") or []
    out = [card_open(495, 195, "Most used languages for krishna6431"),
           '  <defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="0">'
           '<stop offset="0" stop-color="#a78bfa"/>'
           '<stop offset="1" stop-color="#f472b6"/></linearGradient></defs>',
           f'  <text x="28" y="42" font-family="{FONT}" font-size="21" '
           f'font-weight="700" fill="url(#a)">Most Used Languages</text>',
           f'  <g font-family="{FONT}" font-size="14" fill="#e6edf3">']
    for i, lang in enumerate(langs):
        col, row = i % 2, i // 2
        x, y = 38 + col * 222, 72 + row * 32
        color = LANG_COLORS.get(lang["name"], "#6e7681")
        out.append(
            f'    <circle cx="{x}" cy="{y}" r="6" fill="{color}"/>'
            f'<text x="{x + 16}" y="{y + 5}">{escape(lang["name"])}</text>'
            f'<text x="{x + 152}" y="{y + 5}">{lang["pct"]:.1f}%</text>')
    out.append('  </g>')
    x, width = 28, 439
    out.append(f'  <g><rect x="{x}" y="154" width="{width}" height="10" '
               f'rx="5" fill="#21262d"/>')
    for lang in langs:
        w = max(2, round(width * lang["pct"] / 100))
        color = LANG_COLORS.get(lang["name"], "#6e7681")
        out.append(f'  <rect x="{x}" y="154" width="{w}" height="10" '
                   f'fill="{color}"/>')
        x += w
    out += ['  </g>',
            f'  <text x="28" y="184" font-family="{FONT}" font-size="11" '
            f'fill="#8b949e">By code bytes across public repos · '
            f'auto-updated daily · {updated}</text>',
            '</svg>']
    return "\n".join(out) + "\n"


def fmt(v):
    return f"{v:,}" if isinstance(v, int) else (str(v) if v else "-")


def problem_solving_svg(ps, updated):
    lc, cf, cc, gfg = (ps.get(k) or {} for k in
                       ("leetcode", "codeforces", "codechef", "gfg"))
    cols = [
        ("LeetCode", "#ffa116", lc.get("solved"), "problems solved", [
            ("Contest rating", fmt(lc.get("rating"))),
            ("Easy / Med / Hard",
             f'{fmt(lc.get("easy"))} / {fmt(lc.get("medium"))} / '
             f'{fmt(lc.get("hard"))}'),
            ("Global rank", fmt(lc.get("global_rank"))),
            ("Contests", fmt(lc.get("contests")))]),
        ("Codeforces", "#1f8acb", cf.get("solved"), "problems solved", [
            ("Rating", f'{fmt(cf.get("rating"))} '
                       f'({cf.get("rank") or "-"})'),
            ("Max rating", f'{fmt(cf.get("max_rating"))} '
                           f'({cf.get("max_rank") or "-"})'),
            ("Contests", fmt(cf.get("contests")))]),
        ("CodeChef", "#d97706", cc.get("solved"), "problems solved", [
            ("Rating", fmt(cc.get("rating")) +
             (f' · {cc["stars"]}★' if cc.get("stars") else "")),
            ("Highest rating", fmt(cc.get("highest"))),
            ("Global rank", fmt(cc.get("global_rank")))]),
        ("GeeksforGeeks", "#2f8d46", gfg.get("solved"), "problems solved", [
            ("Coding score", fmt(gfg.get("score"))),
            ("Easy / Med / Hard",
             " / ".join(fmt((gfg.get("by_difficulty") or {}).get(k))
                        for k in ("easy", "medium", "hard")))]),
    ]
    w, h, col_w = 1000, 250, 235
    out = [card_open(w, h, "Problem solving stats"),
           f'  <text x="28" y="42" font-family="{FONT}" font-size="21" '
           f'font-weight="700" fill="#e6edf3">Problem Solving</text>',
           f'  <text x="{w - 28}" y="42" text-anchor="end" '
           f'font-family="{FONT}" font-size="11" fill="#8b949e">'
           f'auto-updated daily · {updated}</text>']
    for i, (name, color, big, unit, rows) in enumerate(cols):
        x = 28 + i * (col_w + 12)
        out += [f'  <rect x="{x}" y="60" width="{col_w}" height="162" '
                f'rx="12" fill="#161b22" stroke="#30363d"/>',
                f'  <rect x="{x}" y="60" width="{col_w}" height="4" '
                f'fill="{color}"/>',
                f'  <text x="{x + 18}" y="92" font-family="{FONT}" '
                f'font-size="16" font-weight="700" fill="{color}">'
                f'{name}</text>',
                f'  <text x="{x + 18}" y="128" font-family="{FONT}" '
                f'font-size="30" font-weight="700" fill="#e6edf3">'
                f'{fmt(big)}</text>',
                f'  <text x="{x + 18}" y="148" font-family="{FONT}" '
                f'font-size="12" fill="#8b949e">{unit}</text>']
        y = 172
        for label, value in rows:
            out.append(f'  <text x="{x + 18}" y="{y}" font-family="{FONT}" '
                       f'font-size="12.5" fill="#8b949e">{label}</text>'
                       f'<text x="{x + col_w - 18}" y="{y}" text-anchor="end" '
                       f'font-family="{FONT}" font-size="12.5" '
                       f'font-weight="600" fill="#e6edf3">{escape(value)}</text>')
            y += 20
    out.append('</svg>')
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ main
def main():
    prev = {}
    if STATS_JSON.exists():
        prev = json.loads(STATS_JSON.read_text())
    stats = dict(prev)
    sources = [("github", github_stats), ("leetcode", leetcode_stats),
               ("codeforces", codeforces_stats), ("codechef", codechef_stats),
               ("gfg", gfg_stats)]
    for name, fn in sources:
        for attempt in (1, 2):
            try:
                stats[name] = fn(prev.get(name) or {})
                print(f"{name}: ok {stats[name]}")
                break
            except Exception as e:
                if attempt == 2:
                    print(f"{name}: FAILED ({e}); keeping last known values",
                          file=sys.stderr)
    updated = datetime.now(timezone.utc).strftime("%d %b %Y")
    stats["updated"] = updated
    ASSETS.mkdir(exist_ok=True)
    STATS_JSON.write_text(json.dumps(stats, indent=2) + "\n")
    (ASSETS / "github-stats.svg").write_text(
        github_svg(stats.get("github") or {}, updated))
    (ASSETS / "top-languages.svg").write_text(
        languages_svg(stats.get("github") or {}, updated))
    (ASSETS / "problem-solving.svg").write_text(
        problem_solving_svg(stats, updated))
    print("cards written")


if __name__ == "__main__":
    main()
