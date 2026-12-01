"""Team-Challenge (Timeo + Joel): gemeinsam von 200 auf 10'000 CHF.

Vor jeder Wette eine Analyse mit drei unabhängigen Stimmen:
  Markt       Buchmacher-Quote ohne Marge (die beste einzelne Schätzung)
  GoalOracle  eigenes Modell ohne Markt (Dixon-Coles + Schüsse)
  Joel        Joels Modell (aus seinem Repo nachgebaut, mit seiner Datenbank)
Ein Tipp zählt nur so viel, wie die skeptischste der drei Stimmen ihm gibt (Konsens = Minimum).
Gewählt wird die Wette um Quote 2 (1.85–2.30) mit dem höchsten Konsens, Einzeltipp oder Kombi.
Dabei werden auch die aktuellen Challenge-Tipps von GoalOracle und Joel geprüft.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from itertools import combinations

import challenge as CH
from joelmodel import JoelModel
from sources.espn import parse_date

START = 200.0            # je 100 CHF von Timeo und Joel
GOAL = 10_000.0
MIN_ODDS, MAX_ODDS = 1.85, 2.30
HOURS = 30
NO_JOEL_PENALTY = 0.03   # Spiele, die Joels Modell nicht kennt (Pokale, Europacup): etwas abwerten
JOEL_KEY = {"BTTS_YES": "BTTS", "BTTS_NO": "NOBTTS"}


def market_prob(odds: dict, key: str) -> float | None:
    """Wahrscheinlichkeit laut Buchmacher, Marge herausgerechnet."""
    if key in ("1", "X", "2") and all(k in odds for k in ("1", "X", "2")):
        inv = {k: 1 / odds[k] for k in ("1", "X", "2")}
        return inv[key] / sum(inv.values())
    if key[:1] in "OU" and key[1:]:
        line = key[1:]
        o, u = odds.get("O" + line), odds.get("U" + line)
        if o and u:
            return (1 / odds[key]) / (1 / o + 1 / u)
    return None


def _find_match(upcoming, home, away, kickoff):
    names = {u["id"]: u for u in upcoming}
    ko = parse_date(kickoff)
    cands = [u for u in upcoming if abs((parse_date(u["kickoff"]) - ko).total_seconds()) < 4 * 3600]
    for u in cands:
        if JoelModel.find(home, [u["home"]["name"]]) and JoelModel.find(away, [u["away"]["name"]]):
            return u
    return None


class Analyst:
    def __init__(self, joel: JoelModel | None):
        self.joel = joel

    def votes(self, u: dict, key: str) -> dict:
        """Drei Stimmen zu einem Tipp, dazu Konsens."""
        mk = market_prob(u.get("odds") or {}, key)
        go = (u.get("mm") or {}).get(key)
        if go is None and key in ("1", "X", "2") and u.get("p_model"):
            go = u["p_model"]["1X2".index(key)]
        jo = None
        if self.joel:
            try:
                jo = self.joel.prob(u["comp"], u["home"]["name"], u["away"]["name"], key)
            except Exception:   # noqa: BLE001 – Joels Modell darf die Analyse nie stoppen
                jo = None
        vals = [v for v in (mk, go, jo) if v is not None]
        cons = min(vals) if vals else None
        if cons is not None and jo is None:
            cons -= NO_JOEL_PENALTY
        return {"market": _r(mk), "goaloracle": _r(go), "joel": _r(jo), "consensus": _r(cons)}

    def legs(self, upcoming, now):
        out = []
        for l in CH._legs(upcoming, now):
            if not (CH._ok_key(l["key"])):
                continue
            u = next(x for x in upcoming if x["id"] == l["id"])
            v = self.votes(u, l["key"])
            if v["consensus"] is None or v["market"] is None:
                continue
            out.append({**l, "p": v["consensus"], "votes": v})
        return out

    def review(self, upcoming, legs_in, who):
        """Prüft fremde Tipps (die aktuellen Challenge-Wetten von GoalOracle und Joel)."""
        rows = []
        for l in legs_in:
            u = _find_match(upcoming, l["home"], l["away"], l["kickoff"])
            key = JOEL_KEY.get(l["pick"], l["pick"]) if "pick" in l else l["key"]
            if not u:
                rows.append({"who": who, "home": l["home"], "away": l["away"], "key": key, "odds": l.get("odds"),
                             "votes": None, "note": "Spiel nicht in den Daten"})
                continue
            rows.append({"who": who, "home": u["home"]["name"], "away": u["away"]["name"], "key": key,
                         "odds": l.get("odds"), "market_odds": (u.get("odds") or {}).get(key),
                         "votes": self.votes(u, key)})
        return rows

    def choose(self, upcoming, now, mine=None, joels=None):
        legs = self.legs(upcoming, now)
        cands = [[l] for l in legs if MIN_ODDS <= l["odds"] <= MAX_ODDS]
        strong = sorted([l for l in legs if l["p"] >= 0.6], key=lambda l: -l["p"])[:14]
        for n in (2, 3):
            for c in combinations(strong, n):
                if len({l["id"] for l in c}) == n and MIN_ODDS <= math.prod(l["odds"] for l in c) <= MAX_ODDS:
                    cands.append(list(c))
        scored = []
        for c in cands:
            p = math.prod(l["p"] for l in c)
            o = math.prod(l["odds"] for l in c)
            mkt = math.prod(l["votes"]["market"] for l in c)
            # Einigkeit: wie weit liegen die Stimmen auseinander (kleiner = einiger)
            spread = max(max(v for v in l["votes"].values() if v is not None and v != l["votes"]["consensus"])
                         - l["votes"]["consensus"] for l in c)
            scored.append(((round(p, 3), -round(spread, 3), o), c, p, o, mkt))
        scored.sort(key=lambda x: x[0], reverse=True)
        opts, seen = [], set()
        for _, c, p, o, mkt in scored:
            k = CH.sig(c)
            if k in seen:
                continue
            seen.add(k)
            opts.append({"legs": [dict(l, status="open") for l in c], "p": round(p, 3), "odds": round(o, 2),
                         "p_market": round(mkt, 3)})
            if len(opts) == 3:
                break
        analysis = {
            "at": now.isoformat(), "candidates": len(scored),
            "alternatives": [{"legs": [{k: l[k] for k in ("home", "away", "key", "odds", "votes")} for l in o["legs"]],
                              "p": o["p"], "odds": o["odds"]} for o in opts[1:]],
            "reviewed": (self.review(upcoming, mine or [], "GoalOracle") + self.review(upcoming, joels or [], "Joel")),
        }
        return opts, {"analysis": analysis}


def _r(x):
    return None if x is None else round(float(x), 3)


def joel_open_legs(joel: JoelModel | None) -> list[dict]:
    """Joels aktuell offene Challenge-Wette (aus seiner Datenbank)."""
    if not joel:
        return []
    try:
        return [dict(zip(("home", "away", "pick", "odds", "kickoff"), r)) for r in joel.con.execute(
            "SELECT l.home, l.away, l.pick, l.odds, l.kickoff FROM duel_legs l JOIN duel_bets b ON b.id = l.bet_id "
            "WHERE b.status = 'open'").fetchall()]
    except Exception:   # noqa: BLE001
        return []


def update(state, upcoming, by_id, now: datetime, joel: JoelModel | None, my_challenge: dict | None):
    mine = []
    if my_challenge and my_challenge.get("attempts"):
        att = my_challenge["attempts"][-1]
        if att["bets"] and att["bets"][-1]["status"] == "open":
            mine = [{"home": l["home"], "away": l["away"], "key": l["key"], "odds": l["odds"], "kickoff": l["kickoff"]}
                    for l in att["bets"][-1]["legs"]]
    an = Analyst(joel)
    chooser = lambda up, t: an.choose(up, t, mine, joel_open_legs(joel))
    return CH.update(state, upcoming, by_id, now, start=START, goal=GOAL, chooser=chooser, swappable=False)
