#!/usr/bin/env python3
"""
Gera snapshots JSON da classificação dos campeonatos do r2la (rF2 Log Analyzer,
servidor da VORC) para serem servidos pelo GitHub Pages.

Por quê: o r2la só responde em http:// e sem CORS, então o site (https) não consegue
ler direto. Esta rotina roda no GitHub Actions, baixa os dados e grava arquivos
estáticos em data/ — que o GitHub Pages serve com HTTPS e CORS liberado.

Saída (tudo em data/, JSON compacto e determinístico — só muda quando o dado muda,
para não gerar commits à toa):
  data/championships.json        lista de campeonatos (mais recente primeiro)
  data/standings/<cid>.json      classificação de pilotos e equipes, por classe
  data/status.json               última data em que os dados mudaram (ou foram reconfirmados)

Uso:
  python3 scripts/fetch_r2la.py              # lista + novos + os 8 mais recentes + rodízio dos antigos
  python3 scripts/fetch_r2la.py --all        # refaz todos (carga inicial / correção)
  python3 scripts/fetch_r2la.py --recent 3   # só os 3 mais recentes + os que faltam

Só biblioteca padrão. Falha em um campeonato não derruba a execução: o arquivo
anterior é mantido.
"""
import argparse, json, os, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone
from html import unescape

BASE = os.environ.get("R2LA_BASE", "http://177.74.174.79:10000")
UA = "vorc-ranking-snapshot/1.0 (+https://www.vorcseries.com.br)"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
DELAY = 0.6  # segundos entre requisições: o servidor é pequeno, não vamos pressionar


