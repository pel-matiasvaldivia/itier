"""Adaptador del servidor de backup (deploy/backup/backupd.py, ADR-0012).

Habla con la API de administración de `backupd` por HTTPS con **huella fijada**: antes de mandar el token se compara la huella
SHA256 del certificado con la configurada (ITIER_BACKUP_FP), así un intermediario no puede robarlo ni suplantar al servidor.
Modo demo: devuelve datos de ejemplo sin tocar ninguna red.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import ssl
from urllib.parse import urlsplit

from . import AdapterError

_TIMEOUT_S = 120


class _ConexionFijada(http.client.HTTPSConnection):
    """HTTPS que verifica la huella del certificado inmediatamente después del handshake y ANTES de enviar nada."""

    def __init__(self, host, port, huella, **kw):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE          # la confianza la da la huella, no una autoridad
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        super().__init__(host, port, context=ctx, **kw)
        self._huella = huella

    def connect(self) -> None:
        super().connect()
        der = self.sock.getpeercert(binary_form=True) or b""
        if hashlib.sha256(der).hexdigest() != self._huella:
            self.close()
            raise ssl.SSLError("la huella del certificado del servidor de backup no coincide con ITIER_BACKUP_FP")


def _estado_demo() -> dict:
    return {"cliente": "demo", "altas": {"pc-ventas-01": "2026-11-01T10:00:00", "pc-deposito": "2026-12-10T10:00:00"}, "equipos": {
        "pc-ventas-01": {"carpetas": [{"ruta": "C:\\ProgramData\\iTier\\vss\\C\\Users", "inicio": "2026-12-15T03:10:00Z", "bytes": 48_200_000_000,
                                       "archivos": 120345, "fallidos": 0}], "ultimo_inicio": "2026-12-15T03:10:00Z", "horas_desde_ultimo": 5.0}},
        "sin_copias": ["pc-deposito"], "mantenimiento": "2026-12-15T03:00:00"}


_DEMO_EQUIPOS: set = set()   # modo demo: recuerda a quién ya se dio de alta (para probar el 409)


class BackupClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.demo = cfg.demo or not (cfg.backup_url and cfg.backup_token and cfg.backup_fp)

    def __enter__(self) -> "BackupClient":
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def _pedir(self, metodo: str, ruta: str, cuerpo: dict | None = None) -> dict:
        u = urlsplit(self.cfg.backup_url)
        if u.scheme != "https" or not u.hostname:
            raise AdapterError("backup", "ITIER_BACKUP_URL debe ser https://servidor:puerto")
        con = _ConexionFijada(u.hostname, u.port or 443, self.cfg.backup_fp, timeout=_TIMEOUT_S)
        try:
            datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
            con.request(metodo, ruta, body=datos, headers={"Authorization": f"Bearer {self.cfg.backup_token}", "Content-Type": "application/json"})
            r = con.getresponse()
            cuerpo_resp = json.loads(r.read() or b"{}")
        except (OSError, ssl.SSLError, ValueError) as e:
            raise AdapterError("backup", f"no se pudo hablar con el servidor de backup: {str(e)[:160]}") from e
        finally:
            con.close()
        if r.status >= 400:
            raise AdapterError("backup", f"{r.status}: {cuerpo_resp.get('error', 'error')}")
        return cuerpo_resp

    # -- operaciones -----------------------------------------------------------------------------------------------

    def crear_cliente(self, slug: str) -> dict:
        """→ {creado, puerto, huella[, clave_repo]}; `clave_repo` solo viene la PRIMERA vez."""
        if self.demo:
            return {"creado": True, "puerto": 51600, "huella": "d" * 64, "clave_repo": "clave-demo-" + slug}
        return self._pedir("PUT", f"/clientes/{slug}")

    def agregar_equipo(self, slug: str, equipo: str, renovar: bool = False) -> dict:
        """→ {url, huella, usuario, host, clave}. Un equipo que ya existe da error 409 salvo `renovar` (lo autoriza el operador)."""
        if self.demo:
            if (slug, equipo) in _DEMO_EQUIPOS and not renovar:
                raise AdapterError("backup", "409: el equipo ya existe")
            _DEMO_EQUIPOS.add((slug, equipo))
            return {"url": "https://backup.demo.example:51600", "huella": "d" * 64, "usuario": equipo, "host": slug, "clave": "clave-equipo-demo"}
        return self._pedir("POST", f"/clientes/{slug}/equipos", {"equipo": equipo, "renovar": bool(renovar)})

    def cantidad_equipos(self, slug: str) -> int:
        """Equipos dados de alta del cliente (barato: lee el registro, no consulta a Kopia)."""
        if self.demo:
            return 2
        return int(((self._pedir("GET", "/clientes").get("clientes") or {}).get(slug) or {}).get("equipos", 0))

    def quitar_equipo(self, slug: str, equipo: str) -> dict:
        if self.demo:
            return {"revocado": True}
        return self._pedir("DELETE", f"/clientes/{slug}/equipos/{equipo}")

    def mantenimiento(self, slug: str) -> dict:
        if self.demo:
            return {"ok": True}
        return self._pedir("POST", f"/clientes/{slug}/mantenimiento", {})

    def estado(self, slug: str) -> dict:
        if self.demo:
            return _estado_demo()
        return self._pedir("GET", f"/clientes/{slug}/estado")


def cliente(cfg) -> BackupClient:
    return BackupClient(cfg)
