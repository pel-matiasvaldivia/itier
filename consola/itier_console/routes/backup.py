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
from ..services import ServiceError, backup as backup_svc

router = APIRouter()
_NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def _cliente(conn: sqlite3.Connection, slug: str) -> dict | None:
    r = conn.execute("SELECT * FROM clients WHERE slug=?", (slug,)).fetchone()
    return dict(r) if r else None


@router.get("/clientes/{slug}/backup", response_class=HTMLResponse)
def pantalla(request: Request, slug: str, user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    cfg = request.app.state.cfg
    r, error = {"filas": [], "mantenimiento": "", "total_bytes": 0, "problemas": 0}, ""
    if backup_svc.activo(cli):
        try:
            r = backup_svc.resumen(cfg, cli)
        except Exception as e:  # noqa: BLE001  (el servidor de backup caído no tira la pantalla)
            error = getattr(e, "mensaje", None) or getattr(e, "detalle", None) or "No se pudo consultar el servidor de backup."
    return render(request, "backup.html", cli=cli, activo=backup_svc.activo(cli), r=r, error=error,
                  alertas=backup_svc.alertas_abiertas(conn, cli["id"]), clave=None,
                  reinstalar=backup_svc.reinstalaciones_pendientes(conn, cli["id"]))


def _volver(slug: str):
    return RedirectResponse(f"/clientes/{slug}/backup", status_code=303)


@router.post("/clientes/{slug}/backup/mantenimiento")
def correr_mantenimiento(request: Request, slug: str, csrf: str = Form(""),
                         user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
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
                   user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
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


@router.post("/clientes/{slug}/backup/equipos/{equipo}/reinstalar")
def autorizar_reinstalar(request: Request, slug: str, equipo: str, csrf: str = Form(""),
                         user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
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
              user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
    """Custodia: muestra la clave del repositorio (hace falta para restaurar sin la consola). Queda en la auditoría."""
    cli = _cliente(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    if not security.verificar_csrf(request.session, csrf):
        flash(request, "Sesión expirada, reintentá.", "error")
        return _volver(slug)
    try:
        clave = backup_svc.clave_repositorio(request.app.state.cfg, cli)
    except Exception:  # noqa: BLE001
        flash(request, "No se pudo leer la clave del repositorio (¿cambió ITIER_CONSOLE_SECRET?).", "error")
        return _volver(slug)
    audit.registrar(conn, user["user"], "backup.clave_repositorio.vista", {"cliente": cli["nombre"]})
    r = render(request, "backup.html", cli=cli, activo=True, r={"filas": [], "mantenimiento": "", "total_bytes": 0, "problemas": 0},
               error="", alertas=[], clave=clave, reinstalar=[])
    r.headers["Cache-Control"] = "no-store"
    return r


@router.post("/clientes/{slug}/backup/activar")
def activar(request: Request, slug: str, csrf: str = Form(""),
            user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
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
          user: dict = Depends(require_permiso("instaladores")), conn: sqlite3.Connection = Depends(get_db)):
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
    return JSONResponse({k: r[k] for k in ("url", "huella", "usuario", "host", "clave")}, headers=_NO_CACHE)
