"""Cliente S3 mínimo (firma SigV4, solo la biblioteca estándar + httpx) para PROBAR el bucket de un cliente desde el panel de backup.

No sube datos de clientes: escribe, lee y borra un objeto de prueba bajo el prefijo del cliente para confirmar que las credenciales sirven
(listar, escribir y borrar son los permisos que Kopia necesita). Estilo de ruta (`https://endpoint/bucket/clave`), que aceptan R2, B2, MinIO y AWS.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

from . import AdapterError

_VACIO = hashlib.sha256(b"").hexdigest()


def _firmar(clave: bytes, msg: str) -> bytes:
    return hmac.new(clave, msg.encode(), hashlib.sha256).digest()


def _pedir(conf: dict, metodo: str, clave: str, consulta: dict | None = None, cuerpo: bytes = b"", tls: bool = True) -> httpx.Response:
    host = conf["endpoint"]
    ahora = datetime.now(timezone.utc)
    fecha, dia = ahora.strftime("%Y%m%dT%H%M%SZ"), ahora.strftime("%Y%m%d")
    ruta = "/" + quote(conf["bucket"], safe="") + ("/" + quote(clave, safe="/") if clave else "/")
    q = "&".join(f"{quote(k, safe='')}={quote(str(v), safe='')}" for k, v in sorted((consulta or {}).items()))
    h = hashlib.sha256(cuerpo).hexdigest()
    cab = {"host": host, "x-amz-content-sha256": h, "x-amz-date": fecha}
    firmadas = ";".join(sorted(cab))
    canon = "\n".join([metodo, ruta, q, "".join(f"{k}:{cab[k]}\n" for k in sorted(cab)), firmadas, h])
    region = conf.get("region") or "us-east-1"
    alcance = f"{dia}/{region}/s3/aws4_request"
    a_firmar = "\n".join(["AWS4-HMAC-SHA256", fecha, alcance, hashlib.sha256(canon.encode()).hexdigest()])
    k = _firmar(_firmar(_firmar(_firmar(("AWS4" + conf["secret_key"]).encode(), dia), region), "s3"), "aws4_request")
    firma = hmac.new(k, a_firmar.encode(), hashlib.sha256).hexdigest()
    cab["authorization"] = f"AWS4-HMAC-SHA256 Credential={conf['access_key']}/{alcance}, SignedHeaders={firmadas}, Signature={firma}"
    url = f"{'https' if tls else 'http'}://{host}{ruta}" + (f"?{q}" if q else "")
    return httpx.request(metodo, url, headers=cab, content=cuerpo, timeout=20, follow_redirects=False)


def probar(conf: dict, prefijo: str, tls: bool = True) -> list[str]:
    """Listar → escribir → leer → borrar bajo `prefijo`. Devuelve el detalle de cada paso; AdapterError si alguno falla."""
    if not prefijo.endswith("/"):
        prefijo += "/"
    objeto = f"{prefijo}_itier-prueba-{secrets.token_hex(4)}"
    pasos: list[str] = []

    def paso(nombre: str, r: httpx.Response, ok: tuple = (200, 204)) -> None:
        if r.status_code not in ok:
            causa = {403: "credenciales sin permiso o firma inválida", 404: "bucket o endpoint inexistente", 301: "región o endpoint incorrectos"}.get(
                r.status_code, f"respuesta {r.status_code}")
            raise AdapterError("s3", f"{nombre}: {causa}")
        pasos.append(nombre + " ✓")

    try:
        paso("listar", _pedir(conf, "GET", "", {"list-type": 2, "max-keys": 1, "prefix": prefijo}, tls=tls))
        paso("escribir", _pedir(conf, "PUT", objeto, cuerpo=b"itier", tls=tls))
        r = _pedir(conf, "GET", objeto, tls=tls)
        paso("leer", r)
        if r.content != b"itier":
            raise AdapterError("s3", "leer: el contenido no coincide")
        paso("borrar", _pedir(conf, "DELETE", objeto, tls=tls))
    except httpx.HTTPError as e:
        raise AdapterError("s3", f"no se pudo conectar a {urlsplit('//' + conf['endpoint']).hostname}: {str(e)[:120]}") from e
    return pasos
