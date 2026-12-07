"""Despliegue desatendido de Windows con Ventoy: arma el paquete que se copia al pendrive.

El técnico trae su ISO oficial de Windows 11 (la licencia es del cliente) y la consola le genera, por cliente:
  - ventoy/ventoy.json                         enlaza la ISO con la plantilla de instalación desatendida
  - ventoy/script/itier-<cliente>-win11.xml    autounattend.xml: idioma, particiones, cuenta local, OOBE y, al primer
                                               inicio de sesión, baja e instala los agentes de iTiers del cliente
  - LEEME.txt                                  cómo usarlo y qué verificar

⚠ La plantilla BORRA EL DISCO 0 sin preguntar. La clave de administrador local viaja en texto claro dentro del XML
(así lo exige Windows): se pide al generar, NO se guarda ni se audita, es temporal y se obliga a cambiarla en el primer
inicio de sesión. El instalador de los agentes se baja con un enlace de iTiers que vence y tiene un tope de usos.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from xml.sax.saxutils import escape

from . import ServiceError

_RE_ISO = re.compile(r"^[A-Za-z0-9._ -]{1,80}\.iso$", re.IGNORECASE)
_RE_IMAGEN = re.compile(r"^[A-Za-z0-9 ._()-]{3,60}$")
_RE_USUARIO = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{2,19}$")
_RE_PREFIJO = re.compile(r"^[A-Za-z0-9-]{0,8}$")
_RE_CLAVE_WIN = re.compile(r"^[A-Z0-9]{5}(-[A-Z0-9]{5}){4}$")
_RESERVADOS = {"administrator", "administrador", "guest", "invitado", "system", "defaultaccount", "wdagutilityaccount"}

MODOS = {"usb": "Pendrive con Ventoy", "red": "Por la red (servidor PXE local con iVentoy)"}
IDIOMAS_UI = {"es-ES": "Español (España)", "es-MX": "Español (México)", "en-US": "Inglés (Estados Unidos)"}
MIN_CLAVE = 12


@dataclass
class Opciones:
    iso: str = "Win11_Spanish_x64.iso"
    imagen: str = "Windows 11 Pro"
    idioma_ui: str = "es-ES"
    usuario: str = "itieradmin"
    clave: str = ""
    prefijo: str = ""
    clave_windows: str = ""
    saltar_requisitos: bool = False
    instalar_itiers: bool = True
    confirma_borrado: bool = False
    modo: str = "usb"        # usb = pendrive con Ventoy · red = servidor PXE local (iVentoy)


def validar(o: Opciones) -> Opciones:
    """Normaliza y valida lo que escribió el técnico. Lanza ServiceError con un mensaje claro."""
    o.iso = (o.iso or "").strip()
    o.imagen = (o.imagen or "").strip()
    o.usuario = (o.usuario or "").strip()
    o.prefijo = (o.prefijo or "").strip().upper()
    o.clave_windows = (o.clave_windows or "").strip().upper()
    if o.modo not in MODOS:
        raise ServiceError("Modo de despliegue desconocido.")
    if not o.confirma_borrado:
        raise ServiceError("Confirmá que entendés que la instalación borra el disco 0 del equipo.")
    if not _RE_ISO.match(o.iso):
        raise ServiceError("El nombre de la ISO no es válido (solo letras, números, punto, guion y espacio; termina en .iso).")
    if not _RE_IMAGEN.match(o.imagen):
        raise ServiceError("El nombre de la edición de Windows no es válido (por ejemplo «Windows 11 Pro»).")
    if o.idioma_ui not in IDIOMAS_UI:
        raise ServiceError("Idioma de la imagen desconocido.")
    if not _RE_USUARIO.match(o.usuario) or o.usuario.lower() in _RESERVADOS:
        raise ServiceError("El usuario administrador local no es válido: 3 a 20 caracteres, empieza con letra, y no puede ser «Administrator».")
    if not _RE_PREFIJO.match(o.prefijo):
        raise ServiceError("El prefijo del nombre del equipo admite hasta 8 letras, números o guiones.")
    if o.clave_windows and not _RE_CLAVE_WIN.match(o.clave_windows):
        raise ServiceError("La clave de producto de Windows debe tener el formato AAAAA-BBBBB-CCCCC-DDDDD-EEEEE (o dejala vacía).")
    clave = o.clave or ""
    if len(clave) < MIN_CLAVE or len(clave) > 64:
        raise ServiceError(f"La clave temporal del administrador local debe tener entre {MIN_CLAVE} y 64 caracteres.")
    if any(ord(c) < 32 or ord(c) == 127 for c in clave):
        raise ServiceError("La clave no puede tener caracteres de control.")
    if o.usuario.lower() in clave.lower():
        raise ServiceError("La clave no puede contener el nombre de usuario.")
    return o


def _xml(texto: str) -> str:
    return escape(texto, {'"': "&quot;", "'": "&apos;"})


def _ps(texto: str) -> str:
    """Un texto para ir entre comillas simples dentro de un comando de PowerShell."""
    return texto.replace("'", "''")


def comando_instalador(url_ps1: str) -> str:
    """Baja el instalador de iTiers (reintenta mientras la red se levanta) y lo ejecuta; deja un registro."""
    return (
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \""
        "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; "
        "New-Item -ItemType Directory -Force -Path $env:ProgramData\\iTier | Out-Null; "
        "$log=Join-Path $env:ProgramData 'iTier\\despliegue.log'; $s=$null; "
        f"for($i=0;$i -lt 40 -and -not $s;$i++){{ try{{ $s=(Invoke-WebRequest -UseBasicParsing -Uri '{_ps(url_ps1)}').Content }}catch{{ Start-Sleep -Seconds 15 }} }}; "
        "if(-not $s){ Add-Content $log ((Get-Date -Format s)+' No se pudo bajar el instalador de iTiers'); exit 1 }; "
        "Add-Content $log ((Get-Date -Format s)+' Instalador de iTiers descargado'); "
        "& ([scriptblock]::Create($s))\""
    )


def comando_renombrar(prefijo: str) -> str:
    """Nombre = prefijo + número de serie de la BIOS (limpio y de hasta 15 caracteres, el máximo de NetBIOS)."""
    return (
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \""
        "$sn=((Get-CimInstance Win32_BIOS).SerialNumber -replace '[^A-Za-z0-9]',''); "
        "if(-not $sn -or $sn -match '^(0+|Defaultstring|ToBeFilledByOEM|SystemSerialNumber)$'){ $sn=(-join ((48..57)+(65..90) | Get-Random -Count 6 | ForEach-Object {[char]$_})) }; "
        f"$n=('{_ps(prefijo)}-'+$sn).ToUpper(); if($n.Length -gt 15){{ $n=$n.Substring(0,15) }}; "
        "Rename-Computer -NewName $n -Force -ErrorAction SilentlyContinue\""
    )


def autounattend(o: Opciones, url_instalador: str = "") -> str:
    """El autounattend.xml (UEFI/GPT, borra el disco 0, cuenta local, sin pantallas, agentes de iTiers)."""
    ns = ('xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" '
          'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"')
    comp = 'processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS"'
    ui = o.idioma_ui

    saltar = ""
    if o.saltar_requisitos:
        cmds = [f"reg add HKLM\\SYSTEM\\Setup\\LabConfig /v {k} /t REG_DWORD /d 1 /f"
                for k in ("BypassTPMCheck", "BypassSecureBootCheck", "BypassRAMCheck", "BypassCPUCheck")]
        saltar = "<RunSynchronous>" + "".join(
            f'<RunSynchronousCommand wcm:action="add"><Order>{i}</Order><Path>{_xml(c)}</Path></RunSynchronousCommand>'
            for i, c in enumerate(cmds, 1)) + "</RunSynchronous>"

    clave_prod = (f"<ProductKey><Key>{_xml(o.clave_windows)}</Key><WillShowUI>OnError</WillShowUI></ProductKey>"
                  if o.clave_windows else "")

    pasos: list[tuple[str, str]] = []
    if o.prefijo:
        pasos.append(("Nombre del equipo (prefijo + serie)", comando_renombrar(o.prefijo)))
    if o.instalar_itiers and url_instalador:
        pasos.append(("Instalar agentes de iTiers", comando_instalador(url_instalador)))
    pasos.append(("Exigir cambio de clave del administrador local", f"net user \"{o.usuario}\" /logonpasswordchg:yes"))
    if o.prefijo or (o.instalar_itiers and url_instalador):
        pasos.append(("Reiniciar para aplicar el nombre", 'shutdown /r /t 60 /c "iTiers: finalizando la instalacion"'))
    first_logon = "".join(
        f'<SynchronousCommand wcm:action="add"><Order>{i}</Order><Description>{_xml(d)}</Description>'
        f"<CommandLine>{_xml(c)}</CommandLine><RequiresUserInput>false</RequiresUserInput></SynchronousCommand>"
        for i, (d, c) in enumerate(pasos, 1))

    return f"""<?xml version="1.0" encoding="utf-8"?>
