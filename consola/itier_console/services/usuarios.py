"""ABM de usuarios de la plataforma (técnicos, PM y administradores).

Un alta crea la MISMA cuenta —mismo usuario y clave inicial— en la consola, GLPI, Zabbix y MeshCentral,
con el perfil equivalente al rol (services/rbac.py). La clave se genera acá, se muestra UNA vez al
administrador y no se guarda (solo su hash en la consola). Cada sistema es best-effort e independiente:
si uno falla, el alta de los otros queda y el estado por sistema se muestra en la lista.

⚠ La clave solo es la misma al principio: después cada sistema la maneja por su cuenta (la consola
y Mesh fuerzan el cambio en el primer login). «Reiniciar clave» vuelve a sincronizar las tres.
"""

from __future__ import annotations

import re
import secrets
import sqlite3

from .. import audit, security
from ..adapters import AdapterError, glpi as glpi_mod, mesh as mesh_mod, zabbix as zbx_mod
from . import ServiceError, bienvenida, correo, rbac

_RE_USUARIO = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
_MINUS, _MAYUS, _DIG, _SIM = "abcdefghjkmnpqrstuvwxyz", "ABCDEFGHJKLMNPQRSTUVWXYZ", "23456789", "-_!+"


def generar_clave(largo: int = 16) -> str:
    """Clave aleatoria que cumple políticas típicas (minúscula, mayúscula, dígito y símbolo)."""
    pool = _MINUS + _MAYUS + _DIG
    chars = [secrets.choice(_MINUS), secrets.choice(_MAYUS), secrets.choice(_DIG), secrets.choice(_SIM)]
    chars += [secrets.choice(pool) for _ in range(largo - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _validar(username: str, email: str, rol: str) -> None:
    if not _RE_USUARIO.match(username or ""):
        raise ServiceError("Usuario inválido: 3 a 32 caracteres en minúscula, números, punto, guion o guion bajo.")
    correo.validar_email(email or "")
    if not rbac.rol_valido(rol):
        raise ServiceError("Rol desconocido.")


def listar(conn: sqlite3.Connection) -> list[dict]:
    filas = conn.execute("SELECT * FROM users WHERE client_id IS NULL ORDER BY username").fetchall()
    return [dict(f, rol=rbac.rol_de_fila(bool(f["is_admin"]), None, f["rol"])) for f in filas]


def _fila(conn: sqlite3.Connection, uid: int) -> dict:
    f = conn.execute("SELECT * FROM users WHERE id=? AND client_id IS NULL", (uid,)).fetchone()
    if not f:
        raise ServiceError("Usuario no encontrado.")
    return dict(f, rol=rbac.rol_de_fila(bool(f["is_admin"]), None, f["rol"]))


def _admins_activos(conn: sqlite3.Connection, excepto: int | None = None) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM users WHERE client_id IS NULL AND disabled=0 AND (rol='admin' OR (rol IS NULL AND is_admin=1)) AND id<>?",
        (excepto or 0,)).fetchone()["c"]


def _estado(ok: str, ya: str = "") -> str:
    return f"ok{' (' + ya + ')' if ya else ''}"


def _mesh_aplica(rol: str) -> bool:
    """Tienen cuenta en Mesh el personal de iTiers y el técnico de cliente (solo sobre el grupo de su empresa)."""
    return not rbac.es_de_un_cliente(rol) or rol == "tecnico_cliente"


def _mesh_alta(conn, m, u: dict, clave: str, cfg, reset_next_login: bool = True) -> str:
    if u["rol"] == "tecnico_cliente":
        c = conn.execute("SELECT mesh_id FROM clients WHERE id=?", (u.get("scope_client_id"),)).fetchone()
        if not c or not c["mesh_id"]:
            raise AdapterError("mesh", "el cliente todavía no tiene grupo de equipos en Mesh: generá sus instaladores primero")
        return m.asegurar_usuario_cliente(u["username"], clave, u.get("email") or "", c["mesh_id"], reset_next_login)
    return m.asegurar_usuario(u["username"], clave, u.get("email") or "", u["rol"], cfg.mesh_support_group, reset_next_login)


def _aprovisionar_tecnico_cliente_glpi(conn, cfg, u: dict, clave: str) -> str:
    ent = conn.execute("SELECT glpi_entity_id FROM clients WHERE id=?", (u["scope_client_id"],)).fetchone()
    if not ent or not ent["glpi_entity_id"]:
        return "error: el cliente no tiene entidad en GLPI"
    try:
        with glpi_mod.cliente(cfg) as g:
            gid, que = g.asegurar_usuario(u["username"], clave, u["email"], u.get("nombre") or u["username"],
                                          "tecnico", entidad=str(ent["glpi_entity_id"]))
        conn.execute("UPDATE users SET glpi_user_id=?, sync_glpi=? WHERE id=?",
                     (gid, "ok (solo la entidad de su cliente)" if que == "creado" else "ok (ya existía: clave y perfil actualizados)", u["id"]))
        conn.commit()
        return "ok (solo la entidad de su cliente)" if que == "creado" else "ok (ya existía: clave y perfil actualizados)"
    except (AdapterError, KeyError, TypeError) as e:
        return f"error: {getattr(e, 'detalle', e)}"[:300]


def _aprovisionar_tecnico_cliente(conn, cfg, u: dict, clave: str) -> dict[str, str]:
    """Técnico de Equipo Técnico: cuenta en GLPI (perfil Technician, solo la entidad de su cliente, para poder asignarle
    tickets) y en MeshCentral (solo el grupo de equipos de su cliente, para el control remoto). Sin Zabbix."""
    estados = {"glpi": "no configurado", "zbx": "no aplica", "mesh": "no configurado"}
    if cfg.glpi_configurado:
        estados["glpi"] = _aprovisionar_tecnico_cliente_glpi(conn, cfg, u, clave)
    if cfg.mesh_enabled:
        try:
            with mesh_mod.cliente(cfg) as m:
                que = _mesh_alta(conn, m, u, clave, cfg)
            estados["mesh"] = "ok (solo el grupo de su cliente)" if que == "creado" else "existente: la clave de Mesh no se pudo sincronizar (cambiala en Mesh)"
        except AdapterError as e:
            estados["mesh"] = f"error: {e.detalle}"[:300]
    conn.execute("UPDATE users SET sync_glpi=?, sync_zbx=?, sync_mesh=? WHERE id=?", (*estados.values(), u["id"]))
    conn.commit()
    return estados


def _aprovisionar(conn, cfg, u: dict, clave: str) -> dict[str, str]:
    """Crea/actualiza la cuenta en GLPI, Zabbix y Mesh con `clave`. Devuelve el estado por sistema."""
    estados: dict[str, str] = {}
    if u["rol"] == "tecnico_cliente" and u.get("scope_client_id"):
        return _aprovisionar_tecnico_cliente(conn, cfg, u, clave)
    if rbac.es_de_un_cliente(u["rol"]):     # PM / administrador de cliente: solo la consola, sobre su empresa
        estados = {"glpi": "no aplica", "zbx": "no aplica", "mesh": "no aplica"}
        conn.execute("UPDATE users SET sync_glpi=?, sync_zbx=?, sync_mesh=? WHERE id=?", (*estados.values(), u["id"]))
        conn.commit()
        return estados
    nombre = u.get("nombre") or u["username"]
    if cfg.glpi_configurado:
        try:
            with glpi_mod.cliente(cfg) as g:
                gid, que = g.asegurar_usuario(u["username"], clave, u["email"], nombre, u["rol"])
            conn.execute("UPDATE users SET glpi_user_id=? WHERE id=?", (gid, u["id"]))
            estados["glpi"] = "ok" if que == "creado" else "ok (ya existía: clave y perfil actualizados)"
        except (AdapterError, KeyError, TypeError) as e:
            estados["glpi"] = f"error: {getattr(e, 'detalle', e)}"[:300]
    else:
        estados["glpi"] = "no configurado"
    if cfg.zbx_configurado:
        try:
            with zbx_mod.cliente(cfg) as z:
                zid, que = z.asegurar_usuario(u["username"], clave, nombre, u["rol"], cfg.zbx_soporte_grupo)
            conn.execute("UPDATE users SET zbx_user_id=? WHERE id=?", (zid, u["id"]))
            estados["zbx"] = "ok" if que == "creado" else "ok (ya existía: clave y rol actualizados)"
        except (AdapterError, KeyError, TypeError, IndexError) as e:
            estados["zbx"] = f"error: {getattr(e, 'detalle', e)}"[:300]
    else:
        estados["zbx"] = "no configurado"
    if cfg.mesh_enabled:
        try:
            with mesh_mod.cliente(cfg) as m:
                que = m.asegurar_usuario(u["username"], clave, u["email"], u["rol"], cfg.mesh_support_group)
            estados["mesh"] = "ok" if que == "creado" else "existente: la clave de Mesh no se pudo sincronizar (cambiala en Mesh)"
        except AdapterError as e:
            estados["mesh"] = f"error: {e.detalle}"[:300]
    else:
        estados["mesh"] = "no configurado"
    conn.execute("UPDATE users SET sync_glpi=?, sync_zbx=?, sync_mesh=? WHERE id=?",
                 (estados["glpi"], estados["zbx"], estados["mesh"], u["id"]))
    conn.commit()
    return estados


def _correo(cfg, u: dict, clave: str, motivo: str) -> str:
    """Manda las credenciales (y, en el alta, responsabilidades y manual del rol) al correo del usuario."""
    if not correo.configurado(cfg):
        return "no configurado"
    try:
        asunto, texto, html = bienvenida.armar(cfg, u["username"], u.get("nombre") or "", u["rol"], clave, motivo)
        correo.enviar(cfg, u["email"], asunto, texto, html)
    except ServiceError as e:
        return f"error: {e.mensaje}"[:300]
    return f"ok (enviado a {u['email']})"


def crear(conn: sqlite3.Connection, cfg, actor: str, username: str, email: str, nombre: str, rol: str,
          enviar: bool = False, cliente_id: int | None = None) -> tuple[int, str, dict]:
    """Alta en consola + GLPI + Zabbix + Mesh (+ correo de bienvenida si `enviar`).
    → (uid, clave en claro —mostrar UNA vez—, estados)."""
    username = (username or "").strip().lower()
    email = (email or "").strip().lower()
    nombre = (nombre or "").strip()[:80]
    _validar(username, email, rol)
    if security.obtener_usuario(conn, username):
        raise ServiceError("Ya existe un usuario con ese nombre en la consola.")
    if rbac.es_de_un_cliente(rol):
        if not cliente_id or not conn.execute("SELECT 1 FROM clients WHERE id=?", (cliente_id,)).fetchone():
            raise ServiceError("Elegí la empresa a la que pertenece este técnico de cliente.")
    else:
        cliente_id = None
    clave = generar_clave()
    uid = security.crear_usuario(conn, username, clave, rol=rol, must_change_pw=True, email=email, nombre=nombre,
                                 scope_client_id=cliente_id)
    u = _fila(conn, uid)
    estados = _aprovisionar(conn, cfg, u, clave)
    estados["correo"] = _correo(cfg, u, clave, "alta") if enviar else "no solicitado"
    audit.registrar(conn, actor, "usuario.creado", {"usuario": username, "rol": rol, "email": email, "sync": estados})
    return uid, clave, estados


def asegurar_cuenta_glpi(conn, cfg, actor: str, uid: int) -> str:
    """Crea (si falta) la cuenta de GLPI de un técnico de cliente, limitada a la entidad de su empresa. → su id en GLPI.
    La clave de GLPI es aleatoria: a la consola entra con la suya y, al cambiarla, se sincroniza (propagar_clave)."""
    u = _fila(conn, uid)
    if u["rol"] != "tecnico_cliente" or not u.get("scope_client_id"):
        raise ServiceError("Solo los técnicos de cliente tienen cuenta propia en GLPI.")
    if u.get("glpi_user_id"):
        return str(u["glpi_user_id"])
    if not cfg.glpi_configurado:
        raise ServiceError("GLPI no está configurado.")
    est = _aprovisionar_tecnico_cliente_glpi(conn, cfg, u, generar_clave())
    if not est.startswith("ok"):
        raise ServiceError(est)
    audit.registrar(conn, actor, "usuario.glpi_creado", {"usuario": u["username"], "estado": est})
    return str(conn.execute("SELECT glpi_user_id FROM users WHERE id=?", (uid,)).fetchone()["glpi_user_id"])


def reiniciar_clave(conn: sqlite3.Connection, cfg, actor: str, uid: int) -> tuple[str, dict]:
    """Clave nueva en los tres sistemas (en Mesh se recrea la cuenta: la API no permite fijar la clave de otro)
    y 2FA reiniciado: al entrar cambia la clave temporal y vuelve a configurar el segundo factor."""
    u = _fila(conn, uid)
    clave = generar_clave()
    # Se desvincula también el segundo factor: tras cambiar la clave temporal tiene que configurarlo de nuevo.
    conn.execute("UPDATE users SET password_hash=?, must_change_pw=1, failed_count=0, locked_until=NULL, "
                 "totp_secret=NULL, totp_confirmed=0 WHERE id=?", (security.hash_password(clave), uid))
    conn.commit()
    if cfg.mesh_enabled and _mesh_aplica(u["rol"]):
        try:
            with mesh_mod.cliente(cfg) as m:
                m.eliminar_usuario(u["username"])
        except AdapterError:
            pass   # si no existía, el alta lo crea
    estados = _aprovisionar(conn, cfg, u, clave)
    estados["correo"] = _correo(cfg, u, clave, "reinicio") if u.get("email") else "no configurado"
    audit.registrar(conn, actor, "usuario.clave_reiniciada", {"usuario": u["username"], "sync": estados})
    return clave, estados


def propagar_clave(conn: sqlite3.Connection, cfg, uid: int, nueva: str) -> dict[str, str]:
    """Cuando una persona cambia su propia clave en la consola, se la lleva a las cuentas que ya tiene en GLPI,
    Zabbix y MeshCentral (así sigue siendo la misma en los cuatro). Solo toca los sistemas donde la cuenta existe.
    En Mesh la API no permite fijar la clave de otro usuario: se recrea la cuenta (sin pedir otro cambio)."""
    try:
        u = _fila(conn, uid)
    except ServiceError:
        return {}                                   # usuario del portal u otro que no está en los demás sistemas
    estados: dict[str, str] = {}
    if cfg.glpi_configurado and u.get("glpi_user_id"):
        try:
            with glpi_mod.cliente(cfg) as g:
                g.fijar_password_usuario(u["glpi_user_id"], nueva)
            estados["glpi"] = "ok"
        except AdapterError as e:
            estados["glpi"] = f"error: {e.detalle}"[:300]
    if cfg.zbx_configurado and u.get("zbx_user_id"):
        try:
            with zbx_mod.cliente(cfg) as z:
                z.fijar_password_usuario(u["zbx_user_id"], nueva)
            estados["zbx"] = "ok"
        except AdapterError as e:
            estados["zbx"] = f"error: {e.detalle}"[:300]
    sync_mesh = (u.get("sync_mesh") or "")
    if cfg.mesh_enabled and sync_mesh and sync_mesh not in ("no configurado",) and not sync_mesh.startswith(("error", "no aplica")):
        try:
            with mesh_mod.cliente(cfg) as m:
                try:
                    m.eliminar_usuario(u["username"])
                except AdapterError:
                    pass                            # si ya no existía, el alta lo crea
                _mesh_alta(conn, m, u, nueva, cfg, reset_next_login=False)
            estados["mesh"] = "ok"
        except AdapterError as e:
            estados["mesh"] = f"error: {e.detalle}"[:300]
    for sistema, col in (("glpi", "sync_glpi"), ("zbx", "sync_zbx"), ("mesh", "sync_mesh")):
        if sistema in estados:
            conn.execute(f"UPDATE users SET {col}=? WHERE id=?", (estados[sistema] if estados[sistema] != "ok" else "ok", uid))
    conn.commit()
    audit.registrar(conn, u["username"], "usuario.clave_propagada", {"sync": estados})
    return estados


def cambiar_rol(conn: sqlite3.Connection, cfg, actor: str, uid: int, rol: str) -> dict[str, str]:
    u = _fila(conn, uid)
    if not rbac.rol_valido(rol):
        raise ServiceError("Rol desconocido.")
    if rbac.es_de_un_cliente(rol) != rbac.es_de_un_cliente(u["rol"]):
        raise ServiceError("No se puede pasar entre un usuario de iTiers y un técnico de cliente: eliminá el usuario y creá uno nuevo.")
    if u["rol"] == "admin" and rol != "admin" and _admins_activos(conn, excepto=uid) == 0:
        raise ServiceError("Tiene que quedar al menos un administrador activo.")
    conn.execute("UPDATE users SET rol=?, is_admin=? WHERE id=?", (rol, int(rol == "admin"), uid))
    resultado: dict[str, str] = {}
    if rbac.es_de_un_cliente(rol):
        # Equipo Técnico: solo el técnico de cliente tiene cuentas (GLPI y Mesh, limitadas a su empresa).
        if rol == "tecnico_cliente" and u["rol"] != "tecnico_cliente":
            est = _aprovisionar(conn, cfg, dict(u, rol=rol), generar_clave())   # clave solo para esas cuentas; a la consola entra con la suya
            resultado.update({k: est[k] for k in ("glpi", "mesh") if k in est})
        elif rol != "tecnico_cliente" and u["rol"] == "tecnico_cliente":
            if cfg.glpi_configurado and u.get("glpi_user_id"):
                try:
                    with glpi_mod.cliente(cfg) as g:
                        g.eliminar_usuario(u["glpi_user_id"])
                    conn.execute("UPDATE users SET glpi_user_id=NULL WHERE id=?", (uid,))
                    resultado["glpi"] = "no aplica"
                except AdapterError as e:
                    resultado["glpi"] = f"error: {e.detalle}"[:300]
            if cfg.mesh_enabled:
                try:
                    with mesh_mod.cliente(cfg) as m:
                        m.eliminar_usuario(u["username"])
                    resultado["mesh"] = "no aplica"
                except AdapterError as e:
                    resultado["mesh"] = f"error: {e.detalle}"[:300]
    elif cfg.glpi_configurado and u.get("glpi_user_id"):
        try:
            with glpi_mod.cliente(cfg) as g:
                g.cambiar_rol_usuario(u["glpi_user_id"], rol)
            resultado["glpi"] = "ok"
        except AdapterError as e:
            resultado["glpi"] = f"error: {e.detalle}"[:300]
    if cfg.zbx_configurado and u.get("zbx_user_id"):
        try:
            with zbx_mod.cliente(cfg) as z:
                z.cambiar_rol_usuario(u["zbx_user_id"], rol)
            resultado["zbx"] = "ok"
        except AdapterError as e:
            resultado["zbx"] = f"error: {e.detalle}"[:300]
    if cfg.mesh_enabled and not rbac.es_de_un_cliente(rol):
        try:
            with mesh_mod.cliente(cfg) as m:
                m.cambiar_rol_usuario(u["username"], rol)
            resultado["mesh"] = "ok"
        except AdapterError as e:
            resultado["mesh"] = f"error: {e.detalle}"[:300]
    for k, col in (("glpi", "sync_glpi"), ("zbx", "sync_zbx"), ("mesh", "sync_mesh")):
        if k in resultado:
            conn.execute(f"UPDATE users SET {col}=? WHERE id=?", (resultado[k], uid))
    conn.commit()
    audit.registrar(conn, actor, "usuario.rol_cambiado", {"usuario": u["username"], "de": u["rol"], "a": rol, "sync": resultado})
    return resultado


def activar(conn: sqlite3.Connection, cfg, actor: str, uid: int, activo: bool) -> dict[str, str]:
    """Baja/alta lógica en los cuatro sistemas (nada se borra: se conserva el historial)."""
    u = _fila(conn, uid)
    if not activo and u["rol"] == "admin" and _admins_activos(conn, excepto=uid) == 0:
        raise ServiceError("Tiene que quedar al menos un administrador activo.")
    conn.execute("UPDATE users SET disabled=? WHERE id=?", (0 if activo else 1, uid))
    resultado: dict[str, str] = {}
    if cfg.glpi_configurado and u.get("glpi_user_id"):
        try:
            with glpi_mod.cliente(cfg) as g:
                g.activar_usuario(u["glpi_user_id"], activo)
            resultado["glpi"] = "ok"
        except AdapterError as e:
            resultado["glpi"] = f"error: {e.detalle}"[:300]
    if cfg.zbx_configurado and u.get("zbx_user_id"):
        try:
            with zbx_mod.cliente(cfg) as z:
                z.activar_usuario(u["zbx_user_id"], activo, cfg.zbx_soporte_grupo)
            resultado["zbx"] = "ok"
        except AdapterError as e:
            resultado["zbx"] = f"error: {e.detalle}"[:300]
    if cfg.mesh_enabled and _mesh_aplica(u["rol"]):
        try:
            with mesh_mod.cliente(cfg) as m:
                m.bloquear_usuario(u["username"], not activo, u["rol"], "" if rbac.es_de_un_cliente(u["rol"]) else cfg.mesh_support_group)
            resultado["mesh"] = "ok"
        except AdapterError as e:
            resultado["mesh"] = f"error: {e.detalle}"[:300]
    conn.commit()
    audit.registrar(conn, actor, "usuario.activado" if activo else "usuario.dado_de_baja",
                    {"usuario": u["username"], "sync": resultado})
    return resultado


def eliminar(conn: sqlite3.Connection, cfg, actor: str, actor_uid: int, uid: int) -> dict[str, str]:
    u = _fila(conn, uid)
    if uid == actor_uid:
        raise ServiceError("No podés eliminar tu propio usuario.")
    if u["rol"] == "admin" and _admins_activos(conn, excepto=uid) == 0:
        raise ServiceError("Tiene que quedar al menos un administrador activo.")
    resultado: dict[str, str] = {}
    if cfg.glpi_configurado and u.get("glpi_user_id"):
        try:
            with glpi_mod.cliente(cfg) as g:
                g.eliminar_usuario(u["glpi_user_id"])
            resultado["glpi"] = "ok"
        except AdapterError as e:
            resultado["glpi"] = f"error: {e.detalle}"[:300]
    if cfg.zbx_configurado and u.get("zbx_user_id"):
        try:
            with zbx_mod.cliente(cfg) as z:
                z.eliminar_usuario(u["zbx_user_id"])
            resultado["zbx"] = "ok"
        except AdapterError as e:
            resultado["zbx"] = f"error: {e.detalle}"[:300]
    if cfg.mesh_enabled and _mesh_aplica(u["rol"]):
        try:
            with mesh_mod.cliente(cfg) as m:
                m.eliminar_usuario(u["username"])
            resultado["mesh"] = "ok"
        except AdapterError as e:
            resultado["mesh"] = f"error: {e.detalle}"[:300]
    security.eliminar_usuario(conn, uid)
    audit.registrar(conn, actor, "usuario.eliminado", {"usuario": u["username"], "sync": resultado})
    return resultado
