"""Joels Modell nachgebaut (aus seinem öffentlichen Repo joellanini26-arch/tippbot, bot.py):
Poisson mit Angriffs-/Abwehrstärke je Team, Zeitgewichtung und Schrumpfung.
Daten: seine Datenbank (Branch data, tippbot.db). Wird für die Team-Challenge gebraucht,
damit jeder Tipp auch aus Joels Sicht bewertet werden kann.
"""
from __future__ import annotations

import math
import sqlite3
import subprocess
import tempfile
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

DB_URL = "https://raw.githubusercontent.com/joellanini26-arch/tippbot/data/tippbot.db"
GIT_URL = "https://github.com/joellanini26-arch/tippbot"
LEAGUE_OF = {"eng.1": "PL", "esp.1": "PD", "ger.1": "BL1", "ita.1": "SA", "fra.1": "FL1",
             "uefa.nations": "NL", "fifa.worldq.uefa": "NL", "fifa.friendly": "NL", "uefa.euroq": "NL"}
# wie bei Joel: Nationalteams mit allen Länderspielen, längere Halbwertszeit, stärkere Schrumpfung
OPTS = {"NL": {"train": ("NL", "INT"), "half_life": 540, "prior": 6}}
HALF_LIFE, PRIOR, MAX_GOALS = 120, 4, 8
ALIAS = {"manchester city": "Man City", "manchester united": "Man United", "brighton & hove albion": "Brighton Hove",
         "brighton and hove albion": "Brighton Hove", "nottingham forest": "Nottingham", "tottenham hotspur": "Tottenham",
         "newcastle united": "Newcastle", "barcelona": "Barça", "atletico madrid": "Atleti", "athletic club": "Athletic",
         "celta vigo": "Celta", "sevilla": "Sevilla FC", "bayern munich": "Bayern", "borussia dortmund": "Dortmund",
         "bayer leverkusen": "Leverkusen", "borussia monchengladbach": "M'gladbach", "werder bremen": "Bremen",
         "eintracht frankfurt": "Frankfurt", "fc cologne": "1. FC Köln", "cologne": "1. FC Köln", "hamburg sv": "HSV",
         "hamburger sv": "HSV", "vfb stuttgart": "Stuttgart", "internazionale": "Inter", "ac milan": "Milan", "as roma": "Roma",
         "como": "Como 1907", "venezia": "Venezia FC", "paris saint-germain": "PSG", "lyon": "Olympique Lyon",
         "lens": "RC Lens", "rennes": "Stade Rennais", "angers": "Angers SCO", "le havre ac": "Le Havre",
         "czechia": "Czech Republic", "n ireland": "Northern Ireland", "rep ireland": "Republic of Ireland",
         "republic of ireland": "Republic of Ireland", "turkiye": "Turkey", "bosnia-herzegovina": "Bosnia and Herzegovina",
         "man utd": "Man United", "spurs": "Tottenham", "nottm forest": "Nottingham", "inter milan": "Inter",
         "hamburg": "HSV", "racing": "Santander", "racing santander": "Santander", "c palace": "Crystal Palace",
         "atletico": "Atleti", "betis": "Real Betis", "gladbach": "M'gladbach", "wolves": "Wolverhampton"}


def _norm(s: str) -> str:
    return unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().lower().strip()