<!-- Generado por la consola de iTiers. BORRA EL DISCO 0 sin preguntar. Contiene una clave temporal en texto claro: no lo compartas. -->
<unattend xmlns="urn:schemas-microsoft-com:unattend">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-International-Core-WinPE" {comp} {ns}>
      <SetupUILanguage><UILanguage>{ui}</UILanguage></SetupUILanguage>
      <InputLocale>es-AR</InputLocale>
      <SystemLocale>es-AR</SystemLocale>
      <UILanguage>{ui}</UILanguage>
      <UserLocale>es-AR</UserLocale>
    </component>
    <component name="Microsoft-Windows-Setup" {comp} {ns}>
      {saltar}
      <DiskConfiguration>
        <WillShowUI>OnError</WillShowUI>
        <Disk wcm:action="add">
          <DiskID>0</DiskID>
          <WillWipeDisk>true</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add"><Order>1</Order><Type>EFI</Type><Size>260</Size></CreatePartition>
            <CreatePartition wcm:action="add"><Order>2</Order><Type>MSR</Type><Size>16</Size></CreatePartition>
            <CreatePartition wcm:action="add"><Order>3</Order><Type>Primary</Type><Extend>true</Extend></CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add"><Order>1</Order><PartitionID>1</PartitionID><Format>FAT32</Format><Label>Sistema</Label></ModifyPartition>
            <ModifyPartition wcm:action="add"><Order>2</Order><PartitionID>2</PartitionID></ModifyPartition>
            <ModifyPartition wcm:action="add"><Order>3</Order><PartitionID>3</PartitionID><Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter></ModifyPartition>
          </ModifyPartitions>
        </Disk>
      </DiskConfiguration>
      <ImageInstall>
        <OSImage>
          <InstallTo><DiskID>0</DiskID><PartitionID>3</PartitionID></InstallTo>
          <InstallFrom><MetaData wcm:action="add"><Key>/IMAGE/NAME</Key><Value>{_xml(o.imagen)}</Value></MetaData></InstallFrom>
          <WillShowUI>OnError</WillShowUI>
        </OSImage>
      </ImageInstall>
      <UserData><AcceptEula>true</AcceptEula>{clave_prod}</UserData>
    </component>
  </settings>
  <settings pass="specialize">
    <component name="Microsoft-Windows-Shell-Setup" {comp} {ns}>
      <ComputerName>*</ComputerName>
      <TimeZone>Argentina Standard Time</TimeZone>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-International-Core" {comp} {ns}>
      <InputLocale>es-AR</InputLocale>
      <SystemLocale>es-AR</SystemLocale>
      <UILanguage>{ui}</UILanguage>
      <UserLocale>es-AR</UserLocale>
    </component>
    <component name="Microsoft-Windows-Shell-Setup" {comp} {ns}>
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideLocalAccountScreen>true</HideLocalAccountScreen>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE>
        <ProtectYourPC>3</ProtectYourPC>
      </OOBE>
      <UserAccounts>
        <LocalAccounts>
          <LocalAccount wcm:action="add">
            <Name>{_xml(o.usuario)}</Name>
            <Group>Administrators</Group>
            <DisplayName>Administrador iTiers</DisplayName>
            <Password><Value>{_xml(o.clave)}</Value><PlainText>true</PlainText></Password>
          </LocalAccount>
        </LocalAccounts>
      </UserAccounts>
      <AutoLogon>
        <Enabled>true</Enabled>
        <LogonCount>1</LogonCount>
        <Username>{_xml(o.usuario)}</Username>
        <Password><Value>{_xml(o.clave)}</Value><PlainText>true</PlainText></Password>
      </AutoLogon>
      <FirstLogonCommands>{first_logon}</FirstLogonCommands>
    </component>
  </settings>
