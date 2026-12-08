// Chat del asesor: un botón en todas las páginas abre la conversación al lado (o a pantalla completa en el celular).
// En Negocio → Asesor se muestra dentro de la página. La pregunta corre en el servidor y aquí se ven sus pasos en vivo.
(function () {
  var csrf = (document.querySelector('meta[name="csrf"]') || {}).content;
  if (!csrf) return;
  var seccion = document.body.dataset.seccion || '';
  var enPagina = document.getElementById('asesor-en-pagina');
  var estado = { abierto: false, cargado: false, trabajo: null, adjuntos: [], fondo: false, contexto: !enPagina, datos: null };

  // ---------- markdown simple y seguro ----------
  function esc(t) { return String(t).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function enLinea(t) {
    return esc(t).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;:!?]|$)/g, '$1<i>$2</i>');
  }
  function md(t) {
    var lineas = String(t || '').replace(/\r/g, '').split('\n'), out = [], i = 0;
    while (i < lineas.length) {
      var l = lineas[i];
      if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lineas.length && /^\s*\|?\s*:?-{2,}/.test(lineas[i + 1])) {
        var cab = l.trim().replace(/^\||\|$/g, '').split('|'), filas = [];
        i += 2;
        while (i < lineas.length && /^\s*\|.*\|\s*$/.test(lineas[i])) { filas.push(lineas[i].trim().replace(/^\||\|$/g, '').split('|')); i++; }
        out.push('<div class="as-tabla"><table><tr>' + cab.map(function (c) { return '<th>' + enLinea(c.trim()) + '</th>'; }).join('') + '</tr>' +
          filas.map(function (f) { return '<tr>' + f.map(function (c) { return '<td>' + enLinea(c.trim()) + '</td>'; }).join('') + '</tr>'; }).join('') + '</table></div>');
        continue;
      }
      var h = l.match(/^#{1,4}\s+(.*)/);
      if (h) { out.push('<h4>' + enLinea(h[1]) + '</h4>'); i++; continue; }
      if (/^\s*([-•*]|\d+[.)])\s+/.test(l)) {
        var ord = /^\s*\d/.test(l), items = [];
        while (i < lineas.length && /^\s*([-•*]|\d+[.)])\s+/.test(lineas[i])) { items.push(lineas[i].replace(/^\s*([-•*]|\d+[.)])\s+/, '')); i++; }
        out.push((ord ? '<ol>' : '<ul>') + items.map(function (x) { return '<li>' + enLinea(x) + '</li>'; }).join('') + (ord ? '</ol>' : '</ul>'));
        continue;
      }
      if (!l.trim()) { i++; continue; }
      var p = [];
      while (i < lineas.length && lineas[i].trim() && !/^#{1,4}\s|^\s*([-•*]|\d+[.)])\s+|^\s*\|/.test(lineas[i])) { p.push(enLinea(lineas[i])); i++; }
      if (p.length) out.push('<p>' + p.join('<br>') + '</p>'); else i++;
    }
    return out.join('');
  }
  function clp(n) { return '$' + Math.round(n || 0).toLocaleString('es-CL'); }
  function hora(iso) { return iso ? iso.slice(11, 16) : ''; }

  // ---------- estructura ----------
  var raiz = document.createElement('div');
  raiz.className = 'as' + (enPagina ? ' as-pagina' : '');
  raiz.innerHTML =
    '<div class="as-panel" role="dialog" aria-label="Asesor" aria-modal="false">' +
      '<header class="as-cab"><div><b class="as-titulo">Asesor</b><span class="as-sub">Analiza los datos del panel y recuerda lo que hablan</span></div>' +
      '<div class="as-acc"><button type="button" class="as-ico" data-acc="nueva" title="Empezar un tema nuevo" aria-label="Empezar un tema nuevo"><svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg></button>' +
      (enPagina ? '' : '<a class="as-ico" href="/asesor" title="Abrir en grande, con su memoria y propuestas" aria-label="Abrir en grande"><svg viewBox="0 0 24 24"><path d="M14 4h6v6M20 4l-8 8M10 20H4v-6"/></svg></a>' +
      '<button type="button" class="as-ico" data-acc="cerrar" title="Cerrar (Esc)" aria-label="Cerrar"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>') +
      '</div></header>' +
      '<div class="as-msgs" aria-live="polite"></div>' +
      '<form class="as-form">' +
        '<div class="as-chips"></div>' +
        '<div class="as-caja"><textarea rows="1" placeholder="Pregúntale lo que quieras sobre el café…" aria-label="Pregunta para el asesor"></textarea>' +
        '<div class="as-fila"><label class="as-ico" title="Adjuntar foto o PDF" aria-label="Adjuntar foto o PDF"><input type="file" accept="image/jpeg,image/png,image/webp,application/pdf" multiple hidden>' +
        '<svg viewBox="0 0 24 24"><path d="M21 11.5l-8.6 8.6a5 5 0 0 1-7-7l8.5-8.6a3.4 3.4 0 0 1 4.8 4.8l-8.5 8.6a1.7 1.7 0 0 1-2.4-2.4l7.9-7.9"/></svg></label>' +
        '<button type="button" class="as-fondo" aria-pressed="false" title="Usa más tiempo de análisis: para decisiones grandes">A fondo</button>' +
        '<span class="as-gasto"></span>' +
        '<button type="submit" class="as-enviar" aria-label="Enviar"><svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg></button></div></div>' +
      '</form>' +
    '</div>';
  var panel = raiz.querySelector('.as-panel'), lista = raiz.querySelector('.as-msgs'), form = raiz.querySelector('.as-form'),
    caja = raiz.querySelector('textarea'), chips = raiz.querySelector('.as-chips'), archivo = raiz.querySelector('input[type=file]'),
    bFondo = raiz.querySelector('.as-fondo'), gasto = raiz.querySelector('.as-gasto');
  var fab;
  if (enPagina) {
    enPagina.appendChild(raiz);
  } else {
    fab = document.createElement('button');
    fab.type = 'button'; fab.className = 'as-fab'; fab.setAttribute('aria-label', 'Abrir el asesor (Ctrl+J)');
    fab.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/><path d="M9 10h.01M12 10h.01M15 10h.01"/></svg><span>Asesor</span>';
    document.body.appendChild(fab);
    document.body.appendChild(raiz);
    fab.addEventListener('click', function () { abrir(!estado.abierto); });
  }

  function abrir(si) {
    if (enPagina) return;
    estado.abierto = si;
    raiz.classList.toggle('abierto', si);
    fab.classList.toggle('oculto', si);
    try { sessionStorage.setItem('as-abierto', si ? '1' : ''); } catch (e) {}
    if (si) { cargar(); setTimeout(function () { caja.focus(); }, 60); }
  }

  // ---------- datos ----------
  function api(url, cuerpo) {
    var op = cuerpo ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf }, body: JSON.stringify(cuerpo) } : {};
    return fetch(url, op).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.detail || 'Error ' + r.status); return j; });
    });
  }
  function cargar(forzar) {
    if (estado.cargado && !forzar) return;
    estado.cargado = true;
    api('/api/asesor?seccion=' + encodeURIComponent(seccion)).then(function (d) {
      estado.datos = d;
      pintarTodo();
      if (d.trabajo) seguir(d.trabajo);
    }).catch(function (e) { lista.innerHTML = '<p class="as-error">' + esc(e.message) + '</p>'; });
  }

  // ---------- pintar ----------
  function burbuja(rol, html, extra) {
    var div = document.createElement('div');
    div.className = 'as-m as-' + rol + (extra || '');
    div.innerHTML = html;
    lista.appendChild(div);
    return div;
  }
  function pintarMensaje(m) {
    if (m.rol === 'assistant') return burbuja('yo-no', '<div class="as-quien">Asesor <time>' + hora(m.creado) + '</time></div><div class="as-md">' + md(m.texto) + '</div>', m.antiguo ? ' antiguo' : '');
    var t = m.texto.replace(/^\[[^\]]+\]\s*/, '');            // saca «[Guille]» y el contexto de la página
    t = t.replace(/^\[Estoy mirando la página[\s\S]*?\]\n\n/, '');
    return burbuja('yo', '<div class="as-txt">' + esc(t) + '</div><time>' + hora(m.creado) + '</time>', m.antiguo ? ' antiguo' : '');
  }
  function pintarPropuesta(p) {
    var d = estado.datos, div = document.createElement('div');
    div.className = 'as-prop';
    div.dataset.id = p.id;
    var acciones = p.estado !== 'propuesta' ? '<p class="as-prop-est">' + esc(p.estado === 'decidida' ? '✅ Aprobada' : p.estado === 'descartada' ? 'Descartada' : p.estado) + '</p>' :
      d.puede_aprobar ? '<div class="as-prop-acc"><button type="button" class="as-btn" data-acc="aprobar">Aprobar</button>' +
        '<select aria-label="Descartar porque"><option value="">Descartar porque…</option>' +
        Object.keys(d.motivos).map(function (k) { return '<option value="' + k + '">' + esc(d.motivos[k]) + '</option>'; }).join('') + '</select></div>' :
        '<p class="as-prop-est">Esperando que Guille la apruebe.</p>';
    div.innerHTML = '<div class="as-prop-tag">Propuesta #' + p.id + (p.impacto ? ' · +' + clp(p.impacto) + ' al mes' : '') + '</div>' +
      '<div class="as-prop-que">' + esc(p.que) + '</div>' +
      '<dl>' + (p.por_que ? '<dt>Por qué</dt><dd>' + esc(p.por_que) + '</dd>' : '') + (p.quien ? '<dt>Quién</dt><dd>' + esc(p.quien) + '</dd>' : '') +
      (p.como_medir ? '<dt>Cómo se mide</dt><dd>' + esc(p.como_medir) + (p.revisar ? ' (revisión ' + p.revisar.slice(8, 10) + '/' + p.revisar.slice(5, 7) + ')' : '') + '</dd>' : '') + '</dl>' + acciones;
    lista.appendChild(div);
  }
  function vacio() {
    var d = estado.datos;
    var div = burbuja('vacio', '<p class="as-hola">Hola, ' + esc(d.nombre) + '.</p><p>Pregúntame lo que quieras: por qué pasó algo, qué conviene hacer, cuánto se gana si cambias un precio. Te respondo con los datos del panel y te digo la verdad aunque no te guste.</p>');
    var s = document.createElement('div'); s.className = 'as-sug';
    d.sugerencias.forEach(function (t) {
      var b = document.createElement('button'); b.type = 'button'; b.textContent = t;
      b.addEventListener('click', function () { caja.value = t; enviar(); });
      s.appendChild(b);
    });
    div.appendChild(s);
  }
  function pintarTodo() {
    var d = estado.datos;
    lista.innerHTML = '';
    var hubo = false;
    d.mensajes.forEach(function (m, i) {
      if (!m.antiguo && i > 0 && d.mensajes[i - 1].antiguo) burbuja('sep', 'Lo anterior quedó resumido en su memoria');
      pintarMensaje(m); hubo = true;
    });
    if (!hubo || (d.mensajes.length && d.mensajes[d.mensajes.length - 1].antiguo)) vacio();
    d.propuestas.forEach(pintarPropuesta);
    pintarChips();
    gasto.textContent = 'US$' + d.gasto.usd.toFixed(2).replace('.', ',') + ' de ' + d.gasto.tope + ' este mes';
    bajar();
  }
  function pintarChips() {
    var h = '';
    if (estado.contexto && !enPagina) {
      var t = paginaTitulo();
      h += '<span class="as-chip" title="El asesor ve lo que hay en esta pantalla"><svg viewBox="0 0 24 24"><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>Viendo: ' + esc(t) +
        '<button type="button" data-quitar="ctx" aria-label="No mandar esta pantalla">×</button></span>';
    }
    estado.adjuntos.forEach(function (a, i) {
      h += '<span class="as-chip">' + (a.tipo === 'application/pdf' ? 'PDF' : 'Foto') + ': ' + esc(a.nombre.slice(0, 24)) + '<button type="button" data-quitar="' + i + '" aria-label="Quitar">×</button></span>';
    });
    chips.innerHTML = h;
  }
  function bajar() { lista.scrollTop = lista.scrollHeight; }

  function paginaTitulo() {
    var h1 = document.querySelector('main .cab h1'), sub = document.querySelector('.subtabs a.on');
    var t = (h1 ? h1.textContent.trim() : document.title.split('|')[0].trim());
    return sub && sub.textContent.trim() !== t ? t + ' › ' + sub.textContent.trim() : t;
  }
  function paginaTexto() {
    var m = document.querySelector('main');
    if (!m) return '';
    var c = m.cloneNode(true);
    c.querySelectorAll('script,style,form textarea,.barra-sup,.as,nav,select,svg').forEach(function (x) { x.remove(); });
    return c.innerText.replace(/\n{2,}/g, '\n').replace(/[ \t]+/g, ' ').slice(0, 3500);
  }

  // ---------- enviar y seguir ----------
  function enviar() {
    var texto = caja.value.trim();
    if ((!texto && !estado.adjuntos.length) || estado.trabajo) return;
    estado.trabajo = 'enviando';
    if (lista.querySelector('.as-vacio')) lista.querySelector('.as-vacio').remove();
    burbuja('yo', '<div class="as-txt">' + esc(texto || '(archivo adjunto)') + (estado.adjuntos.length ? '<small>' + estado.adjuntos.map(function (a) { return esc(a.nombre); }).join(', ') + '</small>' : '') + '</div>');
    var cuerpo = { texto: texto, fondo: estado.fondo, adjuntos: estado.adjuntos.map(function (a) { return { tipo: a.tipo, datos: a.datos }; }) };
    if (estado.contexto && !enPagina) cuerpo.pagina = { titulo: paginaTitulo(), texto: paginaTexto() };
    caja.value = ''; autoalto(); estado.adjuntos = []; pintarChips();
    try { sessionStorage.removeItem('as-borrador'); } catch (e) {}
    pensando([]);
    api('/api/asesor/preguntar', cuerpo).then(function (r) { seguir(r.trabajo); })
      .catch(function (e) { fin(); burbuja('error', esc(e.message)); });
  }
  var nodoPiensa = null;
  function pensando(pasos) {
    if (!nodoPiensa) nodoPiensa = burbuja('piensa', '');
    var ult = pasos.length ? pasos[pasos.length - 1] : (estado.fondo ? 'Pensándolo a fondo' : 'Pensando');
    nodoPiensa.innerHTML = '<div class="as-quien">Asesor</div><ul>' +
      pasos.slice(0, -1).map(function (p) { return '<li class="ok">' + esc(p) + '</li>'; }).join('') +
      '<li class="ahora">' + esc(ult) + '<span class="as-puntos"><i></i><i></i><i></i></span></li></ul>';
    form.classList.add('ocupado');
    bajar();
  }
  function fin() { if (nodoPiensa) nodoPiensa.remove(); nodoPiensa = null; estado.trabajo = null; form.classList.remove('ocupado'); }
  function seguir(tid) {
    estado.trabajo = tid;
    var vuelta = function () {
      api('/api/asesor/trabajo/' + tid).then(function (r) {
        if (r.estado === 'pensando') { pensando(r.pasos); return setTimeout(vuelta, 1200); }
        fin();
        if (r.estado === 'error') return burbuja('error', esc(r.respuesta.error));
        var res = r.respuesta;
        burbuja('yo-no', '<div class="as-quien">Asesor <time>' + new Date().toTimeString().slice(0, 5) + '</time></div><div class="as-md">' + md(res.texto) + '</div>' +
          (r.pasos.length ? '<details class="as-hizo"><summary>Revisó ' + r.pasos.length + ' cosa' + (r.pasos.length > 1 ? 's' : '') + '</summary><ul>' + r.pasos.map(function (p) { return '<li>' + esc(p) + '</li>'; }).join('') + '</ul></details>' : ''));
        (res.propuestas || []).forEach(function (p) { if (p) pintarPropuesta(p); });
        if (res.aviso) burbuja('aviso', esc(res.aviso));
        if (estado.datos) { estado.datos.gasto.usd += res.usd || 0; gasto.textContent = 'US$' + estado.datos.gasto.usd.toFixed(2).replace('.', ',') + ' de ' + estado.datos.gasto.tope + ' este mes'; }
        bajar();
        if (!estado.abierto && fab) fab.classList.add('nuevo');
      }).catch(function () { setTimeout(vuelta, 3000); });
    };
    vuelta();
  }

  // ---------- eventos ----------
  form.addEventListener('submit', function (e) { e.preventDefault(); enviar(); });
  function autoalto() { caja.style.height = 'auto'; caja.style.height = Math.min(caja.scrollHeight, 180) + 'px'; }
  caja.addEventListener('input', function () { autoalto(); try { sessionStorage.setItem('as-borrador', caja.value); } catch (e) {} });
  caja.addEventListener('keydown', function (e) { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); enviar(); } });
  bFondo.addEventListener('click', function () { estado.fondo = !estado.fondo; bFondo.setAttribute('aria-pressed', estado.fondo); });
  archivo.addEventListener('change', function () {
    Array.prototype.slice.call(archivo.files, 0, 3).forEach(function (f) {
      if (f.size > 8 * 1024 * 1024) { burbuja('error', esc(f.name) + ': pesa más de 8 MB.'); return; }
      var lector = new FileReader();
      lector.onload = function () { estado.adjuntos.push({ nombre: f.name, tipo: f.type, datos: String(lector.result).split(',')[1] }); pintarChips(); };
      lector.readAsDataURL(f);
    });
    archivo.value = '';
  });
  chips.addEventListener('click', function (e) {
    var b = e.target.closest('[data-quitar]'); if (!b) return;
    if (b.dataset.quitar === 'ctx') estado.contexto = false; else estado.adjuntos.splice(+b.dataset.quitar, 1);
    pintarChips();
  });
  raiz.addEventListener('click', function (e) {
    var b = e.target.closest('[data-acc]'); if (!b) return;
    var acc = b.dataset.acc;
    if (acc === 'cerrar') abrir(false);
    if (acc === 'nueva') {
      if (!confirm('¿Empezar un tema nuevo? Lo conversado queda en su memoria y lo puede buscar.')) return;
      api('/api/asesor/nueva', {}).then(function () { estado.cargado = false; cargar(true); });
    }
    if (acc === 'aprobar') resolver(b.closest('.as-prop'), 'aprobar');
  });
  raiz.addEventListener('change', function (e) {
    var s = e.target.closest('.as-prop select'); if (s && s.value) resolver(s.closest('.as-prop'), 'descartar', s.value);
  });
  function resolver(nodo, accion, motivo) {
    nodo.classList.add('ocupado');
    api('/api/asesor/propuesta', { id: +nodo.dataset.id, accion: accion, motivo: motivo }).then(function (r) {
      var acc = nodo.querySelector('.as-prop-acc');
      if (acc) acc.outerHTML = '<p class="as-prop-est">' + esc(r.nota || '') + (accion === 'aprobar' ? ' La tarea llega por el bot de operación.' : '') + '</p>';
      nodo.classList.remove('ocupado');
    }).catch(function (e) { nodo.classList.remove('ocupado'); alert(e.message); });
  }
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'j') { e.preventDefault(); if (enPagina) caja.focus(); else abrir(!estado.abierto); }
    if (e.key === 'Escape' && estado.abierto) abrir(false);
  });

  try { caja.value = sessionStorage.getItem('as-borrador') || ''; } catch (e) {}
  if (enPagina) { cargar(); }
  else { try { if (sessionStorage.getItem('as-abierto')) abrir(true); } catch (e) {} }
})();
