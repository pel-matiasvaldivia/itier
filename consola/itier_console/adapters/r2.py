"""Credenciales temporales de Cloudflare R2, una por equipo y limitadas a su carpeta.

Se generan LOCALMENTE (firma de un JWT con el secreto del token padre; método documentado por Cloudflare en «R2 · Temporary credentials»),
sin llamar a la API de Cloudflare ni guardar un token de la cuenta: la consola solo necesita la Access Key ID y la Secret Access Key de un
token de R2 con «Object Read & Write» limitado al bucket del cliente.

    JWT HS256 firmado con la secret del token padre; claims: bucket, scope, paths.prefixPaths, sub=cuenta, iss=access key padre, aud=host, iat, exp
    secret temporal  = SHA-256 hexadecimal del JWT firmado
    session token    = base64("jwt/" + JWT)
    access key       = la del token padre

El equipo manda el session token en `X-Amz-Security-Token` (en Kopia: `--session-token`). Si se revoca el token padre, todas dejan de servir.
⚠ Verificado contra la documentación y contra una biblioteca JWT independiente, NO contra R2 real (la cuenta no tiene R2 habilitado todavía).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time

TTL_S = 12 * 3600          # un equipo renueva antes de cada copia; la primera copia de un equipo grande puede tardar horas
_RE_CUENTA = re.compile(r"^[0-9a-f]{32}$")


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def endpoint(cuenta: str, jurisdiccion: str = "") -> str:
    if not _RE_CUENTA.fullmatch(cuenta):
        raise ValueError("ID de cuenta de Cloudflare inválido (32 caracteres hexadecimales)")
    j = {"": "", "eu": "eu.", "fedramp": "fedramp.", "us": "us."}[jurisdiccion]
    return f"{cuenta}.{j}r2.cloudflarestorage.com"


def credenciales_temporales(cuenta: str, bucket: str, parent_key_id: str, parent_secret: str, prefijo: str,
                            ttl_s: int = TTL_S, ahora: int | None = None, jurisdiccion: str = "") -> dict:
    """→ {access_key, secret_key, session_token, expira (epoch)} válidas solo para `prefijo` del bucket (leer, escribir, listar y borrar)."""
    t = int(time.time()) if ahora is None else ahora
    cab = {"alg": "HS256", "typ": "JWT"}
    claims = {"bucket": bucket, "scope": "object-read-write", "paths": {"prefixPaths": [prefijo], "objectPaths": []},
              "sub": cuenta, "iss": parent_key_id, "aud": endpoint(cuenta, jurisdiccion), "iat": t, "exp": t + ttl_s}
    cuerpo = _b64u(json.dumps(cab, separators=(",", ":")).encode()) + "." + _b64u(json.dumps(claims, separators=(",", ":")).encode())
    firma = hmac.new(parent_secret.encode(), cuerpo.encode(), hashlib.sha256).digest()
    jwt = cuerpo + "." + _b64u(firma)
    return {"access_key": parent_key_id, "secret_key": hashlib.sha256(jwt.encode()).hexdigest(),
            "session_token": base64.b64encode(("jwt/" + jwt).encode()).decode(), "expira": t + ttl_s}