</unattend>
"""


def ventoy_json(o: Opciones, slug: str) -> str:
    cfg: dict = {"auto_install": [{"image": f"/ISO/{o.iso}", "template": [f"/ventoy/script/{nombre_plantilla(slug)}"]}]}
    if o.saltar_requisitos:
        cfg["control"] = [{"VTOY_WIN11_BYPASS_CHECK": "1"}]
    return json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"


def nombre_plantilla(slug: str) -> str:
    return f"itier-{re.sub(r'[^a-z0-9-]', '', slug.lower())}-win11.xml"


def leeme(o: Opciones, cli_nombre: str, slug: str, con_itiers: bool, vence: str) -> str:
    return f"""PAQUETE DE DESPLIEGUE DESATENDIDO — {cli_nombre}
Generado por la consola de iTiers. LEER ANTES DE USAR.

⚠ ADVERTENCIAS
  * Esta instalación BORRA EL DISCO 0 DEL EQUIPO sin preguntar. Usala solo en equipos que se van a reinstalar.
  * El archivo ventoy/script/{nombre_plantilla(slug)} contiene la clave temporal del administrador local
    ({o.usuario}) en texto claro. Guardá el pendrive y borrá el archivo cuando termines la tanda.
  * La clave se exige cambiar en el primer inicio de sesión. No se guardó en la consola.
  * La licencia de Windows es del cliente: esta herramienta no la crea ni la elude.

