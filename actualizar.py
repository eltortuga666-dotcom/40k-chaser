"""40k Chaser: descarga resultados de torneos de Warhammer 40k y regenera panel.html.

Uso:
    python actualizar.py              descarga datos nuevos y regenera el panel
    python actualizar.py --solo-panel regenera el panel con lo ya guardado

Fuente: https://listhammer.info. Su robots.txt prohíbe a los programas /api/,
/events/, /players/ y /list/, así que aquí solo se leen la portada, /stats y
/factions/, una página cada pocos segundos.
"""

import datetime as dt
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    import msvcrt
except ImportError:  # la app web se genera en Linux, donde GitHub ya evita solapes
    msvcrt = None

AQUI = Path(__file__).resolve().parent
# Instalado, los datos van aparte del programa para sobrevivir a reinstalaciones.
BASE = (Path(os.environ["LOCALAPPDATA"]) / "40k Chaser"
        if getattr(sys, "frozen", False) else AQUI)
DATOS = BASE / "datos" / "historico.json"
LISTAS = BASE / "datos" / "listas.json"
PLANTILLA = AQUI / "plantilla.html"
PANEL = BASE / "panel.html"
WEB = "https://listhammer.info"
AGENTE = "40k-chaser/1.0 (uso personal)"
PERIODOS = (1, 2, 3, 4, 9, 13)  # semanas; 9 y 13 son 2 y 3 meses
MEJORES = 5  # listas por facción
PAUSA = 3  # segundos entre páginas, para no cargar la web

FACCIONES = """adepta-sororitas adeptus-custodes adeptus-mechanicus aeldari
astra-militarum black-templars blood-angels chaos-daemons chaos-knights
chaos-space-marines dark-angels death-guard deathwatch drukhari
emperors-children genestealer-cult grey-knights imperial-agents
imperial-knights leagues-of-votann necrons orks space-marines space-wolves
tau-empire thousand-sons tyranids world-eaters""".split()

MESES = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}

log = logging.getLogger("40k-chaser")


class FormatoCambiado(Exception):
    """La web ya no tiene la estructura que este programa sabe leer."""


class YaEnMarcha(Exception):
    """Otra copia del programa se está actualizando ahora mismo."""


@contextmanager
def turno():
    """Impide que la ventana y la tarea programada actualicen a la vez."""
    BASE.mkdir(parents=True, exist_ok=True)
    with open(BASE / "actualizando.lock", "w") as f:
        try:
            if msvcrt:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise YaEnMarcha from None
        yield  # al cerrar el archivo, Windows suelta el bloqueo


# ---------------------------------------------------------------- descarga

def descargar(ruta, intentos=3):
    pet = urllib.request.Request(
        WEB + ruta, headers={"User-Agent": AGENTE})
    for n in range(1, intentos + 1):
        try:
            with urllib.request.urlopen(pet, timeout=40) as r:
                return r.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            codigo = getattr(e, "code", None)
            definitivo = codigo and codigo < 500 and codigo != 429
            if definitivo or n == intentos:
                raise
            log.warning("%s: %s; reintento %d", ruta, e, n)
            time.sleep(20 * n)


def leer_nuxt(html):
    """Devuelve los bloques de datos que la página lleva incrustados.

    Nuxt los guarda como una lista plana donde cada valor de un objeto o de
    una lista es el índice de otro elemento de esa misma lista.
    """
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise FormatoCambiado("la página no contiene __NUXT_DATA__")
    plano, hechos = json.loads(m.group(1)), {}

    def valor(i):
        if i < 0:
            return None
        if i in hechos:
            return hechos[i]
        v = plano[i]
        if isinstance(v, dict):
            hechos[i] = sal = {}
            for k, j in v.items():
                sal[k] = valor(j)
            return sal
        if isinstance(v, list):
            if v and isinstance(v[0], str):  # tipo especial: ["Ref", 5]
                if v[0] == "Date":
                    return v[1]
                if len(v) == 2 and isinstance(v[1], int):
                    hechos[i] = valor(v[1])
                    return hechos[i]
                return None
            hechos[i] = sal = []
            sal.extend(valor(j) for j in v)
            return sal
        return v

    datos = (valor(0) or {}).get("data")
    if not isinstance(datos, dict):
        raise FormatoCambiado("los datos incrustados no tienen 'data'")
    return [b for b in datos.values() if isinstance(b, dict)]


