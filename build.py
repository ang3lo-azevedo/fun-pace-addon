#!/usr/bin/env python3
"""The Fun Pace addon for Stremio and AIOStreams, as plain files in dist/.

Fun Pace publishes its episodes in a Google Drive folder, one folder per arc. This lists it and
writes a series with a season per arc, whose streams are the Drive files themselves. Runs daily
(.github/workflows/publish.yml), so new episodes and new versions show up on their own.

When anything it needs cannot be read it fails, and the site keeps what was last published.

Usage:  python3 -I build.py
"""
import csv
import datetime
import html
import io
import itertools
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "dist")
SITE = "https://ang3lo-azevedo.github.io/fun-pace-addon"
FOLDER = "1wglxsln46TVM4LFOo4kVK910fyfl-fWS"
SHEET = "1LYxp1i5FldNiKdL8BKaQ3T8EeueCSpgDWvN51kCBcKI"
SUBTITLES = "ang3lo-azevedo/fun-pace-public-subtitles"
# One Pace's fonts, which those subtitles use: dialogue, its italics, and the opening's lyrics
FONTS = ["ImpressBT-Pace-Regular.ttf", "ImpressBT-Pace-Italics.ttf", "Duality.ttf"]
ANIME = "tt0388629"
POSTERS = "https://cdn.jsdelivr.net/gh/6ip/onepace-assets-prm@main/public"
META = "funpace"
OWN_POSTERS = "https://raw.githubusercontent.com/ang3lo-azevedo/AIOStreams-config/main/anime-edits/posters"
# The arcs with a poster there (AIOStreams-config/scripts/edit_posters.py)
ARC_POSTERS = {
    "best_cook_of_the_east_blue", "warship_island", "nanohana_sandora_desert", "straw_hats_daily", "goat_island", "rainbow_mist", "marine_base_g_8",
    "oceans_dream", "foxys_return", "before_the_voyage", "ice_hunters", "spa_island_vacation", "brooks_struggle", "little_east_blue",
}

# The anime episodes in each cut, where known: found by matching their audio, or from the notes.
# An episode shared by two cuts is in the one where it ends. Other arcs are spread over their cuts, see spread().
COVERS = {
    "8.1": [(54,), (55, 56), (57, 58), (59,), (60, 61)],
    "14.0": [(93,), (98,), (102,), (99,), (101,)],
    "14.2": [(136,), (137, 138)],
    "14.3": [(139,), (140, 141), (142, 143)],
    "16.1": [(196, 197), (198, 199), (200, 201), (202, 203), (204, 205), (206,)],
}
# The One Pace arc each folder belongs to -> its season poster there.
ARC_POSTER = {"8": 7, "14": 12, "16": 14, "17": 15, "20": 18, "21": 19, "27": 24, "29": 26, "30": 27, "31": 28, "32": 29, "34": 31, "35": 32}
# First anime episode of each One Piece season on Trakt.
TRAKT_SEASONS = [1, 62, 78, 92, 131, 144, 196, 229, 264, 337, 382, 408, 422, 523]
# Anime episodes Cinemeta does not list.
NOT_IN_CINEMETA = {590}


def get(url, headers=None):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read(), r.headers
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def listing(folder):
    """[(id, name, is a folder)]"""
    page = get(f"https://drive.google.com/embeddedfolderview?id={folder}#list")[0].decode()
    rows = re.findall(r'id="entry-([^"]+)".*?<a href="([^"]+)".*?flip-entry-title">([^<]+)', page, re.S)
    if not rows:
        raise ValueError(f"Drive folder {folder} is empty or cannot be read")
    return [(i, html.unescape(name).strip(), "/folders/" in link) for i, link, name in rows]


def download_url(file, name=""):
    """Google ignores the name; it is there for players that only see the address."""
    return f"https://drive.usercontent.google.com/download?id={file}&export=download&confirm=t" + (f"&name={urllib.parse.quote(name)}" if name else "")


def size_of(file):
    """None while Google limits the file; it is still listed, since that passes."""
    try:
        found = re.search(r"/(\d+)$", get(download_url(file), {"Range": "bytes=0-0"})[1].get("Content-Range") or "")
        return int(found[1]) if found else None
    except OSError:
        return None