CÓMO USARLO
  1. Instalá Ventoy en el pendrive (ventoy.net, versión reciente; en Ventoy2Disk elegí GPT para equipos UEFI).
  2. Copiá la carpeta «ventoy» de este paquete a la raíz del pendrive. Si ya existía ventoy/ventoy.json, no lo
     reemplaces: sumá a su lista «auto_install» el elemento de este paquete.
  3. Copiá la ISO oficial de Windows a la carpeta ISO del pendrive con el nombre exacto: ISO/{o.iso}
  4. Arrancá el equipo desde el pendrive, elegí la ISO y, cuando Ventoy pregunte, elegí «Boot with auto installation
     template». Es una decisión consciente: si no elegís la plantilla, la instalación es manual.
  5. Esperá. Al terminar el equipo inicia sesión una vez con la cuenta local «{o.usuario}», {'instala los agentes de iTiers (inventario, soporte remoto), ' if con_itiers else ''}{'ajusta el nombre y ' if o.prefijo else ''}reinicia solo.

QUÉ HACE LA PLANTILLA
  * Idioma {IDIOMAS_UI[o.idioma_ui]}, teclado y región de Argentina, zona horaria de Argentina.
  * Edición a instalar: «{o.imagen}» (el nombre exacto de la imagen que trae la ISO).
  * Particiones UEFI/GPT: EFI 260 MB, MSR 16 MB y el resto para Windows (C:). No sirve para BIOS clásico.
  * Cuenta local administradora «{o.usuario}» y sin pantallas de cuenta Microsoft ni de privacidad.
  * Nombre del equipo: {'«' + o.prefijo + '-<número de serie>»' if o.prefijo else 'automático (Windows elige uno al azar)'}.
  * {'Se saltean los requisitos de TPM, Secure Boot, RAM y CPU de Windows 11 (solo para hardware no compatible).' if o.saltar_requisitos else 'Se respetan los requisitos de hardware de Windows 11.'}
{'  * Los agentes de iTiers se bajan de un enlace que vence el ' + vence + ' y tiene un tope de usos; si se agota, generá otro paquete.' if con_itiers else '  * No instala los agentes de iTiers.'}

SI ALGO FALLA
  * Se detiene pidiendo la clave de producto: ingresá la del cliente, o generá el paquete con la clave de Windows.
  * No encuentra la edición: abrí la ISO con install.wim/ESD y copiá el nombre exacto de la imagen (por ejemplo «Windows 11 Pro»).
  * Registro del primer inicio de sesión: C:\\ProgramData\\iTier\\despliegue.log e instalador.log.

PROBALO PRIMERO en una máquina virtual (VirtualBox, VMware o Hyper-V) antes de usarlo en un equipo del cliente.
Esta plantilla no se probó en equipos reales de ustedes: las opciones de Ventoy y de Windows Setup cambian entre versiones.
"""


def leeme_red(o: Opciones, cli_nombre: str, slug: str, con_itiers: bool, vence: str) -> str:
    return f"""DESPLIEGUE DESATENDIDO POR LA RED (PXE con iVentoy) — {cli_nombre}
Generado por la consola de iTiers. LEER ANTES DE USAR.

⚠ ADVERTENCIAS
  * Cada equipo que arranque por la red y elija esta plantilla PIERDE EL DISCO 0 sin preguntar. Un servidor PXE
    abierto en una red con equipos en producción es un riesgo: dejá el arranque por red apagado en la BIOS de los equipos
    que NO se van a reinstalar, y apagá el servicio PXE cuando termines la tanda.
  * {nombre_plantilla(slug)} contiene la clave temporal del administrador local ({o.usuario}) en texto claro. Guardalo solo
    en el servidor de despliegue y borralo al terminar. La clave se obliga a cambiar en el primer inicio de sesión.
  * La licencia de Windows es del cliente: esta herramienta no la crea ni la elude.
  * LICENCIA DE iVENTOY: la edición gratuita NO permite uso comercial (y limita la cantidad de equipos). Un proveedor de TI
    necesita la edición Pro. Confirmá las condiciones vigentes en iventoy.com antes de usarlo con un cliente.

