"""Copias de seguridad con Kopia (ADR-0012): alta del cliente en el servidor de backup y enrolamiento de equipos.

Modelo de confianza:
- El **operador** activa el backup de un cliente (la consola crea su repositorio en `backupd` y guarda la clave del repositorio
  cifrada: es la custodia, sin ella no se restaura).
- Cada **equipo** pide su alta al instalar, con la `backup_key` del cliente (va en el instalador, se puede rotar). Recibe credenciales
  propias (`equipo@cliente`) que solo ven las copias de ese equipo. La clave pública SOLO crea equipos nuevos: renovar uno que ya
  existe lo hace el operador autenticado; así una clave filtrada no sirve para quedarse con las credenciales de otro equipo.
"""

from __future__ import annotations

import logging
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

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


def modo(cli: dict) -> str:
    return cli.get("backup_modo") or "servidor"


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
    if modo(cli) == "s3":
        from . import backup_s3
        try:
            r = backup_s3.enrolar(conn, cfg, cli, nombre, reinstalacion=_reinstalacion_vigente(conn, cli["id"], nombre))
        except ServiceError as e:
            raise
        if _reinstalacion_vigente(conn, cli["id"], nombre):
            conn.execute("DELETE FROM backup_reinstalar WHERE client_id=? AND equipo=?", (cli["id"], nombre))
            conn.commit()
        audit.registrar(conn, f"equipo:{nombre}", "backup.equipo.enrolado", {"cliente": cli["nombre"], "equipo": nombre, "ip": ip, "modo": "s3"})
        return r
    try:
        with backup_adapter.cliente(cfg) as b:
            if b.cantidad_equipos(cli["slug"]) >= cfg.backup_max_equipos:
                raise ServiceError("Se alcanzó el máximo de equipos con backup para este cliente.")
            try:
                r = b.agregar_equipo(cli["slug"], nombre)
            except AdapterError as e:
                if "409" not in e.detalle[:5]:
                    raise
                # Ya existía: solo se renueva si el operador autorizó la reinstalación de ESTE equipo (una vez, con vencimiento).
                if not _reinstalacion_vigente(conn, cli["id"], nombre):
                    raise ServiceError("Ese equipo ya tiene backup configurado. Pedile a soporte que autorice la reinstalación.") from e
                r = b.agregar_equipo(cli["slug"], nombre, renovar=True)
                conn.execute("DELETE FROM backup_reinstalar WHERE client_id=? AND equipo=?", (cli["id"], nombre))
                conn.commit()
                audit.registrar(conn, f"equipo:{nombre}", "backup.equipo.reenrolado", {"cliente": cli["nombre"], "equipo": nombre, "ip": ip})
                return r
    except AdapterError as e:
        raise ServiceError("El servidor de backup no está disponible.") from e
    audit.registrar(conn, f"equipo:{nombre}", "backup.equipo.enrolado", {"cliente": cli["nombre"], "equipo": nombre, "ip": ip})
    return r


# ── Estado, alertas y custodia (B3) ──────────────────────────────────────────────────────────────

log = logging.getLogger("itier.backup")
HORAS_ATRASO = 48          # sin copia nueva desde hace más que esto → alerta
HORAS_GRACIA_ALTA = 48     # un equipo recién dado de alta tiene este plazo para su primera copia


def _horas_desde(ts: str) -> float | None:
    try:
        d = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return (datetime.now(timezone.utc) - d).total_seconds() / 3600


def resumen(cfg, cli: dict, conn: sqlite3.Connection | None = None) -> dict:
    """Estado por equipo, listo para mostrar: ok / atrasado / fallos / sin_copias / nuevo. Ordenado con lo urgente primero."""
    if modo(cli) == "s3":
        from . import backup_s3
        filas = backup_s3.filas(conn, cli, HORAS_ATRASO, HORAS_GRACIA_ALTA)
        orden = {"sin_copias": 0, "atrasado": 1, "fallos": 2, "nuevo": 3, "ok": 4}
        filas.sort(key=lambda f: (orden[f["estado"]], f["equipo"]))
        return {"filas": filas, "mantenimiento": "cada equipo, con su propia copia", "total_bytes": sum(f["bytes"] for f in filas),
                "problemas": sum(1 for f in filas if f["estado"] in ("sin_copias", "atrasado"))}
    with backup_adapter.cliente(cfg) as b:
        st = b.estado(cli["slug"])
    altas = st.get("altas") or {}
    filas: list[dict] = []
    for nombre, e in (st.get("equipos") or {}).items():
        h = e.get("horas_desde_ultimo")
        fallidos = sum(int(c.get("fallidos") or 0) for c in e.get("carpetas", []))
        estado = "atrasado" if h is None or h > HORAS_ATRASO else "fallos" if fallidos else "ok"
        filas.append({"equipo": nombre, "estado": estado, "horas": h, "ultimo": e.get("ultimo_inicio", ""), "fallidos": fallidos,
                      "bytes": sum(int(c.get("bytes") or 0) for c in e.get("carpetas", [])), "carpetas": len(e.get("carpetas", []))})
    for nombre in st.get("sin_copias") or []:
        h = _horas_desde(altas.get(nombre, ""))
        filas.append({"equipo": nombre, "estado": "sin_copias" if h is not None and h > HORAS_GRACIA_ALTA else "nuevo", "horas": None,
                      "ultimo": "", "fallidos": 0, "bytes": 0, "carpetas": 0, "alta_horas": h})
    orden = {"sin_copias": 0, "atrasado": 1, "fallos": 2, "nuevo": 3, "ok": 4}
    filas.sort(key=lambda f: (orden[f["estado"]], f["equipo"]))
    return {"filas": filas, "mantenimiento": st.get("mantenimiento") or "",
            "total_bytes": sum(f["bytes"] for f in filas), "problemas": sum(1 for f in filas if f["estado"] in ("sin_copias", "atrasado"))}


