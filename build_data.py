#!/usr/bin/env python3
"""
build_data.py - Baut shards.json (alle Shards inkl. Beschaffungswegen)
und recipes.json (alle Fusions-Kombis).

Quellen (Open Source, werden live von GitHub geladen):
  - SkyShards (Campionnn/SkyShards):
      fusion-properties.json  Rarity, Kategorie, Familie
      fusion-data.json        konkrete Fusions-Rezepte, Shard-Bereich, API-ID
      desc.json               Attributname, Effekt UND die In-Game-Zeilen
                              "How to obtain" (Basis fuer Direkt/Fusion)
      rates.json              grobe Jagd-Rate (Shards pro Stunde) je Shard
  - NEU-Repo (NotEnoughUpdates):
      constants/attribute_shards.json   echte interne Attribut-IDs und -Namen
      items/ATTRIBUTE_SHARD_*.json      Kopf-Textur (SkullOwner) und In-Game-Lore

Nach einem Update ist das NEU-Repo meist ein paar Wochen vor SkyShards. Shards, die
SkyShards noch nicht kennt, kommen deshalb aus dem NEU-Repo dazu (siehe SUPPLEMENT).

Einmal ausfuehren, dann liegen shards.json und recipes.json neben dem Tracker.
Nach einem Skyblock-Update einfach erneut ausfuehren.
"""

import base64
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SKYSHARDS = "https://raw.githubusercontent.com/Campionnn/SkyShards/master"
NEU = "https://raw.githubusercontent.com/NotEnoughUpdates/NotEnoughUpdates-REPO/master"

RARITY_ORDER = ["Common", "Uncommon", "Rare", "Epic", "Legendary"]
MAX_EXAMPLES = 3

# Shards, die SkyShards noch nicht kennt. Name, Rarity, Attribut, Effekt und Kopf
# kommen aus dem NEU-Repo; hier steht nur, was dort fehlt. Sobald SkyShards den
# Shard fuehrt, wird der Eintrag ignoriert und kann weg.
#   twin = Shard mit gleicher Rarity, Kategorie, Familie und Menge. Fusionen haengen
#          nur davon ab, also passt der neue Shard in dieselben Kombis als Zutat.
SUPPLEMENT = {
    "L51": {   # Packmaster, seit 0.28 (8.12.2026)
        "type": "Combat",
        "twin": "L54",   # Paragon
        "direct_methods": ["Dropped by Sven Packmaster (Tier V) at Wolf Slayer LVL 7. (1% Chance)"],
    },
}

# Effekte, die ein Update geaendert hat, bevor SkyShards nachgezogen ist.
# Fuer diese Shards gilt der Text aus der In-Game-Lore im NEU-Repo.
EFFECT_FROM_NEU = {
    "R81", "E60",   # 14.10.2026: Fiesta Flask verdoppelt
    "R56",          # 0.27.3: Magic-Find-Rework, halber Wert
    "R43", "R58",   # 0.28: Copper heisst Brass, Pet-EXP heisst Pet Growth
}
# Hier weicht SkyShards absichtlich ab (ausfuehrlicher als die Lore) - nicht melden.
EFFECT_KNOWN_DIFF = {"C19", "C27", "U16", "R19", "L30"}


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "shard-tracker-build"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


SKULL_VALUE = re.compile(r'Value:"([^"]+)"')
TEXTURE_HASH = re.compile(r"/texture/([0-9a-f]{20,})")


def fetch_item(internal_name):
    """Item-Datei des Shards aus dem NEU-Repo, oder None."""
    try:
        return fetch_json(f"{NEU}/items/{urllib.parse.quote(internal_name)}.json")
    except Exception:
        return None


def skin_hash(item):
    """Textur-Hash des Spielerkopfs, den das Spiel fuer diesen Shard zeigt.

    Steckt im SkullOwner-NBT des Items als base64-JSON:
    {"textures":{"SKIN":{"url":"http://textures.minecraft.net/texture/<hash>"}}}
    Die Seite laedt das Bild spaeter direkt von textures.minecraft.net.
    """
    m = SKULL_VALUE.search((item or {}).get("nbttag", ""))
    if not m:
        return None   # kein Kopf, sondern ein Block-Item (Sea Lantern, Packed Ice, ...)
    raw = m.group(1)
    try:
        decoded = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
    except Exception:
        return None
    h = TEXTURE_HASH.search(decoded)
    return h.group(1) if h else None


def lore_effect(item):
    """Effekt aus der In-Game-Lore. Die zeigt nur Level 1 ("+0.25%")."""
    lines = []
    for line in (item or {}).get("lore", [])[1:]:     # Zeile 0 ist der Attributname
        line = re.sub(r"\u00a7.", "", line)
        if not line.strip():
            break
        lines.append(line)
    return " ".join("".join(c for c in " ".join(lines) if not is_icon(c)).split())