QUÉ HACE FALTA EN LA RED DEL CLIENTE
  * Un equipo o máquina virtual que quede ENCENDIDO en la misma red (mismo segmento) que los equipos a instalar, con IP fija:
    Windows o Linux x86_64, con unos 8 GB de espacio libre por cada ISO. Si es Linux con Docker, el contenedor debe usar
    la red del equipo (network_mode: host); un PXE detrás de NAT no funciona.
  * iVentoy instalado en ese equipo (descarga desde iventoy.com). Abrí su panel web y elegí cómo conviven con el DHCP:
      - Si el router/servidor del cliente ya entrega IPs y NO se puede tocar: modo «Proxy» o «ProxyNet» (iVentoy solo agrega
        el arranque por red, el DHCP existente sigue entregando las IPs).
      - Si querés que iVentoy entregue las IPs: modo servidor DHCP propio (apagá el otro: dos DHCP en una red la rompen).
  * El firewall del equipo debe dejar pasar los puertos de iVentoy (DHCP/proxyDHCP, TFTP, HTTP y el panel). Los puertos exactos
    están en la documentación de iVentoy de la versión que instales.
  * Los equipos a instalar: arranque por red (PXE) habilitado en la BIOS/UEFI.

CÓMO USARLO
  1. Copiá la ISO oficial de Windows (nombre sugerido: {o.iso}) a la carpeta de ISOs de iVentoy.
  2. En el panel de iVentoy, en la sección de instalación automática (Auto Install), agregá como plantilla el archivo
     iventoy/{nombre_plantilla(slug)} de este paquete y asociala a esa ISO. (Los nombres exactos de los menús cambian
     con la versión: guiate por la documentación de iVentoy.)
  3. Arrancá un equipo por la red, elegí la ISO y la plantilla automática. Instala, crea la cuenta local
     «{o.usuario}», {'instala los agentes de iTiers (inventario, soporte remoto), ' if con_itiers else ''}{'ajusta el nombre y ' if o.prefijo else ''}reinicia solo.

QUÉ HACE LA PLANTILLA
  * Idioma {IDIOMAS_UI[o.idioma_ui]}, teclado/región y zona horaria de Argentina. Edición: «{o.imagen}».
  * UEFI/GPT: EFI 260 MB, MSR 16 MB y el resto para Windows (C:). Solo para equipos UEFI.
  * Cuenta local «{o.usuario}», sin cuenta Microsoft ni pantallas de privacidad.
  * Nombre del equipo: {'«' + o.prefijo + '-<serie>»' if o.prefijo else 'automático'}.
  * {'Se saltean los requisitos de Windows 11 (TPM, Secure Boot, RAM, CPU).' if o.saltar_requisitos else 'Se respetan los requisitos de hardware de Windows 11.'}
{'  * Los agentes de iTiers se bajan de un enlace que vence el ' + vence + ' y tiene tope de usos; los equipos necesitan salida a internet al primer inicio.' if con_itiers else '  * No instala los agentes de iTiers.'}

ALTERNATIVA SIN LICENCIA DE iVENTOY
  Un servidor PXE propio con herramientas libres (dnsmasq + iPXE + WinPE) también es posible, pero hay que armarlo y mantenerlo:
  los controladores de red dentro de WinPE son el punto más frágil. Consultá con iTiers.

PROBALO PRIMERO en una máquina virtual con red puente. Esta plantilla no se probó en equipos reales de ustedes.
"""


def paquete_zip(o: Opciones, cli: dict, url_instalador: str = "", vence: str = "") -> bytes:
    """El ZIP descargable: para pendrive, la carpeta ventoy/; por la red, la plantilla para iVentoy."""
    validar(o)
    slug = cli["slug"]
    con_itiers = bool(o.instalar_itiers and url_instalador)
    buf = io.BytesIO()
    if o.modo == "red":
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"iventoy/{nombre_plantilla(slug)}", autounattend(o, url_instalador if con_itiers else ""))
            z.writestr("LEEME.txt", leeme_red(o, cli["nombre"], slug, con_itiers, vence))
        return buf.getvalue()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ventoy/ventoy.json", ventoy_json(o, slug))
        z.writestr(f"ventoy/script/{nombre_plantilla(slug)}", autounattend(o, url_instalador if con_itiers else ""))
        z.writestr("LEEME.txt", leeme(o, cli["nombre"], slug, con_itiers, vence))
    return buf.getvalue()
