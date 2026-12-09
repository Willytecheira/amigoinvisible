#!/usr/bin/env python3
"""Amigo Invisible: servidor de un solo archivo, sin dependencias (solo Python 3.7+).

Uso:          python3 server.py          (PORT=8000 por defecto)
Datos:        datos.json junto a este archivo (o la ruta en la variable DATOS)
Autochequeo:  python3 server.py test
"""
import hashlib, hmac, json, os, re, secrets, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AQUI = os.path.dirname(os.path.abspath(__file__))
ARCHIVO = os.environ.get("DATOS", os.path.join(AQUI, "datos.json"))
# ponytail: un candado global y se reescribe el archivo entero en cada pedido.
# Sobra para grupos de amigos; SQLite si alguna vez hay miles de grupos.
candado = threading.Lock()
grupos = {}


class Error(Exception):
    pass


def cargar():
    global grupos
    grupos = json.load(open(ARCHIVO, encoding="utf-8")) if os.path.exists(ARCHIVO) else {}


def guardar():
    with open(ARCHIVO + ".tmp", "w", encoding="utf-8") as f:
        json.dump(grupos, f, ensure_ascii=False)
    os.replace(ARCHIVO + ".tmp", ARCHIVO)  # atómico: nunca queda un archivo a medias


def _hash(pin, sal):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), sal.encode(), 100_000).hex()


def _cel(a):
    return re.sub(r"\D", "", str(a.get("celular", "")))


def _sortear_si_toca(g):
    """Si ya llegó la hora y hay 3 o más: una ronda al azar, cada uno le regala al siguiente.
    ponytail: no hay cron; se sortea en la primera visita después de la hora (para la gente es lo mismo)."""
    n = len(g["gente"])
    if g["sorteado"] or time.time() < g["sorteo_en"] or n < 3:
        return
    orden = list(range(n))
    secrets.SystemRandom().shuffle(orden)
    for i, p in enumerate(orden):
        g["gente"][p]["regala_a"] = orden[(i + 1) % n]
    g["sorteado"] = True


def _grupo(a):
    g = grupos.get(str(a.get("grupo")))
    if not g:
        raise Error("Ese grupo no existe.")
    _sortear_si_toca(g)
    return g


