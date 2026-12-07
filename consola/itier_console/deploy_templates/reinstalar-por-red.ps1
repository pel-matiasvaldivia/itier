#Requires -RunAsAdministrator
<#
  iTiers - Reiniciar este equipo en modo PXE (arranque por red de UNA sola vez) para reinstalar Windows

  ATENCION: si el servidor de despliegue (iVentoy) esta configurado con instalacion desatendida, el equipo
  BORRA SU DISCO 0 y se reinstala sin preguntar. Sin copia de seguridad, los datos se pierden.

  Que hace
    1. Verifica que el equipo arranque en UEFI (con BIOS clasica este metodo no sirve).
    2. Busca en el firmware una entrada de arranque por red (PXE IPv4).
    3. Fija ESA entrada como proximo arranque, solo para el proximo reinicio (bcdedit bootsequence).
    4. Reinicia. Si el arranque por red no responde, el equipo vuelve a arrancar Windows normalmente.

  Uso (PowerShell como administrador, o desde MeshCentral "Ejecutar comandos")
      .\reinstalar-por-red.ps1 -SoloVerificar                          muestra las entradas de red; no cambia nada
      .\reinstalar-por-red.ps1 -Confirmo -Motivo "Ticket 1234"         fija el arranque por red y reinicia en 60 s
      shutdown /a                                                      cancela el reinicio mientras cuenta

  Opciones: -NoReiniciar (solo fija el arranque) -EsperaSeg 120 (segundos antes del reinicio)
  Requisitos: equipo UEFI con el arranque por red habilitado en la BIOS, servidor PXE encendido en la misma red,
  y un respaldo de los datos. Si el disco esta cifrado con BitLocker, guardar antes la clave de recuperacion.
  Registro: %ProgramData%\iTier\reinstalar.log
#>
param(
  [switch]$SoloVerificar,
  [switch]$Confirmo,
  [string]$Motivo = "",
  [switch]$NoReiniciar,
  [ValidateRange(15, 600)][int]$EsperaSeg = 60
)

$ErrorActionPreference = "Stop"
$LogDir = Join-Path $env:ProgramData "iTier"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir "reinstalar.log"

function Anotar([string]$Texto) {
  Add-Content -Path $Log -Value ("{0} {1}" -f (Get-Date -Format "s"), $Texto)
  Write-Host "[iTiers] $Texto"
}

# 1) Solo UEFI: con BIOS clasica no hay entradas de firmware que bcdedit pueda fijar.
$tipo = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control" -ErrorAction SilentlyContinue).PEFirmwareType
if ($tipo -ne 2) {
  Anotar "Este equipo no arranca en UEFI (tipo $tipo): no se puede fijar el arranque por red desde Windows. Use el pendrive o la herramienta del fabricante."
  exit 2
}

# 2) Entradas de firmware. Cada bloque de bcdedit tiene un {GUID} y una descripcion que pone el firmware.
$salida = (& bcdedit.exe /enum firmware | Out-String) -replace "`r", ""
$bloques = $salida -split "(?m)^\s*$" | Where-Object { $_ -match "\{[0-9a-fA-F-]{36}\}" }
$candidatas = @()
foreach ($b in $bloques) {
  $guid = [regex]::Match($b, "\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}").Value
  if (-not $guid) { continue }
  $texto = ($b -split "`n" | Where-Object { $_ -notmatch "^-+$" }) -join " "
  if ($texto -match "(?i)pxe|ipv4|network|ethernet|\blan\b|nic\b|\bred\b") {
    $puntos = 0
    if ($texto -match "(?i)pxe") { $puntos += 3 }
    if ($texto -match "(?i)ipv4") { $puntos += 2 }
    if ($texto -match "(?i)ipv6") { $puntos -= 3 }
    if ($texto -match "(?i)http") { $puntos -= 2 }     # arranque por HTTP, no PXE
    if ($texto -match "(?i)usb|wifi|wi-fi|wlan|wireless") { $puntos -= 4 }
    $candidatas += [pscustomobject]@{ Guid = $guid; Puntos = $puntos; Texto = ($texto -replace "\s+", " ").Trim() }
  }
}
$candidatas = @($candidatas | Sort-Object Puntos -Descending)

if ($candidatas.Count -eq 0) {
  Anotar "No hay una entrada de arranque por red en el firmware. Habilite el arranque por red (Network Stack / PXE) en la BIOS y vuelva a probar."
  exit 3
}
Write-Host "Entradas de arranque por red encontradas:"
$candidatas | ForEach-Object { Write-Host ("  {0}  [{1}]  {2}" -f $_.Guid, $_.Puntos, $_.Texto.Substring(0, [Math]::Min(110, $_.Texto.Length))) }
$elegida = $candidatas[0]

if ($SoloVerificar) { Anotar ("Verificacion: se usaria " + $elegida.Guid); exit 0 }

# 3) Salvaguardas: es destructivo, hace falta decirlo dos veces (-Confirmo y el motivo).
if (-not $Confirmo) {
  Anotar "Falta -Confirmo: la reinstalacion borra el disco 0. No se hizo ningun cambio."
  exit 4
}
if ([string]::IsNullOrWhiteSpace($Motivo)) {
  Anotar "Falta -Motivo (por ejemplo el numero de ticket). No se hizo ningun cambio."
  exit 5
}

$serie = try { (Get-CimInstance Win32_BIOS).SerialNumber } catch { "?" }
Anotar ("Solicitud de reinstalacion por red. Equipo {0} (serie {1}), usuario {2}, motivo: {3}" -f $env:COMPUTERNAME, $serie, $env:USERNAME, $Motivo)

# 4) Arranque por red SOLO para el proximo reinicio; no cambia el orden permanente.
& bcdedit.exe /set '{fwbootmgr}' bootsequence $elegida.Guid | Out-Null
if ($LASTEXITCODE -ne 0) {
  Anotar "bcdedit no pudo fijar el arranque por red (codigo $LASTEXITCODE). No se reinicia."
  exit 6
}
Anotar ("Proximo arranque: " + $elegida.Guid + " (una sola vez)")

if ($NoReiniciar) { Anotar "Listo. Reinicie cuando quiera: el proximo arranque sera por red."; exit 0 }

Anotar ("Reiniciando en $EsperaSeg segundos. Para cancelar: shutdown /a")
& shutdown.exe /r /t $EsperaSeg /c "iTiers: reinstalacion de Windows por la red. Se borrara el disco. Para cancelar: shutdown /a"
exit 0