def get(path, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(BASE + path, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(2 * (i + 1))
    raise last


def parse_ongoing(html):
    """Campeonatos em andamento: o r2la os mostra em painéis acima da tabela "Finished championships"
    (a área fica vazia quando não há nenhum). Reconhecimento defensivo: qualquer link de campeonato
    nessa área conta como em andamento. Retorna {cid: nome}."""
    i = html.find("Finished championships")
    seg = html[:i] if i > 0 else ""
    j = seg.find("uk-grid-match")
    seg = seg[j:] if j >= 0 else ""
    out = {}
    for m in re.finditer(r'championship\?cid=(\d+)"[^>]*>(.*?)</a>', seg, re.S):
        name = unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
        name = re.sub(r"\s+", " ", name).strip()
        out.setdefault(int(m.group(1)), name or None)
    return out


def parse_list(html):
    """Linhas: <a href="/championships/championship?cid=N"><b>Nome</b></a> ... <div class="uk-badge">12 Dec 2026</div>"""
    out, seen = [], set()
    for row in html.split("<tr")[1:]:
        m = re.search(r'championship\?cid=(\d+)"[^>]*>\s*<b>(.*?)</b>', row, re.S)
        if not m:
            continue
        cid = int(m.group(1))
        if cid in seen:
            continue
        seen.add(cid)
        d = re.search(r"uk-badge[^>]*>\s*(\d{1,2} [A-Za-z]{3} \d{4})\s*<", row)
        date = None
        if d:
            try:
                date = datetime.strptime(d.group(1), "%d %b %Y").strftime("%Y-%m-%d")
            except ValueError:
                pass
        out.append({"cid": cid, "name": unescape(re.sub(r"\s+", " ", m.group(2))).strip(), "date": date})
    return out


def num(x):
    try:
        f = float(x)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return None


STAGE_RE = re.compile(r"^(.*?)[\s_-]+(?:R|Race|Bateria|Heat|Corrida)\s*(\d+)$", re.I)


def count_stages(races):
    """Etapas = corridas agrupadas pelo nome ("Monza R1", "Monza R2" → 1 etapa com 2 baterias).
    Mesma regra do classificacao.html (groupRaces): só agrupa corridas vizinhas."""
    n, prev = 0, None
    for r in races:
        m = STAGE_RE.match(r)
        key = m.group(1).strip() if m else r  # sem sufixo Rn: nomes iguais em sequência ("CHU","CHU") = baterias da mesma etapa
        if key != prev:
            n += 1
        prev = key
    return n


def abbrev(full):
    """Como o r2la abrevia o piloto na tabela de equipes: inicial do 1º nome + último termo
    ("Vinicius de Oliveira" → "V. Oliveira", "Edgar Horst Jr" → "E. Jr")."""
    parts = full.split()
    return f"{parts[0][0]}. {parts[-1]}" if len(parts) > 1 else full


def is_sc(s):
    """"SafetyCar", "Safety Car", "Clio Cup 2013 Safetycar"… (o safety car não é competidor)."""
    return "safetycar" in re.sub(r"[\s_-]+", "", str(s or "").lower())


def drop_safety(cls):
    """Tira o safety car dos resultados: pilotos chamados "Safety Car" ou que só usaram carro de safety car,
    e equipes que só tinham esses pilotos. Quem alternou carro normal e safety car fica (só o texto do carro
    perde a parte do safety car). Renumera as posições."""
    gone, keep = set(), []
    for d in cls["drivers"]:
        parts = [x.strip() for x in str(d.get("car") or "").split(",") if x.strip()]
        if is_sc(d["name"]) or (parts and all(is_sc(x) for x in parts)):
            gone.add(d["name"])
            continue
        d["car"] = ", ".join(x for x in parts if not is_sc(x))
        if is_sc(d.get("team")):  # piloto real que aparecia numa equipe chamada "Safety Car"
            d.pop("team")
        keep.append(d)
    for i, d in enumerate(keep, 1):
        d["pos"] = i
    cls["drivers"] = keep
    kept_abbr = {abbrev(d["name"]) for d in keep}
    gone_tokens = gone | {abbrev(n) for n in gone if abbrev(n) not in kept_abbr}
    teams = []
    for t in cls["teams"]:
        if is_sc(t["name"]):
            continue
        toks = [x.strip() for x in (t["drivers"] or "").split(",") if x.strip()]
        left = [x for x in toks if not is_sc(x) and x not in gone_tokens]
        if toks and not left:
            continue
        t["drivers"] = ", ".join(left)
        teams.append(t)
    for i, t in enumerate(teams, 1):
        t["pos"] = i
    cls["teams"] = teams


def add_teams(cls):
    """O r2la só liga piloto↔equipe pelos nomes abreviados da tabela de equipes. Cruza com os nomes
    completos para gravar `team` em cada piloto e trocar as abreviações por nomes completos.
    Só atribui quando a abreviação é única na classe — na dúvida, não chuta."""
    by_abbr = {}
    for d in cls["drivers"]:
        by_abbr.setdefault(abbrev(d["name"]), []).append(d)
    for t in cls["teams"]:
        full = []
        for tok in [x.strip() for x in (t["drivers"] or "").split(",") if x.strip()]:
            m = by_abbr.get(tok, [])
            if len(m) == 1:
                m[0]["team"] = t["name"]
                full.append(m[0]["name"])
            else:
                full.append(tok)
        t["drivers"] = ", ".join(full)


def event_stats(raw):
    """Evento = campeonato de uma corrida só. Nesse caso o 'Driver Stats' do r2la descreve a própria prova.
    Retorna {posição na classificação: (nome abreviado, dados)}. O tempo total do r2la fica de fora: ele
    não conta as voltas inválidas, então não serve para comparar pilotos."""
    out = {}
    for pos, s in (raw.get("Driver Stats") or {}).items():
        val = lambda k: (s.get(k) or [0, "", 0])[2]
        grid = s.get("stlist") or []
        d = {"grid": num(grid[0]) if grid else None, "laps": num(val("tripl")) or 0, "km": num(val("tripkm")) or 0,
             "led": num(val("lled")) or 0}
        for k, v in (("pole", val("poles")), ("fl", val("flaps")), ("dnf", val("dnf")), ("dns", s.get("dns"))):
            if v:
                d[k] = 1
        if d.get("dns"):
            d["grid"] = None
        out[num(pos)] = (s.get("name", ""), d)
    return out


def add_event_stats(classes, raw):
    ov = next((c for c in classes if c["name"] == "Overall"), None)
    if not ov or len(ov["races"]) != 1:
        return
    st = event_stats(raw)
    for d in ov["drivers"]:
        name, info = st.get(d["results"][0] if d["results"] else None, ("", None))
        if info and name.lower() == abbrev(d["name"]).lower():  # posição e nome têm de bater
            d["ev"] = info
    # grid sem o safety car e sem quem não largou
    started = [d["ev"] for d in ov["drivers"] if d.get("ev") and d["ev"]["grid"]]
    order = sorted(e["grid"] for e in started)
    if len(set(order)) == len(order):
        for e in started:
            e["grid"] = order.index(e["grid"]) + 1


def slim(cid, meta, raw):
    """Reduz o export do r2la ao que o site usa (do 'Driver Stats', que é grande, só o resumo dos eventos)."""
    classes = []
    for key, val in raw.items():
        if not key.startswith("Class "):
            continue
        name = key[len("Class "):]
        if is_sc(name):  # classe só do safety car
            continue
        ds, ts = val.get("Driver Standings") or {}, val.get("Team Standings") or {}
        drivers = []
        for pos, d in sorted((ds.get("drivers") or {}).items(), key=lambda kv: int(kv[0])):
            drivers.append({
                "pos": int(pos), "name": d.get("name", ""),
                "car": d.get("vehicles", ""),
                "results": [num(p) for p in d.get("positions", [])],
                "points": [num(p) for p in d.get("points", [])],
                "total": num(d.get("points_sum")) or 0,
            })
        teams = []
        for pos, t in sorted((ts.get("teams") or {}).items(), key=lambda kv: int(kv[0])):
            teams.append({
                "pos": int(pos), "name": t.get("team_name", ""),
                "drivers": t.get("team_drivers", ""),
                "points": [num(p) for p in t.get("points", [])],
                "total": num(t.get("points_sum")) or 0,
            })
        cls = {"name": name, "races": ds.get("races") or ts.get("races") or [], "drivers": drivers, "teams": teams}
        drop_safety(cls)
        add_teams(cls)
        classes.append(cls)
    add_event_stats(classes, raw)
    # "Overall" sempre primeiro
    classes.sort(key=lambda c: (c["name"] != "Overall", c["name"].lower()))
    return {"cid": cid, "name": meta["name"], "date": meta["date"], "classes": classes}


def dump(path, obj):
    """Grava só se mudou. Retorna True se escreveu."""
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    if os.path.exists(path) and open(path, encoding="utf-8").read() == text:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="refaz todos os campeonatos")
    ap.add_argument("--recent", type=int, default=8, help="quantos dos mais recentes refazer sempre (padrão 8)")
    ap.add_argument("--cid", default="", help="refaz também estes campeonatos (ids separados por vírgula)")
    ap.add_argument("--rotate", type=int, default=0, help="refaz também N campeonatos antigos por execução, em rodízio "
                    "(assim uma correção feita no r2la num campeonato antigo chega ao site sozinha)")
    a = ap.parse_args()
    extra = {int(x) for x in a.cid.split(",") if x.strip()}

    page = get("/championships")
    lst = parse_list(page)
    ongoing = parse_ongoing(page)
    known = {c["cid"] for c in lst}
    for cid, name in ongoing.items():  # em andamento e ainda fora da tabela de finalizados
        if cid not in known:
            lst.append({"cid": cid, "name": name or f"Campeonato {cid}", "date": None})
    if not lst:
        sys.exit("lista de campeonatos vazia — a página do r2la mudou? abortando sem alterar nada")
    for c in lst:
        c["ongoing"] = c["cid"] in ongoing
    # em andamento primeiro; depois por data (mais recente primeiro)
    lst.sort(key=lambda c: (c["ongoing"], c["date"] or "9999", c["cid"]), reverse=True)

    old = [c["cid"] for c in lst[a.recent:]]
    if a.rotate and old:
        start = int(time.time() // 1200) * a.rotate  # avança a cada 20 min
        extra |= {old[(start + k) % len(old)] for k in range(min(a.rotate, len(old)))}

    changed, failed, fetched = 0, [], 0
    summary = []
    for i, meta in enumerate(lst):
        path = os.path.join(OUT, "standings", f"{meta['cid']}.json")
        need = a.all or i < a.recent or meta["cid"] in extra or not os.path.exists(path)
        snap = None
        if need:
            time.sleep(DELAY)
            try:
                raw = json.loads(get(f"/championships/export_standings_json.json?cid={meta['cid']}"))
                snap = slim(meta["cid"], meta, raw)
                fetched += 1
                changed += dump(path, snap)
            except Exception as e:  # 500 do servidor, JSON inválido, timeout...
                failed.append((meta["cid"], str(e)[:80]))
        if snap is None and os.path.exists(path):
            snap = json.load(open(path, encoding="utf-8"))
        ov = next((c for c in (snap or {}).get("classes", []) if c["name"] == "Overall"), None) or \
             next(iter((snap or {}).get("classes", [])), None)
        summary.append({
            "cid": meta["cid"], "name": meta["name"], "date": meta["date"], "ongoing": meta["ongoing"],
            "ok": bool(snap and snap["classes"]),
            "races": len(ov["races"]) if ov else 0,
            "stages": count_stages(ov["races"]) if ov else 0,
            "drivers": len(ov["drivers"]) if ov else 0,
            "points": bool(ov and any(d["total"] for d in ov["drivers"])),
            "classes": [c["name"] for c in snap["classes"]] if snap else [],
            "leader": ov["drivers"][0]["name"] if ov and ov["drivers"] else None,
            "leader_pts": ov["drivers"][0]["total"] if ov and ov["drivers"] else None,
            "podium": [d["name"] for d in ov["drivers"][:3]] if ov else [],
        })
    changed += dump(os.path.join(OUT, "championships.json"), summary)

    # O GitHub desliga agendamentos de repositórios parados há 60 dias. Fora de temporada nada muda,
    # então a data é regravada a cada 14 dias para manter o robô vivo.
    status = os.path.join(OUT, "status.json")
    today = datetime.now(timezone.utc).date()
    try:
        last = datetime.strptime(json.load(open(status, encoding="utf-8"))["updated"], "%Y-%m-%d").date()
    except (OSError, ValueError, KeyError):
        last = None
    if changed or last is None or (today - last).days >= 14:
        dump(status, {"updated": today.isoformat()})

    print(f"campeonatos: {len(lst)} | baixados agora: {fetched} | arquivos alterados: {changed} | falhas: {len(failed)}")
    for cid, err in failed:
        print(f"  falhou cid={cid}: {err}", file=sys.stderr)


if __name__ == "__main__":
    main()
