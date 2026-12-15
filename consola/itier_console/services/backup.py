"""Copias de seguridad con Kopia (ADR-0012): alta del cliente en el servidor de backup y enrolamiento de equipos.

Modelo de confianza:
- El **operador** activa el backup de un cliente (la consola crea su repositorio en `backupd` y guarda la clave del repositorio
  cifrada: es la custodia, sin ella no se restaura).
- Cada **equipo** pide su alta al instalar, con la `backup_key` del cliente (va en el instalador, se puede rotar). Recibe credenciales
  propias (`equipo@cliente`) que solo ven las copias de ese equipo. La clave pública SOLO crea equipos nuevos: renovar uno que ya
  existe lo hace el operador autenticado; así una clave filtrada no sirve para quedarse con las credenciales de otro equipo.
"""

from __future__ import annotations

import re
import secrets
import sqlite3

from .. import audit
from ..adapters import AdapterError
from ..adapters import backup as backup_adapter
from . import ServiceError, ayuda as ayuda_svc
from .ajustes import _fernet

_EQUIPO_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_POR_IP = (10, 600)
_POR_CLIENTE = (120, 3600)


def limpiar_equipo(v: str | None) -> str:
    """Nombre de equipo apto para Kopia (minúsculas, dígitos y guion)."""
    return re.sub(r"[^a-z0-9-]", "-", (v or "").strip().lower()).strip("-")[:63]


def activo(cli: dict) -> bool:
    return cli.get("backup_estado") == "activo" and bool(cli.get("backup_key"))


def clave_inscripcion(conn: sqlite3.Connection, cli: dict) -> str:
    if cli.get("backup_key"):
        return cli["backup_key"]
    return rotar_clave(conn, "sistema", cli, auditar=False)


def rotar_clave(conn: sqlite3.Connection, actor: str, cli: dict, auditar: bool = True) -> str:
    clave = secrets.token_urlsafe(24)
    conn.execute("UPDATE clients SET backup_key=? WHERE id=?", (clave, cli["id"]))
    conn.commit()
    cli["backup_key"] = clave
    if auditar:
        audit.registrar(conn, actor, "backup.clave_inscripcion.rotada", {"cliente": cli["nombre"]})
    return clave


def cliente_por_clave(conn: sqlite3.Connection, clave: str) -> dict | None:
    if not clave or len(clave) > 64:
        return None
    r = conn.execute("SELECT * FROM clients WHERE backup_key=? AND estado='activo' AND backup_estado='activo'", (clave,)).fetchone()
    return dict(r) if r else None


def activar(conn: sqlite3.Connection, cfg, actor: str, cli: dict) -> None:
    """Crea el repositorio del cliente en el servidor de backup (idempotente) y guarda su clave cifrada."""
    if not cfg.backup_enabled:
        raise ServiceError("El servidor de backup no está configurado (ITIER_BACKUP_URL / ITIER_BACKUP_TOKEN / ITIER_BACKUP_FP).")
    try:
        with backup_adapter.cliente(cfg) as b:
            r = b.crear_cliente(cli["slug"])
    except AdapterError as e:
        raise ServiceError(f"No se pudo activar el backup: {e.detalle}") from e
    # La clave del repositorio solo la entrega backupd al crearlo: se guarda cifrada (custodia). Si ya existía y no la tenemos, se avisa.
    if r.get("clave_repo"):
        conn.execute("UPDATE clients SET backup_clave=?, backup_puerto=? WHERE id=?",
                     (_fernet(cfg).encrypt(r["clave_repo"].encode()).decode(), str(r.get("puerto", "")), cli["id"]))
    elif not cli.get("backup_clave"):
        raise ServiceError("El repositorio ya existía en el servidor de backup pero la consola no tiene su clave: recuperala con "
                           "`exportar-claves` en el servidor.")
    conn.execute("UPDATE clients SET backup_estado='activo' WHERE id=?", (cli["id"],))
    conn.commit()
    cli["backup_estado"] = "activo"
    clave_inscripcion(conn, cli)
    audit.registrar(conn, actor, "backup.activado", {"cliente": cli["nombre"]})


def clave_repositorio(cfg, cli: dict) -> str:
    """Clave del repositorio descifrada (custodia). Quien llame debe auditar la lectura."""
    if not cli.get("backup_clave"):
        raise ServiceError("Este cliente no tiene clave de repositorio guardada.")
    return _fernet(cfg).decrypt(cli["backup_clave"].encode()).decode()


def enrolar_equipo(conn: sqlite3.Connection, cfg, clave: str, equipo: str, ip: str) -> dict:
    """Alta pública de un equipo. Devuelve las credenciales del equipo. Levanta ServiceError(mensaje) con el motivo."""
    if not ayuda_svc.permitir("bk-ip:" + ip, *_POR_IP):
        raise ServiceError("Demasiados pedidos, probá en unos minutos.")
    cli = cliente_por_clave(conn, clave)
    if not cli:
        raise ServiceError("Clave de backup inválida.")
    if not ayuda_svc.permitir("bk-cli:" + cli["slug"], *_POR_CLIENTE):
        raise ServiceError("Demasiados pedidos para este cliente.")
    nombre = limpiar_equipo(equipo)
    if not _EQUIPO_RE.fullmatch(nombre):
        raise ServiceError("Nombre de equipo inválido.")
    try:
        with backup_adapter.cliente(cfg) as b:
            if b.cantidad_equipos(cli["slug"]) >= cfg.backup_max_equipos:
                raise ServiceError("Se alcanzó el máximo de equipos con backup para este cliente.")
            r = b.agregar_equipo(cli["slug"], nombre)
    except AdapterError as e:
        if "409" in e.detalle[:5]:
            raise ServiceError("Ese equipo ya tiene backup configurado. Pedile a soporte que renueve sus credenciales.") from e
        raise ServiceError("El servidor de backup no está disponible.") from e
    audit.registrar(conn, f"equipo:{nombre}", "backup.equipo.enrolado", {"cliente": cli["nombre"], "equipo": nombre, "ip": ip})
    return r