def _motivo(f: dict) -> str:
    if f["estado"] == "sin_copias":
        return "nunca hizo una copia desde que se dio de alta"
    return f"sin copia nueva hace {int(f['horas']) if f['horas'] is not None else '?'} h"


def sincronizar(conn: sqlite3.Connection, cfg) -> int:
    """Abre una alerta (ticket + push) por equipo sin copia reciente y la cierra cuando vuelve a copiar. → cambios."""
    from . import push as push_svc, tickets as tickets_svc
    cambios = 0
    for cli in [dict(r) for r in conn.execute("SELECT * FROM clients WHERE estado='activo' AND backup_estado='activo'")]:
        try:
            filas = resumen(cfg, cli, conn)["filas"]
        except (AdapterError, ServiceError) as e:
            log.info("Vigía de backup: no se pudo leer %s: %s", cli["slug"], e)
            continue
        malos = {f["equipo"]: f for f in filas if f["estado"] in ("sin_copias", "atrasado")}
        abiertas = {r["equipo"]: dict(r) for r in conn.execute("SELECT * FROM backup_alertas WHERE client_id=? AND fin IS NULL", (cli["id"],))}
        ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for nombre, f in malos.items():
            if nombre in abiertas:
                continue
            motivo = _motivo(f)
            ticket = None
            if cfg.glpi_configurado and cli.get("glpi_entity_id"):
                try:
                    ticket = tickets_svc.crear(cfg, f"[Backup] {nombre} sin copia reciente",
                                               f"Alerta automática de iTiers.\n\nCliente: {cli['nombre']}\nEquipo: {nombre}\nMotivo: {motivo}\n\n"
                                               "Revisar que el equipo esté encendido y con internet, y el registro C:\\ProgramData\\iTier\\backup.log.",
                                               int(cli["glpi_entity_id"]), priority=3)
                except Exception as e:  # noqa: BLE001
                    log.info("Vigía de backup: no se pudo abrir el ticket: %s", e)
            conn.execute("INSERT INTO backup_alertas(client_id, equipo, motivo, inicio, ticket_id) VALUES (?,?,?,?,?)",
                         (cli["id"], nombre, motivo, ahora, ticket))
            try:
                push_svc.avisar(conn, cfg, f"💾 Backup · {cli['nombre']}", f"{nombre}: {motivo}", f"/clientes/{cli['slug']}/backup",
                                cliente_id=cli["id"], urgente=False, tag=f"backup-{cli['id']}-{nombre}")
            except Exception:  # noqa: BLE001
                pass
            cambios += 1
        for nombre, a in abiertas.items():
            if nombre not in malos:
                conn.execute("UPDATE backup_alertas SET fin=? WHERE id=?", (ahora, a["id"]))
                if a.get("ticket_id"):
                    try:
                        tickets_svc.seguimiento(cfg, int(a["ticket_id"]), f"{nombre} volvió a hacer copias (aviso automático de la consola).")
                    except Exception:  # noqa: BLE001
                        pass
                cambios += 1
        conn.commit()
    return cambios


def iniciar_vigia(cfg, cada_s: int = 3600) -> threading.Event | None:
    if cfg.demo or not cfg.backup_enabled:
        return None
    from .. import db as db_mod
    parar = threading.Event()

    def _loop() -> None:
        while not parar.wait(cada_s):
            try:
                conn = db_mod.connect(cfg.db_path)
                try:
                    sincronizar(conn, cfg)
                finally:
                    conn.close()
            except Exception as e:  # noqa: BLE001
                log.warning("Vigía de backup: %s", e)

    threading.Thread(target=_loop, name="itier-backup", daemon=True).start()
    return parar


