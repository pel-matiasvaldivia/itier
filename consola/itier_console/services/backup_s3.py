"""Backup en modo S3 (ADR-0012, B5): cada equipo escribe DIRECTO en el bucket del cliente, con su propio repositorio Kopia y su propia clave de cifrado.

Diferencias con el modo «servidor» (backupd), que hay que tener presentes:
- No hay VPS ni Cloudflare en el camino de los datos (sin el corte de ~2 min del túnel, sin cuello de botella de ancho de banda).
- El equipo recibe credenciales del almacenamiento. Con proveedor «genérico» son las MISMAS para todo el cliente: un equipo comprometido
  podría borrar las copias de los demás. Lo que lo cubre es el versionado / bloqueo de objetos del bucket, y, cuando haya un proveedor
  con API de claves (R2, B2, AWS), credenciales por equipo limitadas a su prefijo (ver `credenciales_equipo`).
- La clave del repositorio es POR EQUIPO (un repositorio por equipo, sin deduplicación entre equipos). La consola guarda cada clave cifrada
  (custodia): si se pierde, las copias de ese equipo no se pueden abrir.
- El estado lo informa el propio equipo con un token propio (la consola no abre los repositorios).
"""

from __future__ import annotations

import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timezone

from .. import audit
from ..adapters import AdapterError
from ..adapters import s3 as s3_adapter
from . import ServiceError
from .ajustes import _fernet

_RE_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:\d{1,5})?$")
_RE_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_RE_REGION = re.compile(r"^[A-Za-z0-9-]{0,30}$")
_RE_AK = re.compile(r"^[A-Za-z0-9/+=_.-]{3,128}$")
_RE_SK = re.compile(r"^[\x21-\x7e]{8,200}$")
PROVEEDORES = {"generico": "Cualquier S3 (credencial compartida por el cliente)"}


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _host_privado(host: str) -> bool:
    import ipaddress
    import socket
    nombre = host.rsplit(":", 1)[0] if re.search(r":\d+$", host) else host
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(nombre, None)}
    except OSError:
        return False        # no resuelve: la prueba de conexión lo va a informar
    for ip in ips:
        d = ipaddress.ip_address(ip)
        if d.is_private or d.is_loopback or d.is_link_local or d.is_reserved or d.is_multicast:
            return True
    return False


