#!/usr/bin/env python3
"""iTiers · backupd — servicio de backup (etapa B1, ver docs/adr/ADR-0012-backup-con-kopia.md).

Administra UN servidor de repositorio de Kopia POR CLIENTE (cada cliente: su repositorio cifrado, su clave, su puerto) y
expone una API chica y autenticada para que la consola dé de alta clientes y equipos y lea el estado de las copias.

  GET    /salud
  GET    /clientes                                 clientes y puertos
  PUT    /clientes/{slug}                          crea el cliente (idempotente); devuelve las claves UNA sola vez, solo al crearlo
  POST   /clientes/{slug}/equipos  {"equipo": "pc-01", "renovar": false}
                                                   crea el usuario del equipo; devuelve los datos de conexión (la clave, UNA vez)
  DELETE /clientes/{slug}/equipos/{equipo}         revoca al equipo (sus copias quedan hasta que venzan por retención)
  GET    /clientes/{slug}/estado                   última copia de cada equipo (fecha, tamaño, fallos, antigüedad)
  POST   /clientes/{slug}/mantenimiento            vence copias y corre el mantenimiento ahora

Seguridad (lo que mostró el laboratorio B0, deploy/backup/lab/probar-servidor.sh): los permisos por defecto de Kopia dejan a un
equipo borrar sus copias y bajar su retención. Acá, al crear el cliente, las copias propias pasan a APPEND y las políticas
propias a READ; solo este servicio (y el administrador con acceso al volumen) puede borrar, vencer y cambiar políticas.
La API usa un token (BACKUPD_TOKEN) y TLS con certificado propio (la consola fija su huella).

Almacenamiento: disco local (por defecto) o S3-compatible (BACKUP_S3_BUCKET + claves). ⚠ El modo S3 no se probó.
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.environ.get("BACKUPD_DATA", "/data"))
KOPIA = os.environ.get("KOPIA", "kopia")
TOKEN = os.environ.get("BACKUPD_TOKEN", "")
API_PUERTO = int(os.environ.get("BACKUPD_PORT", "8443"))
API_BIND = os.environ.get("BACKUPD_BIND", "0.0.0.0")
INSEGURO = os.environ.get("BACKUPD_INSECURE") == "1"                       # solo para pruebas: la API sin TLS
HOST_PUBLICO = os.environ.get("BACKUP_PUBLIC_HOST", "127.0.0.1")           # lo que ven los equipos en la URL
PUERTO_BASE = int(os.environ.get("BACKUP_PORT_BASE", "51600"))
MANTENIMIENTO_HORA = int(os.environ.get("BACKUP_MAINTENANCE_HOUR", "3"))   # hora local del mantenimiento diario
RETENCION = {"latest": 10, "daily": 7, "weekly": 4, "monthly": 12}         # política global por defecto de cada repositorio
# Exclusiones globales (sintaxis tipo .gitignore, relativas a cada carpeta respaldada): temporales, cachés, y las carpetas de OneDrive
# (con «archivos a pedido» leerlas descargaría todo lo que está en la nube). Las decide el servidor: los equipos no pueden cambiarlas.
IGNORAR = ["**/AppData/Local/Temp/", "**/AppData/Local/Microsoft/Windows/INetCache/", "**/AppData/Local/Packages/",
           "**/AppData/Local/Google/Chrome/User Data/*/Cache/", "**/AppData/Local/Microsoft/Edge/User Data/*/Cache/",
           "**/OneDrive*/", "**/NTUSER.DAT*", "**/Thumbs.db", "**/*.tmp", "**/$RECYCLE.BIN/"]
S3 = {k: os.environ.get(k, "") for k in ("BACKUP_S3_BUCKET", "BACKUP_S3_ENDPOINT", "BACKUP_S3_ACCESS_KEY", "BACKUP_S3_SECRET_KEY",
                                         "BACKUP_S3_RETENTION_MODE", "BACKUP_S3_RETENTION_PERIOD")}

RE_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
RE_EQUIPO = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_LOCK = threading.RLock()
_PROCS: dict[str, subprocess.Popen] = {}
_LOGS: dict[str, object] = {}


class Error(Exception):
    def __init__(self, codigo: int, mensaje: str):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


# ── Registro y secretos (en el volumen de datos; los secretos con permiso 0600) ───────────────────────────────────────

def _ruta(*partes: str) -> Path:
    return DATA.joinpath(*partes)


def leer_registro() -> dict:
    p = _ruta("registro.json")
    return json.loads(p.read_text()) if p.exists() else {}


def guardar_registro(reg: dict) -> None:
    _ruta("registro.json").parent.mkdir(parents=True, exist_ok=True)
    tmp = _ruta("registro.json.tmp")
    tmp.write_text(json.dumps(reg, indent=2))
    os.replace(tmp, _ruta("registro.json"))


def secretos(slug: str) -> dict:
    return json.loads(_ruta("secretos", f"{slug}.json").read_text())


def guardar_secretos(slug: str, s: dict) -> None:
    d = _ruta("secretos")
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    p = d / f"{slug}.json"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(s, f)


# ── Kopia ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def _env(slug: str, rol: str = "admin") -> dict:
    s = secretos(slug)
    env = {**os.environ, "KOPIA_CHECK_FOR_UPDATES": "false", "KOPIA_PERSIST_CREDENTIALS_ON_CONNECT": "true",
           "KOPIA_CACHE_DIRECTORY": str(_ruta("cache", slug, rol)), "KOPIA_LOG_DIR": str(_ruta("logs", slug, rol)),
           "KOPIA_CONFIG_PATH": str(_ruta("cfg", slug, f"{rol}.config"))}
    env["KOPIA_PASSWORD"] = s["clave_repo"] if rol == "admin" else s["monitor"]
    for k in ("BACKUPD_TOKEN", "BACKUP_S3_SECRET_KEY"):
        env.pop(k, None)
    return env


def kopia(slug: str, *args: str, rol: str = "admin", timeout: int = 600, ok: bool = True) -> subprocess.CompletedProcess:
    for sub in ("cache", "logs"):
        _ruta(sub, slug, rol).mkdir(parents=True, exist_ok=True)
    _ruta("cfg", slug).mkdir(parents=True, exist_ok=True)
    r = subprocess.run([KOPIA, *args], env=_env(slug, rol), capture_output=True, text=True, timeout=timeout)
    if ok and r.returncode != 0:
        raise Error(500, f"kopia {' '.join(args[:3])} falló: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def huella(slug: str) -> str:
    pem = _ruta("tls", f"{slug}.cert").read_text()
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def _esperar_servidor(puerto: int, cert: Path, segundos: int = 40) -> bool:
    """Espera a que el servidor escuche Y a que el certificado generado esté escrito (Kopia abre el puerto antes de grabarlo)."""
    fin = time.time() + segundos
    while time.time() < fin:
        try:
            with socket.create_connection(("127.0.0.1", puerto), timeout=1):
                if cert.exists() and cert.stat().st_size > 0:
                    return True
        except OSError:
            pass
        time.sleep(0.3)
    return False


def iniciar_servidor(slug: str) -> None:
    with _LOCK:
        p = _PROCS.get(slug)
        if p and p.poll() is None:
            return
        reg = leer_registro()[slug]
        s = secretos(slug)
        cert, key = _ruta("tls", f"{slug}.cert"), _ruta("tls", f"{slug}.key")
        cert.parent.mkdir(parents=True, exist_ok=True)
        args = [KOPIA, "server", "start", "--tls-cert-file", str(cert), "--tls-key-file", str(key),
                "--address", f"0.0.0.0:{reg['puerto']}", "--server-control-username", "control"]
        if not cert.exists():
            args.insert(3, "--tls-generate-cert")
        env = {**_env(slug), "KOPIA_SERVER_CONTROL_PASSWORD": s["control"]}
        _ruta("logs", slug).mkdir(parents=True, exist_ok=True)
        salida = open(_ruta("logs", slug, "servidor.log"), "ab")
        _LOGS[slug] = salida
        _PROCS[slug] = subprocess.Popen(args, env=env, stdout=salida, stderr=subprocess.STDOUT)
    if not _esperar_servidor(reg["puerto"], cert):
        raise Error(500, f"el servidor de {slug} no arrancó (ver logs/{slug}/servidor.log)")
    log(f"servidor de repositorio de {slug} escuchando en el puerto {reg['puerto']}")


def refrescar(slug: str) -> None:
    """Aplica de inmediato los cambios de usuarios y de ACL en el servidor en marcha (si no, tarda de 5 a 10 minutos)."""
    reg, s = leer_registro()[slug], secretos(slug)
    kopia(slug, "server", "refresh", f"--address=https://127.0.0.1:{reg['puerto']}", f"--server-cert-fingerprint={huella(slug)}",
          "--server-control-username=control", f"--server-control-password={s['control']}", timeout=60)


# ── Operaciones ─────────────────────────────────────────────────────────────────────────────────────────────────────

def _acl_endurecer(slug: str) -> None:
    """Copias propias en APPEND (crear sí, borrar no) y políticas propias en READ (no pueden bajar su retención)."""
    kopia(slug, "server", "acl", "enable")
    lista = kopia(slug, "server", "acl", "list").stdout.splitlines()
    for linea in lista:
        if "access:FULL" in linea and ("type=snapshot" in linea or "type=policy" in linea) and "OWN_HOST" in linea:
            kopia(slug, "server", "acl", "remove", linea.split()[0].split(":", 1)[1], "--delete")
    kopia(slug, "server", "acl", "add", "--user", "*@*", "--access", "APPEND", "--target",
          "type=snapshot,hostname=OWN_HOST,username=OWN_USER")
    kopia(slug, "server", "acl", "add", "--user", "*@*", "--access", "READ", "--target",
          "type=policy,hostname=OWN_HOST,username=OWN_USER")
    kopia(slug, "server", "acl", "add", "--user", f"monitor@{slug}", "--access", "READ", "--target", "type=snapshot")


def crear_cliente(slug: str) -> dict:
    if not RE_SLUG.match(slug):
        raise Error(400, "slug inválido: 2 a 41 caracteres, minúsculas, números y guiones")
    with _LOCK:
        reg = leer_registro()
        if slug in reg:
            iniciar_servidor(slug)
            return {"creado": False, "puerto": reg[slug]["puerto"], "huella": huella(slug)}
        usados = {c["puerto"] for c in reg.values()}
        puerto = next(p for p in range(PUERTO_BASE, PUERTO_BASE + 1000) if p not in usados)
        s = {"clave_repo": secrets.token_urlsafe(32), "control": secrets.token_urlsafe(24), "monitor": secrets.token_urlsafe(24)}
        guardar_secretos(slug, s)
        try:
            if S3["BACKUP_S3_BUCKET"]:
                extra = []
                if S3["BACKUP_S3_RETENTION_MODE"]:
                    extra += ["--retention-mode", S3["BACKUP_S3_RETENTION_MODE"], "--retention-period", S3["BACKUP_S3_RETENTION_PERIOD"] or "30d"]
                kopia(slug, "repository", "create", "s3", "--bucket", S3["BACKUP_S3_BUCKET"], "--prefix", f"{slug}/",
                      "--access-key", S3["BACKUP_S3_ACCESS_KEY"], "--secret-access-key", S3["BACKUP_S3_SECRET_KEY"],
                      *(["--endpoint", S3["BACKUP_S3_ENDPOINT"]] if S3["BACKUP_S3_ENDPOINT"] else []), *extra)
            else:
                destino = _ruta("repos", slug)
                destino.mkdir(parents=True, exist_ok=True)
                kopia(slug, "repository", "create", "filesystem", "--path", str(destino), "--description", f"iTiers {slug}")
            _acl_endurecer(slug)
            kopia(slug, "server", "user", "add", f"monitor@{slug}", "--user-password", s["monitor"])
            kopia(slug, "policy", "set", "--global", "--compression=zstd", f"--keep-latest={RETENCION['latest']}", f"--keep-daily={RETENCION['daily']}",
                  f"--keep-weekly={RETENCION['weekly']}", f"--keep-monthly={RETENCION['monthly']}", "--keep-hourly=0", "--keep-annual=0",
                  *[f"--add-ignore={p}" for p in IGNORAR])
            reg[slug] = {"puerto": puerto, "creado": time.strftime("%Y-%m-%dT%H:%M:%S"), "equipos": {}, "mantenimiento": None}
            guardar_registro(reg)
            iniciar_servidor(slug)
            kopia(slug, "repository", "connect", "server", f"--url=https://127.0.0.1:{puerto}", f"--server-cert-fingerprint={huella(slug)}",
                  f"--override-username=monitor", f"--override-hostname={slug}", rol="monitor")
        except Exception:
            # alta incompleta: no dejar un cliente a medias (permite reintentar el alta desde cero)
            p = _PROCS.pop(slug, None)
            if p and p.poll() is None:
                p.terminate()
                p.wait(timeout=10)
            reg.pop(slug, None)
            guardar_registro(reg)
            for carpeta in ("repos", "cfg", "tls", "cache", "logs", "secretos"):
                shutil.rmtree(_ruta(carpeta, slug), ignore_errors=True)
            _ruta("secretos", f"{slug}.json").unlink(missing_ok=True)
            raise
    log(f"cliente {slug} creado (puerto {puerto})")
    return {"creado": True, "puerto": puerto, "huella": huella(slug), "clave_repo": s["clave_repo"],
            "aviso": "guardá clave_repo en la consola (cifrada): sin ella las copias no se pueden recuperar"}


def _cliente(slug: str) -> dict:
    reg = leer_registro()
    if slug not in reg:
        raise Error(404, "cliente desconocido")
    return reg[slug]


def agregar_equipo(slug: str, equipo: str, renovar: bool = False) -> dict:
    if not RE_EQUIPO.match(equipo):
        raise Error(400, "nombre de equipo inválido: minúsculas, números y guiones (hasta 63)")
    reg = _cliente(slug)
    usuario = f"{equipo}@{slug}"
    clave = secrets.token_urlsafe(24)
    existe = usuario in kopia(slug, "server", "user", "list").stdout.split()
    if existe and not renovar:
        raise Error(409, "el equipo ya existe (usá renovar para generar una clave nueva)")
    kopia(slug, "server", "user", "set" if existe else "add", usuario, "--user-password", clave)
    refrescar(slug)
    with _LOCK:
        r = leer_registro()
        r[slug]["equipos"][equipo] = time.strftime("%Y-%m-%dT%H:%M:%S")
        guardar_registro(r)
    return {"url": f"https://{HOST_PUBLICO}:{reg['puerto']}", "huella": huella(slug), "usuario": equipo, "host": slug, "clave": clave,
            "conectar": f"kopia repository connect server --url=https://{HOST_PUBLICO}:{reg['puerto']} --server-cert-fingerprint={huella(slug)} "
                        f"--override-username={equipo} --override-hostname={slug} --enable-actions"}


def quitar_equipo(slug: str, equipo: str) -> dict:
    if not RE_EQUIPO.match(equipo):
        raise Error(400, "nombre de equipo inválido")
    _cliente(slug)
    kopia(slug, "server", "user", "delete", f"{equipo}@{slug}")
    refrescar(slug)
    with _LOCK:
        r = leer_registro()
        r[slug]["equipos"].pop(equipo, None)
        guardar_registro(r)
    return {"revocado": True}


def estado(slug: str) -> dict:
    reg = _cliente(slug)
    r = kopia(slug, "snapshot", "list", "--all", "--json", rol="monitor", timeout=120)
    ultimos: dict[tuple, dict] = {}
    for sn in json.loads(r.stdout or "[]"):
        src = sn["source"]
        clave = (src["userName"], src["path"])
        if clave not in ultimos or sn["startTime"] > ultimos[clave]["startTime"]:
            ultimos[clave] = sn
    ahora = time.time()
    equipos: dict[str, dict] = {}
    for (equipo, ruta), sn in ultimos.items():
        summ = (sn.get("rootEntry") or {}).get("summ") or {}
        ts = calendar.timegm(time.strptime(sn["startTime"][:19], "%Y-%m-%dT%H:%M:%S"))
        e = equipos.setdefault(equipo, {"carpetas": [], "ultimo_inicio": "", "horas_desde_ultimo": None})
        e["carpetas"].append({"ruta": ruta, "inicio": sn["startTime"], "bytes": summ.get("size"), "archivos": summ.get("files"),
                              "fallidos": summ.get("numFailed", 0)})
        if sn["startTime"] > e["ultimo_inicio"]:
            e["ultimo_inicio"] = sn["startTime"]
            e["horas_desde_ultimo"] = round((ahora - ts) / 3600, 1)
    sin = [n for n in reg["equipos"] if n not in equipos]
    return {"cliente": slug, "equipos": equipos, "sin_copias": sin, "altas": dict(reg["equipos"]), "mantenimiento": reg.get("mantenimiento")}


def mantenimiento(slug: str) -> dict:
    _cliente(slug)
    kopia(slug, "snapshot", "expire", "--all", "--delete", timeout=3600)
    kopia(slug, "maintenance", "run", "--full", timeout=3600)
    with _LOCK:
        r = leer_registro()
        r[slug]["mantenimiento"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        guardar_registro(r)
    log(f"mantenimiento de {slug} terminado")
    return {"ok": True}


# ── Supervisión y mantenimiento diario ─────────────────────────────────────────────────────────────────────────────

def supervisor() -> None:
    ultimo_dia = None
    while True:
        time.sleep(5)
        for slug in list(leer_registro()):
            p = _PROCS.get(slug)
            if p is None or p.poll() is not None:
                try:
                    log(f"reiniciando el servidor de {slug}")
                    iniciar_servidor(slug)
                except Exception as e:  # noqa: BLE001
                    log(f"no se pudo reiniciar {slug}: {e}")
        hoy, hora = time.strftime("%Y-%m-%d"), int(time.strftime("%H"))
        if hora == MANTENIMIENTO_HORA and ultimo_dia != hoy:
            ultimo_dia = hoy
            for slug in list(leer_registro()):
                try:
                    mantenimiento(slug)
                except Exception as e:  # noqa: BLE001
                    log(f"mantenimiento de {slug} falló: {e}")


# ── API HTTP ────────────────────────────────────────────────────────────────────────────────────────────────────────

class Manejador(BaseHTTPRequestHandler):
    server_version = "itier-backupd"

    def log_message(self, *a) -> None:   # no registrar las rutas con datos
        pass

    def _responder(self, codigo: int, cuerpo: dict) -> None:
        datos = json.dumps(cuerpo).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def _autorizado(self) -> bool:
        enviado = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        return bool(TOKEN) and hmac.compare_digest(enviado.encode(), TOKEN.encode())

    def _atender(self, metodo: str) -> None:
        try:
            if self.path == "/salud":
                return self._responder(200, {"ok": True})
            if not self._autorizado():
                return self._responder(401, {"error": "no autorizado"})
            largo = int(self.headers.get("Content-Length") or 0)
            if largo > 4096:
                raise Error(413, "pedido demasiado grande")
            cuerpo = json.loads(self.rfile.read(largo) or b"{}") if largo else {}
            ruta = self.path.split("?")[0].rstrip("/")
            m = re.fullmatch(r"/clientes(?:/([^/]+))?(?:/(equipos|estado|mantenimiento)(?:/([^/]+))?)?", ruta)
            if not m:
                raise Error(404, "ruta desconocida")
            slug, sub, equipo = m.groups()
            if slug is None and metodo == "GET":
                return self._responder(200, {"clientes": {k: {"puerto": v["puerto"], "equipos": len(v["equipos"])} for k, v in leer_registro().items()}})
            if sub is None and metodo == "PUT":
                return self._responder(200, crear_cliente(slug))
            if sub == "equipos" and equipo is None and metodo == "POST":
                return self._responder(200, agregar_equipo(slug, str(cuerpo.get("equipo", "")), bool(cuerpo.get("renovar"))))
            if sub == "equipos" and equipo and metodo == "DELETE":
                return self._responder(200, quitar_equipo(slug, equipo))
            if sub == "estado" and metodo == "GET":
                return self._responder(200, estado(slug))
            if sub == "mantenimiento" and metodo == "POST":
                return self._responder(200, mantenimiento(slug))
            raise Error(405, "método no permitido")
        except Error as e:
            self._responder(e.codigo, {"error": e.mensaje})
        except (json.JSONDecodeError, ValueError):
            self._responder(400, {"error": "pedido inválido"})
        except Exception as e:  # noqa: BLE001
            log(f"error interno: {str(e)[:300]}")
            self._responder(500, {"error": "error interno"})

    def do_GET(self): self._atender("GET")
    def do_PUT(self): self._atender("PUT")
    def do_POST(self): self._atender("POST")
    def do_DELETE(self): self._atender("DELETE")


def _certificado_api() -> tuple[Path, Path]:
    cert, key = _ruta("tls", "api.cert"), _ruta("tls", "api.key")
    if not cert.exists():
        cert.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-subj", "/CN=itier-backupd",
                        "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
        os.chmod(key, 0o600)
    return cert, key


def servir() -> None:
    if not TOKEN or len(TOKEN) < 24:
        sys.exit("Definí BACKUPD_TOKEN (24 caracteres o más): openssl rand -hex 32")
    DATA.mkdir(parents=True, exist_ok=True)
    for slug in leer_registro():
        try:
            iniciar_servidor(slug)
        except Error as e:
            log(f"no arrancó {slug}: {e.mensaje}")
    threading.Thread(target=supervisor, daemon=True).start()
    srv = ThreadingHTTPServer((API_BIND, API_PUERTO), Manejador)
    if not INSEGURO:
        cert, key = _certificado_api()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        log("API con TLS. Huella SHA256 del certificado (la consola la fija): "
            + hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest())
    else:
        log("⚠ API SIN TLS (BACKUPD_INSECURE=1): solo para pruebas")
    log(f"backupd listo en {API_BIND}:{API_PUERTO}")
    srv.serve_forever()


def main() -> None:
    p = argparse.ArgumentParser(description="iTiers backupd")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("servir", help="levanta la API y los servidores de repositorio")
    x = sub.add_parser("exportar-claves", help="muestra las claves de un cliente (para guardarlas cifradas en la consola)")
    x.add_argument("slug")
    a = p.parse_args()
    if a.cmd == "servir":
        servir()
    elif a.cmd == "exportar-claves":
        print(json.dumps(secretos(a.slug), indent=2))


if __name__ == "__main__":
    main()
