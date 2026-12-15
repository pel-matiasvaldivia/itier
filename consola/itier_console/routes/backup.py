"""Backup con Kopia: activación por el operador y alta pública de equipos (la usa el instalador de Windows).

    POST /clientes/{slug}/backup/activar        operador (permiso «instaladores», CSRF)
    POST /clientes/{slug}/backup/rotar          operador: invalida la clave con la que los equipos piden su alta
    POST /backup/{clave}/enrolar                público: {"equipo": "pc-01"} → credenciales del equipo (no se cachea)
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .. import security
from ..deps import flash, get_db, require_permiso
from ..services import ServiceError, backup as backup_svc

router = APIRouter()
_NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def _cliente(conn: sqlite3.Connection, slug: str) -> dict | None:
    r = conn.execute("SELECT * FROM clients WHERE slug=?", (slug,)).fetchone()
    return dict(r) if r else None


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