def load_db(cache: Path, log=print) -> sqlite3.Connection | None:
    """Joels Datenbank holen (raw-Link, sonst git). Zwischenspeicher reicht für 6 Stunden."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    fresh = cache.exists() and (datetime.now().timestamp() - cache.stat().st_mtime) < 6 * 3600
    if not fresh:
        ok = False
        try:
            r = requests.get(DB_URL, timeout=60)
            if r.ok and r.content[:15] == b"SQLite format 3":
                cache.write_bytes(r.content)
                ok = True
        except requests.RequestException:
            pass
        if not ok:
            try:
                with tempfile.TemporaryDirectory() as d:
                    subprocess.run(["git", "init", "-q", d], check=True)
                    subprocess.run(["git", "-C", d, "fetch", "-q", "--depth=1", GIT_URL, "data"], check=True, timeout=120)
                    data = subprocess.run(["git", "-C", d, "show", "FETCH_HEAD:tippbot.db"], check=True,
                                          capture_output=True, timeout=60).stdout
                    cache.write_bytes(data)
                    ok = True
            except Exception as err:   # noqa: BLE001
                log(f"Joels Datenbank nicht erreichbar: {err}")
        if not ok and not cache.exists():
            return None
    return sqlite3.connect(cache)


class JoelModel:
    def __init__(self, con: sqlite3.Connection, now: datetime | None = None):
        self.con = con
        self.now = now or datetime.now(timezone.utc)
        self.models: dict[str, dict | None] = {}

    def _fit(self, league: str) -> dict | None:
        o = OPTS.get(league, {})
        train, hl, prior = o.get("train", (league,)), o.get("half_life", HALF_LIFE), o.get("prior", PRIOR)
        marks = ",".join("?" * len(train))
        rows = self.con.execute("SELECT utc_date, home, away, home_goals, away_goals FROM matches WHERE status='FINISHED' "
                                f"AND home_goals IS NOT NULL AND league IN ({marks})", train).fetchall()
        if len(rows) < 30:
            return None
        P = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
        games = [(h, a, hg, ag, 0.5 ** (max((self.now - P(d)).days, 0) / hl)) for d, h, a, hg, ag in rows]
        ws = sum(g[4] for g in games)
        mh = sum(g[2] * g[4] for g in games) / ws
        ma = sum(g[3] * g[4] for g in games) / ws
        bt = defaultdict(list)
        for h, a, hg, ag, w in games:
            bt[h].append((True, a, hg, ag, w))
            bt[a].append((False, h, ag, hg, w))
        att = {t: 1.0 for t in bt}
        dfn = {t: 1.0 for t in bt}
        for _ in range(30):
            na, nd = {}, {}
            for t in bt:
                sc = ex = co = exd = 0.0
                for ih, opp, gf, ga, w in bt[t]:
                    sc += w * gf
                    co += w * ga
                    ex += w * (mh if ih else ma) * dfn[opp]
                    exd += w * (ma if ih else mh) * att[opp]
                na[t] = (sc + prior) / (ex + prior)
                nd[t] = (co + prior) / (exd + prior)
            m1, m2 = sum(na.values()) / len(na), sum(nd.values()) / len(nd)
            att = {t: v / m1 for t, v in na.items()}
            dfn = {t: v / m2 for t, v in nd.items()}
        return {"att": att, "dfn": dfn, "mh": mh, "ma": ma, "n": {t: len(g) for t, g in bt.items()}}

    def model(self, league: str) -> dict | None:
        if league not in self.models:
            self.models[league] = self._fit(league)
        return self.models[league]

    @staticmethod
    def find(name: str, teams) -> str | None:
        """ESPN-Teamname → Joels Teamname."""
        n = _norm(name)
        if n in ALIAS and ALIAS[n] in teams:
            return ALIAS[n]
        by = {_norm(t): t for t in teams}
        if n in by:
            return by[n]
        stop = {"fc", "cf", "sc", "ac", "afc", "ssc", "us", "as", "sv", "fk", "cd", "ud", "rc", "club", "de", "1", "the"}
        weak = {"city", "united", "town", "real", "sporting", "athletic", "olympique", "stade", "borussia"}
        toks = lambda s: [w for w in "".join(c if c.isalnum() else " " for c in _norm(s)).split() if w not in stop]
        a = toks(name)
        best, score2, best_score = None, 0.0, 0.0
        for t in teams:
            b = toks(t)
            sc = 0.0
            for p in a:
                for q in b:
                    if len(p) >= 3 and len(q) >= 3 and (p.startswith(q) or q.startswith(p)):
                        sc = max(sc, 0.4 if p in weak or q in weak else 1.0) if sc < 1 else sc + (0.0 if p in weak else 0.5)
            if sc > best_score:
                best, score2, best_score = t, best_score, sc
            elif sc > score2:
                score2 = sc
        return best if best_score >= 1.0 and best_score > score2 else None

    def grid(self, slug: str, home: str, away: str, min_games: int = 8):
        lg = LEAGUE_OF.get(slug)
        m = self.model(lg) if lg else None
        if not m:
            return None
        h, a = self.find(home, m["att"]), self.find(away, m["att"])
        if not h or not a or min(m["n"].get(h, 0), m["n"].get(a, 0)) < min_games:
            return None
        lh = m["mh"] * m["att"][h] * m["dfn"][a]
        la = m["ma"] * m["att"][a] * m["dfn"][h]
        pois = lambda k, l: math.exp(-l) * l ** k / math.factorial(k)
        g = [[pois(i, lh) * pois(j, la) for j in range(MAX_GOALS + 1)] for i in range(MAX_GOALS + 1)]
        s = sum(map(sum, g))
        return [[v / s for v in row] for row in g], (h, a)

    def prob(self, slug, home, away, key):
        """Wahrscheinlichkeit für einen Tipp (eigene Schlüssel: 1, X, 2, 1X, X2, 12, O2.5, U2.5, BTTS, NOBTTS)."""
        r = self.grid(slug, home, away)
        if not r:
            return None
        g, _ = r
        from markets import outcome_hit
        return sum(g[i][j] for i in range(len(g)) for j in range(len(g)) if outcome_hit(key, i, j))