def level_range(effect):
    """"+0.25%" -> "0.25-2.5%": Attribute steigen linear, Level 10 ist das Zehnfache."""
    return re.sub(r"\+(\d+(?:\.\d+)?)",
                  lambda m: f"{m.group(1)}-{float(m.group(1)) * 10:g}", effect)


def same_effect(ranged, lore):
    """Sagt der Text mit Level-Spannen dasselbe wie die Lore von Level 1?"""
    level_1 = re.sub(r"(\d+(?:\.\d+)?)-\d+(?:\.\d+)?", r"\1", ranged)
    norm = lambda t: re.sub(r"[^a-z0-9.]", "", t.lower())
    return norm(level_1) == norm(lore)


# Shards, die im Spiel kein Spielerkopf sind (Vanilla-Mobkopf oder Block).
# 1) Gibt es den gleichnamigen Mob im Bestiary, nehmen wir Hypixels Kopf dafuer.
BESTIARY_ALIAS = {"Wither": "Wither Skeleton"}
# 2) Sonst ein eigenes Pixel-Icon aus dem Ordner icons/ (Block = Wuerfel, Sprite = flach).
LOCAL_ICONS = {
    "Glacite Walker":    ("icons/packed_ice.png", "block"),
    "Obsidian Defender": ("icons/obsidian.png",   "block"),
    "Flora":             ("icons/sunflower.png",  "sprite"),
}


def bestiary_heads(bestiary):
    """Mobname -> Textur-Hash aus NEUs bestiary.json."""
    heads = {}

    def walk(node):
        if isinstance(node, dict):
            name = re.sub(r"\u00a7.", "", str(node.get("name", "")))
            raw = node.get("texture")
            if name and isinstance(raw, str):
                try:
                    dec = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
                    h = TEXTURE_HASH.search(dec)
                    if h:
                        heads.setdefault(name, h.group(1))
                except Exception:
                    pass
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(bestiary)
    return heads


def is_icon(c):
    """Private-Use-Zeichen: die Minecraft-Icons vor Stat-Namen."""
    return "\ue000" <= c <= "\uf8ff"


def flatten(nodes):
    """Minecraft-Textbausteine ({t:..}, {range:[a,b]}) zu Klartext."""
    out = []
    for n in nodes or []:
        if "t" in n:
            out.append(n["t"])
        elif "range" in n:
            lo, hi = n["range"]
            out.append(f"{lo}-{hi}{n.get('unit', '')}")
    return "".join(c for c in "".join(out) if not is_icon(c))


# Die Quelle liefert vereinzelt kaputte Zeilen mit Farbcode-Resten
# (z.B. bei Rainbug: "lIlIlIlIlIlIlI%gray%% Critter Safari."). Den Muell
# vorne abschneiden und den lesbaren Rest behalten.
BROKEN = re.compile(r"^lIlI[lI]*(?:%\w*%+)?\s*")


def clean_line(line):
    txt = " ".join(flatten(line).replace("-", "-").split()).lstrip("- ").strip()
    if BROKEN.search(txt):
        txt = BROKEN.sub("", txt).strip()
    return txt if len(txt) >= 6 else ""


