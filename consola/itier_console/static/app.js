// Mínimo y sin dependencias: copiar al portapapeles. La consola funciona sin JS;
// esto es solo una comodidad para el bundle de enrolamiento.
document.addEventListener("click", function (ev) {
  const btn = ev.target.closest("[data-copy]");
  if (!btn) return;
  const el = document.querySelector(btn.getAttribute("data-copy"));
  if (!el) return;
  const texto = el.innerText;
  const ok = () => {
    const orig = btn.textContent;
    btn.textContent = "¡Copiado!";
    setTimeout(() => (btn.textContent = orig), 1400);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(texto).then(ok).catch(fallback);
  } else {
    fallback();
  }
  function fallback() {
    const r = document.createRange();
    r.selectNodeContents(el);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    try { document.execCommand("copy"); ok(); } catch (e) {}
    sel.removeAllRanges();
  }
});

// Feedback inmediato al navegar: barra de progreso arriba + cursor de espera. Las pantallas consultan
// GLPI/Zabbix/Mesh y pueden tardar un poco; sin esto parece que el clic no hizo nada.
(function () {
  var barra = document.createElement("div");
  barra.id = "nav-bar";
  document.addEventListener("DOMContentLoaded", function () { document.body.appendChild(barra); });
  function iniciar() { barra.className = "on"; document.documentElement.classList.add("cargando"); }
  function terminar() { barra.className = ""; document.documentElement.classList.remove("cargando"); }
  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target.closest("a[href]");
    if (!a || a.target === "_blank" || a.hasAttribute("download") || a.hasAttribute("data-copy")) return;
    var h = a.getAttribute("href") || "";
    if (h.charAt(0) === "#" || /^(mailto:|tel:|javascript:)/.test(h)) return;
    if (a.origin && a.origin !== location.origin) return;
    iniciar();
  });
  document.addEventListener("submit", function (ev) { if (!ev.defaultPrevented) iniciar(); });
  window.addEventListener("pageshow", terminar);   // al volver con «atrás» no debe quedar colgada
})();

/* Selector de personas a copiar (CC): botón que despliega un panel con buscador y casillas; los elegidos se ven como etiquetas. */
(function () {
  function actualizar(cc) {
    var sel = cc.querySelector(".cc-sel"), n = 0;
    sel.textContent = "";
    cc.querySelectorAll(".cc-lista input:checked").forEach(function (i) {
      n++;
      var chip = document.createElement("span"); chip.className = "cc-chip";
      var t = document.createElement("span"); t.textContent = i.getAttribute("data-nombre") || i.value; t.title = i.value;
      var x = document.createElement("button"); x.type = "button"; x.setAttribute("aria-label", "Quitar"); x.textContent = "×";
      x.addEventListener("click", function () { i.checked = false; actualizar(cc); });
      chip.appendChild(t); chip.appendChild(x); sel.appendChild(chip);
    });
    var c = cc.querySelector(".cc-n"); if (c) c.textContent = n ? " (" + n + ")" : "";
  }
  function filtrar(cc) {
    var q = (cc.querySelector(".cc-q").value || "").toLowerCase().trim(), visibles = 0;
    cc.querySelectorAll(".cc-op").forEach(function (l) {
      var ok = !q || l.textContent.toLowerCase().indexOf(q) !== -1;
      l.hidden = !ok; if (ok) visibles++;
    });
    var v = cc.querySelector(".cc-vacio"); if (v) v.hidden = visibles > 0;
  }
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest && ev.target.closest(".cc-btn");
    if (b) {
      var p = b.closest(".cc").querySelector(".cc-panel"); p.hidden = !p.hidden;
      if (!p.hidden) { var q = p.querySelector(".cc-q"); if (q) q.focus(); }
    }
  });
  document.addEventListener("input", function (ev) { var cc = ev.target.closest && ev.target.closest(".cc"); if (cc && ev.target.classList.contains("cc-q")) filtrar(cc); });
  document.addEventListener("change", function (ev) { var cc = ev.target.closest && ev.target.closest(".cc"); if (cc && ev.target.name === "cc") actualizar(cc); });
  document.addEventListener("keydown", function (ev) {   // Enter en el buscador no envía el formulario
    if (ev.key === "Enter" && ev.target.classList && ev.target.classList.contains("cc-q")) ev.preventDefault();
  });
})();

/* Backup: atajos que agregan tipos de archivo al campo de exclusiones y selección de equipo que carga sus ajustes. */
(function () {
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest && ev.target.closest(".pol-atajo");
    if (!b) return;
    var t = document.querySelector(b.getAttribute("data-destino")); if (!t) return;
    var actuales = t.value.split(/[,\n;]/).map(function (x) { return x.trim(); }).filter(Boolean);
    b.getAttribute("data-valor").split(",").forEach(function (v) { v = v.trim(); if (v && actuales.map(function (a) { return a.toLowerCase(); }).indexOf(v.toLowerCase()) < 0) actuales.push(v); });
    t.value = actuales.join(", ");
  });
  document.addEventListener("change", function (ev) {
    if (ev.target.id !== "pol-eq") return;
    var o = ev.target.selectedOptions[0], f = ev.target.form; if (!o || !f) return;
    f.querySelector("[name=rutas]").value = o.getAttribute("data-rutas") || "";
    f.querySelector("[name=excluir]").value = o.getAttribute("data-excluir") || "";
    var cont = document.getElementById("pol-discos"); if (cont) {
      cont.textContent = ""; var ds = (o.getAttribute("data-discos") || "").split(";").filter(Boolean);
      ds.forEach(function (d) {
        var p = d.split("|"), btn = document.createElement("button");
        btn.type = "button"; btn.className = "u-b pol-atajo"; btn.setAttribute("data-destino", "#f-pol-eq [name=rutas]");
        btn.setAttribute("data-valor", p[0] + "\\"); btn.textContent = "Copiar también " + p[0] + " (" + (p[1] || "") + ")";
        cont.appendChild(btn);
      });
      cont.hidden = ds.length === 0;
    }
  });
})();