def numbers(text):
    out = []
    for a, b in re.findall(r"(\d+)(?:\s*[-–~]\s*(\d+))?", re.sub(r"\([^)]*\)", "", text)):
        out += range(int(a), int(b or a) + 1)
    return out


def spread(episodes, cuts):
    """The arc's anime episodes over its cuts, in order and as evenly as they go."""
    out = [[] for _ in range(cuts)]
    for i, n in enumerate(episodes, 1):
        out[-(-i * cuts // len(episodes)) - 1].append(n)
    return out


def read_sheet():
    rows = csv.reader(io.StringIO(get(f"https://docs.google.com/spreadsheets/d/{SHEET}/export?format=csv&gid=0")[0].decode()))
    head = [h.strip() for h in next(rows)]
    arcs = {}
    for row in rows:
        r = dict(zip(head, row))
        if re.fullmatch(r"\d+\.\d+", r["Pace #"]):
            arc = arcs.setdefault(r["Pace #"], {"anime": [], "minutes": 0.0, "guide": []})
            arc["anime"] += numbers(r["Episodes"])
            arc["minutes"] += float(r["FunPace Mins"] or 0)
            arc["guide"].append(re.sub(r"^TBR;\s*", "", next(v for k, v in r.items() if k.startswith("Fillers Watch Guide"))))
    if len(arcs) < 10:
        raise ValueError("the sheet has changed")
    return arcs


def read_subtitles():
    """{"straw hats daily 01": url of the English .ass}"""
    out = {}
    headers = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"} if os.environ.get("GITHUB_TOKEN") else {}
    for release in json.loads(get(f"https://api.github.com/repos/{SUBTITLES}/releases?per_page=100", headers)[0]):
        # "Marine Base G-8 01: The Ghosting Merry"; Straw Hats Daily's are just "Episode 01: ...".
        found = re.match(r"(.+?) (\d+(?:\.\d+)?): ", release["name"] or "")
        files = [a for a in release["assets"] if a["name"].endswith(".ass") and "retimed" in a["name"]]
        if found and files:
            newest = max(files, key=lambda a: a["updated_at"])
            series = "Straw Hats Daily" if found[1] == "Episode" else found[1]
            out[f"{series.lower()} {found[2]}"] = newest["browser_download_url"]
    return out


def font_section():
    """The [Fonts] part of an .ass file: 3 bytes as 4 characters, each 6 bits + 33."""
    out = "[Fonts]\n"
    for name in FONTS:
        data = get(f"https://raw.githubusercontent.com/{SUBTITLES}/main/input/fonts/{name}")[0]
        if data[:4] != b"\0\1\0\0":
            raise ValueError(f"{name} is not a font")
        text = ""
        for i in range(0, len(data), 3):
            part = data[i:i + 3]
            bits = int.from_bytes(part.ljust(3, b"\0"), "big")
            text += "".join(chr((bits >> shift & 63) + 33) for shift in (18, 12, 6, 0)[:len(part) + 1])
        out += f"fontname: {name}\n" + "\n".join(text[i:i + 80] for i in range(0, len(text), 80)) + "\n"
    return out + "\n"


def with_fonts(ass, fonts):
    """Players only have these fonts when the file brings them; without, they show another one."""
    text = ass.decode("utf-8-sig")
    if text.count("[Events]") != 1 or "[Fonts]" in text:
        raise ValueError("unexpected subtitle file")
    return text.replace("[Events]", fonts + "[Events]").encode()


def write(path, content):
    file = os.path.join(OUT, path)
    os.makedirs(os.path.dirname(file), exist_ok=True)
    with open(file, "wb") as f:
        f.write(content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode())


def arc_poster(arc, other):
    """The arc's own poster (AIOStreams-config/scripts/edit_posters.py), or else another"""
    name = re.sub(r"[^a-z0-9]+", "_", re.sub("['’]", "", arc.lower())).strip("_")
    return f"{OWN_POSTERS}/seasons/funpace/{name}.jpg?v=2" if name in ARC_POSTERS else other


def main():
    with ThreadPoolExecutor(6) as pool:
        sheet, subtitles, fonts = pool.submit(read_sheet), pool.submit(read_subtitles), pool.submit(font_section)
        stills = pool.submit(lambda: [(e["image"] or {}).get("original") for e in json.loads(get("https://api.tvmaze.com/shows/1505/episodes")[0])])
        cinemeta = pool.submit(lambda: json.loads(get(f"https://v3-cinemeta.strem.io/meta/series/{ANIME}.json")[0])["meta"]["videos"])
        groups = [f for f in listing(FOLDER) if f[2]]
        folders = [f for files in pool.map(lambda g: listing(g[0]), groups) for f in files if f[2]]
        folders = sorted(
            ((m[1], m[2], f) for f, name, _ in folders if (m := re.match(r"0*(\d+\.\d+) (?:[^:]*: )?(.+)", name))),
            key=lambda x: [int(n) for n in x[0].split(".")],
        )
        contents = list(pool.map(lambda x: listing(x[2]), folders))
        files = {i: name for c in contents for i, name, is_dir in c if not is_dir and re.search(r"\.(mkv|mp4)$", name)}
        sizes = dict(zip(files, pool.map(size_of, files)))
        sheet, subtitles, fonts, cinemeta, stills = sheet.result(), subtitles.result(), fonts.result(), cinemeta.result(), stills.result()
    ordered = sorted((v for v in cinemeta if v["season"] > 0), key=lambda v: (v["season"], v["episode"]))
    anime = dict(zip((n for n in itertools.count(1) if n not in NOT_IN_CINEMETA), ordered))

    shutil.rmtree(OUT, ignore_errors=True)
    seasons, videos, trakt = [], [], {}
    for (number, arc_name, _), content in zip(folders, contents):
        # "[FunPace] Ice Hunter 01 - Helping Hand [Dual Audio][en,dub][1080p][v2].mkv"; the newest version of each.
        cuts = {}
        for file, name, _ in content:
            m = re.match(r"\[Fun ?Pace\] (.+?) ?((?:\[[^\]]*\])+)\.(?:mkv|mp4)$", name)
            if file not in files or not m:
                if file in files:
                    print(f"::warning::Not understood: {name}")
                continue
            version = int((re.search(r"\[v(\d+)\]", m[2]) or [0, 1])[1])
            title = re.sub(r"^(.*\D) - (\d+)$", r"\1 \2", m[1])  # "Foxy's Return - 01"
            label, _, subtitle = title.partition(" - ")
            plain = unicodedata.normalize("NFKD", label).replace("'", "").replace("’", "").lower()
            vid = "fp_" + re.sub(r"[^a-z0-9]+", "_", plain).strip("_")
            if vid not in cuts or version > cuts[vid]["version"]:
                cuts[vid] = {"id": vid, "file": file, "name": name, "tags": m[2], "version": version, "label": label, "title": title}
        cuts = sorted(cuts.values(), key=lambda c: c["label"])
        if not cuts:
            continue
        info = sheet.get(number) or {"anime": [], "minutes": 0, "guide": []}
        covers = COVERS.get(number) or [info["anime"]]
        covers = [list(c) for c in covers] if len(covers) == len(cuts) else spread([n for c in covers for n in c], len(cuts)) if any(covers) else [[] for _ in cuts]
        guide = " ".join(info["guide"]).replace("OnePace", "One Pace").replace("FunPace", "Fun Pace")
        season = len(seasons) + 1
        art = ARC_POSTER.get(number.split(".")[0])
        seasons.append({"season": season, "name": arc_name, "overview": guide, "poster": arc_poster(arc_name, f"{POSTERS}/poster-s/poster-s{art:02}.jpg" if art else f"{POSTERS}/poster.jpg")})
        for n, (cut, eps) in enumerate(zip(cuts, covers), 1):
            known = [anime[e] for e in eps if e in anime]
            span = f"{eps[0]}–{eps[-1]}" if len(eps) > 1 else f"{eps[0]}" if eps else ""
            missing = "subs missing" in cut["tags"].lower()
            sub = subtitles.get(cut["label"].lower())
            # With subtitles from here, the file's own "[Subs Missing]" is no longer true.
            name = re.sub(r"\[subs missing\]", "[en]", cut["name"], flags=re.I) if sub else cut["name"]
            facts = [f"Anime {span}" if span else "", "Dual audio" if "dual" in cut["tags"].lower() else "English audio"]
            notes = ["No subtitles yet" if missing and not sub else "", guide if n == 1 else ""]
            text = " ".join(dict.fromkeys(filter(None, (v.get("overview") or v.get("description") for v in known))))
            video = {
                "id": cut["id"],
                "title": cut["title"],
                "season": season,
                "episode": n,
                "released": known[-1]["released"] if known else "2024-01-01T00:00:00.000Z",
                "overview": "\n".join(filter(None, [" • ".join(filter(None, facts)), *notes, text])),
            }
            # TVmaze's picture, as Cinemeta's are often gone
            if picture := next((stills[e - 1] for e in eps if e <= len(stills) and stills[e - 1]), None) or (known[0].get("thumbnail") if known else None):
                video["thumbnail"] = picture
            if info["minutes"]:
                video["runtime"] = f"{round(info['minutes'] / len(cuts))} min"
            videos.append(video)
            if eps:
                trakt[cut["id"]] = [["one-piece", sum(e >= s for s in TRAKT_SEASONS), e] for e in eps]
            size = sizes[cut["file"]]
            stream = {
                "name": "Fun Pace\n1080p" if "1080p" in cut["tags"] else "Fun Pace",
                "description": f"{name}\n{facts[1]}" + (f" • {size / 1e6:.0f} MB" if size else "") + " • Google Drive",
                "url": download_url(cut["file"], name),
                "behaviorHints": {"notWebReady": True, "bingeGroup": "fun-pace", "filename": name, **({"videoSize": size} if size else {})},
            }
            if sub:
                write(f"subtitles/{cut['id']}.ass", with_fonts(get(sub)[0], fonts))
                stream["subtitles"] = [{"id": f"{cut['id']}-en", "lang": "eng", "url": f"{SITE}/subtitles/{cut['id']}.ass?v=2"}]
            write(f"stream/series/{cut['id']}.json", {"streams": [stream]})

    if len({v["id"] for v in videos}) != len(videos):
        raise ValueError("two episodes have the same id")
    try:
        before = len(json.loads(urllib.request.urlopen(f"{SITE}/meta/series/{META}.json", timeout=30).read())["meta"]["videos"])
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        before = 40
    if len(videos) < before - 3:
        raise ValueError(f"only {len(videos)} episodes, {before} before")

    preview = {
        "id": META,
        "type": "series",
        "name": "Fun Pace",
        "poster": f"{OWN_POSTERS}/{META}.jpg?v=2",
        "background": f"https://images.metahub.space/background/medium/{ANIME}/img",
        "genres": ["Animation", "Action", "Adventure"],
        "description": "One Piece's filler arcs, cut to fit between One Pace's: no repeated scenes, no recaps and no spoilers in the intros. A fan edit, not affiliated with One Pace.",
    }
    manifest = {
        "id": "io.github.ang3lo-azevedo.fun-pace",
        "version": "1.0.0",
        "name": "Fun Pace",
        "description": "Fun Pace: One Piece's filler arcs, cut to fit between One Pace's. Plays the project's own Google Drive files. Unofficial.",
        "logo": f"{POSTERS}/logo.png",
        "types": ["series"],
        "resources": ["catalog", {"name": "meta", "types": ["series"], "idPrefixes": [META]}, {"name": "stream", "types": ["series"], "idPrefixes": ["fp_"]}],
        "idPrefixes": [META, "fp_"],
        "catalogs": [{"type": "series", "id": META, "name": "Fun Pace"}],
    }
    write("manifest.json", manifest)
    write(f"catalog/series/{META}.json", {"metas": [preview]})
    links = [{"name": "Fun Pace's sheet", "category": "Links", "url": f"https://docs.google.com/spreadsheets/d/{SHEET}"}]
    write(f"meta/series/{META}.json", {"meta": {**preview, "releaseInfo": "1999-", "links": links, "seasons": seasons, "videos": videos}})
    write("trakt.json", {"videos": trakt})
    with open(os.path.join(ROOT, "index.html"), "rb") as f:
        write("index.html", f.read())
    unknown = sum(s is None for s in sizes.values())
    print(f"{len(videos)} episodes in {len(seasons)} arcs, {sum(1 for _ in os.scandir(os.path.join(OUT, 'subtitles')))} with added subtitles, {unknown} files limited by Google now ({datetime.date.today()})")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"::error::Fun Pace addon: {type(exc).__name__}: {exc}")
