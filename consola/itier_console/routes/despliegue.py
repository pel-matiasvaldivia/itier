"""Despliegue desatendido de Windows con Ventoy (por cliente).

  GET  /clientes/{slug}/despliegue    formulario
  POST /clientes/{slug}/despliegue    genera y descarga el paquete (ZIP con ventoy/ y LEEME)

La clave del administrador local se usa para armar el archivo y NO se guarda ni se audita.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import audit, security
from ..deps import flash, get_db, render, require_permiso
from ..services import ServiceError, despliegue as despliegue_svc, enrolamiento, onboarding

router = APIRouter()

_NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _base_publica(request: Request) -> str:
    cfg = request.app.state.cfg
    return cfg.console_public_url or str(request.base_url).rstrip("/")


@router.get("/clientes/{slug}/despliegue", response_class=HTMLResponse)
def formulario(request: Request, slug: str, user: dict = Depends(require_permiso("instaladores.cliente")),
               conn: sqlite3.Connection = Depends(get_db)):
    cli = onboarding.obtener_cliente_por_slug(conn, slug)
    if not cli:
        flash(request, "Cliente no encontrado.", "error")
        return RedirectResponse("/clientes", status_code=303)
    return render(request, "despliegue.html", cli=cli, o=despliegue_svc.Opciones(), idiomas=despliegue_svc.IDIOMAS_UI, modos=despliegue_svc.MODOS,
                  min_clave=despliegue_svc.MIN_CLAVE, error="", dias=14, equipos=100,
                  itiers_ok=enrolamiento.glpi_publica_ok(request.app.state.cfg))


@router.get("/clientes/{slug}/despliegue/reinstalar-por-red.ps1")
def script_reinstalar(request: Request, slug: str, user: dict = Depends(require_permiso("instaladores.cliente")),
                      conn: sqlite3.Connection = Depends(get_db)):
    """Script que deja un equipo en uso arrancando por la red (PXE) una sola vez, para reinstalarlo sin pendrive."""
    cli = onboarding.obtener_cliente_por_slug(conn, slug)
    if not cli:
        return RedirectResponse("/clientes", status_code=303)
    ruta = Path(__file__).resolve().parent.parent / "deploy_templates" / "reinstalar-por-red.ps1"
    audit.registrar(conn, user["user"], "despliegue.script_reinstalar.descargado", {"cliente": cli["nombre"]})
    cuerpo = ruta.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
    return Response(cuerpo, media_type="application/octet-stream",
                    headers={**_NO_CACHE, "Content-Disposition": 'attachment; filename="reinstalar-por-red.ps1"'})


@router.post("/clientes/{slug}/despliegue")
def generar(request: Request, slug: str, iso: str = Form(""), imagen: str = Form(""), idioma_ui: str = Form("es-ES"),
            usuario: str = Form(""), clave: str = Form(""), prefijo: str = Form(""), clave_windows: str = Form(""),
            saltar_requisitos: str = Form(""), instalar_itiers: str = Form(""), confirma_borrado: str = Form(""),
            dias: int = Form(14), equipos: int = Form(100), modo: str = Form("usb"), csrf: str = Form(""),
            user: dict = Depends(require_permiso("instaladores.cliente")), conn: sqlite3.Connection = Depends(get_db)):
    cli = onboarding.obtener_cliente_por_slug(conn, slug)
    if not cli:
        flash(request, "Cliente no encontrado.", "error")
        return RedirectResponse("/clientes", status_code=303)
    cfg = request.app.state.cfg
    o = despliegue_svc.Opciones(iso=iso, imagen=imagen, idioma_ui=idioma_ui, usuario=usuario, clave=clave, prefijo=prefijo,
                                clave_windows=clave_windows, saltar_requisitos=bool(saltar_requisitos),
                                instalar_itiers=bool(instalar_itiers), confirma_borrado=bool(confirma_borrado), modo=modo)
    dias, equipos = min(max(int(dias), 1), 60), min(max(int(equipos), 1), 1000)

    def volver(error: str):
        o.clave = ""   # la clave nunca vuelve a la pantalla
        return render(request, "despliegue.html", cli=cli, o=o, idiomas=despliegue_svc.IDIOMAS_UI, modos=despliegue_svc.MODOS, min_clave=despliegue_svc.MIN_CLAVE,
                      error=error, dias=dias, equipos=equipos, itiers_ok=enrolamiento.glpi_publica_ok(cfg), status_code=400)

    if not security.verificar_csrf(request.session, csrf):
        return volver("La sesión venció. Reintentá.")
    try:
        despliegue_svc.validar(o)
        url, vence = "", ""
        if o.instalar_itiers:
            token = enrolamiento.crear_enlace(conn, cfg, user["user"], cli, tipo="equipos", ttl_h=dias * 24, max_usos=equipos)
            url = f"{_base_publica(request)}/descargar/{token}/instalador.ps1"
            vence = (datetime.now() + timedelta(days=dias)).strftime("%d/%m/%Y")
        contenido = despliegue_svc.paquete_zip(o, cli, url, vence)
    except ServiceError as e:
        return volver(e.mensaje)
    # La clave NO se registra: solo qué se generó.
    audit.registrar(conn, user["user"], "despliegue.paquete.generado", {
        "cliente": cli["nombre"], "iso": o.iso, "imagen": o.imagen, "usuario_local": o.usuario, "prefijo": o.prefijo or None,
        "modo": o.modo, "itiers": o.instalar_itiers, "saltar_requisitos": o.saltar_requisitos, "clave_windows": bool(o.clave_windows),
        "enlace_dias": dias if o.instalar_itiers else None, "enlace_usos": equipos if o.instalar_itiers else None})
    return Response(contenido, media_type="application/zip",
                    headers={**_NO_CACHE, "Content-Disposition": f'attachment; filename="itier-{cli["slug"]}-{"pxe" if o.modo == "red" else "ventoy"}.zip"'})
