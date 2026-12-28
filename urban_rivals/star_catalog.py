"""Full per-star-level card catalog built from official_evolution_pages.

Accounts for every character's stats, clan bonus, and ability at each star
level (1..max_stars), including characters that unlock or change abilities
before their maximum star level. Falls back gracefully to a neutral Card
wrapper when an ability uses mechanics not yet modeled by engine.parse_effect.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
from pathlib import Path
import re
import unicodedata

from .engine import Card, Effect, parse_effect
from .card_text import annotate


# Cards the live game prints differently from the saved official pages:
# (name, level) -> what changed. An old version with other stats stays known,
# for recorded matches from before the change.
LIVE_CHANGES = {        # all confirmed on the official card pages, 23 and 24 Dec 2026
    ("Dunkelstern", 3): {"damage": 4, "ability": "Repris.: Toxin 1, Min 3"},      # live, 10 Dec 2026
    ("Dunkelstern", 4): {"ability": "Repris.: Consume 1, Min 1"},                 # (was Min 4)
    ("Dark Estalt", 2): {"power": 7, "damage": 2},                                # iClintz, 21 Dec 2026
    ("Dark Estalt", 3): {"power": 7, "damage": 4},                                # live, 21 Dec 2026
    ("Scylla Cr", 2): {"ability": "Equalizer: -1 Opp Damage, Min 3"},             # live, 23 Dec 2026 (was Min 2)
    ("Scylla Cr", 3): {"ability": "Equalizer: -1 Opp Damage, Min 3"},             # (was Min 2)
    ("ED-O", 3): {"power": 7},                                                    # live, 23 Dec 2026 (was 8)
    ("ED-O", 4): {"power": 7},                                                    # (was 8)
    ("Sigma Cr", 2): {"power": 8, "ability": "Poison 2, Min 4", "ability_unlock_level": 2},   # live, 23 Dec 2026 (was 6/1, no ability)
    ("Gregor Ld", 3): {"ability": "Asymmetry: Cancel Opp. Power Mod."},           # (was Protection: Power)
    ("Gregor Ld", 4): {"ability": "Asymmetry: Cancel Opp. Power Mod."},           # live, 23 Dec 2026 (was Protection: Power)
    # Official pages of the 306 cards met live in Dec 2026, re-read on 23 Dec:
    ("Oxen", 2): {"power": 7, "damage": 2, "ability": "-3 Opp. Life Min 5", "ability_unlock_level": 2},     # (was 5/3, no ability)
    ("Leone Cr", 4): {"power": 6, "damage": 7, "ability": "Reprisal: Stop Opp. Ability"},   # (was 7/6, Confidence)
    ("Shinobi", 4): {"ability": "Revenge: Stop Opp. Ability"},                    # (was Confidence)
    ("Allie", 3): {"power": 7, "damage": 5, "ability": "Revenge: Copy: Opp. Ability", "ability_unlock_level": 3},   # (was 4/3, no ability)
    ("Talhia", 3): {"ability": "Dope 3, Max. 3"},                                 # (was Max. 4)
    ("Talhia", 4): {"ability": "Dope 3, Max. 3"},                                 # (was Max. 4)
    ("Dark Carlos", 1): {"ability": "Equalizer: Attack +3"},                      # (was +2)
    # All 2,515 official pages, re-read on 24 Dec 2026: 15 more cards had changed.
    ("Baldovino", 4): {"power": 8, "damage": 5, "ability": "-2 Opp Pillz. Min 4", "ability_unlock_level": 4},   # (was 7/4, no ability)
    ("Kalindra Cr", 3): {"power": 7, "damage": 2, "ability": "+1 Life Per Damage", "ability_unlock_level": 3},   # (was 6/3, no ability)
    ("Kalindra Cr", 4): {"power": 7},                                             # (was 8/3)
    ("Behemoth Cr", 3): {"power": 9, "damage": 6, "ability": "Cancel Opp. Pillz & Life Modif.", "ability_unlock_level": 3},   # (was 8/3, no ability)
    ("Behemoth Cr", 4): {"power": 9, "damage": 8},                                # (was 8/7)
    ("Scarlacc", 2): {"damage": 4},                                               # (was 1/5)
    ("Scarlacc", 3): {"power": 9, "damage": 4, "ability": "Victory Or Defeat: Corrosion 1, Min 0", "ability_unlock_level": 3},   # (was 8/5, no ability)
    ("Death Adder Cr", 4): {"damage": 7},                                         # (was 8/5)
    ("Captn Rescue Cr", 4): {"ability": "Asymmetry: Stop Opp. Ability"},          # (was Stop Opp. Ability)
    ("Duchess", 4): {"damage": 4, "ability": "Power And Damage Exchange", "ability_unlock_level": 4},   # (was 4/3, no ability)
    ("Volkan Cr", 3): {"power": 9, "ability": "Victory Or Defeat: Combust 1, Min 3", "ability_unlock_level": 3},   # (was 6/4, no ability)
    ("Bender", 2): {"damage": 5},                                                 # (was 2/6)
    ("Bender", 3): {"power": 7, "damage": 5, "ability": "Power +2", "ability_unlock_level": 3},   # (was 4/6, no ability)
    ("Dark Kaizerin", 2): {"power": 8, "ability": "-2 Opp Pillz. Min 5"},         # (was 7/2, -2 Opp Pillz. Min 2)
    ("Dark Kaizerin", 3): {"damage": 4, "ability": "-2 Opp Pillz. Min 5"},        # (was 8/3, -2 Opp Pillz. Min 2)
    ("Dark Kaizerin", 4): {"damage": 5, "ability": "-2 Opp Pillz. Min 5"},        # (was 8/4, -2 Opp Pillz. Min 2)
    ("Alekperov", 1): {"ability": "-2 Opp Power, Min 5"},                         # (was -2 Opp Power, Min 6)
    ("Lapinka", 3): {"power": 9, "damage": 2, "ability": "Victory Or Defeat : +4 Life", "ability_unlock_level": 3},   # (was 3/1, no ability)
    ("Lapinka", 4): {"ability": "Victory Or Defeat : +4 Life"},                   # (was Victory Or Defeat : +3 Life)
    ("Buford", 2): {"ability": "Bet > 4 Pillz: -4 Opp. Life Min 3"},              # (was Bet > 4 Pillz: -3 Opp. Life Min 3)
    ("Zerkov", 4): {"power": 7, "ability": "Victory Or Defeat : +2 Life"},        # (was 8/4, Victory Or Defeat : +1 Life)
    ("Maelt Riv", 2): {"power": 8},                                               # (was 7/2)
}

# What a "Day: ..." ability becomes at night. A page shows only the half for the
# game's clock at that moment; the pages of all cards saved by day were read
# again at night on 24 Dec 2026.
NIGHT_HALVES = {        # (name, level, power, damage)
    ("Zodiack", 3, 5, 6): "Night: Copy: Opp. Power",
    ("Dan", 3, 7, 4): "Night: Degrowth: Damage +1 Max. 7",
    ("Aigwon", 4, 6, 6): "Night: -2 Opp Pow. And Damage, Min 2",
    ("Aigwon Noel", 4, 6, 6): "Night: Courage: -4 Opp Power, Min 2",
    ("Marshal Cr", 2, 7, 2): "Night: Stop Opp. Ability",
    ("Marshal Cr", 3, 7, 4): "Night: Stop Opp. Ability",
    ("Marshal Cr", 4, 7, 5): "Night: Stop Opp. Ability",
    ("Marshal Cr", 5, 8, 6): "Night: Stop Opp. Ability",
    ("Dakota Cr", 2, 8, 2): "Night: Revenge: +1 Life Per Damage",
    ("Judge Lynch", 1, 5, 3): "Night: -1 Opp Att. Per Life Left, Min 1",
    ("Judge Lynch", 2, 6, 3): "Night: -1 Opp Att. Per Life Left, Min 1",
    ("Judge Lynch", 3, 6, 4): "Night: -2 Opp Att. Per Life Left, Min 1",
    ("Tannen", 5, 8, 7): "Night: Backlash: - 2 Pillz Min 4",
    ("Bambino Cr", 3, 8, 3): "Night: Power And Damage + 1",
    ("Djanghost Ld", 1, 5, 1): "Night: -4 Opp Power, Min 4",
    ("Djanghost Ld", 2, 5, 3): "Night: -4 Opp Power, Min 4",
    ("Djanghost Ld", 3, 5, 4): "Night: -4 Opp Power, Min 4",
    ("Djanghost Ld", 4, 5, 6): "Night: -4 Opp Power, Min 4",
    ("Dizzy Vulture", 2, 7, 1): "Night: Equalizer: +1 Life",
    ("Sentenza Cr", 3, 7, 4): "Night: Cancel Opp. Attack Modif.",
    ("Sentenza Cr", 4, 7, 6): "Night: Cancel Opp. Attack Modif.",
    ("Sentenza Cr", 5, 8, 8): "Night: Cancel Opp. Attack Modif.",
    ("Serleena", 2, 7, 2): "Night: Revenge: Damage Exchange",
    ("Schwarz", 2, 8, 2): "Night: Confid.: -2 Opp Pow. & Damage, Min 3",
    ("Schwarz", 3, 8, 4): "Night: Confid.: -2 Opp Pow. & Damage, Min 3",
    ("Consuelo", 4, 7, 4): "Night: +1 Life Per Damage",
    ("McBrown", 2, 7, 2): "Night: Recover 1 Pillz Out Of 2",
    ("Sioux", 5, 8, 6): "Night: Defeat: Equalizer: +1 Life",
    ("MKali", 4, 7, 6): "Night: +2 Life",
    ("MKali", 5, 7, 7): "Night: +2 Life",
    ("Anan", 1, 8, 1): "Night: Cancel Opp. Power Modif.",
    ("Anan", 2, 8, 2): "Night: Cancel Opp. Power Modif.",
    ("Hollow Spyke", 4, 7, 5): "Night: Power +4",
    ("Graou", 1, 8, 1): "Night: Reprisal: -1 Opp Damage, Min 0",
    ("Graou", 2, 8, 2): "Night: Reprisal: -2 Opp Damage, Min 0",
    ("Lyra", 3, 8, 3): "Night: -2 Opp. Life Min 0",
    ("Nox Ld", 2, 8, 2): "Night: +1 Pillz Max. 12",
    ("Nox Ld", 3, 8, 3): "Night: +1 Pillz Max. 12",
    ("Nox Ld", 4, 8, 4): "Night: +2 Pillz Max. 12",
    ("Donna Luna", 2, 5, 3): "Night: -4 Opp Power, Min 3",
    ("Donna Luna", 3, 5, 6): "Night: Brawl: -5 Opp Attack, Min 8",
    ("Donna Luna", 4, 9, 6): "Night: Cancel Opp. Pillz & Life Modif.",
    ("Cango & Tash", 1, 8, 1): "Night: Courage: Damage +3",
    ("Cango & Tash", 2, 8, 2): "Night: Courage: Damage +3",
    ("Skeletrezar", 1, 7, 1): "Night: Stop Opp. Ability",
    ("Skeletrezar", 2, 8, 1): "Night: Stop Opp. Ability",
}

# Cards newer than the saved official pages (which end at number 2731, 21 Dec
# 2026), one level each, exactly as printed on a live board: dicts of name,
# clan, level, power, damage, ability and bonus. Their other levels are
# unknown: such a card is then played on its printed numbers alone.
LIVE_CARDS = ()


def _normalize(text: str) -> str:
    from .vision import PLAIN_LETTERS      # the same letters as the on-screen names
    text = unicodedata.normalize("NFKD", text.casefold().translate(PLAIN_LETTERS))
    return re.sub(r"[^a-z0-9]", "", text)


# Letters that look like digits in the game's title font: "L LACE01" reads LLACEOI.
_LOOKALIKE = str.maketrans("oil", "011")


def _safe_parse_effects(text: str) -> tuple[tuple[Effect, ...], bool]:
    """Return (effects, fully_parsed). Never raises on unmodeled card text."""
    cleaned = (text or "").strip()
    if not cleaned or cleaned.lower() in {"none", "no ability", "no bonus", "-"}:
        return (), True
    try:
        return parse_effect(cleaned), True
    except ValueError:
        return (), False


@dataclass(frozen=True)
class StarEvolution:
    name: str
    norm_name: str
    level: int
    max_level: int
    power: int
    damage: int
    clan: str
    ability_text: str
    bonus_text: str
    ability_unlock_level: int | None
    ability_unlocked: bool
    ability_parsed: bool
    bonus_parsed: bool
    card: Card


class StarCatalog:
    """Per-star-level catalog covering all 2,507+ official Urban Rivals cards."""

    def __init__(self, reference_path: str | Path | None = None):
        path = (
            Path(reference_path)
            if reference_path is not None
            else Path(__file__).resolve().parent / "data" / "card_reference.json"
        )
        raw = json.loads(path.read_text(encoding="utf-8"))
        pages = list(raw.get("official_evolution_pages", []))
        known = {_normalize(str(lvl.get("name", ""))) for page in pages for lvl in page.get("levels") or []}
        new = [card for card in LIVE_CARDS if _normalize(card["name"]) not in known]
        pages += [{"levels": [card]} for card in new]
        self._one_level = {_normalize(card["name"]) for card in new}
        self._by_name: dict[str, list[StarEvolution]] = {}
        self._by_name_level: dict[tuple[str, int], StarEvolution] = {}

        for page in pages:
            levels = page.get("levels") or []
            if not levels:
                continue
            max_level = max(int(lvl.get("level", 1)) for lvl in levels)
            versions = []
            for lvl in levels:
                change = LIVE_CHANGES.get((lvl.get("name"), lvl.get("level")))
                if change is None or "power" in change or "damage" in change:
                    versions.append(lvl)
                if change is not None:          # last, so it is the level's current version
                    versions.append({**lvl, **change})
            for lvl in versions:
                name = str(lvl.get("name", "")).strip()
                if not name:
                    continue
                norm = _normalize(name)
                level = int(lvl["level"])
                power = int(lvl["power"])
                damage = int(lvl["damage"])
                clan = str(lvl.get("clan", "")).strip()
                raw_ability = str(lvl.get("ability") or "").strip()
                bonus_text = str(lvl.get("bonus") or "").strip()
                unlock_lvl = lvl.get("ability_unlock_level")
                if unlock_lvl is not None:
                    unlock_lvl = int(unlock_lvl)

                # An ability is active at this star level if it has text and
                # either no unlock_level is specified or level >= unlock_level.
                ability_unlocked = bool(
                    raw_ability
                    and raw_ability.lower() not in {"none", "no ability", "-"}
                    and (unlock_lvl is None or level >= unlock_lvl)
                )
                active_ability_text = annotate(raw_ability, clan, page.get("url"), "ability") if ability_unlocked else ""
                bonus_text = annotate(bonus_text, clan, page.get("url"), "bonus")
                ability_effects, ability_parsed = _safe_parse_effects(active_ability_text)
                if active_ability_text.startswith("Day:") and " / " not in active_ability_text:
                    # Only the effects: the text stays the one the page prints.
                    ability_effects += parse_effect(NIGHT_HALVES.get((name, level, power, damage), ""))
                bonus_effects, bonus_parsed = _safe_parse_effects(bonus_text)

                card = Card(
                    name=name,
                    power=power,
                    damage=damage,
                    clan=clan,
                    ability=ability_effects,
                    bonus=bonus_effects,
                    stars=level,
                )
                evo = StarEvolution(
                    name=name,
                    norm_name=norm,
                    level=level,
                    max_level=max_level,
                    power=power,
                    damage=damage,
                    clan=clan,
                    ability_text=active_ability_text,
                    bonus_text=bonus_text,
                    ability_unlock_level=unlock_lvl,
                    ability_unlocked=ability_unlocked,
                    ability_parsed=ability_parsed,
                    bonus_parsed=bonus_parsed,
                    card=card,
                )
                self._by_name.setdefault(norm, []).append(evo)
                self._by_name_level[(norm, level)] = evo

        for norm, evos in self._by_name.items():
            evos.sort(key=lambda e: e.level)
        looks: dict[str, list[str]] = {}
        for norm in self._by_name:
            looks.setdefault(norm.translate(_LOOKALIKE), []).append(norm)
        self._by_look = {look: norms[0] for look, norms in looks.items() if len(norms) == 1}

    def __len__(self) -> int:
        return len(self._by_name)

    def evolutions(self, name: str) -> list[StarEvolution]:
        return list(self._by_name.get(_normalize(name), ()))

    def by_face(self, text: str, power: int, damage: int, stars: int | None) -> StarEvolution | None:
        """The one card level with these printed numbers whose ability reads
        like the first part of `text` (the clan bonus follows it): for a title
        that is covered or misread. The ability must match by itself: cards of
        a clan share the bonus, so Nox Ld passed for Talhia on the whole text."""
        read = _normalize(text)
        # As many digits as the card's text has, but others: another card
        # (ED-O's "-3 Opp Damage, Min 0" passed for Jane Ramba Cr's "-2 ...
        # Min 1", 23 Dec 2026). Fewer or more digits prove nothing.
        digits = lambda words: re.findall(r"\d", re.sub(r"min[o0]", "min0", words.replace("0pp", "opp")))
        shown = digits(read)
        scored = []
        for evos in self._by_name.values():
            for e in evos:
                if (e.power, e.damage) != (power, damage) or stars not in (None, e.level):
                    continue
                ability, bonus = _normalize(e.ability_text), _normalize(e.bonus_text)
                if len(ability) < 6 or len(read) <= len(bonus):
                    continue
                own = digits(ability + bonus)
                if len(own) == len(shown) and own != shown:
                    continue
                first = read[:len(read) - len(bonus)] if bonus else read
                last = read[len(read) - len(bonus):] if bonus else ""
                score = difflib.SequenceMatcher(None, first, ability, autojunk=False).ratio()
                if difflib.SequenceMatcher(None, last, bonus, autojunk=False).ratio() >= .7:
                    scored.append((score, len(scored), e))
        scored.sort(reverse=True, key=lambda row: row[:2])
        if not scored or scored[0][0] < .75 or (len(scored) > 1 and scored[0][0] - scored[1][0] < .1):
            return None
        return scored[0][2]

    def levels(self, evo: StarEvolution) -> list[StarEvolution]:
        """Every known level of the same card."""
        return self._by_name[evo.norm_name]

    def by_ability(self, evo: StarEvolution, read) -> StarEvolution:
        """`evo`, or the level of the same card with the same printed power
        and damage whose ability is the one read. read() returns readings of
        the card's text; only called when levels differ in nothing else.
        The numbers in the text must be exactly the other level's and not
        this one's: words alone mislead when the first line is missed
        (Burdock's "After ...: Stop Opp. Bonus" read as "Opp. Bonus")."""
        same = [e for e in self._by_name[evo.norm_name]
                if (e.power, e.damage) == (evo.power, evo.damage) and e.ability_text != evo.ability_text]
        numbers = lambda text: re.findall(r"\d", _normalize(text).replace("0pp", "opp"))
        own = numbers(evo.ability_text + evo.bonus_text)
        twins = [e for e in same if numbers(e.ability_text + e.bonus_text) != own]
        # Same numbers, other words (Harrow Ld, live 17 Dec 2026: level 3
        # "Damage Impose", level 4 "Asymmetry: Damage Exchange", both 8/1, on
        # a frame whose stars are not counted): the read must hold every word
        # only the other level has and none only this one has. A missed first
        # line then settles nothing (Burdock's levels differ by "After ...").
        words = lambda text: set(re.findall(r"[a-z]{4,}", text.lower()))
        own_words = words(evo.ability_text + " " + evo.bonus_text)
        worded = [(e, words(e.ability_text + " " + e.bonus_text)) for e in same if e not in twins]
        worded = [(e, w - own_words, own_words - w) for e, w in worded if w - own_words]
        if not twins and not worded:
            return evo

        def there(word, letters):
            """The word in the read letters, a long one with a letter wrong:
            "Eombusti" (Kontrø Ld's 4 stars counted as 3, live 28 Dec 2026)."""
            n = len(word)
            return word in letters or n >= 6 and any(
                difflib.SequenceMatcher(None, word, letters[i:i + n], autojunk=False).ratio() >= .8
                for i in range(len(letters) - n + 1))
        for text in read():
            fits = [e for e in twins if numbers(e.ability_text + e.bonus_text) == numbers(text)
                    and difflib.SequenceMatcher(None, _normalize(text), _normalize(e.ability_text + e.bonus_text),
                                                autojunk=False).ratio() >= .8]
            if len(fits) == 1:
                return fits[0]
            # OCR often runs words together ("DamageImpose"): look for each
            # word inside the read letters.
            seen = re.sub(r"[^a-z]", "", text.lower())
            fits = [e for e, theirs, mine in worded
                    if all(there(w, seen) for w in theirs) and not any(there(w, seen) for w in mine)]
            if len(fits) == 1:
                return fits[0]
        return evo

    def resolve(
        self,
        name: str,
        stars: int | None = None,
        power: int | None = None,
        damage: int | None = None,
    ) -> StarEvolution | None:
        """Resolve exact active star level using stars and/or (power, damage)."""
        norm = _normalize(name)
        evos = self._by_name.get(norm)
        if not evos and norm.translate(_LOOKALIKE) in self._by_look:
            norm = self._by_look[norm.translate(_LOOKALIKE)]
            evos = self._by_name[norm]
        if not evos and norm:
            # Handle OCR confusions like 0/O (X-ODUS -> X-0DUS), 1/I/l, etc.
            close = difflib.get_close_matches(norm, self._by_name.keys(), n=5, cutoff=0.78)
            for cand_norm in close:
                cand_evos = self._by_name[cand_norm]
                if power is not None and damage is not None:
                    if any(e.power == power and e.damage == damage for e in cand_evos):
                        norm = cand_norm
                        evos = cand_evos
                        break
            if not evos and close:
                norm = close[0]
                evos = self._by_name[norm]
        if not evos:
            return None

        # 1. Exact star level match (cross-checked with stats if provided).
        if stars is not None and (norm, stars) in self._by_name_level:
            cand = self._by_name_level[(norm, stars)]
            if (power is None or cand.power == power) and (damage is None or cand.damage == damage):
                return cand

        # 2. Match by (power, damage) if star count was misread or omitted.
        if power is not None and damage is not None:
            stat_matches = [e for e in evos if e.power == power and e.damage == damage]
            if len(stat_matches) == 1:
                return stat_matches[0]
            if stat_matches:
                # If multiple levels share identical base stats, prefer closest to read stars or max.
                if stars is not None:
                    return min(stat_matches, key=lambda e: abs(e.level - stars))
                return stat_matches[-1]

        if norm in self._one_level and any(seen is not None and seen != known for seen, known in (
                (stars, evos[0].level), (power, evos[0].power), (damage, evos[0].damage))):
            return None                        # a level of a new card not seen yet

        # 3. Fallback to star level even if OCR stat had a transient mismatch.
        if stars is not None and (norm, stars) in self._by_name_level:
            return self._by_name_level[(norm, stars)]

        # 4. Default to max star level if only the card name was read.
        return evos[-1]