def leer_config(conn: sqlite3.Connection, cfg, client_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM backup_s3 WHERE client_id=?", (client_id,)).fetchone()
    if not r:
        return None
    return {"proveedor": r["proveedor"], "endpoint": r["endpoint"], "bucket": r["bucket"], "region": r["region"] or "",
            "access_key": r["access_key"], "secret_key": _fernet(cfg).decrypt(r["secret_enc"].encode()).decode()}


def guardar_config(conn: sqlite3.Connection, cfg, actor: str, cli: dict, datos: dict) -> list[str]:
    """Valida, PRUEBA el bucket (listar, escribir, leer y borrar) y recién entonces guarda y activa el modo S3. → pasos de la prueba."""
    endpoint = (datos.get("endpoint") or "").strip().removeprefix("https://").rstrip("/")
    bucket, region = (datos.get("bucket") or "").strip(), (datos.get("region") or "").strip()
    ak, sk = (datos.get("access_key") or "").strip(), (datos.get("secret_key") or "").strip()
    previo = leer_config(conn, cfg, cli["id"])
    if not sk and previo and previo["access_key"] == ak:
        sk = previo["secret_key"]                       # al editar sin tocar la clave secreta se conserva
    if not _RE_HOST.fullmatch(endpoint):
        raise ServiceError("Endpoint inválido: poné solo el nombre del servidor, por ejemplo s3.us-west-002.backblazeb2.com")
    if not _RE_BUCKET.fullmatch(bucket):
        raise ServiceError("Nombre de bucket inválido (minúsculas, números, puntos y guiones; 3 a 63 caracteres).")
    if not _RE_REGION.fullmatch(region):
        raise ServiceError("Región inválida.")
    if not _RE_AK.fullmatch(ak) or not _RE_SK.fullmatch(sk):
        raise ServiceError("Credenciales con caracteres no admitidos o demasiado cortas.")
    inseguro = bool(getattr(cfg, "backup_s3_inseguro", False))
    if not inseguro and _host_privado(endpoint):
        raise ServiceError("El endpoint apunta a una red privada: no se permite desde la consola.")
    conf = {"endpoint": endpoint, "bucket": bucket, "region": region, "access_key": ak, "secret_key": sk}
    try:
        pasos = s3_adapter.probar(conf, f"{cli['slug']}/", tls=not inseguro)
    except AdapterError as e:
        raise ServiceError(f"El bucket no pasó la prueba: {e.detalle}") from e
    conn.execute("INSERT INTO backup_s3(client_id, proveedor, endpoint, bucket, region, access_key, secret_enc, actualizado) VALUES (?,?,?,?,?,?,?,?) "
                 "ON CONFLICT(client_id) DO UPDATE SET endpoint=excluded.endpoint, bucket=excluded.bucket, region=excluded.region, "
                 "access_key=excluded.access_key, secret_enc=excluded.secret_enc, actualizado=excluded.actualizado",
                 (cli["id"], "generico", endpoint, bucket, region, ak, _fernet(cfg).encrypt(sk.encode()).decode(), _ahora()))
    conn.execute("UPDATE clients SET backup_modo='s3', backup_estado='activo' WHERE id=?", (cli["id"],))
    conn.commit()
    cli["backup_modo"], cli["backup_estado"] = "s3", "activo"
    audit.registrar(conn, actor, "backup.s3.configurado", {"cliente": cli["nombre"], "bucket": bucket, "endpoint": endpoint})
    return pasos


def credenciales_equipo(conf: dict, cli: dict, equipo: str) -> dict:
    """Credenciales S3 que recibe ESTE equipo. Genérico: las del cliente (compartidas). Punto de extensión: R2, B2 y AWS pueden crear
    una clave por equipo limitada al prefijo `<cliente>/<equipo>/` (y revocarla). Todavía no implementado: falta decidir el proveedor."""
    return {"access_key": conf["access_key"], "secret_key": conf["secret_key"]}


def enrolar(conn: sqlite3.Connection, cfg, cli: dict, equipo: str, reinstalacion: bool) -> dict:
    """Alta (o reinstalación autorizada) de un equipo. En la reinstalación se devuelve la MISMA clave de repositorio: es el mismo repositorio."""
    conf = leer_config(conn, cfg, cli["id"])
    if not conf:
        raise ServiceError("El cliente no tiene bucket configurado.")
    fila = conn.execute("SELECT * FROM backup_s3_equipos WHERE client_id=? AND equipo=?", (cli["id"], equipo)).fetchone()
    if fila and not reinstalacion:
        raise ServiceError("Ese equipo ya tiene backup configurado. Pedile a soporte que autorice la reinstalación.")
    if fila:
        clave = _fernet(cfg).decrypt(fila["clave_enc"].encode()).decode()
        token = secrets.token_urlsafe(24)                # el token viejo deja de servir
        conn.execute("UPDATE backup_s3_equipos SET token_reporte=? WHERE client_id=? AND equipo=?", (token, cli["id"], equipo))
    else:
        total = conn.execute("SELECT COUNT(*) FROM backup_s3_equipos WHERE client_id=?", (cli["id"],)).fetchone()[0]
        if total >= cfg.backup_max_equipos:
            raise ServiceError("Se alcanzó el máximo de equipos con backup para este cliente.")
        clave, token = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        conn.execute("INSERT INTO backup_s3_equipos(client_id, equipo, clave_enc, token_reporte, creado) VALUES (?,?,?,?,?)",
                     (cli["id"], equipo, _fernet(cfg).encrypt(clave.encode()).decode(), token, _ahora()))
    conn.commit()
    cred = credenciales_equipo(conf, cli, equipo)
    return {"modo": "s3", "endpoint": conf["endpoint"], "bucket": conf["bucket"], "region": conf["region"], "prefijo": f"{cli['slug']}/{equipo}/",
            "access_key": cred["access_key"], "secret_key": cred["secret_key"], "clave": clave, "token": token, "usuario": equipo, "host": cli["slug"]}


def clave_equipo(cfg, conn: sqlite3.Connection, cli: dict, equipo: str) -> str:
    r = conn.execute("SELECT clave_enc FROM backup_s3_equipos WHERE client_id=? AND equipo=?", (cli["id"], equipo)).fetchone()
    if not r:
        raise ServiceError("Equipo sin clave guardada.")
    return _fernet(cfg).decrypt(r["clave_enc"].encode()).decode()


def reportar(conn: sqlite3.Connection, cli: dict, equipo: str, token: str, datos: dict) -> None:
    """El equipo informa el resultado de su última copia. Solo con el token de ESE equipo."""
    r = conn.execute("SELECT token_reporte FROM backup_s3_equipos WHERE client_id=? AND equipo=?", (cli["id"], equipo)).fetchone()
    if not r or not hmac.compare_digest(r["token_reporte"], token or ""):
        raise ServiceError("Token inválido.")
    ini = str(datos.get("inicio") or "")[:19]
    ini = ini if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", ini) else _ahora()[:19]
    num = lambda k: max(0, min(int(datos.get(k) or 0), 10**15))  # noqa: E731
    conn.execute("UPDATE backup_s3_equipos SET ultimo_reporte=?, ultimo_inicio=?, ultimo_ok=?, ultimo_bytes=?, ultimo_fallos=? WHERE client_id=? AND equipo=?",
                 (_ahora(), ini, 1 if datos.get("ok") else 0, num("bytes"), num("fallidos"), cli["id"], equipo))
    conn.commit()


def filas(conn: sqlite3.Connection, cli: dict, horas_atraso: int, horas_gracia: int) -> list[dict]:
    """Mismas filas que el modo servidor: equipo, estado, horas, último, fallidos, bytes."""
    ahora = datetime.now(timezone.utc)

    def horas(ts: str | None) -> float | None:
        try:
            return round((ahora - datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)).total_seconds() / 3600, 1)
        except (ValueError, TypeError):
            return None

    out = []
    for r in conn.execute("SELECT * FROM backup_s3_equipos WHERE client_id=? ORDER BY equipo", (cli["id"],)):
        if r["ultimo_ok"] is None:
            h = horas(r["creado"])
            estado = "sin_copias" if h is not None and h > horas_gracia else "nuevo"
            out.append({"equipo": r["equipo"], "estado": estado, "horas": None, "ultimo": "", "fallidos": 0, "bytes": 0, "carpetas": 0, "alta_horas": h})
            continue
        h = horas(r["ultimo_inicio"])
        estado = "atrasado" if h is None or h > horas_atraso else "fallos" if (not r["ultimo_ok"] or (r["ultimo_fallos"] or 0) > 0) else "ok"
        out.append({"equipo": r["equipo"], "estado": estado, "horas": h, "ultimo": r["ultimo_inicio"] or "", "fallidos": r["ultimo_fallos"] or 0,
                    "bytes": r["ultimo_bytes"] or 0, "carpetas": 1})
    return out


def quitar(conn: sqlite3.Connection, cli: dict, equipo: str) -> None:
    conn.execute("DELETE FROM backup_s3_equipos WHERE client_id=? AND equipo=?", (cli["id"], equipo))
    conn.commit()