def revocar(conn: sqlite3.Connection, cfg, actor: str, cli: dict, equipo: str) -> None:
    equipo = limpiar_equipo(equipo)
    if not _EQUIPO_RE.fullmatch(equipo):
        raise ServiceError("Nombre de equipo inválido.")
    if modo(cli) == "s3":
        from . import backup_s3
        backup_s3.quitar(conn, cli, equipo)     # deja de poder informar; con credencial compartida NO se le corta el acceso al bucket
    else:
        try:
            with backup_adapter.cliente(cfg) as b:
                b.quitar_equipo(cli["slug"], equipo)
        except AdapterError as e:
            raise ServiceError(f"No se pudo revocar: {e.detalle}") from e
    conn.execute("UPDATE backup_alertas SET fin=? WHERE client_id=? AND equipo=? AND fin IS NULL",
                 (datetime.now(timezone.utc).isoformat(timespec="seconds"), cli["id"], equipo))
    conn.commit()
    audit.registrar(conn, actor, "backup.equipo.revocado", {"cliente": cli["nombre"], "equipo": equipo})


def mantenimiento(conn: sqlite3.Connection, cfg, actor: str, cli: dict) -> None:
    if modo(cli) == "s3":
        raise ServiceError("En modo S3 cada equipo hace su propio mantenimiento: no hay nada que correr desde acá.")
    try:
        with backup_adapter.cliente(cfg) as b:
            b.mantenimiento(cli["slug"])
    except AdapterError as e:
        raise ServiceError(f"No se pudo correr el mantenimiento: {e.detalle}") from e
    audit.registrar(conn, actor, "backup.mantenimiento", {"cliente": cli["nombre"]})


def alertas_abiertas(conn: sqlite3.Connection, client_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM backup_alertas WHERE client_id=? AND fin IS NULL ORDER BY inicio", (client_id,))]


# ── Reinstalación de un equipo (B4) ──────────────────────────────────────────────────────────────

HORAS_REINSTALACION = 24


def _reinstalacion_vigente(conn: sqlite3.Connection, client_id: int, equipo: str) -> bool:
    r = conn.execute("SELECT vence FROM backup_reinstalar WHERE client_id=? AND equipo=?", (client_id, equipo)).fetchone()
    return bool(r and r["vence"] > datetime.now(timezone.utc).isoformat(timespec="seconds"))


def autorizar_reinstalacion(conn: sqlite3.Connection, actor: str, cli: dict, equipo: str) -> str:
    """El operador deja que ESTE equipo vuelva a darse de alta (credenciales nuevas, las viejas dejan de servir) durante 24 h, una vez."""
    equipo = limpiar_equipo(equipo)
    if not _EQUIPO_RE.fullmatch(equipo):
        raise ServiceError("Nombre de equipo inválido.")
    vence = (datetime.now(timezone.utc) + timedelta(hours=HORAS_REINSTALACION)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO backup_reinstalar(client_id, equipo, vence, por) VALUES (?,?,?,?) "
                 "ON CONFLICT(client_id, equipo) DO UPDATE SET vence=excluded.vence, por=excluded.por", (cli["id"], equipo, vence, actor))
    conn.commit()
    audit.registrar(conn, actor, "backup.reinstalacion.autorizada", {"cliente": cli["nombre"], "equipo": equipo, "vence": vence})
    return vence


def reinstalaciones_pendientes(conn: sqlite3.Connection, client_id: int) -> list[dict]:
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return [dict(r) for r in conn.execute("SELECT equipo, vence FROM backup_reinstalar WHERE client_id=? AND vence>? ORDER BY equipo", (client_id, ahora))]


def iniciar_copia(conn: sqlite3.Connection, cfg, actor: str, cli: dict, equipo: str) -> None:
    """Pide al equipo, por el agente de Mesh, que arranque ya la tarea «iTier-Backup» (sin esperar la hora programada)."""
    from ..adapters import AdapterError, mesh as mesh_mod
    equipo = limpiar_equipo(equipo)
    if not _EQUIPO_RE.fullmatch(equipo):
        raise ServiceError("Nombre de equipo inválido.")
    if not (cfg.mesh_enabled and cli.get("mesh_id")):
        raise ServiceError("Este cliente no tiene Mesh configurado: corré la tarea «iTier-Backup» en el equipo.")
    try:
        with mesh_mod.cliente(cfg) as m:
            m.ejecutar_powershell(cli["mesh_id"], equipo, "Start-ScheduledTask -TaskName iTier-Backup")
    except AdapterError as e:
        raise ServiceError(f"No se pudo iniciar la copia: {e}") from e
    audit.registrar(conn, actor, "backup.iniciar", {"cliente": cli["nombre"], "equipo": equipo})
