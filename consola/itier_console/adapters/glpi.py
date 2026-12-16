"""Adaptador de GLPI (núcleo ITSM).

Habla con la API REST de GLPI (apirest.php): abre sesión, crea entidades (una por
cliente) y opera tickets. En modo demo devuelve fixtures.

⚠ VERIFICAR CONTRA GLPI 11 (reciente, 2025-10):
  - La ruta de la API (ITIER_GLPI_APIREST_PATH, por defecto /apirest.php) y el
    esquema de autenticación (App-Token + user_token) vienen del API REST clásico
    de GLPI 9/10. GLPI 11 podría exponer una API nueva o cambiar nombres de campos.
  - Confirmá: initSession, el header de App-Token, y los campos de Entity/Ticket.
  - Todo el acoplamiento con GLPI vive en ESTE archivo: si algo difiere, es un
    cambio localizado (ADR-0001/0003).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from .. import perf
from . import AdapterError

log = logging.getLogger("itier.glpi")

# ── Fixtures de demo ────────────────────────────────────────────────────────

_DEMO_ENTIDADES = [
    {"id": 0, "name": "Raíz (entidad raíz)", "completename": "Raíz"},
    {"id": 2, "name": "Ferretería San Martín", "completename": "Raíz > Ferretería San Martín"},
    {"id": 3, "name": "Estudio Contable Paz", "completename": "Raíz > Estudio Contable Paz"},
]

# IP → dispositivo que GLPI conoce (demo)
_DEMO_INV_IP = {
    "192.168.1.1": {"nombre": "RB-SEDE", "itemtype": "NetworkEquipment", "tipo": "Router", "fabricante": "MikroTik", "mac": "", "id": "31"},
    "192.168.1.57": {"nombre": "CECILIA-PC", "itemtype": "Computer", "tipo": "Notebook", "fabricante": "Lenovo", "mac": "", "id": "902"},
    "192.168.1.60": {"nombre": "HP-LASER-ADM", "itemtype": "Printer", "tipo": "", "fabricante": "HP", "mac": "", "id": "12"},
}

_DEMO_TICKETS = [
    {"id": 1042, "name": "No anda el correo en recepción", "status": 2, "priority": 4,
     "entities_id": 2, "date": "2026-11-11 09:14", "users_id_recipient": "mesa"},
    {"id": 1041, "name": "Pedido: alta de usuario para pasante", "status": 1, "priority": 3,
     "entities_id": 3, "date": "2026-11-11 08:40", "users_id_recipient": "mesa"},
    {"id": 1038, "name": "Impresora de administración sin tóner", "status": 4, "priority": 2,
     "entities_id": 2, "date": "2026-11-10 17:02", "users_id_recipient": "mesa"},
]

# Tickets creados en modo demo (memoria del proceso), para que la demo sea
# coherente entre requests sin tocar GLPI real.
_DEMO_TICKETS_EXTRA: dict[int, dict] = {}

# Tareas con tiempo registrado (demo): {tickets_id, actiontime (segundos), users_id_tech, date, content}.
_DEMO_TAREAS: list[dict] = []

# Equipos que «reporta el agente» en demo (los mismos para cualquier entidad).
def _hace(dias: int) -> str:
    return (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")


_DEMO_EQUIPOS_GLPI = [
    {"id": "901", "nombre": "PC-VENTAS-01", "serie": "SER-V01", "fabricante": "Dell", "modelo": "OptiPlex 7090", "tipo": "Desktop",
     "ultimo_inventario": _hace(0), "usuario": "ventas", "por_agente": True},
    {"id": "902", "nombre": "NOTE-GERENCIA", "serie": "PF3ABC12", "fabricante": "Lenovo", "modelo": "ThinkPad E14", "tipo": "Laptop",
     "ultimo_inventario": _hace(2), "usuario": "gerencia", "por_agente": True},
    {"id": "903", "nombre": "NOTE-VIEJA", "serie": "OLD-777", "fabricante": "HP", "modelo": "ProBook 450", "tipo": "Notebook",
     "ultimo_inventario": _hace(40), "usuario": "", "por_agente": True},
    {"id": "904", "nombre": "SRV-DEMO", "serie": "SRVSER1", "fabricante": "Dell", "modelo": "PowerEdge T40", "tipo": "Server",
     "ultimo_inventario": _hace(0), "usuario": "", "por_agente": True},
]

# Conversación, estado y solución de los tickets en demo (memoria del proceso).
_DEMO_SEG: dict[int, list[dict]] = {}
_DEMO_ESTADOS: dict[int, int] = {}
_DEMO_SOLUCIONES: dict[int, str] = {}

# Técnico asignado por ticket (demo).
_DEMO_TECNICOS: dict[int, str] = {1042: "María Técnica", 1041: "", 1038: "Juan Soporte"}

# status GLPI: 1 nuevo, 2 en curso (asignado), 3 en curso (planificado),
#              4 en espera, 5 resuelto, 6 cerrado.
ESTADOS_TICKET = {
    1: "Nuevo", 2: "En curso", 3: "Planificado", 4: "En espera", 5: "Resuelto", 6: "Cerrado",
}
PRIORIDADES = {1: "Muy baja", 2: "Baja", 3: "Media", 4: "Alta", 5: "Muy alta", 6: "Mayor"}

# ── Descubrimiento de red (SNMP): itemtypes de GLPI 11 + plugin GlpiInventory ──
# ⚠ Itemtypes y campos confirmados contra el código fuente (core SNMPCredential y
#   el plugin glpi-inventory, nov-2026), NO contra una instancia GLPI 11 viva. Si
#   tu plugin/versión difiere, se ajusta todo acá (adaptador aislado, ADR-0001).
IT_SNMPCRED = "SNMPCredential"                                 # core (Administración → Inventario)
IT_IPRANGE = "PluginGlpiinventoryIPRange"                      # plugin GlpiInventory
IT_IPRANGE_CRED = "PluginGlpiinventoryIPRange_SNMPCredential"  # link rango↔credencial
_SNMP_VER_COD = {"1": 1, "2c": 2, "3": 3}                      # glpi_snmpcredentials.snmpversion
_SNMP_AUTH_COD = {"MD5": 1, "SHA": 2, "SHA224": 3, "SHA256": 4, "SHA384": 5, "SHA512": 6}
_SNMP_PRIV_COD = {"DES": 1, "AES": 2, "3DES": 3, "AES192": 4, "AES256": 5}

# ── Criticidad (curación de CMDB): business criticity de GLPI ──────────────
# ⚠ Itemtype del dropdown confirmado como BusinessCriticity (CommonTreeDropdown);
#   el campo en el ítem es businesscriticities_id. Confirmá contra tu GLPI 11.
#   Es la MISMA criticidad que el agente de borde lee (reference/.../datos.py).
IT_BUSINESSCRIT = "BusinessCriticity"
CRITICIDADES = {"critica": "Crítica", "alta": "Alta", "media": "Media", "baja": "Baja"}

_DEMO_CIS = [
    {"itemtype": "Computer", "id": "501", "name": "SRV-DC01", "entities_id": 2, "criticidad": "Crítica"},
    {"itemtype": "Computer", "id": "502", "name": "SRV-FILE01", "entities_id": 2, "criticidad": "Alta"},
    {"itemtype": "Computer", "id": "503", "name": "PC-RECEPCION", "entities_id": 2, "criticidad": ""},
    {"itemtype": "Computer", "id": "601", "name": "SRV-APP", "entities_id": 3, "criticidad": ""},
]


# Salud inventariada por id de Computer (demo): discos en MB y antivirus.
_DEMO_SALUD = {
    "501": {"discos": [{"nombre": "C:", "total_mb": 500000, "libre_mb": 30000},
                       {"nombre": "D:", "total_mb": 1000000, "libre_mb": 600000}],
            "antivirus": [{"nombre": "Windows Defender", "activo": True, "actualizado": True}]},
    "502": {"discos": [{"nombre": "C:", "total_mb": 250000, "libre_mb": 20000}],
            "antivirus": [{"nombre": "Windows Defender", "activo": False, "actualizado": False}]},
    "503": {"discos": [{"nombre": "C:", "total_mb": 250000, "libre_mb": 120000}], "antivirus": []},
}


_DEMO_USUARIOS: dict[str, dict] = {}

# Sesión de API y lecturas pesadas COMPARTIDAS entre requests: abrir y cerrar una sesión de GLPI (PHP) por
# cada pantalla y bajar toda la lista de equipos por cada cliente era buena parte de la lentitud.
_SESIONES = perf.Cache()      # (base, token de usuario) → session_token
_LECTURAS = perf.Cache()      # (base, ruta, params) → respuesta JSON
_SESION_TTL_S = 600


class GLPIClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.demo = cfg.demo or not (cfg.glpi_url and cfg.glpi_app_token)
        self._base = f"{cfg.glpi_url}{cfg.glpi_apirest_path}" if cfg.glpi_url else ""
        self._session_token: str | None = None
        self._http: httpx.Client | None = None
        self._users_cache: dict[int, str] = {}

    def __enter__(self) -> "GLPIClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _cacheando(self) -> bool:
        return (not self.demo) and getattr(self.cfg, "adapter_cache_s", 0) > 0

    def _clave_sesion(self) -> tuple:
        return (self._base, self.cfg.glpi_user_token or self.cfg.glpi_app_token)

    def close(self) -> None:
        if self._cacheando():   # la sesión queda abierta para el próximo request
            self._session_token = None
        if self._session_token and self._http is not None:
            try:
                self._http.get(
                    f"{self._base}/killSession", headers=self._headers_sesion()
                )
            except httpx.HTTPError:
                pass
        if self._http is not None:
            self._http.close()
            self._http = None
        self._session_token = None

    # -- sesión --------------------------------------------------------------

    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=self.cfg.http_timeout_s)
        return self._http

    def _headers_sesion(self) -> dict[str, str]:
        return {
            "Session-Token": self._session_token or "",
            "App-Token": self.cfg.glpi_app_token or "",
            "Content-Type": "application/json",
        }

    def _asegurar_sesion(self) -> None:
        if self._session_token:
            return
        if self._cacheando():
            tok = _SESIONES.fresco(self._clave_sesion(), _SESION_TTL_S)
            if tok:
                self._session_token = tok
                self._de_cache = True
                return
        self._de_cache = False
        headers = {"App-Token": self.cfg.glpi_app_token or ""}
        if self.cfg.glpi_user_token:
            headers["Authorization"] = f"user_token {self.cfg.glpi_user_token}"
        try:
            with perf.medir("glpi"):
                r = self._client().get(f"{self._base}/initSession", headers=headers)
        except httpx.HTTPError as e:
            raise AdapterError("GLPI", f"no se pudo conectar a initSession: {e}") from e
        if r.status_code != 200:
            raise AdapterError("GLPI", f"initSession devolvió {r.status_code}: {r.text[:200]}")
        self._session_token = r.json().get("session_token")
        if not self._session_token:
            raise AdapterError("GLPI", "initSession no devolvió session_token")
        if self._cacheando():
            _SESIONES.poner(self._clave_sesion(), self._session_token)

    def _req(self, metodo: str, ruta: str, *, params=None, cuerpo=None, ok=(200,), reintento=True):
        """Una llamada a la API. Si la sesión venía del caché y GLPI la dio por vencida, abre otra y repite una vez."""
        self._asegurar_sesion()
        with perf.medir("glpi"):
            r = self._client().request(metodo, f"{self._base}{ruta}", headers=self._headers_sesion(),
                                       params=params, json=cuerpo)
        if reintento and getattr(self, "_de_cache", False) and (
                r.status_code == 401 or "ERROR_SESSION_TOKEN" in r.text[:200]):
            _SESIONES.quitar(self._clave_sesion())
            self._session_token = None
            return self._req(metodo, ruta, params=params, cuerpo=cuerpo, ok=ok, reintento=False)
        if r.status_code not in ok:
            raise AdapterError("GLPI", f"{metodo} {ruta} → {r.status_code}: {r.text[:200]}")
        if metodo != "GET":
            _LECTURAS.vaciar()   # una escritura invalida lo leído
        return r

    def _get(self, ruta: str, params: dict | None = None) -> Any:
        return self._req("GET", ruta, params=params, ok=(200, 206)).json()

    def _get_cacheado(self, ruta: str, params: dict | None = None) -> Any:
        """Lecturas pesadas y repetidas (lista de equipos, discos…): se reusan unos segundos entre pantallas y clientes."""
        if not self._cacheando():
            return self._get(ruta, params)
        clave = (self._base, ruta, tuple(sorted((params or {}).items())))
        return _LECTURAS.get(clave, self.cfg.adapter_cache_s, lambda: self._get(ruta, params))

    def _post(self, ruta: str, cuerpo: dict) -> Any:
        return self._req("POST", ruta, cuerpo=cuerpo, ok=(200, 201)).json()

    def _delete(self, ruta: str, params: dict | None = None) -> Any:
        r = self._req("DELETE", ruta, params=params, ok=(200, 204))
        return r.json() if r.content else {}

    def _put(self, ruta: str, cuerpo: dict) -> Any:
        return self._req("PUT", ruta, cuerpo=cuerpo, ok=(200, 201)).json()

    # -- marca ---------------------------------------------------------------

    def aplicar_marca(self) -> str:
        """Pone la marca de iTiers en la pantalla de ingreso de GLPI: CSS personalizado de la entidad RAÍZ, que GLPI aplica
        a las páginas sin sesión. Idempotente y respetuoso: si ya hay CSS propio, se conserva y el de iTiers va aparte.
        → 'aplicada' | 'ya estaba' | 'demo'. Requiere un usuario de servicio con permiso sobre la entidad raíz."""
        if self.demo:
            return "demo"
        css = _MARCA_CSS.read_text(encoding="utf-8")
        ent = self._get("/Entity/0")
        actual = ent.get("custom_css_code") or ""
        if _MARCA_ID in actual and str(ent.get("enable_custom_css")) == "1" and actual.count("/* /itiers-marca */") == 1 \
                and css.strip() in actual:
            return "ya estaba"
        ajeno = _RE_MARCA.sub("", actual).strip()          # lo que haya puesto otra persona
        self._put("/Entity/0", {"input": {"enable_custom_css": 1, "custom_css_code": (ajeno + "\n" if ajeno else "") + css}})
        return "aplicada"

    # -- salud ---------------------------------------------------------------

    def health(self) -> dict:
        if self.demo:
            return {"ok": True, "detalle": "demo", "version": "11.0 (demo)"}
        try:
            self._asegurar_sesion()
            return {"ok": True, "detalle": "sesión iniciada"}
        except AdapterError as e:
            return {"ok": False, "detalle": e.detalle}

    # -- entidades (una por cliente) ----------------------------------------

    def listar_entidades(self) -> list[dict]:
        if self.demo:
            return list(_DEMO_ENTIDADES)
        datos = self._get("/Entity", params={"range": "0-500", "expand_dropdowns": "true"})
        return datos if isinstance(datos, list) else []

    def crear_entidad(self, nombre: str, parent_id: int = 0) -> int:
        if self.demo:
            return 900 + (abs(hash(nombre)) % 99)
        # ⚠ GLPI 11: confirmar el nombre del campo padre (entities_id).
        resp = self._post("/Entity", {"input": {"name": nombre, "entities_id": parent_id}})
        if isinstance(resp, list):
            resp = resp[0] if resp else {}
        nuevo = resp.get("id")
        if nuevo is None:
            raise AdapterError("GLPI", f"crear_entidad sin id en respuesta: {resp}")
        return int(nuevo)

    # -- regla de asignación de entidad por tag (inventario) -----------------

    def asegurar_regla_tag(self, nombre: str, tag: str, entity_id: int) -> int:
        """Crea (si falta) la regla que manda a la entidad del cliente todo
        inventario que llegue con ese TAG del agente. Idempotente por nombre.

        ⚠ GLPI 11: RuleImportEntity + RuleCriteria (criteria=tag) + RuleAction
          (assign entities_id). Verificar contra el server real.
        """
        if self.demo:
            return 800 + (abs(hash(tag)) % 99)
        try:
            existentes = self._get("/RuleImportEntity", {"range": "0-999"})
        except AdapterError:
            existentes = []
        for r in existentes if isinstance(existentes, list) else []:
            if r.get("name") == nombre:
                return int(r["id"])
        rid = self._id_de(self._post("/RuleImportEntity", {"input": {
            "name": nombre, "sub_type": "RuleImportEntity", "match": "AND",
            "is_active": 1, "entities_id": 0, "is_recursive": 1,
            "comment": "Creada por la consola de iTiers"}}))
        if rid is None:
            raise AdapterError("GLPI", "RuleImportEntity sin id en la respuesta")
        # condition 0 = "es"
        self._post("/RuleCriteria", {"input": {"rules_id": rid, "criteria": "tag", "condition": 0, "pattern": tag}})
        self._post("/RuleAction", {"input": {"rules_id": rid, "action_type": "assign",
                                             "field": "entities_id", "value": int(entity_id)}})
        return rid

    # -- descubrimiento de red (SNMP) ---------------------------------------

    @staticmethod
    def _id_de(resp: Any) -> int | None:
        if isinstance(resp, list):
            resp = resp[0] if resp else {}
        return resp.get("id") if isinstance(resp, dict) else None

    def crear_credencial_snmp(
        self, nombre: str, version: str, *, community: str | None = None,
        username: str | None = None, auth_proto: str | None = None, auth_pass: str | None = None,
        priv_proto: str | None = None, priv_pass: str | None = None,
    ) -> int:
        """Crea una credencial SNMP (core). Es global (no por entidad); por eso el
        servicio prefija el nombre con el tenant, para ubicarla en la lista."""
        if self.demo:
            return 700 + (abs(hash(nombre)) % 99)
        inp: dict[str, Any] = {"name": nombre, "snmpversion": _SNMP_VER_COD.get(version, 2)}
        if version in ("1", "2c"):
            inp["community"] = community or "public"
        else:  # v3
            inp["username"] = username or ""
            if auth_proto:
                inp["authentication"] = _SNMP_AUTH_COD.get(auth_proto.upper(), 2)
            if auth_pass:
                inp["auth_passphrase"] = auth_pass
            if priv_proto:
                inp["encryption"] = _SNMP_PRIV_COD.get(priv_proto.upper(), 2)
            if priv_pass:
                inp["priv_passphrase"] = priv_pass
        cid = self._id_de(self._post(f"/{IT_SNMPCRED}", {"input": inp}))
        if cid is None:
            raise AdapterError("GLPI", "crear_credencial_snmp sin id en la respuesta")
        return int(cid)

    def crear_rango_ip(self, entity_id: int, nombre: str, ip_start: str, ip_end: str) -> int:
        """Crea un rango de IP (plugin GlpiInventory), acotado a la entidad del cliente.
        ⚠ ip_start/ip_end como string dotted-quad; confirmá el formato en tu plugin."""
        if self.demo:
            return 800 + (abs(hash(nombre)) % 99)
        inp = {"name": nombre, "entities_id": entity_id, "ip_start": ip_start, "ip_end": ip_end}
        rid = self._id_de(self._post(f"/{IT_IPRANGE}", {"input": inp}))
        if rid is None:
            raise AdapterError("GLPI", "crear_rango_ip sin id en la respuesta")
        return int(rid)

    def vincular_rango_credencial(self, range_id: int, cred_id: int, rank: int = 1) -> None:
        if self.demo:
            return
        self._post(
            f"/{IT_IPRANGE_CRED}",
            {"input": {"plugin_glpiinventory_ipranges_id": range_id,
                       "snmpcredentials_id": cred_id, "rank": rank}},
        )

    # -- criticidad (curación de CMDB) --------------------------------------

    def listar_cis(self, entity_id) -> list[dict]:
        """CIs (computers) de una entidad, con su criticidad actual (para curar)."""
        if self.demo:
            return [dict(c) for c in _DEMO_CIS if str(c["entities_id"]) == str(entity_id)]
        if entity_id in (None, ""):
            return []
        try:
            comps = self._get_cacheado("/Computer", params={"range": "0-500"})
        except AdapterError as e:
            if "RANGE_EXCEED_TOTAL" in str(e):
                return []
            raise
        if not isinstance(comps, list):
            return []
        comps = [c for c in comps if str(c.get("entities_id")) == str(entity_id)]
        nombres: dict[str, str] = {}  # id de business criticity → nombre (valor actual)
        try:
            for x in self._get_cacheado(f"/{IT_BUSINESSCRIT}", params={"range": "0-200"}) or []:
                if isinstance(x, dict):
                    nombres[str(x.get("id"))] = x.get("name") or ""
        except AdapterError:
            pass
        return [{"itemtype": "Computer", "id": str(c.get("id")), "name": c.get("name"),
                 "criticidad": nombres.get(str(c.get("businesscriticities_id")), "")}
                for c in comps]

    def _nombres(self, itemtype: str) -> dict[str, str]:
        """id → nombre de un listado auxiliar de GLPI (fabricantes, modelos, tipos). Cacheado."""
        try:
            datos = self._get_cacheado(f"/{itemtype}", params={"range": "0-2000"})
        except AdapterError:
            return {}
        return {str(x.get("id")): (x.get("name") or "") for x in (datos if isinstance(datos, list) else []) if isinstance(x, dict)}

    def equipos_inventariados(self, entity_id) -> list[dict]:
        """Computadoras de una entidad con lo que sabe GLPI (agente o carga manual): para cruzarlas con la lista de activos.

        → [{id, nombre, serie, fabricante, modelo, tipo, ultimo_inventario, usuario, por_agente}]
        """
        if self.demo:
            return [dict(x) for x in _DEMO_EQUIPOS_GLPI]
        if entity_id in (None, ""):
            return []
        try:
            comps = self._get_cacheado("/Computer", params={"range": "0-2000"})
        except AdapterError as e:
            if "RANGE_EXCEED_TOTAL" in str(e):
                return []
            raise
        if not isinstance(comps, list):
            return []
        fab, mod, tip = self._nombres("Manufacturer"), self._nombres("ComputerModel"), self._nombres("ComputerType")
        salida = []
        for c in comps:
            if str(c.get("entities_id")) != str(entity_id) or int(c.get("is_template") or 0) or int(c.get("is_deleted") or 0):
                continue
            salida.append({
                "id": str(c.get("id")), "nombre": c.get("name") or "", "serie": (c.get("serial") or "").strip(),
                "fabricante": fab.get(str(c.get("manufacturers_id")), ""), "modelo": mod.get(str(c.get("computermodels_id")), ""),
                "tipo": tip.get(str(c.get("computertypes_id")), ""),
                "ultimo_inventario": str(c.get("last_inventory_update") or c.get("date_mod") or "")[:19],
                "usuario": c.get("contact") or "", "por_agente": bool(int(c.get("is_dynamic") or 0)),
            })
        return salida

    # Tipos de GLPI que pueden tener IP (el agente inventaría computadoras; el descubrimiento SNMP trae red, impresoras y «no administrados»).
    _TIPOS_RED = (("Computer", "ComputerType", "computertypes_id"), ("NetworkEquipment", "NetworkEquipmentType", "networkequipmenttypes_id"),
                  ("Printer", "PrinterType", "printertypes_id"), ("Phone", "PhoneType", "phonetypes_id"),
                  ("Peripheral", "PeripheralType", "peripheraltypes_id"), ("Unmanaged", None, None))

    def inventario_por_ip(self, entity_id) -> dict[str, dict]:
        """Lo que GLPI sabe de cada IP de la entidad: {ip: {nombre, itemtype, tipo, fabricante, mac, id}}.

        Cruza IPAddress → NetworkName → NetworkPort → equipo (todas las listas en bloque, cacheadas). Cubre lo que reportan
        el GLPI Agent (computadoras) y su descubrimiento de red (equipos de red, impresoras, «Unmanaged»).
        ⚠ Los itemtypes de red pueden variar con la versión/plugin de GLPI: si alguno no responde se ignora."""
        if self.demo:
            return {k: dict(v) for k, v in _DEMO_INV_IP.items()}
        if entity_id in (None, ""):
            return {}

        def listar(clase: str) -> list[dict]:
            try:
                r = self._get_cacheado(f"/{clase}", params={"range": "0-4999"})
            except AdapterError:
                return []
            return [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []

        redes = {str(n.get("id")): n for n in listar("NetworkName")}
        puertos = {str(p.get("id")): p for p in listar("NetworkPort")}
        ips: dict[str, tuple] = {}
        for a in listar("IPAddress"):
            ip = (a.get("name") or "").strip()
            nn = redes.get(str(a.get("items_id")))
            pt = puertos.get(str(nn.get("items_id"))) if nn else None
            if ip and pt and str(pt.get("entities_id", entity_id)) == str(entity_id):
                ips[ip] = (pt.get("itemtype"), str(pt.get("items_id")), (pt.get("mac") or "").lower())
        if not ips:
            return {}
        fab = self._nombres("Manufacturer")
        items: dict[tuple, dict] = {}
        for clase, tipo_cls, campo in self._TIPOS_RED:
            tipos = self._nombres(tipo_cls) if tipo_cls else {}
            for x in listar(clase):
                if int(x.get("is_template") or 0) or int(x.get("is_deleted") or 0):
                    continue
                tipo = tipos.get(str(x.get(campo)), "") if campo else (x.get("item_type") or x.get("itemtype") or "")
                items[(clase, str(x.get("id")))] = {"nombre": x.get("name") or "", "itemtype": clase, "tipo": tipo,
                                                     "fabricante": fab.get(str(x.get("manufacturers_id")), ""), "id": str(x.get("id"))}
        salida = {}
        for ip, (it, iid, mac) in ips.items():
            d = items.get((it, iid))
            if d:
                salida[ip] = dict(d, mac=mac)
        return salida

    # -- usuarios de plataforma (técnicos / PM / administradores) ---------------

    # rol de iTiers → (nombre del perfil de GLPI, id por defecto de una instalación estándar)
    PERFILES = {"admin": ("Super-Admin", 4), "pm": ("Supervisor", 7), "tecnico": ("Technician", 6)}

    def _perfil_id(self, rol: str) -> int:
        nombre, por_defecto = self.PERFILES[rol]
        try:
            for p in self._get("/Profile", params={"range": "0-200"}) or []:
                if isinstance(p, dict) and (p.get("name") or "").strip().lower() == nombre.lower():
                    return int(p["id"])
        except AdapterError:
            pass
        return por_defecto

    def buscar_usuario(self, username: str) -> dict | None:
        if self.demo:
            return _DEMO_USUARIOS.get(username.lower())
        for u in self._get("/User", params={"range": "0-1999"}) or []:
            if isinstance(u, dict) and (u.get("name") or "").lower() == username.lower():
                return {"id": str(u["id"]), "activo": bool(int(u.get("is_active") or 0))}
        return None

    def _asignar_perfil(self, uid: str, rol: str, entidad: str | None = None) -> None:
        """Deja al usuario con UN solo perfil (el del rol). Sin `entidad`: sobre la entidad raíz y sus hijas
        (todos los clientes, presentes y futuros). Con `entidad`: solo sobre esa entidad (un cliente)."""
        try:
            for pu in self._get(f"/User/{uid}/Profile_User") or []:
                if isinstance(pu, dict) and pu.get("id") is not None:
                    self._delete(f"/Profile_User/{pu['id']}")
        except AdapterError:
            pass
        self._post("/Profile_User", {"input": {"users_id": int(uid), "profiles_id": self._perfil_id(rol),
                                               "entities_id": int(entidad) if entidad else 0,
                                               "is_recursive": 0 if entidad else 1}})

    def asegurar_usuario(self, username: str, password: str, email: str, nombre: str, rol: str,
                         entidad: str | None = None) -> tuple[str, str]:
        """Crea el usuario o, si ya existe, le fija clave, perfil y lo activa. → (id, 'creado'|'actualizado').
        `entidad`: limita el perfil a la entidad de un cliente (técnicos de Equipo Técnico)."""
        if self.demo:
            ya = username.lower() in _DEMO_USUARIOS
            _DEMO_USUARIOS[username.lower()] = {"id": str(700 + len(_DEMO_USUARIOS)), "activo": True}
            return _DEMO_USUARIOS[username.lower()]["id"], "actualizado" if ya else "creado"
        ex = self.buscar_usuario(username)
        if ex:
            self._put(f"/User/{ex['id']}", {"input": {"password": password, "password2": password, "is_active": 1}})
            self._asignar_perfil(ex["id"], rol, entidad)
            return ex["id"], "actualizado"
        partes = (nombre or username).split(" ", 1)
        r = self._post("/User", {"input": {
            "name": username, "password": password, "password2": password, "is_active": 1,
            "firstname": partes[0], "realname": partes[1] if len(partes) > 1 else "",
            "_useremails": [email], "_profiles_id": self._perfil_id(rol),
            "_entities_id": int(entidad) if entidad else 0, "_is_recursive": 0 if entidad else 1}})
        uid = str(r["id"] if isinstance(r, dict) else r[0]["id"])
        return uid, "creado"

    def fijar_password_usuario(self, uid: str, password: str) -> None:
        if not self.demo:
            self._put(f"/User/{uid}", {"input": {"password": password, "password2": password}})

    def cambiar_rol_usuario(self, uid: str, rol: str) -> None:
        if not self.demo:
            self._asignar_perfil(uid, rol)

    def activar_usuario(self, uid: str, activo: bool) -> None:
        if not self.demo:
            self._put(f"/User/{uid}", {"input": {"is_active": 1 if activo else 0}})

    def eliminar_usuario(self, uid: str) -> None:
        if not self.demo:
            self._delete(f"/User/{uid}", params={"force_purge": 1})

    def salud_cis(self, ids: list[str]) -> dict[str, dict]:
        """Discos y antivirus que el GLPI Agent inventarió, por id de Computer.

        Dos consultas en bloque (no una por equipo): /Item_Disk y /ItemAntivirus (en GLPI < 10.0.x
        el antivirus era /ComputerAntivirus, con `computers_id`). tamaños de disco en MB.
        ⚠ Es lo del último inventario del agente (suele ser diario), no tiempo real."""
        quiere = {str(i) for i in ids}
        salida: dict[str, dict] = {i: {"discos": [], "antivirus": [], "inventariado": False} for i in quiere}
        if self.demo:
            for i in quiere:
                d = _DEMO_SALUD.get(i)
                if d:
                    salida[i] = {**d, "inventariado": True}
            return salida
        if not quiere:
            return salida

        def listar(clase: str) -> list[dict]:
            try:
                r = self._get_cacheado(f"/{clase}", params={"range": "0-4999"})
            except AdapterError as e:
                if "RANGE_EXCEED_TOTAL" in str(e):
                    return []
                raise
            return [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []

        for d in listar("Item_Disk"):
            i = str(d.get("items_id"))
            if i in quiere and (d.get("itemtype") or "Computer") == "Computer":
                salida[i]["inventariado"] = True
                salida[i]["discos"].append({
                    "nombre": d.get("mountpoint") or d.get("name") or d.get("device") or "?",
                    "total_mb": int(d.get("totalsize") or 0), "libre_mb": int(d.get("freesize") or 0)})
        av: list[dict] = []
        for clase in ("ItemAntivirus", "ComputerAntivirus"):
            try:
                av = listar(clase)
                break
            except AdapterError:
                continue
        for a in av:
            i = str(a.get("items_id") if a.get("items_id") is not None else a.get("computers_id"))
            if i in quiere:
                salida[i]["inventariado"] = True
                salida[i]["antivirus"].append({
                    "nombre": a.get("name") or "Antivirus", "activo": bool(int(a.get("is_active") or 0)),
                    "actualizado": bool(int(a.get("is_uptodate") or 0))})
        return salida

    def _criticidad_id(self, nombre: str) -> int:
        """Id del valor de business criticity en GLPI (lo crea si no existe)."""
        if self.demo:
            return 900 + (abs(hash(nombre)) % 99)
        try:
            for x in self._get(f"/{IT_BUSINESSCRIT}", params={"range": "0-200"}) or []:
                if isinstance(x, dict) and (x.get("name") or "") == nombre:
                    return int(x["id"])
        except AdapterError:
            pass
        cid = self._id_de(self._post(f"/{IT_BUSINESSCRIT}", {"input": {"name": nombre}}))
        if cid is None:
            raise AdapterError("GLPI", "no se pudo crear el valor de criticidad")
        return int(cid)

    def fijar_criticidad(self, itemtype: str, items_id: str, criticidad: str) -> dict:
        """Escribe la criticidad del CI en GLPI (campo businesscriticities_id). Es la
        fuente que lee el agente de borde para el techo de autonomía."""
        nombre = CRITICIDADES.get(criticidad)
        if not nombre:
            raise AdapterError("GLPI", f"criticidad inválida: {criticidad}")
        if self.demo:
            for c in _DEMO_CIS:
                if c["itemtype"] == itemtype and str(c["id"]) == str(items_id):
                    c["criticidad"] = nombre
            return {"ok": True, "criticidad": nombre}
        crit_id = self._criticidad_id(nombre)
        self._put(f"/{itemtype}/{items_id}",
                  {"input": {"id": int(items_id), "businesscriticities_id": crit_id}})
        return {"ok": True, "criticidad": nombre}

    # -- tickets -------------------------------------------------------------

    def listar_tickets(self, entity_id: int | None = None, limit: int = 100) -> list[dict]:
        if self.demo:
            t = [{**x, "status": _DEMO_ESTADOS.get(x["id"], x["status"])} for x in list(_DEMO_TICKETS_EXTRA.values()) + list(_DEMO_TICKETS)]
            if entity_id is not None:
                t = [x for x in t if x["entities_id"] == entity_id]
            return t
        # GLPI entrega /Ticket por id ASCENDENTE y `range` corta desde el principio: pedir solo «los primeros N» deja afuera, en cuanto hay más
        # de N tickets, justamente los NUEVOS (bug: «creo un ticket y no aparece»). Además GLPI 11 (api.php/v1) valida `sort` distinto que
        # GLPI 10. Para no depender de eso se lee TODO en bloques (el volumen es chico) y se ordena y se corta acá.
        datos = self._tickets_todos()
        if entity_id is not None:
            datos = [t for t in datos if str(t.get("entities_id")) == str(entity_id)]
        datos.sort(key=lambda t: int(t.get("id", 0) or 0), reverse=True)
        return datos[:limit]

    _BLOQUE_TICKETS = 500
    _MAX_TICKETS = 5000

    def _tickets_todos(self) -> list[dict]:
        out: list[dict] = []
        desde = 0
        while desde < self._MAX_TICKETS:
            hasta = desde + self._BLOQUE_TICKETS - 1
            try:
                datos = self._get_cacheado("/Ticket", params={"range": f"{desde}-{hasta}"})
            except AdapterError as e:
                # Sin tickets (o el rango ya pasó el total): GLPI responde 400 ERROR_RANGE_EXCEED_TOTAL.
                if "RANGE_EXCEED_TOTAL" in str(e):
                    break
                raise
            if not isinstance(datos, list) or not datos:
                break
            out.extend(datos)
            if len(datos) < self._BLOQUE_TICKETS:
                break
            desde = hasta + 1
        if len(out) >= self._MAX_TICKETS:
            log.warning("GLPI: se leyeron %s tickets (tope); los más viejos pueden faltar", self._MAX_TICKETS)
        return out

    def tecnico_de_ticket(self, ticket_id: int) -> str:
        """Técnico(s) asignado(s) a un ticket.

        El asignado no es un campo del ticket: es un actor (Ticket_User con
        type=2). Se leen los actores y se devuelven los nombres de los de tipo 2.
        """
        if self.demo:
            return _DEMO_TECNICOS.get(ticket_id, "")
        try:
            recs = self._get(f"/Ticket/{ticket_id}/Ticket_User", params={"expand_dropdowns": "true"})
        except AdapterError:
            return ""
        if not isinstance(recs, list):
            return ""
        nombres: list[str] = []
        for r in recs:
            if str(r.get("type")) != "2":  # 1=solicitante, 2=asignado, 3=observador
                continue
            u = r.get("users_id")
            if u in (None, "", 0, "0"):
                continue
            if isinstance(u, str) and not u.isdigit():
                nombres.append(u)  # expand_dropdowns ya trajo el nombre
            else:
                nombres.append(self._nombre_usuario(int(u)))
        return ", ".join(n for n in nombres if n)

    def _nombre_usuario(self, uid: int) -> str:
        if uid in self._users_cache:
            return self._users_cache[uid]
        nombre = str(uid)
        try:
            u = self._get(f"/User/{uid}")
            full = " ".join(p for p in [u.get("realname") or "", u.get("firstname") or ""] if p).strip()
            nombre = full or u.get("name") or str(uid)
        except AdapterError:
            pass
        self._users_cache[uid] = nombre
        return nombre

    def ver_ticket(self, ticket_id: int) -> dict:
        if self.demo:
            if ticket_id in _DEMO_TICKETS_EXTRA:
                return {**_DEMO_TICKETS_EXTRA[ticket_id], "status": _DEMO_ESTADOS.get(ticket_id, _DEMO_TICKETS_EXTRA[ticket_id]["status"])}
            for t in _DEMO_TICKETS:
                if t["id"] == ticket_id:
                    return {**t, "status": _DEMO_ESTADOS.get(ticket_id, t["status"]), "content": "Detalle de ejemplo (modo demo)."}
            raise AdapterError("GLPI", f"ticket {ticket_id} no encontrado (demo)")
        return self._get(f"/Ticket/{ticket_id}")

    def crear_ticket(self, titulo: str, contenido: str, entity_id: int, priority: int = 3) -> int:
        if self.demo:
            tid = 2001 + len(_DEMO_TICKETS_EXTRA)
            _DEMO_TICKETS_EXTRA[tid] = {
                "id": tid, "name": titulo, "status": 1, "priority": priority,
                "entities_id": entity_id, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "content": contenido or "(sin descripción)",
            }
            return tid
        resp = self._post(
            "/Ticket",
            {"input": {"name": titulo, "content": contenido, "entities_id": entity_id, "priority": priority}},
        )
        if isinstance(resp, list):
            resp = resp[0] if resp else {}
        nuevo = resp.get("id")
        if nuevo is None:
            raise AdapterError("GLPI", f"crear_ticket sin id en respuesta: {resp}")
        return int(nuevo)

    def agregar_seguimiento(self, ticket_id: int, contenido: str, privado: bool = False, users_id: int | None = None) -> None:
        """Suma un seguimiento al ticket: la respuesta del solicitante (canales) o de un técnico (privado = nota interna)."""
        if self.demo:
            _DEMO_SEG.setdefault(ticket_id, []).append({
                "id": len(_DEMO_SEG.get(ticket_id, [])) + 1, "content": contenido, "autor": f"usuario {users_id}" if users_id else "solicitante",
                "fecha": datetime.now().strftime("%Y-%m-%d %H:%M"), "privado": privado})
            return
        entrada = {"itemtype": "Ticket", "items_id": ticket_id, "content": contenido, "is_private": 1 if privado else 0}
        if users_id:
            entrada["users_id"] = users_id
        self._post("/ITILFollowup", {"input": entrada})

    def seguimientos(self, ticket_id: int) -> list[dict]:
        """Conversación del ticket (seguimientos), del más viejo al más nuevo."""
        if self.demo:
            return list(_DEMO_SEG.get(ticket_id, []))
        try:
            datos = self._get(f"/Ticket/{ticket_id}/ITILFollowup")
        except AdapterError:
            return []
        salida = []
        for r in datos if isinstance(datos, list) else []:
            uid = int(r.get("users_id") or 0)
            salida.append({"id": r.get("id"), "content": r.get("content") or "", "autor": self._nombre_usuario(uid) if uid else "",
                           "fecha": str(r.get("date_creation") or r.get("date") or "")[:16], "privado": bool(int(r.get("is_private") or 0))})
        salida.sort(key=lambda x: (x["fecha"], x["id"] or 0))
        return salida

    def cambiar_estado(self, ticket_id: int, accion: str, solucion: str = "") -> None:
        """accion: en_curso | pendiente | resolver (requiere solución) | cerrar | reabrir."""
        if accion not in ("en_curso", "pendiente", "resolver", "cerrar", "reabrir"):
            raise AdapterError("GLPI", f"acción de estado desconocida: {accion}")
        destino = {"en_curso": 2, "pendiente": 4, "resolver": 5, "cerrar": 6, "reabrir": 2}[accion]
        if self.demo:
            _DEMO_ESTADOS[ticket_id] = destino
            if accion == "resolver":
                _DEMO_SOLUCIONES[ticket_id] = solucion
            return
        if accion == "resolver":
            # La solución es un objeto aparte: al agregarla GLPI pasa el ticket a «Resuelto» por sí mismo.
            self._post("/ITILSolution", {"input": {"itemtype": "Ticket", "items_id": ticket_id, "content": solucion}})
            return
        self._put(f"/Ticket/{ticket_id}", {"input": {"id": ticket_id, "status": destino}})

    def listar_tareas(self, limit: int = 20000) -> list[dict]:
        """Tareas de tickets con su tiempo (`actiontime` en segundos) y quién las hizo."""
        if self.demo:
            return list(_DEMO_TAREAS)
        datos: list = []
        desde = 0
        while desde < limit:                      # en bloques: un solo range=0-N dejaría afuera las tareas más nuevas
            hasta = min(desde + 999, limit - 1)
            try:
                bloque = self._get("/TicketTask", params={"range": f"{desde}-{hasta}"})
            except AdapterError as e:
                if "RANGE_EXCEED_TOTAL" in str(e):
                    break
                raise
            if not isinstance(bloque, list) or not bloque:
                break
            datos.extend(bloque)
            if len(bloque) < hasta - desde + 1:
                break
            desde = hasta + 1
        salida = []
        for r in datos if isinstance(datos, list) else []:
            salida.append({"tickets_id": int(r.get("tickets_id") or 0), "actiontime": int(r.get("actiontime") or 0),
                           "users_id_tech": int(r.get("users_id_tech") or 0),
                           "date": str(r.get("date") or r.get("date_creation") or ""), "content": r.get("content") or ""})
        return salida

    def tareas_de_ticket(self, ticket_id: int) -> list[dict]:
        if self.demo:
            return [t for t in _DEMO_TAREAS if t["tickets_id"] == ticket_id]
        try:
            datos = self._get(f"/Ticket/{ticket_id}/TicketTask")
        except AdapterError:
            return []
        return [{"tickets_id": ticket_id, "actiontime": int(r.get("actiontime") or 0),
                 "users_id_tech": int(r.get("users_id_tech") or 0),
                 "date": str(r.get("date") or r.get("date_creation") or ""), "content": r.get("content") or ""}
                for r in (datos if isinstance(datos, list) else [])]

    def registrar_tarea(self, ticket_id: int, segundos: int, contenido: str, users_id_tech: int) -> None:
        """Suma una tarea con tiempo a un ticket (así se cuentan las horas por cliente)."""
        if self.demo:
            _DEMO_TAREAS.append({"tickets_id": ticket_id, "actiontime": segundos, "users_id_tech": users_id_tech,
                                 "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "content": contenido})
            return
        self._post("/TicketTask", {"input": {"tickets_id": ticket_id, "content": contenido or "Trabajo registrado",
                                             "actiontime": segundos, "users_id_tech": users_id_tech, "state": 2}})

    def nombre_usuario(self, uid: int) -> str:
        return self._nombre_usuario(uid) if not self.demo else f"usuario {uid}"

    def _asignados(self, ticket_id: int) -> list[dict]:
        """Actores de tipo 2 (asignado) del ticket, con su id de Ticket_User y el users_id numérico."""
        try:
            recs = self._get(f"/Ticket/{ticket_id}/Ticket_User")
        except AdapterError:
            return []
        return [r for r in (recs if isinstance(recs, list) else []) if str(r.get("type")) == "2"]

    def asignar_ticket(self, ticket_id: int, users_id: int, reemplazar: bool = False) -> None:
        """Asigna el ticket a un usuario (actor tipo 2 vía Ticket_User). Es idempotente: si ya es
        el asignado no hace nada (GLPI rechaza el duplicado con ERROR_GLPI_ADD). Con `reemplazar`,
        quita antes a los demás asignados (reasignación del PM)."""
        if self.demo:
            return
        actuales = self._asignados(ticket_id)
        if reemplazar:
            for r in actuales:
                if str(r.get("users_id")) != str(users_id) and r.get("id"):
                    self._delete(f"/Ticket_User/{r['id']}")
        if any(str(r.get("users_id")) == str(users_id) for r in actuales):
            return
        try:
            self._post("/Ticket_User", {"input": {"tickets_id": ticket_id, "users_id": users_id, "type": 2}})
        except AdapterError:
            if any(str(r.get("users_id")) == str(users_id) for r in self._asignados(ticket_id)):
                return                              # se asignó entre tanto
            raise


_MARCA_CSS = Path(__file__).resolve().parent.parent / "deploy_templates" / "glpi-marca.css"
_MARCA_ID = "/* itiers-marca v1 */"
_RE_MARCA = re.compile(r"/\* itiers-marca v\d+ \*/.*?/\* /itiers-marca \*/\s*", re.S)


def cliente(cfg) -> GLPIClient:
    return GLPIClient(cfg)