def crear_grupo(a):
    nombre = str(a.get("nombre", "")).strip()
    if not 1 <= len(nombre) <= 40:
        raise Error("Escribe un nombre para el grupo.")
    try:
        cuando = datetime.fromisoformat(str(a.get("sorteo_en")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise Error("Elige la fecha y hora del sorteo.")
    if cuando <= time.time():
        raise Error("La fecha del sorteo tiene que ser futura.")
    if len(grupos) >= 5000:
        raise Error("El servidor está lleno.")
    gid = secrets.token_hex(6)
    grupos[gid] = {"nombre": nombre, "sorteo_en": cuando, "sorteado": False, "gente": []}
    return gid


def ver_grupo(a):
    g = _grupo(a)
    return {"nombre": g["nombre"], "sorteado": g["sorteado"],
            "sorteo_en": datetime.fromtimestamp(g["sorteo_en"], timezone.utc).isoformat(),
            "participantes": [p["nombre"] for p in g["gente"]]}


def unirse(a):
    g = _grupo(a)
    nombre, cel, pin = str(a.get("nombre", "")).strip(), _cel(a), str(a.get("pin", ""))
    if g["sorteado"]:
        raise Error("El sorteo ya se hizo; no se puede anotar nadie más.")
    if not 1 <= len(nombre) <= 30:
        raise Error("Escribe tu nombre.")
    if not 8 <= len(cel) <= 15:
        raise Error("Escribe tu celular completo.")
    if not re.fullmatch(r"\d{4}", pin):
        raise Error("El PIN son 4 números.")
    if any(p["celular"] == cel for p in g["gente"]):
        raise Error("Ese celular ya está anotado. Entra con tu PIN.")
    if len(g["gente"]) >= 200:
        raise Error("El grupo está lleno.")
    sal = secrets.token_hex(8)
    g["gente"].append({"nombre": nombre, "celular": cel, "sal": sal, "pin": _hash(pin, sal),
                       "regala_a": None, "fallos": 0, "bloqueado_hasta": 0})


def mi_amigo(a):
    """Devuelve solo TU amigo, y solo con tu celular + PIN. 5 PIN errados = 15 minutos de bloqueo."""
    g = _grupo(a)
    cel = _cel(a)
    yo = next((p for p in g["gente"] if p["celular"] == cel), None)
    if not yo:
        raise Error("Ese celular no está anotado en este grupo.")
    if yo["bloqueado_hasta"] > time.time():
        raise Error("Demasiados intentos. Prueba de nuevo en 15 minutos.")
    if not hmac.compare_digest(yo["pin"], _hash(str(a.get("pin", "")), yo["sal"])):
        yo["fallos"] += 1
        if yo["fallos"] >= 5:
            yo["fallos"], yo["bloqueado_hasta"] = 0, time.time() + 900
        raise Error("PIN incorrecto.")
    yo["fallos"] = 0
    amigo = yo["regala_a"]
    return {"nombre": yo["nombre"], "amigo": None if amigo is None else g["gente"][amigo]["nombre"]}


API = {f.__name__: f for f in (crear_grupo, ver_grupo, unirse, mi_amigo)}


def llamar(fn, args):
    with candado:
        try:
            return API[fn](args)
        finally:
            guardar()  # también si falla: el contador de PIN errados tiene que quedar


class Servidor(BaseHTTPRequestHandler):
    def responder(self, codigo, cuerpo, tipo="application/json"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        if self.path.split("?")[0] not in ("/", "/index.html"):
            return self.responder(404, b"No existe", "text/plain")
        with open(os.path.join(AQUI, "index.html"), "rb") as f:
            self.responder(200, f.read(), "text/html; charset=utf-8")

    def do_POST(self):
        fn = self.path.rsplit("/", 1)[-1]
        try:
            largo = int(self.headers.get("Content-Length", 0))
            if fn not in API or not self.path.endswith("/api/" + fn) or largo > 10_000:
                raise ValueError
            args = json.loads(self.rfile.read(largo))
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return self.responder(400, b'{"message":"Pedido invalido."}')
        try:
            self.responder(200, json.dumps(llamar(fn, args)).encode())
        except Error as e:
            self.responder(400, json.dumps({"message": str(e)}).encode())


def test():
    import tempfile
    global ARCHIVO
    ARCHIVO = os.path.join(tempfile.mkdtemp(), "datos.json")

    def falla(fn, **a):
        try:
            llamar(fn, a)
        except Error as e:
            return str(e)
        raise AssertionError(f"{fn} debía fallar")

    futuro = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat().replace("+00:00", "Z")
    assert "futura" in falla("crear_grupo", nombre="x", sorteo_en="2020-01-01T00:00:00.000Z")
    gid = llamar("crear_grupo", {"nombre": "Familia", "sorteo_en": futuro})
    assert "PIN" in falla("unirse", grupo=gid, nombre="Ana", celular="099111111", pin="12a4")
    gente = [("Ana", "099 111 111", "1111"), ("Beto", "099222222", "2222"), ("Caro", "099333333", "3333"), ("Dani", "099444444", "4444")]
    for n, c, p in gente:
        llamar("unirse", {"grupo": gid, "nombre": n, "celular": c, "pin": p})
    assert "ya está anotado" in falla("unirse", grupo=gid, nombre="Otra", celular="099111111", pin="9999")
    assert llamar("mi_amigo", {"grupo": gid, "celular": "099111111", "pin": "1111"}) == {"nombre": "Ana", "amigo": None}

    for _ in range(300):  # el sorteo nunca te asigna a ti mismo y todos reciben exactamente un regalo
        grupos[gid].update(sorteado=False, sorteo_en=time.time() - 1)
        assert llamar("ver_grupo", {"grupo": gid})["sorteado"]
        r = [p["regala_a"] for p in grupos[gid]["gente"]]
        assert sorted(r) == [0, 1, 2, 3] and all(x != i for i, x in enumerate(r)), r

    cargar()  # lo guardado en disco sobrevive a un reinicio
    amigo = llamar("mi_amigo", {"grupo": gid, "celular": "099 111 111", "pin": "1111"})["amigo"]
    assert amigo in ("Beto", "Caro", "Dani")
    assert "ya se hizo" in falla("unirse", grupo=gid, nombre="Eva", celular="099555555", pin="5555")
    for _ in range(5):
        assert "incorrecto" in falla("mi_amigo", grupo=gid, celular="099222222", pin="0000")
    assert "Demasiados" in falla("mi_amigo", grupo=gid, celular="099222222", pin="2222")
    assert '"pin": "1111"' not in open(ARCHIVO, encoding="utf-8").read()  # el PIN no se guarda en claro
    print("test ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        test()
    else:
        cargar()
        puerto = int(os.environ.get("PORT", 8000))
        print(f"Amigo Invisible en http://localhost:{puerto}  (datos: {ARCHIVO})")
        ThreadingHTTPServer(("", puerto), Servidor).serve_forever()