def bloque(bloques, *claves):
    for b in bloques:
        if all(c in b for c in claves):
            return b
    raise FormatoCambiado("falta el bloque con " + ", ".join(claves))


def num(v):
    f = float(v or 0)
    return int(f) if f == int(f) else f


def nombre(f):
    return re.sub(r"\s*\(.*\)$", "", f or "").strip()


# ------------------------------------------------------------- extracción

def leer_ventana(html):
    """Fechas del fin de semana mostrado, y el domingo que lo identifica."""
    m = re.search(r"(\d{1,2}) ([A-Z][a-z]{2})[a-z]*(?: (\d{4}))? - "
                  r"(\d{1,2}) ([A-Z][a-z]{2})[a-z]* (\d{4})", html)
    if not m:
        raise FormatoCambiado("no aparece el rango de fechas en /stats")
    d1, m1, a1, d2, m2, a2 = m.groups()
    fin = dt.date(int(a2), MESES[m2], int(d2))
    ini = dt.date(int(a1 or a2), MESES[m1], int(d1))
    if ini > fin:  # de diciembre a enero
        ini = ini.replace(year=ini.year - 1)
    domingo = ini + dt.timedelta(days=(6 - ini.weekday()) % 7)
    if domingo > fin or (fin - ini).days > 10:
        raise FormatoCambiado(f"rango inesperado en /stats: {ini} - {fin}")
    return ini.isoformat(), fin.isoformat(), domingo.isoformat()


def leer_stats(html):
    ini, fin, domingo = leer_ventana(html)
    b = bloque(leer_nuxt(html), "result", "recentEvents")
    facciones = {
        nombre(r["faction"]): {
            "v": num(r["wins"]), "d": num(r["losses"]),
            "jugadores": num(r["players"]), "x0": num(r["undefeated"]),
            "x1": num(r["xMinus1"]), "top4": num(r["top4"]),
            "torneos": num(r["eventWins"]), "sobrerrep": num(r["overrep"]),
        } for r in b["result"] or []}
    torneos = [{
        "nombre": e["name"], "pais": e.get("country") or "",
        "jugadores": num(e["players"]), "uid": e["eventUid"],
    } for e in b["recentEvents"] or []]
    return domingo, {"inicio": ini, "fin": fin, "facciones": facciones,
                     "torneos": torneos}


def leer_disposiciones(html):
    """Uso de cada disposición (el «color» de la lista) y cruces entre ellas.

    Cada cruce: victorias, derrotas, diferencia media de puntos y partidas con ese
    dato; después, lo mismo contando solo las partidas en que se empezó primero.
    """
    b = bloque(leer_nuxt(html), "overall", "matchups")
    cruces = {}
    for m in b["matchups"] or []:
        cruces.setdefault(m["disposition"], {})[m["opponentDisposition"]] = [
            num(x.get(c)) for x in (m, m.get("goingFirst") or {})
            for c in ("wins", "losses", "avgDifferential", "differentialGames")]
    return {"uso": {x["disposition"]: [num(x["wins"]), num(x["losses"]),
                                       num(x["players"])]
                    for x in b["overall"] or []}, "cruces": cruces}


def leer_faccion(html):
    b = bloque(leer_nuxt(html), "faction", "weekly", "matchups")
    return nombre(b["faction"]), {
        "semanas": {w["week"][:10]: [num(w["wins"]), num(w["losses"])]
                    for w in b["weekly"] or []},
        "cruces": {nombre(m["opponentFaction"]): [num(m["wins"]), num(m["losses"])]
                   for m in b["matchups"] or []},
        "destacamentos": {
            d["detachment"]: [num(d["wins"]), num(d["losses"]), num(d["players"])]
            for d in b.get("detachmentIndividuals") or []},
        "disposiciones": {d: num(n) for d, n in
                          (b.get("dispositions") or {}).items()},
    }


def leer_listas(html):
    b = bloque(leer_nuxt(html), "result", "totalCount")
    return [{
        "jugador": r["playerName"], "faccion": nombre(r["faction"]),
        "destacamento": (r.get("detachment") or "").replace(" | ", " / "),
        "torneo": r["eventName"], "uid": r["eventUid"],
        "v": num(r["wins"]), "e": num(r["draws"]), "d": num(r["losses"]),
        "asistentes": num(r["numberOfPlayers"]), "fecha": r["startDate"][:10],
        "disposicion": r.get("disposition") or "",
        "texto": (r.get("listText") or "").strip(),
    } for r in b["result"] or []]


