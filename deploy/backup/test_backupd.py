#!/usr/bin/env python3
"""Prueba de integración de backupd con Kopia REAL (etapa B1). Levanta backupd en una carpeta temporal (API sin TLS, solo para la
prueba), da de alta un cliente y equipos, conecta clientes de Kopia con los datos que devuelve la API y verifica permisos,
estado, revocación, mantenimiento, persistencia y manejo de secretos.

    KOPIA=/ruta/a/kopia python3 deploy/backup/test_backupd.py
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
KOPIA = os.environ.get("KOPIA", "kopia")
TMP = Path(tempfile.mkdtemp(prefix="itier-backupd-test."))
TOKEN = "t" * 40
API = "http://127.0.0.1:18443"
ENV = {**os.environ, "BACKUPD_DATA": str(TMP / "data"), "KOPIA": KOPIA, "BACKUPD_TOKEN": TOKEN, "BACKUPD_INSECURE": "1",
       "BACKUPD_PORT": "18443", "BACKUPD_BIND": "127.0.0.1", "BACKUP_PORT_BASE": "51700", "BACKUP_PUBLIC_HOST": "127.0.0.1",
       "BACKUP_MAINTENANCE_HOUR": "99", "KOPIA_CHECK_FOR_UPDATES": "false"}
fails = []
proc = None


def check(nombre, cond, extra=""):
    print(("  ok " if cond else " FALLA ") + nombre + ("" if cond else f"  <<< {extra}"))
    if not cond:
        fails.append(nombre)


def api(metodo, ruta, cuerpo=None, token=TOKEN):
    req = urllib.request.Request(API + ruta, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo is not None else None)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def arrancar():
    global proc
    proc = subprocess.Popen([sys.executable, str(AQUI / "backupd.py"), "servir"], env=ENV, stdout=open(TMP / "backupd.log", "ab"),
                            stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(60):
        try:
            if api("GET", "/salud", token=None)[0] == 200:
                return
        except Exception:
            time.sleep(0.5)
    raise SystemExit("backupd no arrancó:\n" + (TMP / "backupd.log").read_text()[-1000:])


def parar():
    if proc and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
    subprocess.run(["pkill", "-f", f"{TMP}"], capture_output=True)


def kcli(cfg, *args, clave=None):
    env = {**ENV, "KOPIA_CONFIG_PATH": str(TMP / f"{cfg}.config"), "KOPIA_CACHE_DIRECTORY": str(TMP / f"cache-{cfg}"),
           "KOPIA_LOG_DIR": str(TMP / f"logs-{cfg}")}
    if clave:
        env["KOPIA_PASSWORD"] = clave
    return subprocess.run([KOPIA, *args], env=env, capture_output=True, text=True, timeout=300)


def conectar(cfg, d, clave=None):
    return kcli(cfg, "repository", "connect", "server", f"--url={d['url']}", f"--server-cert-fingerprint={d['huella']}",
                f"--override-username={d['usuario']}", f"--override-hostname={d['host']}", f"--password={clave or d['clave']}")


try:
    arrancar()
    print("== API: acceso")
    check("/salud responde sin token", api("GET", "/salud", token=None)[0] == 200)
    check("sin token: 401", api("GET", "/clientes", token=None)[0] == 401)
    check("token equivocado: 401", api("GET", "/clientes", token="x" * 40)[0] == 401)

    print("== Alta de cliente")
    check("slug inválido: 400", api("PUT", "/clientes/A_B")[0] == 400)
    cod, c = api("PUT", "/clientes/clientea")
    check("crea el cliente y devuelve la clave del repositorio UNA vez", cod == 200 and c.get("creado") is True and len(c.get("clave_repo", "")) >= 30 and c.get("huella"), c)
    cod, c2 = api("PUT", "/clientes/clientea")
    check("repetir el alta es idempotente y NO vuelve a mostrar la clave", cod == 200 and c2.get("creado") is False and "clave_repo" not in c2 and c2["huella"] == c["huella"], c2)
    cod, lista = api("GET", "/clientes")
    check("lista el cliente con su puerto", lista["clientes"]["clientea"]["puerto"] == 51700, lista)

    print("== Alta de equipos y conexión real con Kopia")
    check("nombre de equipo inválido: 400", api("POST", "/clientes/clientea/equipos", {"equipo": "PC 1"})[0] == 400)
    cod, pc1 = api("POST", "/clientes/clientea/equipos", {"equipo": "pc1"})
    check("crea el usuario del equipo con URL, huella y clave", cod == 200 and pc1["url"].endswith(":51700") and pc1["usuario"] == "pc1" and len(pc1["clave"]) >= 20, pc1)
    check("repetir el equipo: 409", api("POST", "/clientes/clientea/equipos", {"equipo": "pc1"})[0] == 409)
    check("el equipo se conecta con los datos de la API", conectar("pc1", pc1).returncode == 0)
    datos = TMP / "datos-pc1"; datos.mkdir()
    (datos / "a.txt").write_text("hola")
    (datos / "b.bin").write_bytes(os.urandom(500000))
    r = kcli("pc1", "snapshot", "create", str(datos))
    check("el equipo hace su copia", r.returncode == 0, r.stderr[-200:])

    print("== Exclusiones globales (como las ve un perfil de Windows)")
    perfil = TMP / "Users" / "bob"
    for d in ("Documents", "AppData/Local/Temp", "AppData/Local/Google/Chrome/User Data/Default/Cache", "OneDrive - Empresa", "AppData/Roaming/App"):
        (perfil / d).mkdir(parents=True)
        (perfil / d / "x.txt").write_text("x")
    (perfil / "NTUSER.DAT").write_text("x"); (perfil / "Documents" / "uno.tmp").write_text("x"); (perfil / "Documents" / "bueno.docx").write_text("x")
    r = kcli("pc1", "snapshot", "create", str(TMP / "Users"))
    sid_u = json.loads(kcli("pc1", "snapshot", "list", "--json").stdout)
    sid_u = [s for s in sid_u if s["source"]["path"].endswith("Users")][-1]["id"]
    rest = TMP / "rest-users"
    kcli("pc1", "snapshot", "restore", sid_u, str(rest))
    hay = lambda rel: (rest / rel).exists()
    check("se respaldan los documentos y la configuración de la aplicación",
          hay("bob/Documents/bueno.docx") and hay("bob/AppData/Roaming/App/x.txt"))
    check("se excluyen temporales, caché del navegador, OneDrive, NTUSER.DAT y *.tmp",
          not hay("bob/AppData/Local/Temp") and not hay("bob/AppData/Local/Google/Chrome/User Data/Default/Cache") and not hay("bob/OneDrive - Empresa")
          and not hay("bob/NTUSER.DAT") and not hay("bob/Documents/uno.tmp"), [str(p.relative_to(rest)) for p in rest.rglob("*")])

    print("== Equipo comprometido: permisos")
    sid = json.loads(kcli("pc1", "snapshot", "list", "--json").stdout)[-1]["id"]
    r = kcli("pc1", "snapshot", "delete", sid, "--delete")
    check("no puede borrar copias", "access denied" in (r.stdout + r.stderr).lower(), r.stdout + r.stderr)
    r = kcli("pc1", "policy", "set", str(datos), "--keep-latest=1")
    check("no puede bajar su retención", "access denied" in (r.stdout + r.stderr).lower(), r.stdout + r.stderr)
    r = kcli("pc1", "maintenance", "run", "--full")
    check("no puede correr el mantenimiento", "direct repository" in (r.stdout + r.stderr).lower())
    cfg = (TMP / "pc1.config").read_text()
    check("la configuración del equipo no tiene credenciales del almacenamiento ni la clave del repositorio",
          c["clave_repo"] not in cfg and "/repos/" not in cfg and "s3" not in cfg.lower())

    print("== Estado para la consola")
    cod, pc2 = api("POST", "/clientes/clientea/equipos", {"equipo": "pc2"})
    cod, st = api("GET", "/clientes/clientea/estado")
    e1 = st["equipos"].get("pc1", {})
    check("estado: pc1 con sus carpetas, tamaño, sin fallos y copia reciente",
          cod == 200 and len(e1.get("carpetas", [])) == 2 and max(c["bytes"] for c in e1["carpetas"]) > 500000
          and all(c["fallidos"] == 0 for c in e1["carpetas"]) and e1["horas_desde_ultimo"] is not None and e1["horas_desde_ultimo"] < 1, st)
    check("estado: pc2 figura SIN copias (para alertar)", st["sin_copias"] == ["pc2"], st)
    check("estado: trae la fecha de alta de cada equipo", set(st["altas"]) >= {"pc1", "pc2"} and st["altas"]["pc2"][:2] == "20", st)

    print("== Mantenimiento")
    cod, m = api("POST", "/clientes/clientea/mantenimiento")
    check("mantenimiento a pedido", cod == 200 and m.get("ok") is True, m)
    check("queda registrada la fecha del mantenimiento", api("GET", "/clientes/clientea/estado")[1]["mantenimiento"])

    print("== Renovar clave y revocar")
    cod, nuevo = api("POST", "/clientes/clientea/equipos", {"equipo": "pc1", "renovar": True})
    check("renovar genera otra clave", cod == 200 and nuevo["clave"] != pc1["clave"], nuevo)
    check("la clave vieja deja de servir", conectar("pc1-viejo", pc1).returncode != 0)
    check("la clave nueva sirve", conectar("pc1-nuevo", nuevo).returncode == 0)
    cod, _ = api("DELETE", "/clientes/clientea/equipos/pc1")
    check("revoca al equipo", cod == 200)
    r = kcli("pc1-nuevo", "snapshot", "create", str(datos))
    check("tras revocar, el equipo ya no puede respaldar", r.returncode != 0, r.stdout[-200:])

    print("== Persistencia y secretos")
    parar(); arrancar()
    cod, lista = api("GET", "/clientes")
    check("tras reiniciar backupd el cliente sigue y su servidor vuelve a arrancar", "clientea" in lista.get("clientes", {}) and api("PUT", "/clientes/clientea")[1].get("creado") is False, lista)
    cod, pc3 = api("POST", "/clientes/clientea/equipos", {"equipo": "pc3"})
    check("después del reinicio un equipo nuevo puede conectarse", cod == 200 and conectar("pc3", pc3).returncode == 0)
    arch = TMP / "data" / "secretos" / "clientea.json"
    check("los secretos están en un archivo con permiso 0600 (y la carpeta 0700)", oct(arch.stat().st_mode & 0o777) == "0o600" and oct(arch.parent.stat().st_mode & 0o777) == "0o700")
    sal = subprocess.run([sys.executable, str(AQUI / "backupd.py"), "exportar-claves", "clientea"], env=ENV, capture_output=True, text=True)
    check("exportar-claves entrega la clave para guardarla en la consola", c["clave_repo"] in sal.stdout)
    logs = (TMP / "backupd.log").read_text()
    check("el registro de backupd no contiene claves", c["clave_repo"] not in logs and pc1["clave"] not in logs and TOKEN not in logs)
finally:
    parar()
    shutil.rmtree(TMP, ignore_errors=True)

print("\nRESULTADO:", "TODO OK" if not fails else f"{len(fails)} FALLAS: {fails}")
sys.exit(1 if fails else 0)
