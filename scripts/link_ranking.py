#!/usr/bin/env python3
"""
Liga os campeonatos do r2la (data/standings) aos do ranking VORCRating (planilha do Google publicada em CSV).

As duas bases não têm id em comum e escrevem nomes de forma diferente. O casamento é feito pelo resultado:
um campeonato do ranking é o mesmo do r2la quando os mesmos pilotos terminam nas mesmas posições. Depois,
dentro de um par já confirmado, quem sobrou dos dois lados na mesma posição é a mesma pessoa com outra
grafia ("Leonardo de Souza" = "Leo de Souza").

Saída: data/ranking-links.json
  champs  {"T5 2026|Super Formula": [cid, "classe"]}
  alias   {"cid": {"nome no r2la": "nome no ranking"}}   (só quando a grafia não casa sozinha)
  names   {"nome no r2la": "nome no ranking"}            (apelidos que sempre apontam para a mesma pessoa)

Se a planilha não responder ou vier incompleta, o arquivo anterior é mantido.
"""
import csv, glob, io, json, os, re, sys, unicodedata, urllib.request
from collections import OrderedDict

SHEET = "https://docs.google.com/spreadsheets/d/e/2PACX-1vSZpKW7_n6v478FyxI4lC9u3dYrmzFX6fg5PmVT3rXxiFPfyn3Bu9K4Iu_stCB26g/pub"
GID_HIST = "2116738190"
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")


def norm(s):  # mesma regra de rkey() no classificacao.html
    s = unicodedata.normalize("NFD", str(s or "").lower())
    return re.sub(r"[^a-z0-9]", "", s)


def read_history():
    with urllib.request.urlopen(f"{SHEET}?gid={GID_HIST}&single=true&output=csv", timeout=60) as r:
        rows = csv.DictReader(io.StringIO(r.read().decode("utf-8")))
        groups = OrderedDict()
        for d in rows:
            name, champ = (d.get("Piloto") or "").strip(), (d.get("Campeonato") or "").strip()
            if name and champ:
                groups.setdefault((d["Temporada"].strip(), champ), {})[norm(name)] = (name, (d.get("Pos.Final") or "").strip())
        return groups


def main():
    groups = read_history()
    if len(groups) < 50:
        sys.exit("histórico do ranking veio incompleto — mantendo o arquivo anterior")
    classes = []
    for f in glob.glob(os.path.join(DATA, "standings", "*.json")):
        d = json.load(open(f, encoding="utf-8"))
        m = re.match(r"(\d{4})(?:\s+(T\d+))?", d["name"])
        for c in d["classes"]:
            pil = {norm(x["name"]): (x["name"], str(x["pos"])) for x in c["drivers"]}
            classes.append((d["cid"], c["name"], m.group(1) if m else (d["date"] or "")[:4], m.group(2) if m else None, pil))
    known = {k for g in groups.values() for k in g}

    champs, alias = {}, {}
    for (season, champ), rk in groups.items():
        t, _, year = season.partition(" ")
        best = None
        for cid, cname, cy, ct, pil in classes:
            if cy != year:
                continue
            common = set(rk) & set(pil)
            if len(common) < 3:
                continue
            cover = len(common) / len(set(rk) | set(pil))
            exact = sum(rk[k][1] == pil[k][1] for k in common) / len(common)
            same_t = ct == t
            if (exact >= .85 and cover >= (.4 if same_t else .5) and len(common) >= 4) or (same_t and cover >= .8 and exact >= .4) or (exact == 1 and cover >= .6):
                score = (cover + exact + .3 * same_t, cname == "Overall")
                if best is None or score > best[0]:
                    best = (score, cid, cname, pil, exact)
        if not best:
            continue
        _, cid, cname, pil, exact = best
        champs[f"{season}|{champ}"] = [cid, cname]
        if exact < .95:
            continue
        left = {pos: name for k, (name, pos) in rk.items() if k not in pil}
        for k, (name, pos) in pil.items():
            if k not in known and pos in left:
                alias.setdefault(str(cid), {})[name] = left[pos]

    targets = {}
    for m in alias.values():
        for a, b in m.items():
            targets.setdefault(a, set()).add(b)
    names = {a: next(iter(b)) for a, b in sorted(targets.items()) if len(b) == 1}

    out = {"champs": dict(sorted(champs.items())), "alias": dict(sorted(alias.items(), key=lambda kv: int(kv[0]))), "names": names}
    path = os.path.join(DATA, "ranking-links.json")
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    if not os.path.exists(path) or open(path, encoding="utf-8").read() != text:
        open(path, "w", encoding="utf-8").write(text)
    print(f"campeonatos do ranking: {len(groups)} | ligados: {len(champs)} | cids: {len({v[0] for v in champs.values()})} | apelidos: {sum(map(len, alias.values()))}")


if __name__ == "__main__":
    main()
