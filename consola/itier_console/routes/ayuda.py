"""«Solicitar ayuda» público (sin usuario): el ícono de la bandeja de Windows abre este formulario.

    GET  /ayuda/{clave}   formulario (la clave es la del cliente, la lleva el instalador; se puede rotar)
    POST /ayuda/{clave}   abre el ticket en la entidad de ese cliente y avisa a soporte

Defensas: la entidad sale de la clave (nunca del formulario), CSRF de sesión, campo trampa anti-bots y
límite de pedidos por IP y por cliente. Si la clave se filtra, se rota desde Instaladores.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from .. import audit, security
from ..adapters import AdapterError
from ..deps import get_db, render
from ..services import ServiceError, ayuda as ayuda_svc, canales as canales_svc, correo, tickets as tickets_svc

router = APIRouter()

_NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
_POR_IP = (6, 600)        # pedidos / segundos
_POR_CLIENTE = (60, 3600)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _pagina(request: Request, cli: dict | None, clave: str, status: int = 200, **ctx):
    r = render(request, "ayuda_publica.html", user={}, status_code=status, cli=cli, clave=clave, **ctx)
    r.headers.update(_NO_CACHE)
    return r


@router.get("/ayuda/{clave}", response_class=HTMLResponse)
def formulario(request: Request, clave: str, equipo: str = "", usuario: str = "", conn: sqlite3.Connection = Depends(get_db)):
    cli = ayuda_svc.cliente_por_clave(conn, clave)
    if not cli:
        return _pagina(request, None, clave, status=404)
    return _pagina(request, cli, clave, equipo=ayuda_svc.limpiar_equipo(equipo), usuario_win=ayuda_svc.limpiar_usuario(usuario),
                   valores={}, error="", ticket=None)


@router.post("/ayuda/{clave}", response_class=HTMLResponse)
def enviar(request: Request, clave: str, nombre: str = Form(""), email: str = Form(""), titulo: str = Form(""),
           contenido: str = Form(""), prioridad: int = Form(3), equipo: str = Form(""), usuario_win: str = Form(""),
           web: str = Form(""), csrf: str = Form(""), conn: sqlite3.Connection = Depends(get_db)):
    cli = ayuda_svc.cliente_por_clave(conn, clave)
    if not cli:
        return _pagina(request, None, clave, status=404)
    equipo, usuario_win = ayuda_svc.limpiar_equipo(equipo), ayuda_svc.limpiar_usuario(usuario_win)
    valores = {"nombre": nombre, "email": email, "titulo": titulo, "contenido": contenido, "prioridad": prioridad}

    def volver(error: str, status: int = 200):
        return _pagina(request, cli, clave, status=status, equipo=equipo, usuario_win=usuario_win, valores=valores, error=error, ticket=None)

    if web:  # campo trampa: una persona no lo ve ni lo completa
        return volver("No se pudo enviar el pedido.", 400)
    if not security.verificar_csrf(request.session, csrf):
        return volver("La página venció. Volvé a abrirla desde el ícono de ayuda e intentá de nuevo.", 400)
    if not ayuda_svc.permitir(f"ip:{_ip(request)}", *_POR_IP) or not ayuda_svc.permitir(f"cli:{cli['id']}", *_POR_CLIENTE):
        return volver("Se enviaron muchos pedidos seguidos. Esperá unos minutos o escribí a soporte@itiers.io.", 429)
    nombre, titulo, contenido = nombre.strip()[:80], titulo.strip()[:140], contenido.strip()[:4000]
    if not nombre or not titulo:
        return volver("Completá tu nombre y qué necesitás.")
    try:
        email = correo.validar_email(email) if email.strip() else ""
    except ServiceError:
        return volver("El correo no es válido. Dejalo vacío si no querés recibir respuesta por correo.")
    try:
        entity = int(cli["glpi_entity_id"])
    except (TypeError, ValueError):
        return volver("Esta empresa todavía no tiene la mesa de ayuda lista. Escribí a soporte@itiers.io.", 503)
    prioridad = min(max(int(prioridad), 2), 4)   # «muy alta» solo desde el portal: evita avisos urgentes falsos
    try:
        tid = tickets_svc.crear(request.app.state.cfg, titulo, ayuda_svc.armar_contenido(
            contenido, equipo, usuario_win, "icono de ayuda del equipo", nombre=nombre, email=email), entity, prioridad)
    except AdapterError as e:
        audit.registrar(conn, f"ayuda:{cli['slug']}", "ayuda.ticket.error", {"detalle": str(e.detalle)[:160]})
        return volver("No pudimos registrar el pedido ahora. Escribí a soporte@itiers.io.", 502)
    # Con correo, las respuestas de soporte le llegan; sin correo, soporte lo contacta por el equipo.
    conn.execute("INSERT OR REPLACE INTO ticket_origen(ticket_id, client_id, canal, remitente, created_at) VALUES (?,?,?,?,?)",
                 (tid, cli["id"], "ayuda", email or None, canales_svc.ahora()))
    conn.commit()
    from ..services import push as push_svc
    push_svc.avisar(conn, request.app.state.cfg, f"🆘 Pedido de ayuda · {cli['nombre']}",
                    f"#{tid} {titulo} ({nombre}{' · ' + equipo if equipo else ''})", f"/tickets/{tid}",
                    cliente_id=cli["id"], urgente=False, tag=f"ticket-{tid}")
    audit.registrar(conn, f"ayuda:{cli['slug']}", "ayuda.ticket.creado",
                    {"cliente": cli["nombre"], "ticket_id": tid, "equipo": equipo or None, "ip": _ip(request)})
    return _pagina(request, cli, clave, equipo=equipo, usuario_win=usuario_win, valores={}, error="", ticket=tid, tiene_email=bool(email))