def main():
    print("Lade SkyShards-Daten ...")
    props = fetch_json(f"{SKYSHARDS}/public/fusion-properties.json")
    fusion = fetch_json(f"{SKYSHARDS}/public/fusion-data.json")   # ~3 MB
    desc = fetch_json(f"{SKYSHARDS}/src/desc.json")
    rates = fetch_json(f"{SKYSHARDS}/public/rates.json")
    print("Lade NEU-Konstanten (echte Attribut-IDs) ...")
    neu = fetch_json(f"{NEU}/constants/attribute_shards.json")
    print(f"  {len(props)} Shards gefunden")

    # Die Hypixel-API schluesselt attributes.stacks nach der INTERNEN Attribut-ID,
    # nicht nach dem Anzeigenamen. Bei umbenannten Attributen faellt das auseinander:
    # Drowned heisst intern humanoid_ruler, obwohl das Attribut "Undead Fortune" ist.
    # Darum die ID aus dem Item-Namen im NEU-Repo ziehen, den desc-Slug nur als Alias.
    real_id = {}
    internal_by_sid = {}
    neu_by_sid = {}
    for e in neu.get("attributes", []):
        internal = e.get("internalName", "")
        if internal.startswith("ATTRIBUTE_SHARD_"):
            real_id[e["shardId"]] = internal.replace("ATTRIBUTE_SHARD_", "").split(";")[0].lower()
            internal_by_sid[e["shardId"]] = internal
            neu_by_sid[e["shardId"]] = e

    # Shards, die man nicht syphonen kann (nur Fusionsmaterial, z.B. Chameleon)
    fusion_only = set(neu.get("unconsumable_attributes") or ["SHARD_CHAMELEON"])

    print(f"Lade Item-Dateien (Kopf, Lore) fuer {len(internal_by_sid)} Shards ...")
    with ThreadPoolExecutor(max_workers=12) as pool:
        sids = list(internal_by_sid)
        items = dict(zip(sids, pool.map(lambda s: fetch_item(internal_by_sid[s]), sids)))
    skins = {sid: skin_hash(item) for sid, item in items.items()}
    print("Lade Bestiary (Ersatz-Koepfe) ...")
    mob_heads = bestiary_heads(fetch_json(f"{NEU}/constants/bestiary.json"))

    fd_shards = fusion["shards"]
    recipes = fusion.get("recipes", {})

    # Shards aus dem NEU-Repo, die SkyShards noch fehlen, in dessen Format bringen
    added = [sid for sid in neu_by_sid if sid not in props]
    for sid in added:
        e, extra = neu_by_sid[sid], SUPPLEMENT.get(sid, {})
        twin = extra.get("twin")
        props[sid] = {
            "name": e["displayName"],
            "rarity": e["rarity"],
            "category": e.get("alignment"),
            "family": e.get("family") or [],
        }
        fd_shards[sid] = {
            "internal_id": e["bazaarName"],
            "type": extra.get("type"),
            "fuse_amount": fd_shards.get(twin, {}).get("fuse_amount", 5),
        }
        desc[sid] = {"how_to_hunt": [[{"t": m}] for m in extra.get("direct_methods")
                                     or ["Neu im Spiel, Fundort noch nicht in den Quelldaten."]]}
        if twin:
            for by_qty in recipes.values():
                for pairs in by_qty.values():
                    pairs += [[sid if x == twin else x for x in p] for p in pairs if twin in p]

    # Erst Grunddaten, dann Rezepte (die brauchen die Grunddaten aller Shards)
    base = {}
    for sid, p in props.items():
        fd = fd_shards.get(sid, {})
        d = desc.get(sid, {})

        lines = [clean_line(l) for l in d.get("how_to_hunt", [])]
        lines = [l for l in lines if l]
        fusion_rules = [l for l in lines if l.lower().startswith("fusing")]
        direct = [l for l in lines if not l.lower().startswith("fusing")]

        effect = " ".join(flatten(d.get("description")).split())
        neu_effect = lore_effect(items.get(sid))
        if neu_effect and (sid in added or sid in EFFECT_FROM_NEU):
            effect = level_range(neu_effect)

        base[sid] = {
            "shard_id": sid,
            "name": p.get("name") or fd.get("name"),
            "api_id": fd.get("internal_id"),
            # Name aus dem NEU-Repo, der ist nach Umbenennungen schneller aktuell
            "attribute": neu_by_sid.get(sid, {}).get("abilityName") or d.get("title"),
            "attribute_id": real_id.get(sid) or d.get("id"),
            "attribute_aliases": sorted({x for x in (d.get("id"), real_id.get(sid)) if x}
                                        - {real_id.get(sid) or d.get("id")}),
            "effect": effect,
            "rarity": (p.get("rarity") or fd.get("rarity") or "").capitalize(),
            "skin": skins.get(sid),                  # textures.minecraft.net/texture/<skin>
            "skin_source": "item" if skins.get(sid) else None,
            "syphonable": fd.get("internal_id") not in fusion_only,
            "category": p.get("category"),           # Forest / Water / Combat
            "type": fd.get("type"),                  # Bereich: Foraging, Fishing, ...
            "family": p.get("family") or [],
            "fuse_amount": fd.get("fuse_amount"),
            "direct_methods": direct,                # leer = nur ueber Fusion
            "obtainable_directly": bool(direct),
            "rate": rates.get(sid) or None,          # Shards pro Stunde, grob
            "fusion_rules": fusion_rules,
            # Maschinenlesbare Regel: "Forest&Common" + "Uncommon+"
            # & = und, | = oder, "X+" = X oder hoeher, "X Shard" = genau dieser Shard
            "fuse_inputs": [p.get("input1") or "", p.get("input2") or ""],
            "fusion_examples": [],
        }

    # Ersatz fuer Shards ohne eigenen Kopf
    for info in base.values():
        if info["skin"]:
            continue
        mob = BESTIARY_ALIAS.get(info["name"], info["name"])
        if mob in mob_heads:
            info["skin"] = mob_heads[mob]
            info["skin_source"] = "bestiary"
        elif info["name"] in LOCAL_ICONS:
            info["icon"], info["icon_kind"] = LOCAL_ICONS[info["name"]]

    # Konkrete Fusions-Rezepte: die praktischsten zuerst
    # (Zutaten die man selbst jagen kann > alles andere, dann niedrige Rarity)
    def rank(pair_and_qty):
        (a, b), qty = pair_and_qty
        ia, ib = base.get(a), base.get(b)
        if not ia or not ib:
            return (9, 9, 9)
        direct_score = -(int(ia["obtainable_directly"]) + int(ib["obtainable_directly"]))
        rarity_score = sum(
            RARITY_ORDER.index(i["rarity"]) if i["rarity"] in RARITY_ORDER else 5
            for i in (ia, ib)
        )
        return (direct_score, rarity_score, -qty)

    for sid, info in base.items():
        cands = []
        seen = set()
        for qty, pairs in (recipes.get(sid) or {}).items():
            for a, b in pairs:
                key = tuple(sorted((a, b)))
                if key in seen:
                    continue
                seen.add(key)
                cands.append(((a, b), int(qty)))
        cands.sort(key=rank)

        for (a, b), qty in cands[:MAX_EXAMPLES]:
            ia, ib = base.get(a), base.get(b)
            if not ia or not ib:
                continue
            def label(i):
                return f"{i['name']} ({i['rarity']}, {i['category']})"
            txt = f"{label(ia)} + {label(ib)}"
            if qty > 1:
                txt += f" = {qty}x"
            info["fusion_examples"].append(txt)

    out = {info["api_id"]: info for info in base.values() if info.get("api_id")}

    with open("shards.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    # Alle Kombis kommen in eine eigene Datei, die die Seite nachlaedt (~70 KB
    # gezippt). Die Regel allein reicht nicht: Passt eine Paarung auf mehrere
    # Fusionen, haben andere Vorrang, und es kommt etwas anderes raus.
    #   ids     Shard-IDs; die Kombis nennen nur die Position in dieser Liste
    #   combos  Ziel -> Menge -> [[a, b1, b2, ...], ...] heisst a+b1, a+b2, ...
    ids = list(base)
    pos = {sid: n for n, sid in enumerate(ids)}
    combos, total = {}, 0
    for api, info in out.items():
        by_qty = {}
        for qty, pairs in (recipes.get(info["shard_id"]) or {}).items():
            groups = {}
            for a, b in {tuple(sorted(p, key=pos.get)) for p in pairs}:
                groups.setdefault(pos[a], []).append(pos[b])
            if groups:
                by_qty[qty] = [[a] + sorted(bs) for a, bs in sorted(groups.items())]
                total += sum(map(len, groups.values()))
        if by_qty:
            combos[api] = by_qty

    with open("recipes.json", "w", encoding="utf-8") as f:
        json.dump({"ids": ids, "combos": combos}, f, separators=(",", ":"))

    renamed = sum(1 for i in out.values() if i["attribute_aliases"])
    no_skin = [i["name"] for i in out.values() if not i["skin"] and not i.get("icon")]
    from_best = [i["name"] for i in out.values() if i.get("skin_source") == "bestiary"]
    local = [i["name"] for i in out.values() if i.get("icon")]
    print("Kopf aus dem Bestiary:", ", ".join(from_best) or "-")
    print("Eigenes Icon:", ", ".join(local) or "-")
    print("Nicht syphonbar:", ", ".join(i["name"] for i in out.values() if not i["syphonable"]) or "-")
    print(f"Koepfe: {len(out) - len(no_skin)}/{len(out)}"
          + (f" (ohne: {', '.join(no_skin[:8])})" if no_skin else ""))
    direct = sum(1 for i in out.values() if i["obtainable_directly"])
    print(f"OK: {len(out)} Shards -> shards.json ({renamed} mit abweichender Alt-ID)")
    print(f"     davon {direct} direkt erhaeltlich, {len(out) - direct} nur durch Fusion")
    print(f"OK: {total} Kombis fuer {len(combos)} Shards -> recipes.json")

    # Was die Quellen noch nicht hergeben oder wo sie sich widersprechen
    for sid in added:
        hint = "" if sid in SUPPLEMENT else "  <- Fundort und Zwilling in SUPPLEMENT nachtragen!"
        print(f"Fehlt bei SkyShards, aus dem NEU-Repo ergaenzt: {base[sid]['name']} ({sid}){hint}")
    for sid in SUPPLEMENT:
        if sid not in added:
            print(f"SkyShards kennt {base[sid]['name']} ({sid}) jetzt, SUPPLEMENT-Eintrag kann weg")
    for sid, info in base.items():
        neu_effect = lore_effect(items.get(sid))
        if neu_effect and sid not in EFFECT_KNOWN_DIFF and not same_effect(info["effect"], neu_effect):
            print(f"Effekt pruefen: {info['name']} ({sid})\n"
                  f"    SkyShards: {info['effect']}\n    NEU-Repo:  {neu_effect}")


if __name__ == "__main__":
    main()
