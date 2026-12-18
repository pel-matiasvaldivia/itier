"""Backup con Kopia: activación por el operador y alta pública de equipos (la usa el instalador de Windows).

    POST /clientes/{slug}/backup/activar        operador (permiso «instaladores», CSRF)
    POST /clientes/{slug}/backup/rotar          operador: invalida la clave con la que los equipos piden su alta
    POST /backup/{clave}/enrolar                público: {"equipo": "pc-01"} → credenciales del equipo (no se cachea)
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import audit, security
from ..deps import flash, get_db, render, require_permiso
from ..services import ServiceError, backup as backup_svc, backup_politica as pol_svc, backup_s3 as s3_svc

router = APIRouter()
_NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def _cliente(conn: sqlite3.Connection, slug: str) -> dict | None:
    r = conn.execute("SELECT * FROM clients WHERE slug=?", (slug,)).fetchone()
    return dict(r) if r else None


@router.get("/clientes/{slug}/backup", response_class=HTMLResponse)
def pantalla(request: Request, slug: str, user: dict = Depends(require_permiso("backup")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    cfg = request.app.state.cfg
    r, error = {"filas": [], "mantenimiento": "", "total_bytes": 0, "problemas": 0}, ""
    if backup_svc.activo(cli):
        try:
            r = backup_svc.resumen(cfg, cli, conn)
        except Exception as e:  # noqa: BLE001  (el servidor de backup caído no tira la pantalla)
            error = getattr(e, "mensaje", None) or getattr(e, "detalle", None) or "No se pudo consultar el servidor de backup."
    conf = s3_svc.leer_config(conn, cfg, cli["id"])
    if conf:
        conf.pop("secret_key", None)
    return render(request, "backup.html", cli=cli, activo=backup_svc.activo(cli), r=r, error=error, modo=backup_svc.modo(cli), s3=conf or {},
                  bk_ok=cfg.backup_enabled, clave_equipo=None, clave_de=None,
                  alertas=backup_svc.alertas_abiertas(conn, cli["id"]), clave=None,
                  reinstalar=backup_svc.reinstalaciones_pendientes(conn, cli["id"]),
                  pol=pol_svc.leer(conn, cli["id"]), pol_equipos=pol_svc.listar_equipos(conn, cli["id"]), discos=s3_svc.discos_de(conn, cli["id"]),
                  pol_base=pol_svc.EXCLUSIONES_BASE, pol_sugeridas=pol_svc.SUGERIDAS, pol_ruta=pol_svc.RUTA_DEFECTO)


def _volver(slug: str):
    return RedirectResponse(f"/clientes/{slug}/backup", status_code=303)


@router.post("/clientes/{slug}/backup/mantenimiento")
def correr_mantenimiento(request: Request, slug: str, csrf: str = Form(""),
                         user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            backup_svc.mantenimiento(conn, request.app.state.cfg, user["user"], cli)
            flash(request, "Mantenimiento ejecutado: se vencieron las copias viejas según la retención.", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/clientes/{slug}/backup/equipos/{equipo}/revocar")
def revocar_equipo(request: Request, slug: str, equipo: str, csrf: str = Form(""),
                   user: dict = Depends(require_permiso("backup")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            backup_svc.revocar(conn, request.app.state.cfg, user["user"], cli, equipo)
            flash(request, f"Equipo «{equipo}» revocado: ya no puede copiar ni leer. Sus copias quedan hasta que venzan por retención.", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/clientes/{slug}/backup/equipos/{equipo}/iniciar")
def iniciar_copia(request: Request, slug: str, equipo: str, csrf: str = Form(""),
                  user: dict = Depends(require_permiso("backup")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            backup_svc.iniciar_copia(conn, request.app.state.cfg, user["user"], cli, equipo)
            flash(request, f"Orden enviada a «{equipo}». La primera copia puede tardar; el estado se actualiza solo cuando termine (recargá en unos minutos).", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/clientes/{slug}/backup/equipos/{equipo}/reinstalar")
def autorizar_reinstalar(request: Request, slug: str, equipo: str, csrf: str = Form(""),
                         user: dict = Depends(require_permiso("backup")), conn: sqlite3.Connection = Depends(get_db)):
    """Antes de reinstalar un equipo: le permite pedir credenciales nuevas (una vez, 24 h) desde el instalador."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            backup_svc.autorizar_reinstalacion(conn, user["user"], cli, equipo)
            flash(request, f"Reinstalación de «{equipo}» autorizada por {backup_svc.HORAS_REINSTALACION} h: al correr el instalador recibe credenciales nuevas y puede restaurar sus datos.", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/clientes/{slug}/backup/clave", response_class=HTMLResponse)
def ver_clave(request: Request, slug: str, csrf: str = Form(""),
              user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    """Custodia: muestra la clave del repositorio (hace falta para restaurar sin la consola). Queda en la auditoría."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
        return _volver(slug)
    if backup_svc.modo(cli) == "s3":
        flash(request, "En modo S3 cada equipo tiene su propia clave: usá «Ver clave» en la fila del equipo.", "info")
        return _volver(slug)
    try:
        clave = backup_svc.clave_repositorio(request.app.state.cfg, cli)
    except Exception:  # noqa: BLE001
        flash(request, "No se pudo leer la clave del repositorio (¿cambió ITIER_CONSOLE_SECRET?).", "error")
        return _volver(slug)
    audit.registrar(conn, user["user"], "backup.clave_repositorio.vista", {"cliente": cli["nombre"]})
    r = render(request, "backup.html", cli=cli, activo=True, r={"filas": [], "mantenimiento": "", "total_bytes": 0, "problemas": 0},
               error="", alertas=[], clave=clave, reinstalar=[], modo="servidor", s3={}, bk_ok=True, clave_equipo=None, clave_de=None)
    r.headers["Cache-Control"] = "no-store"
    return r


@router.post("/clientes/{slug}/backup/politica")
def guardar_politica(request: Request, slug: str, equipo: str = Form(""), rutas: str = Form(""), excluir: str = Form(""), csrf: str = Form(""),
                     user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    """Qué se copia y qué se excluye: para todo el cliente (equipo vacío) o solo para un equipo. Los equipos la toman en su próxima copia."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
        return _volver(slug)
    equipo = backup_svc.limpiar_equipo(equipo)
    try:
        pol_svc.guardar(conn, user["user"], cli, equipo, rutas, excluir)
        flash(request, ("Se guardó para " + (f"el equipo {equipo}" if equipo else "todos los equipos del cliente"))
              + ". Cada equipo lo aplica en su próxima copia (también los ya instalados, si tienen el instalador nuevo).", "ok")
    except ServiceError as e:
        flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/backup/{clave}/politica")
async def politica(request: Request, clave: str, conn: sqlite3.Connection = Depends(get_db)):
    """El equipo (modo S3) pide qué copiar y qué excluir antes de cada copia, con SU token."""
    ip = request.client.host if request.client else "?"
    from ..services import ayuda as ayuda_svc
    if not ayuda_svc.permitir("bkp-ip:" + ip, 60, 600):
        return JSONResponse({"error": "Demasiados pedidos."}, status_code=429, headers=_NO_CACHE)
    cli = backup_svc.cliente_por_clave(conn, clave)
    try:
        cuerpo = await request.json()
        if not cli or backup_svc.modo(cli) != "s3" or not isinstance(cuerpo, dict):
            raise ServiceError("Clave de backup inválida.")
        equipo = backup_svc.limpiar_equipo(str(cuerpo.get("equipo", "")))
        s3_svc.validar_token(conn, cli, equipo, str(cuerpo.get("token", "")))
        s3_svc.guardar_discos(conn, cli, equipo, cuerpo.get("discos"))
        r = pol_svc.efectiva(conn, cli["id"], equipo)
    except (ValueError, TypeError):
        return JSONResponse({"error": "pedido inválido"}, status_code=400, headers=_NO_CACHE)
    except ServiceError as e:
        return JSONResponse({"error": e.mensaje}, status_code=404, headers=_NO_CACHE)
    return JSONResponse(r, headers=_NO_CACHE)


@router.post("/clientes/{slug}/backup/s3")
def guardar_s3(request: Request, slug: str, proveedor: str = Form("generico"), cuenta: str = Form(""), endpoint: str = Form(""), bucket: str = Form(""), region: str = Form(""),
               access_key: str = Form(""), secret_key: str = Form(""), csrf: str = Form(""),
               user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    """Bucket S3 del cliente: se prueba (listar, escribir, leer, borrar) y recién entonces se guarda y se activa el modo S3."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            pasos = s3_svc.guardar_config(conn, request.app.state.cfg, user["user"], cli,
                                          {"proveedor": proveedor, "cuenta": cuenta, "endpoint": endpoint, "bucket": bucket, "region": region, "access_key": access_key, "secret_key": secret_key})
            backup_svc.clave_inscripcion(conn, cli)
            flash(request, "Bucket guardado. Prueba: " + ", ".join(pasos) + ". Descargá de nuevo el instalador de Windows para los equipos.", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return _volver(slug)


@router.post("/clientes/{slug}/backup/equipos/{equipo}/clave", response_class=HTMLResponse)
def ver_clave_equipo(request: Request, slug: str, equipo: str, csrf: str = Form(""),
                     user: dict = Depends(require_permiso("backup")), conn: sqlite3.Connection = Depends(get_db)):
    """Custodia (modo S3): clave del repositorio de UN equipo. Queda en la auditoría."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf) or backup_svc.modo(cli) != "s3":
        flash(request, "No se pudo mostrar la clave.", "error")
        return _volver(slug)
    nombre = backup_svc.limpiar_equipo(equipo)
    try:
        clave = s3_svc.clave_equipo(request.app.state.cfg, conn, cli, nombre)
    except Exception:  # noqa: BLE001
        flash(request, "No se pudo leer la clave de ese equipo.", "error")
        return _volver(slug)
    audit.registrar(conn, user["user"], "backup.clave_repositorio.vista", {"cliente": cli["nombre"], "equipo": nombre})
    cfg = request.app.state.cfg
    conf = s3_svc.leer_config(conn, cfg, cli["id"]) or {}
    conf.pop("secret_key", None)
    r = render(request, "backup.html", cli=cli, activo=True, r={"filas": [], "mantenimiento": "", "total_bytes": 0, "problemas": 0}, error="",
               alertas=[], clave=None, reinstalar=[], modo="s3", s3=conf, bk_ok=True, clave_equipo=clave, clave_de=nombre)
    r.headers["Cache-Control"] = "no-store"
    return r


@router.post("/backup/{clave}/credenciales")
async def credenciales(request: Request, clave: str, conn: sqlite3.Connection = Depends(get_db)):
    """El equipo (modo S3) pide credenciales frescas antes de cada copia, con SU token."""
    ip = request.client.host if request.client else "?"
    from ..services import ayuda as ayuda_svc
    if not ayuda_svc.permitir("bkc-ip:" + ip, 60, 600):
        return JSONResponse({"error": "Demasiados pedidos."}, status_code=429, headers=_NO_CACHE)
    cli = backup_svc.cliente_por_clave(conn, clave)
    try:
        cuerpo = await request.json()
        if not cli or backup_svc.modo(cli) != "s3" or not isinstance(cuerpo, dict):
            raise ServiceError("Clave de backup inválida.")
        r = s3_svc.renovar_credenciales(conn, request.app.state.cfg, cli, backup_svc.limpiar_equipo(str(cuerpo.get("equipo", ""))), str(cuerpo.get("token", "")))
    except (ValueError, TypeError):
        return JSONResponse({"error": "pedido inválido"}, status_code=400, headers=_NO_CACHE)
    except ServiceError as e:
        return JSONResponse({"error": e.mensaje}, status_code=404, headers=_NO_CACHE)
    return JSONResponse(r, headers=_NO_CACHE)


@router.post("/backup/{clave}/reporte")
async def reporte(request: Request, clave: str, conn: sqlite3.Connection = Depends(get_db)):
    """El equipo (modo S3) informa el resultado de su última copia, con SU token."""
    ip = request.client.host if request.client else "?"
    from ..services import ayuda as ayuda_svc
    if not ayuda_svc.permitir("bkr-ip:" + ip, 60, 600):
        return JSONResponse({"error": "Demasiados pedidos."}, status_code=429, headers=_NO_CACHE)
    cli = backup_svc.cliente_por_clave(conn, clave)
    try:
        cuerpo = await request.json()
        if not cli or backup_svc.modo(cli) != "s3" or not isinstance(cuerpo, dict):
            raise ServiceError("Clave de backup inválida.")
        s3_svc.reportar(conn, cli, backup_svc.limpiar_equipo(str(cuerpo.get("equipo", ""))), str(cuerpo.get("token", "")), cuerpo)
    except (ValueError, TypeError):
        return JSONResponse({"error": "pedido inválido"}, status_code=400, headers=_NO_CACHE)
    except ServiceError as e:
        return JSONResponse({"error": e.mensaje}, status_code=404, headers=_NO_CACHE)
    return JSONResponse({"ok": True}, headers=_NO_CACHE)


@router.post("/clientes/{slug}/backup/activar")
def activar(request: Request, slug: str, csrf: str = Form(""),
            user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    else:
        try:
            backup_svc.activar(conn, request.app.state.cfg, user["user"], cli)
            flash(request, "Backup activado. Descargá de nuevo el instalador de Windows para que los equipos lo configuren.", "ok")
        except ServiceError as e:
            flash(request, e.mensaje, "error")
    return RedirectResponse(f"/clientes/{slug}/instaladores", status_code=303)


@router.post("/clientes/{slug}/backup/rotar")
def rotar(request: Request, slug: str, csrf: str = Form(""),
          user: dict = Depends(require_permiso("backup.config")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
    elif backup_svc.activo(cli):
        backup_svc.rotar_clave(conn, user["user"], cli)
        flash(request, "Clave de alta de backup rotada: los instaladores viejos ya no dan de alta equipos nuevos.", "ok")
    return RedirectResponse(f"/clientes/{slug}/instaladores", status_code=303)


@router.post("/backup/{clave}/enrolar")
async def enrolar(request: Request, clave: str, conn: sqlite3.Connection = Depends(get_db)):
    ip = request.client.host if request.client else "?"
    try:
        cuerpo = await request.json()
        equipo = str(cuerpo.get("equipo", "")) if isinstance(cuerpo, dict) else ""
    except ValueError:
        return JSONResponse({"error": "pedido inválido"}, status_code=400, headers=_NO_CACHE)
    try:
        r = backup_svc.enrolar_equipo(conn, request.app.state.cfg, clave, equipo, ip)
    except ServiceError as e:
        codigo = 429 if "Demasiados" in e.mensaje else 409 if "ya tiene" in e.mensaje else 404 if "inválida" in e.mensaje else 400
        return JSONResponse({"error": e.mensaje}, status_code=codigo, headers=_NO_CACHE)
    if r.get("modo") == "s3":
        return JSONResponse(r, headers=_NO_CACHE)
    return JSONResponse({k: r[k] for k in ("url", "huella", "usuario", "host", "clave")}, headers=_NO_CACHE)
