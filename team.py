"""Team-Challenge (Timeo + Joel): gemeinsam von 100 auf 10'000 CHF.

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

START = 100.0            # je 50 CHF von Timeo und Joel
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


# Rückblick vom 14.11.2026: beide Modelle auf denselben 1'424 Spielen (Top-5-Ligen), Log-Loss 1X2
BACKTEST = {"n": 1424, "goaloracle": 0.981, "joel": 0.999, "market": 0.965}


def _pp(x):
    return f"{x * 100:.0f} %"


def track_record(state: dict) -> dict:
    """Wer lag in der Team-Challenge bisher näher am Ergebnis? (Brier-Abstand je abgerechnetem Spiel)"""
    go = jo = n = 0
    for att in state.get("attempts", []):
        for b in att["bets"]:
            for l in b["legs"]:
                v = l.get("votes") or {}
                if l.get("status") not in ("won", "lost") or v.get("goaloracle") is None or v.get("joel") is None:
                    continue
                hit = 1.0 if l["status"] == "won" else 0.0
                dg, dj = (v["goaloracle"] - hit) ** 2, (v["joel"] - hit) ** 2
                n += 1
                go += dg < dj
                jo += dj < dg
    return {"n": n, "goaloracle": go, "joel": jo}


def debate(bet: dict, state: dict) -> str:
    """Kurze Diskussion der Modelle und der dokumentierte Entscheid."""
    legs = bet["legs"]
    prod = lambda k: (math.prod(l["votes"][k] for l in legs) if all(l["votes"].get(k) is not None for l in legs) else None)
    g, j, m, c = prod("goaloracle"), prod("joel"), prod("market"), bet["p"]
    what = "diese Kombi" if len(legs) > 1 else "diesen Tipp"
    parts = []
    if j is None and g is not None:
        parts.append(f"GoalOracle gibt {what} {_pp(g)}, der Markt {_pp(m)}. Joels Modell kennt "
                     f"{'nicht alle Spiele' if len(legs) > 1 else 'das Spiel nicht'} (Wettbewerb fehlt in seinen Daten); "
                     f"seine Stimme fehlt, darum wird der Tipp leicht abgewertet.")
    elif g is None and j is not None:
        parts.append(f"Joel gibt {what} {_pp(j)}, der Markt {_pp(m)}. GoalOracle hat für diesen Markt keine eigene Zahl.")
    elif g is not None and j is not None:
        parts.append(f"GoalOracle gibt {what} {_pp(g)}, Joel {_pp(j)}, der Markt {_pp(m)}.")
        diff = abs(g - j)
        if diff <= 0.05:
            parts.append(f"Die beiden Modelle sind sich einig (nur {diff * 100:.0f} Punkte auseinander).")
        else:
            hi, lo = ("GoalOracle", "Joel") if g > j else ("Joel", "GoalOracle")
            parts.append(f"{hi} ist deutlich optimistischer als {lo} ({diff * 100:.0f} Punkte). "
                         f"Im Rückblick über {BACKTEST['n']:,} Spiele lag GoalOracle genauer "
                         f"(Log-Loss {BACKTEST['goaloracle']:.3f} gegen {BACKTEST['joel']:.3f})"
                         + (", sein Argument ist das stärkere. Weil Joel widerspricht, gilt als Kompromiss "
                            "trotzdem die vorsichtigere Zahl." if hi == "GoalOracle" else
                            ", darum wird Joels höhere Zahl nicht übernommen."))
        below = [n for n, v in (("GoalOracle", g), ("Joel", j)) if v < m - 0.02]
        if not below:
            parts.append("Keines der Modelle liegt unter dem Markt, niemand widerspricht der Wette.")
        else:
            parts.append(f"{' und '.join(below)} {'liegt' if len(below) == 1 else 'liegen'} unter dem Markt und bremst.")
    tr = track_record(state)
    if tr["n"] >= 5:
        parts.append(f"Bisher in der Team-Challenge näher am Ergebnis: GoalOracle in {tr['goaloracle']}, "
                     f"Joel in {tr['joel']} von {tr['n']} Spielen.")
    alt = (bet.get("analysis") or {}).get("alternatives") or []
    entscheid = f"Entscheid: gespielt wird mit der vorsichtigsten Stimme, {_pp(c)}"
    if alt:
        entscheid += f"; die nächstbeste Wette kam nur auf {_pp(alt[0]['p'])}"
    parts.append(entscheid + ".")
    return " ".join(parts).replace("1,424", "1'424")


def update(state, upcoming, by_id, now: datetime, joel: JoelModel | None, my_challenge: dict | None):
    mine = []
    if my_challenge and my_challenge.get("attempts"):
        att = my_challenge["attempts"][-1]
        if att["bets"] and att["bets"][-1]["status"] == "open":
            mine = [{"home": l["home"], "away": l["away"], "key": l["key"], "odds": l["odds"], "kickoff": l["kickoff"]}
                    for l in att["bets"][-1]["legs"]]
    an = Analyst(joel)
    chooser = lambda up, t: an.choose(up, t, mine, joel_open_legs(joel))
    state, events = CH.update(state, upcoming, by_id, now, start=START, goal=GOAL, chooser=chooser, swappable=False)
    for kind, att, bet in events:
        if kind == "placed" and bet.get("analysis"):
            bet["analysis"]["debate"] = debate(bet, state)
    return state, events
