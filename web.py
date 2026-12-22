"""Genera la app web de 40k Chaser en la carpeta "sitio". Lo ejecuta GitHub.

    python web.py               descarga datos nuevos y genera el sitio
    python web.py --solo-panel  genera el sitio con lo ya guardado

El sitio es público: antes de guardar nada se quitan los nombres de los jugadores,
los correos y los enlaces que algunas listas llevan escritos.
"""

import hashlib
import json
import re
import shutil
import sys

import actualizar as a

SITIO = a.AQUI / "sitio"
PERSONAL = re.compile(
    r"^[^\w\n]*(?:player(?: name)?|team(?: name)?|jugador|name|nombre|coach|captain|author|"
    r"discord|e-?mail|itc|bcp)\s*(?:id|name)?\s*[:=].*$", re.I | re.M)
# El título y las frases del principio los escribe cada jugador: a veces llevan nombres.
TITULO = re.compile(r"\A.*?\b([12][\s.,]?\d{3})\s*(?:points|pts|puntos)\b.*", re.I)
EMPIEZA = re.compile(
    r"^(?:.*\b[12][\s.,]?\d{3}\s*(?:points|pts|puntos)\b.*|[+=]{3,}.*|.*\(\d+\s*(?:points|pts)\).*|"
    r"(?:strike force|incursion|take and hold|purge the foe|priority assets|reconnaissance|"
    r"disruption|characters?|battleline|epic hero|xenos.*|imperium.*|chaos.*|space marines|"
    r"adeptus .*|char\s?\d.*)\W*)$", re.I)
EQUIPO = re.compile(r"\d\s?x\b|\bx\s?\d|\d\s*(?:pts|points)|:|•", re.I)  # si no, un párrafo suelto
CORREO = re.compile(r"\S+@\S+\.\w+")
ENLACE = re.compile(r"(?:https?://|www\.)\S+", re.I)


def anonimizar(x):
    """Cambia el nombre por un código, que solo sirve para no repetir jugador."""
    x, jugador = dict(x), x["jugador"] or ""
    if re.fullmatch(r"#[0-9a-f]{10}", jugador):
        return x
    x["jugador"] = "#" + hashlib.sha256(jugador.encode()).hexdigest()[:10]
    if x.get("texto"):
        t = PERSONAL.sub("", x["texto"]).strip()
        lineas, faccion = t.splitlines(), x["faccion"].lower().replace("’", "'")
        for i, linea in enumerate(lineas[:40]):
            suya = linea.strip().lower().replace("’", "'") == faccion
            if suya or EMPIEZA.match(linea.strip()):
                t = "\n".join(lineas[i:]).strip()
                break
        t = "\n".join(n for n in t.splitlines() if len(n) < 120 or EQUIPO.search(n))
        t = TITULO.sub(r"Lista (\1 puntos)", t)
        t = ENLACE.sub("", CORREO.sub("", t))
        if len(jugador) > 3:
            t = re.sub(re.escape(jugador), "", t, flags=re.I)
        x["texto"] = re.sub(r"\n{3,}", "\n\n", t).strip()
    return x


def generar(hist, listas):
    mejores = a.elegir_mejores(listas, hist["semanas"]) if hist["semanas"] else None
    sin = lambda xs: [{**x, "jugador": ""} for x in xs]
    if mejores:
        mejores["listas"] = sin(mejores["listas"])
    datos = {**hist, "listas": sin(hist["listas"]), "mejores": mejores}
    js = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")

    t = (a.AQUI / "plantilla.html").read_text(encoding="utf-8")
    cabecera, pie = (a.AQUI / "extra.html").read_text(encoding="utf-8").split("<!--PIE-->")
    for viejo, nuevo in (
            ('<meta name="viewport" content="width=device-width, initial-scale=1">', ""),
            ("[['Jugador'], ['Facción y destacamento']", "[['Torneo'], ['Facción y destacamento']"),
            ("Pulsa «Actualizar ahora» para descargarlos.", "Vuelve a probar en unas horas."),
            ("</head>", cabecera + "</head>"), ("</body>", pie + "</body>"),
            ("/*DATOS*/null", js)):  # los datos, al final: nada de ellos se reemplaza
        if t.count(viejo) != 1:
            raise a.FormatoCambiado(f"La plantilla debe contener una vez: {viejo}")
        t = t.replace(viejo, nuevo)

    shutil.rmtree(SITIO, ignore_errors=True)
    shutil.copytree(a.AQUI / "estatico", SITIO)
    a.escribir(SITIO / "index.html", t)
    a.escribir(SITIO / "version.json", json.dumps({"actualizado": hist["actualizado"]}))


leer_original = a.leer_listas
a.leer_listas = lambda html: [anonimizar(x) for x in leer_original(html)]
a.generar_panel = generar
a.AGENTE = "40k-chaser/1.1 (app web no oficial)"

if __name__ == "__main__":
    sys.exit(a.main())
