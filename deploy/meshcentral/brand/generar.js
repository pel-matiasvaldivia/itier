// Genera las imágenes de marca de la pantalla de ingreso de MeshCentral (itiers-login.png e itiers-fondo.jpg)
// a partir del logo de docs/brand. Uso (desde esta carpeta): NODE_PATH=$(npm root -g) node generar.js
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
const logo = fs.readFileSync(path.join(__dirname, '../../../docs/brand/itier-horizontal-white.svg'), 'utf8')
  .replace(/<svg /, '<svg style="width:720px;height:auto;display:block" ');
const FUENTE = "'Space Grotesk','Segoe UI',Arial,sans-serif";
const paginaLogo = `<html><body style="margin:0;background:transparent"><div id="c" style="display:inline-block;padding:24px 40px 28px 40px;text-align:center">
${logo}
<div style="font:600 44px ${FUENTE};color:#F5A524;margin-top:18px;letter-spacing:1px">tu aliado en tecnología</div></div></body></html>`;
const paginaFondo = `<html><body style="margin:0;width:1920px;height:1080px;background:
 radial-gradient(900px 600px at 78% 18%, rgba(79,70,229,.45), rgba(79,70,229,0) 70%),
 radial-gradient(800px 600px at 12% 90%, rgba(14,165,233,.28), rgba(14,165,233,0) 70%),
 linear-gradient(160deg,#10142B 0%,#141A3A 55%,#0B0F22 100%)"></body></html>`;
(async () => {
  const b = await chromium.launch();
  let p = await b.newPage({ viewport: { width: 900, height: 300 }, deviceScaleFactor: 1 });
  await p.setContent(paginaLogo);
  await p.locator('#c').screenshot({ path: path.join(__dirname, 'itiers-login.png'), omitBackground: true });
  p = await b.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  await p.setContent(paginaFondo);
  await p.screenshot({ path: path.join(__dirname, 'itiers-fondo.jpg'), type: 'jpeg', quality: 80 });
  await b.close();
})();
