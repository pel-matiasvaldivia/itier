"""«Solicitar ayuda» desde el equipo del cliente (ícono de la bandeja de Windows).

Dos caminos hacia el mismo formulario de ticket:
  A. Portal (con usuario):  /portal/tickets/nuevo?equipo=PC-01&usuario=jperez
  B. Público (sin usuario): /ayuda/{clave}?equipo=PC-01&usuario=jperez — la clave es por cliente, la
     lleva el instalador y se puede rotar. Solo permite ABRIR un ticket en la entidad de ese cliente.

Lo que manda el equipo (nombre y usuario de Windows) es una PISTA: se limpia y se anota en el ticket,
pero la entidad sale siempre de la sesión (A) o de la clave (B), nunca del enlace.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque

from .. import audit

_RE_EQUIPO = re.compile(r"[^A-Za-z0-9_.\-]")
_RE_USUARIO = re.compile(r"[^\w.\\@\- ]")


def limpiar_equipo(v: str | None) -> str:
    return _RE_EQUIPO.sub("", v or "")[:64].upper()


def limpiar_usuario(v: str | None) -> str:
    return _RE_USUARIO.sub("", v or "").strip()[:64]


def armar_contenido(texto: str, equipo: str = "", usuario: str = "", origen: str = "portal",
                    nombre: str = "", email: str = "") -> str:
    """Descripción del ticket: lo que escribió la persona + los datos del pedido (equipo, usuario, origen)."""
    datos: list[str] = []
    if nombre:
        datos.append(f"Solicitante: {nombre}" + (f" <{email}>" if email else ""))
    if equipo:
        datos.append(f"Equipo: {equipo}")
    if usuario:
        datos.append(f"Usuario de Windows: {usuario}")
    datos.append(f"Origen: {origen}")
    cuerpo = (texto or "").strip()
    return (cuerpo + "\n\n" if cuerpo else "") + "— Datos del pedido —\n" + "\n".join(datos)


# ── Clave pública del cliente (camino B) ─────────────────────────────────────

def clave_ayuda(conn: sqlite3.Connection, cli: dict) -> str:
    """Clave por cliente que lleva el instalador. No da acceso a datos: solo permite abrir tickets."""
    if cli.get("help_key"):
        return cli["help_key"]
    clave = secrets.token_urlsafe(18)
    conn.execute("UPDATE clients SET help_key=? WHERE id=? AND help_key IS NULL", (clave, cli["id"]))
    conn.commit()
    cli["help_key"] = conn.execute("SELECT help_key FROM clients WHERE id=?", (cli["id"],)).fetchone()["help_key"]
    return cli["help_key"]


def rotar_clave(conn: sqlite3.Connection, actor: str, cli: dict) -> str:
    """Invalida la clave anterior (los equipos con el instalador viejo dejan de poder abrir tickets por B)."""
    clave = secrets.token_urlsafe(18)
    conn.execute("UPDATE clients SET help_key=? WHERE id=?", (clave, cli["id"]))
    conn.commit()
    cli["help_key"] = clave
    audit.registrar(conn, actor, "ayuda.clave.rotada", {"cliente": cli["nombre"]})
    return clave


def cliente_por_clave(conn: sqlite3.Connection, clave: str) -> dict | None:
    if not clave or len(clave) > 64:
        return None
    r = conn.execute("SELECT * FROM clients WHERE help_key=? AND estado='activo'", (clave,)).fetchone()
    return dict(r) if r else None


# ── Límite de pedidos (en memoria; con varios procesos, cada uno cuenta aparte) ─────

_LOCK = threading.Lock()
_VENTANAS: dict[str, deque] = defaultdict(deque)


def permitir(clave: str, maximo: int, ventana_s: int, ahora: float | None = None) -> bool:
    """True si todavía hay cupo para `clave` en la ventana; y lo consume."""
    t = time.monotonic() if ahora is None else ahora
    with _LOCK:
        d = _VENTANAS[clave]
        while d and t - d[0] > ventana_s:
            d.popleft()
        if len(d) >= maximo:
            return False
        d.append(t)
        if len(_VENTANAS) > 5000:   # no crecer sin límite
            for k in [k for k, v in _VENTANAS.items() if not v or t - v[-1] > ventana_s][:2500]:
                _VENTANAS.pop(k, None)
        return True


def reiniciar_limites() -> None:
    with _LOCK:
        _VENTANAS.clear()
