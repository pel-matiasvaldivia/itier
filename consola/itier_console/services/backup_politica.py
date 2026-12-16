"""Qué se copia y qué no (modo bucket): carpetas adicionales y exclusiones, por cliente y, si hace falta, por equipo.

- Siempre se copia `C:\\Users`. Se pueden sumar carpetas (p. ej. la del programa contable: `C:\\Abaco\\Datos`).
- Las exclusiones se escriben como tipos de archivo (`mp3, mp4, wav` → `*.mp3` sin distinguir mayúsculas) o carpetas / patrones
  (`Descargas/`, `**/Cache/`). Al cliente se le suman las de la base (temporales, cachés, OneDrive, papelera…).
- El equipo pide su política a la consola antes de cada copia (con su token) y la aplica en SU repositorio; la consola solo guarda el texto.
- Los valores se validan acá y se pasan al equipo como lista (no como texto de comando): ni una ruta ni un patrón pueden ejecutar nada.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone

from .. import audit
from . import ServiceError

RUTA_DEFECTO = "C:\\Users"
MAX_RUTAS, MAX_EXCLUSIONES = 20, 60

# Exclusiones de la base (las mismas que ya llevaba el instalador): no tienen sentido en ningún backup de archivos de usuario.
EXCLUSIONES_BASE = [
    "**/AppData/Local/Temp/", "**/AppData/Local/Microsoft/Windows/INetCache/", "**/AppData/Local/Packages/",
    "**/AppData/Local/Google/Chrome/User Data/*/Cache/", "**/AppData/Local/Microsoft/Edge/User Data/*/Cache/",
    "**/OneDrive*/", "**/NTUSER.DAT*", "**/Thumbs.db", "**/*.tmp", "**/$RECYCLE.BIN/",
]
# Tipos de archivo que suelen pedirse; se ofrecen como atajo en la pantalla.
SUGERIDAS = {"Audio": ["mp3", "wav", "wma", "flac", "aac", "ogg"], "Video": ["mp4", "avi", "mkv", "mov", "wmv"], "Imágenes de disco": ["iso", "vhd", "vhdx"]}

_RE_RUTA = re.compile(r'^[A-Za-z]:\\[^<>:"|?*\r\n\x00-\x1f]*$')
_RE_EXT = re.compile(r"^\*?\.?([A-Za-z0-9]{1,10})$")
_RE_PATRON = re.compile(r"^[\w .\-()$@+&~%/*\[\]áéíóúÁÉÍÓÚñÑüÜ]{1,120}$")


def _partes(texto: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,\n;]", texto or "") if p.strip()]


def normalizar_rutas(texto: str) -> list[str]:
    salida: list[str] = []
    for p in _partes(texto):
        r = p.replace("/", "\\").rstrip()
        r = re.sub(r"\\{2,}", "\\\\", r)
        if len(r) > 3:
            r = r.rstrip("\\")
        if len(r) > 240 or not _RE_RUTA.match(r):
            raise ServiceError(f"Carpeta no válida: «{p[:60]}». Tiene que ser una ruta completa como C:\\Abaco\\Datos.")
        if any(seg == ".." for seg in r.split("\\")):
            raise ServiceError(f"Carpeta no válida: «{p[:60]}» (no se permite «..»).")
        if r.lower() == RUTA_DEFECTO.lower() or r.lower().startswith(RUTA_DEFECTO.lower() + "\\"):
            continue                                  # ya se copia siempre
        if r.lower() not in {x.lower() for x in salida}:
            salida.append(r)
    if len(salida) > MAX_RUTAS:
        raise ServiceError(f"Demasiadas carpetas (máximo {MAX_RUTAS}).")
    return salida


def normalizar_exclusiones(texto: str) -> list[str]:
    salida: list[str] = []
    for p in _partes(texto):
        m = _RE_EXT.match(p)
        if m:
            t = "*." + m.group(1).lower()
        else:
            t = p.replace("\\", "/")
            if t.startswith(("!", "#", "/")) or ".." in t.split("/") or not _RE_PATRON.match(t):
                raise ServiceError(f"Exclusión no válida: «{p[:60]}». Usá tipos de archivo (mp3, mp4) o carpetas como Descargas/.")
        if t not in salida:
            salida.append(t)
    if len(salida) > MAX_EXCLUSIONES:
        raise ServiceError(f"Demasiadas exclusiones (máximo {MAX_EXCLUSIONES}).")
    return salida


def a_kopia(token: str) -> str:
    """«*.mp3» → «*.[mM][pP]3»: Windows no distingue mayúsculas y Kopia sí; así `FOTO.MP3` también queda afuera."""
    if token.startswith("*.") and re.fullmatch(r"\*\.[A-Za-z0-9]+", token):
        return "*." + "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in token[2:])
    return token


def leer(conn: sqlite3.Connection, cli_id: int, equipo: str = "") -> dict:
    f = conn.execute("SELECT rutas, excluir FROM backup_politica WHERE client_id=? AND equipo=?", (cli_id, equipo)).fetchone()
    return {"rutas": [x for x in (f["rutas"] or "").split("\n") if x] if f else [],
            "excluir": [x for x in (f["excluir"] or "").split("\n") if x] if f else []}


def listar_equipos(conn: sqlite3.Connection, cli_id: int) -> dict[str, dict]:
    return {r["equipo"]: leer(conn, cli_id, r["equipo"]) for r in conn.execute(
        "SELECT equipo FROM backup_politica WHERE client_id=? AND equipo<>'' ORDER BY equipo", (cli_id,))}


def guardar(conn: sqlite3.Connection, actor: str, cli: dict, equipo: str, rutas_txt: str, excluir_txt: str) -> None:
    rutas, excl = normalizar_rutas(rutas_txt), normalizar_exclusiones(excluir_txt)
    if not rutas and not excl and equipo:
        conn.execute("DELETE FROM backup_politica WHERE client_id=? AND equipo=?", (cli["id"], equipo))
    else:
        conn.execute("INSERT INTO backup_politica(client_id, equipo, rutas, excluir, actualizado) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(client_id, equipo) DO UPDATE SET rutas=excluded.rutas, excluir=excluded.excluir, actualizado=excluded.actualizado",
                     (cli["id"], equipo, "\n".join(rutas), "\n".join(excl), datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.commit()
    audit.registrar(conn, actor, "backup.politica", {"cliente": cli["nombre"], "equipo": equipo or "(todos)", "rutas": rutas, "excluir": excl})


def efectiva(conn: sqlite3.Connection, cli_id: int, equipo: str) -> dict:
    """Lo que aplica el equipo: C:\\Users + carpetas del cliente y del equipo; exclusiones de la base + cliente + equipo (ya en formato Kopia)."""
    c, e = leer(conn, cli_id), leer(conn, cli_id, equipo)
    rutas = [RUTA_DEFECTO]
    for r in c["rutas"] + e["rutas"]:
        if r.lower() not in {x.lower() for x in rutas}:
            rutas.append(r)
    excl: list[str] = []
    for t in EXCLUSIONES_BASE + c["excluir"] + e["excluir"]:
        k = a_kopia(t)
        if k not in excl:
            excl.append(k)
    return {"rutas": rutas, "excluir": excl}