def clave(lista):
    return lista["uid"], lista["jugador"]


UNIDAD = re.compile(r"(?!.*(?:strike force|incursion|onslaught|enhancement)).*"
                    r"[(\[]\s*([0-9]{2,3})\s*(?:points|pts)\s*[)\]]", re.I)


def perfilar(listas):
    """Cómo son las listas guardadas (invictas o con una derrota) de cada disposición.

    Las unidades solo se cuentan si sus puntos suman unos 2000: así se descartan
    las listas escritas en un formato que no se entiende bien.
    """
    mediana = lambda xs: sorted(xs)[(len(xs) - 1) // 2] if xs else None
    grupos = {}
    for faccion, xs in listas.items():
        for x in xs:
            if not x["disposicion"]:
                continue
            g = grupos.setdefault(x["disposicion"], {"n": 0, "uds": [], "ej": {}, "des": {}})
            g["n"] += 1
            g["ej"][faccion] = g["ej"].get(faccion, 0) + 1
            if x["destacamento"] not in ("", "Unknown"):
                d = f'{x["destacamento"]} ({faccion})'
                g["des"][d] = g["des"].get(d, 0) + 1
            puntos = [int(m[1]) for m in map(UNIDAD.match, (x["texto"] or "").split("\n")) if m]
            if 1900 <= sum(puntos) <= 2010:
                g["uds"].append((len(puntos), max(puntos), sum(p <= 100 for p in puntos)))
    top = lambda o: [[k, n] for k, n in sorted(o.items(), key=lambda y: (-y[1], y[0]))[:5]]
    return {d: {"n": g["n"], "leidas": len(g["uds"]), "unidades": mediana([u[0] for u in g["uds"]]),
                "cara": mediana([u[1] for u in g["uds"]]),
                "baratas": mediana([u[2] for u in g["uds"]]),
                "ejercitos": [[f, n, len(listas[f])] for f, n in top(g["ej"])],
                "destacamentos": top(g["des"])}
            for d, g in grupos.items()}


def elegir_mejores(listas, semanas):
    """Las mejores listas de cada facción en cada periodo.

    Primero las de menos derrotas, luego más victorias y torneo más grande.
    Cada jugador aparece como mucho una vez por facción.
    """
    elegidas, posicion, tabla = [], {}, {}
    for k in PERIODOS:
        domingo = dt.date.fromisoformat(sorted(semanas)[-k:][0])
        desde = (domingo - dt.timedelta(days=6)).isoformat()
        tabla[k] = {}
        for faccion, todas in listas.items():
            orden = sorted(
                (x for x in todas if x["fecha"] >= desde and x["texto"]),
                key=lambda x: (x["d"], -x["v"], x["e"], -x["asistentes"]))
            por_jugador = {}
            for x in orden:
                por_jugador.setdefault(x["jugador"], x)
            tabla[k][faccion] = sal = []
            for x in list(por_jugador.values())[:MEJORES]:
                id_ = (faccion, *clave(x))
                if id_ not in posicion:
                    posicion[id_] = len(elegidas)
                    elegidas.append(x)
                sal.append(posicion[id_])
    desde = {f: min(x["fecha"] for x in y) for f, y in listas.items() if y}
    return {"listas": elegidas, "periodos": tabla, "desde": desde, "perfiles": perfilar(listas)}


# ----------------------------------------------------------- almacenamiento

def cargar_listas():
    if LISTAS.exists():
        return json.loads(LISTAS.read_text(encoding="utf-8"))
    return {}


def cargar():
    if DATOS.exists():
        return json.loads(DATOS.read_text(encoding="utf-8"))
    return {"actualizado": None, "avisos": [], "semanas": {}, "findes": {},
            "listas": []}


def escribir(ruta, texto):
    """Escribe entero o nada: un corte a medias no estropea lo anterior."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    tmp.write_text(texto, encoding="utf-8")
    tmp.replace(ruta)


def generar_panel(hist, listas):
    datos = {**hist, "mejores": elegir_mejores(listas, hist["semanas"])
             if hist["semanas"] else None}
    # "<" se escapa para que ningún texto ajeno pueda cerrar el <script>
    js = json.dumps(datos, ensure_ascii=False).replace("<", "\\u003c")
    plantilla = PLANTILLA.read_text(encoding="utf-8")
    escribir(PANEL, plantilla.replace("/*DATOS*/null", js, 1))


def actualizar(progreso=lambda hecho, total: None):
    with turno():
        _actualizar(progreso)


def _actualizar(progreso):
    total = len(FACCIONES) + 2
    progreso(0, total)
    hist, listas, avisos = cargar(), cargar_listas(), []

    html = descargar("/stats")
    domingo, finde = leer_stats(html)
    try:
        finde["disposiciones"] = leer_disposiciones(html)
    except Exception as e:
        log.error("Disposiciones: %r", e)
        avisos.append("No se pudieron leer los colores (disposiciones)")
    log.info("Fin de semana %s a %s: %d torneos", finde["inicio"],
             finde["fin"], len(finde["torneos"]))

    detalle, leidas = {}, 0
    for i, slug in enumerate(FACCIONES, 1):
        progreso(i, total)
        time.sleep(PAUSA)
        try:
            html = descargar(f"/factions/{slug}")
            nom, f = leer_faccion(html)
            recientes = leer_listas(html)
        except Exception as e:  # una facción que falle no tumba el resto
            log.error("Facción %s: %r", slug, e)
            avisos.append(f"No se pudo leer {slug}")
            continue
        leidas += 1
        # Se reemplaza el valor: la web corrige resultados a posteriori.
        for semana, vd in f["semanas"].items():
            hist["semanas"].setdefault(semana, {})[nom] = vd
        # Lo que la web ya no muestra en las fechas que cubre se descarta: son
        # torneos que estaban a medias y cuyo resultado final empeoró.
        corte = min((x["fecha"] for x in recientes), default="9999")
        antiguas = [x for x in listas.get(nom, []) if x["fecha"] <= corte]
        juntas = {clave(x): x for x in antiguas + recientes}
        limite = (dt.date.today() - dt.timedelta(weeks=27)).isoformat()
        listas[nom] = [x for x in juntas.values() if x["fecha"] >= limite]
        detalle[nom] = {c: f[c] for c in ("cruces", "destacamentos", "disposiciones")}
    if not leidas:
        raise FormatoCambiado("no se pudo leer ninguna facción")

    # Entre semana la web puede mostrar ya el próximo finde, aún sin partidas.
    if finde["facciones"]:
        guardado = hist["findes"].get(domingo, {})
        previo = guardado.get("detalle", {})
        if "disposiciones" not in finde and "disposiciones" in guardado:
            finde["disposiciones"] = guardado["disposiciones"]
        finde["detalle"] = {**previo, **detalle}
        hist["findes"][domingo] = finde
        for nom in sorted(set(finde["facciones"]) - set(detalle) - set(previo)):
            avisos.append(f"Sin historial para la facción {nom}")

    progreso(total - 1, total)
    time.sleep(PAUSA)
    try:
        nuevas = leer_listas(descargar("/"))
        for x in nuevas:
            del x["texto"]  # el texto completo va en listas.json
        juntas = {clave(x): x for x in hist["listas"] + nuevas}
        hist["listas"] = sorted(
            juntas.values(), key=lambda x: (x["fecha"], x["asistentes"]),
            reverse=True)[:300]
    except Exception as e:
        log.error("Listas recientes: %r", e)
        avisos.append("No se pudieron leer las listas recientes")

    hist["avisos"] = avisos
    hist["actualizado"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    escribir(DATOS, json.dumps(hist, ensure_ascii=False, indent=1))
    escribir(LISTAS, json.dumps(listas, ensure_ascii=False, indent=1))
    generar_panel(hist, listas)
    log.info("Listo: %d facciones, %d semanas, %d avisos", leidas,
             len(hist["semanas"]), len(avisos))


def preparar_registro():
    BASE.mkdir(parents=True, exist_ok=True)
    salidas = [RotatingFileHandler(BASE / "registro.log", maxBytes=200_000,
                                   backupCount=1, encoding="utf-8")]
    if sys.stdout:  # con pythonw no hay consola
        salidas.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, handlers=salidas,
                        format="%(asctime)s %(levelname)s %(message)s")


def main():
    preparar_registro()
    try:
        if "--solo-panel" in sys.argv:
            generar_panel(cargar(), cargar_listas())
        else:
            actualizar()
    except Exception:
        log.exception("No se pudo actualizar; se conservan los datos anteriores")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
