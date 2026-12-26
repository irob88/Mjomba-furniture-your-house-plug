/* Mjomba photo editor: crop, rotate, text and stickers before a photo is uploaded.
   It attaches itself to every photo picker (<input type="file" accept="image/...">) on the page.
   Photos are edited in the browser; the edited copy replaces the picked file in the form. */
(function () {
  'use strict';
  if (!window.DataTransfer || !HTMLCanvasElement.prototype.toBlob) return; // very old browser: upload as is

  var MAX_SIDE = 2000;            // the server keeps 1600px, so this is plenty
  var PURPLE = '#512477';
  var COLOURS = ['#ffffff', '#171717', PURPLE, '#f5c400', '#c62828', '#1c6b43'];
  var BADGES = ['SALE', 'NEW', 'Made to order', 'Free delivery', 'Mjomba Your House Plug'];
  var EMOJI = ['⭐', '🔥', '✅', '❤️', '🛋️', '👍', '🎉', '💯'];
  var ASPECTS = [['Free', 0], ['Square', 1], ['4:3', 4 / 3], ['3:4', 3 / 4]];
  // The shop logo sticker. The page passes its address (data-logo) because the live site renames static files.
  var LOGO_URL = document.currentScript && document.currentScript.getAttribute('data-logo');
  var logoImg = null;
  if (LOGO_URL) { logoImg = new Image(); logoImg.src = LOGO_URL; }
  function logoReady() { return logoImg && logoImg.complete && logoImg.naturalWidth > 0; }

  // Styles live in css/photo-editor.css: the site's security policy blocks inline <style>.

  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) {
      if (k === 'text') e.textContent = attrs[k];
      else if (k === 'on') for (var ev in attrs.on) e.addEventListener(ev, attrs.on[ev]);
      else e.setAttribute(k, attrs[k]);
    }
    (kids || []).forEach(function (c) { if (c) e.appendChild(c); });
    return e;
  }

  function loadImage(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file), img = new Image();
      img.onload = function () {
        // Work on a copy no bigger than MAX_SIDE so big phone photos stay quick.
        var s = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
        var c = document.createElement('canvas');
        c.width = Math.round(img.naturalWidth * s); c.height = Math.round(img.naturalHeight * s);
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url); resolve(c);
      };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error('unreadable')); };
      img.src = url;
    });
  }

  /* ---------- drawing shared by the screen and the saved photo ---------- */
  function itemFont(it) {
    return (it.kind === 'emoji' ? '' : '700 ') + it.size + 'px ' +
      (it.kind === 'emoji' ? '"Noto Color Emoji","Apple Color Emoji","Segoe UI Emoji",sans-serif' : 'Bricolage,Figtree,"Segoe UI",sans-serif');
  }
  function itemBox(ctx, it) {
    if (it.kind === 'logo') { // size works like a font size; the logo is drawn three times taller
      var lh = it.size * 3, lw = lh * logoImg.naturalWidth / logoImg.naturalHeight;
      return { x: it.x - lw / 2, y: it.y - lh / 2, w: lw, h: lh };
    }
    ctx.font = itemFont(it);
    var w = ctx.measureText(it.text).width, h = it.size * 1.15, pad = it.boxed ? it.size * 0.35 : it.size * 0.1;
    return { x: it.x - w / 2 - pad, y: it.y - h / 2 - pad, w: w + pad * 2, h: h + pad * 2 };
  }
  function drawItem(ctx, it) {
    var b = itemBox(ctx, it);
    if (it.kind === 'logo') { ctx.drawImage(logoImg, b.x, b.y, b.w, b.h); return; }
    ctx.save();
    ctx.font = itemFont(it); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    if (it.boxed) {
      ctx.fillStyle = it.bg; roundRect(ctx, b.x, b.y, b.w, b.h, it.size * 0.3); ctx.fill();
      ctx.fillStyle = it.color; ctx.fillText(it.text, it.x, it.y + it.size * 0.05);
    } else if (it.kind === 'emoji') {
      ctx.fillText(it.text, it.x, it.y);
    } else {
      ctx.lineJoin = 'round'; ctx.lineWidth = Math.max(2, it.size / 7);
      ctx.strokeStyle = it.color === '#171717' ? '#ffffff' : '#000000';
      ctx.strokeText(it.text, it.x, it.y); ctx.fillStyle = it.color; ctx.fillText(it.text, it.x, it.y);
    }
    ctx.restore();
  }
  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
  }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

  /* ---------- the editor itself: resolves with a File, or null for "use as is" ---------- */
  function openEditor(file, index, total) {
    return loadImage(file).then(function (base) {
      return new Promise(function (resolve) {
        var st = { img: base, crop: { x: 0, y: 0, w: base.width, h: base.height }, aspect: 0, items: [], sel: -1,
                   mode: 'crop', colour: '#ffffff', boxed: false, draft: '' };

        var canvas = el('canvas'), stage = el('div', { class: 'pe-stage' }, [canvas]);
        var title = el('b', { text: total > 1 ? 'Photo ' + (index + 1) + ' of ' + total : 'Edit photo' });
        var root, panel = el('div', { class: 'pe-panel' });
        var tabs = {};
        function tab(name, label) {
          tabs[name] = el('button', { type: 'button', text: label, on: { click: function () { st.mode = name; st.sel = -1; build(); draw(); } } });
          return tabs[name];
        }
        function finish(result) { window.removeEventListener('resize', draw); root.remove(); document.body.style.overflow = ''; resolve(result); }

        root = el('div', { class: 'pe', role: 'dialog', 'aria-label': 'Edit photo' }, [
          el('div', { class: 'pe-top' }, [
            el('button', { type: 'button', text: 'Use as is', on: { click: function () { finish(null); } } }),
            title,
            el('button', { type: 'button', class: 'go', text: 'Done ✓', on: { click: save } })
          ]),
          stage,
          el('div', { class: 'pe-bar' }, [tab('crop', '✂️ Crop'), tab('text', '🔤 Text'), tab('stickers', '⭐ Stickers'),
            el('button', { type: 'button', text: '↻ Rotate', on: { click: rotate } })]),
          panel
        ]);
        document.body.appendChild(root); document.body.style.overflow = 'hidden';

        /* layout: which part of the photo is on screen, and at what scale */
        var view = { s: 1, ox: 0, oy: 0, dpr: 1 };
        function layout() {
          var r = stage.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
          canvas.width = Math.max(1, Math.round(r.width * dpr)); canvas.height = Math.max(1, Math.round(r.height * dpr));
          var src = st.mode === 'crop' ? { x: 0, y: 0, w: st.img.width, h: st.img.height } : st.crop;
          var pad = 16 * dpr, s = Math.min((canvas.width - pad * 2) / src.w, (canvas.height - pad * 2) / src.h);
          view = { s: s, ox: (canvas.width - src.w * s) / 2 - src.x * s, oy: (canvas.height - src.h * s) / 2 - src.y * s, dpr: dpr };
        }
        function draw() {
          layout();
          var ctx = canvas.getContext('2d'), v = view, c = st.crop;
          ctx.clearRect(0, 0, canvas.width, canvas.height);
          ctx.save(); ctx.translate(v.ox, v.oy); ctx.scale(v.s, v.s);
          if (st.mode !== 'crop') { ctx.beginPath(); ctx.rect(c.x, c.y, c.w, c.h); ctx.clip(); }
          ctx.drawImage(st.img, 0, 0);
          st.items.forEach(function (it) { drawItem(ctx, it); });
          ctx.restore();
          if (st.mode === 'crop') {
            var x = v.ox + c.x * v.s, y = v.oy + c.y * v.s, w = c.w * v.s, h = c.h * v.s;
            var ix = v.ox, iy = v.oy, iw = st.img.width * v.s, ih = st.img.height * v.s;
            ctx.fillStyle = 'rgba(0,0,0,.6)';
            ctx.fillRect(ix, iy, iw, y - iy); ctx.fillRect(ix, y + h, iw, iy + ih - y - h);
            ctx.fillRect(ix, y, x - ix, h); ctx.fillRect(x + w, y, ix + iw - x - w, h);
            ctx.strokeStyle = '#fff'; ctx.lineWidth = 2 * v.dpr; ctx.strokeRect(x, y, w, h);
            ctx.strokeStyle = 'rgba(255,255,255,.4)'; ctx.lineWidth = v.dpr;
            for (var i = 1; i < 3; i++) {
              ctx.beginPath(); ctx.moveTo(x + w * i / 3, y); ctx.lineTo(x + w * i / 3, y + h);
              ctx.moveTo(x, y + h * i / 3); ctx.lineTo(x + w, y + h * i / 3); ctx.stroke();
            }
            var hs = 16 * v.dpr; ctx.fillStyle = '#fff';
            [[x, y], [x + w, y], [x, y + h], [x + w, y + h]].forEach(function (p) { ctx.fillRect(p[0] - hs / 2, p[1] - hs / 2, hs, hs); });
          } else if (st.sel >= 0) {
            var b = itemBox(ctx, st.items[st.sel]);
            ctx.setLineDash([6 * v.dpr, 4 * v.dpr]); ctx.strokeStyle = '#fff'; ctx.lineWidth = 2 * v.dpr;
            ctx.strokeRect(v.ox + b.x * v.s, v.oy + b.y * v.s, b.w * v.s, b.h * v.s); ctx.setLineDash([]);
          }
        }

        /* the controls under the photo */
        function build() {
          for (var k in tabs) tabs[k].classList.toggle('on', k === st.mode);
          panel.textContent = '';
          if (st.mode === 'crop') {
            panel.appendChild(el('div', { class: 'pe-row' }, ASPECTS.map(function (a) {
              return el('button', { type: 'button', text: a[0], class: st.aspect === a[1] ? 'on' : '', on: { click: function () { setAspect(a[1]); build(); draw(); } } });
            }).concat([el('button', { type: 'button', text: 'Reset', on: { click: function () { st.aspect = 0; st.crop = { x: 0, y: 0, w: st.img.width, h: st.img.height }; build(); draw(); } } })])));
            panel.appendChild(el('div', { class: 'hint', text: 'Drag the white corners to crop. Drag inside the box to move it.' }));
            return;
          }
          var it = st.items[st.sel];
          if (st.mode === 'text') {
            var input = el('input', { type: 'text', placeholder: 'Type your text, e.g. KSh 22,000', maxlength: '60' });
            input.value = it && it.kind === 'text' ? it.text : st.draft; // keep typing when a colour is tapped
            input.addEventListener('input', function () {
              var c = st.items[st.sel];
              if (c && c.kind === 'text') { c.text = input.value || ' '; draw(); } else st.draft = input.value;
            });
            panel.appendChild(el('div', { class: 'pe-row' }, [input, el('button', { type: 'button', class: 'go', text: '+ Add text', on: { click: function () {
              if (!input.value.trim()) { input.focus(); return; }
              st.draft = '';
              addItem({ kind: 'text', text: input.value.trim(), color: st.colour, bg: st.colour === '#ffffff' ? PURPLE : '#ffffff', boxed: st.boxed });
            } } })]));
            panel.appendChild(el('div', { class: 'pe-row' }, COLOURS.map(function (c) {
              var b = el('button', { type: 'button', class: 'sw' + (st.colour === c ? ' on' : ''), 'aria-label': 'Colour ' + c, on: { click: function () {
                st.colour = c; var s = st.items[st.sel];
                if (s && s.kind === 'text') { s.color = c; s.bg = c === '#ffffff' ? PURPLE : '#ffffff'; }
                build(); draw();
              } } });
              b.style.background = c; return b;
            }).concat([el('button', { type: 'button', text: 'Box behind text', class: st.boxed ? 'on' : '', on: { click: function () {
              st.boxed = !st.boxed; var s = st.items[st.sel]; if (s && s.kind === 'text') s.boxed = st.boxed; build(); draw();
            } } })])));
          } else {
            if (logoReady()) panel.appendChild(el('div', { class: 'pe-row' }, [el('button', { type: 'button', class: 'logo', 'aria-label': 'Mjomba logo sticker',
              on: { click: function () { addItem({ kind: 'logo', boxed: false }); } } }, [el('img', { src: LOGO_URL, alt: '' })])]));
            panel.appendChild(el('div', { class: 'pe-row' }, BADGES.map(function (t) {
              return el('button', { type: 'button', text: t, on: { click: function () { addItem({ kind: 'badge', text: t, color: '#ffffff', bg: t === 'SALE' ? '#c62828' : PURPLE, boxed: true }); } } });
            })));
            panel.appendChild(el('div', { class: 'pe-row' }, EMOJI.map(function (t) {
              return el('button', { type: 'button', text: t, 'aria-label': 'Sticker ' + t, on: { click: function () { addItem({ kind: 'emoji', text: t, boxed: false }); } } });
            })));
          }
          if (it) {
            var size = el('input', { type: 'range', min: '4', max: '40', value: String(Math.round(it.size / Math.min(st.crop.w, st.crop.h) * 200)), 'aria-label': 'Size' });
            size.addEventListener('input', function () { var c = st.items[st.sel]; if (c) { c.size = Math.min(st.crop.w, st.crop.h) * size.value / 200; draw(); } });
            panel.appendChild(el('div', { class: 'pe-row' }, [el('span', { class: 'hint', text: 'Size' }), size,
              el('button', { type: 'button', text: '🗑 Remove', on: { click: function () { st.items.splice(st.sel, 1); st.sel = -1; build(); draw(); } } })]));
          }
          panel.appendChild(el('div', { class: 'hint', text: 'Tap an item to choose it, then drag it where you want.' }));
        }
        function addItem(it) {
          var c = st.crop;
          it.x = c.x + c.w / 2; it.y = c.y + c.h / 2;
          it.size = Math.min(c.w, c.h) * (it.kind === 'emoji' ? 0.14 : it.kind === 'logo' ? 0.1 : 0.08);
          if (!it.color) it.color = '#ffffff';
          st.items.push(it); st.sel = st.items.length - 1; build(); draw();
        }
        function setAspect(a) {
          st.aspect = a; if (!a) return;
          var W = st.img.width, H = st.img.height, w = W, h = w / a;
          if (h > H) { h = H; w = h * a; }
          st.crop = { x: (W - w) / 2, y: (H - h) / 2, w: w, h: h };
        }
        function rotate() { // a quarter turn clockwise; crop box and stickers turn with the photo
          var o = st.img, c = document.createElement('canvas'); c.width = o.height; c.height = o.width;
          var ctx = c.getContext('2d'); ctx.translate(c.width, 0); ctx.rotate(Math.PI / 2); ctx.drawImage(o, 0, 0);
          var H = o.height;
          st.items.forEach(function (it) { var x = it.x; it.x = H - it.y; it.y = x; });
          var k = st.crop; st.crop = { x: H - k.y - k.h, y: k.x, w: k.h, h: k.w };
          st.img = c; if (st.aspect) st.aspect = 1 / st.aspect;
          build(); draw();
        }

        /* touch and mouse */
        var drag = null;
        function toImage(e) {
          var r = canvas.getBoundingClientRect(), v = view;
          return { x: ((e.clientX - r.left) * v.dpr - v.ox) / v.s, y: ((e.clientY - r.top) * v.dpr - v.oy) / v.s };
        }
        canvas.addEventListener('pointerdown', function (e) {
          var p = toImage(e), c = st.crop, grab = 30 * view.dpr / view.s;
          if (canvas.setPointerCapture) canvas.setPointerCapture(e.pointerId);
          if (st.mode === 'crop') {
            var corners = [['nw', c.x, c.y], ['ne', c.x + c.w, c.y], ['sw', c.x, c.y + c.h], ['se', c.x + c.w, c.y + c.h]];
            for (var i = 0; i < 4; i++) if (Math.abs(p.x - corners[i][1]) < grab && Math.abs(p.y - corners[i][2]) < grab) { drag = { corner: corners[i][0], start: p, crop: Object.assign({}, c) }; return; }
            if (p.x > c.x && p.x < c.x + c.w && p.y > c.y && p.y < c.y + c.h) drag = { move: true, start: p, crop: Object.assign({}, c) };
            return;
          }
          var ctx = canvas.getContext('2d');
          for (var j = st.items.length - 1; j >= 0; j--) {
            var b = itemBox(ctx, st.items[j]);
            if (p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h) {
              var it = st.items[j];
              st.mode = it.kind === 'text' ? 'text' : 'stickers';
              st.sel = j; drag = { item: it, dx: p.x - it.x, dy: p.y - it.y }; build(); draw(); return;
            }
          }
          if (st.sel !== -1) { st.sel = -1; build(); draw(); }
        });
        canvas.addEventListener('pointermove', function (e) {
          if (!drag) return;
          var p = toImage(e);
          if (drag.item) { drag.item.x = p.x - drag.dx; drag.item.y = p.y - drag.dy; draw(); return; }
          var W = st.img.width, H = st.img.height, o = drag.crop, dx = p.x - drag.start.x, dy = p.y - drag.start.y, min = Math.min(W, H) * 0.08;
          if (drag.move) {
            st.crop = { x: clamp(o.x + dx, 0, W - o.w), y: clamp(o.y + dy, 0, H - o.h), w: o.w, h: o.h };
          } else {
            var l = o.x, t = o.y, r = o.x + o.w, b = o.y + o.h, k = drag.corner;
            if (k[1] === 'w') l = clamp(l + dx, 0, r - min); else r = clamp(r + dx, l + min, W);
            if (k[0] === 'n') t = clamp(t + dy, 0, b - min); else b = clamp(b + dy, t + min, H);
            if (st.aspect) { // keep the chosen shape: follow the width, then fit inside the photo
              var w = r - l, h = w / st.aspect;
              if (k[0] === 'n') { t = b - h; if (t < 0) { t = 0; h = b; w = h * st.aspect; } }
              else { b = t + h; if (b > H) { b = H; h = b - t; w = h * st.aspect; } }
              if (k[1] === 'w') l = r - w; else r = l + w;
            }
            st.crop = { x: l, y: t, w: r - l, h: b - t };
          }
          draw();
        });
        canvas.addEventListener('pointerup', function () { drag = null; });
        canvas.addEventListener('pointercancel', function () { drag = null; });
        window.addEventListener('resize', draw);

        function save() {
          var c = st.crop, s = Math.min(1, MAX_SIDE / Math.max(c.w, c.h));
          var out = document.createElement('canvas'); out.width = Math.round(c.w * s); out.height = Math.round(c.h * s);
          var ctx = out.getContext('2d'); ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, out.width, out.height);
          ctx.scale(s, s); ctx.translate(-c.x, -c.y); ctx.drawImage(st.img, 0, 0);
          st.items.forEach(function (it) { drawItem(ctx, it); });
          out.toBlob(function (blob) {
            if (!blob) { finish(null); return; }
            var name = (file.name || 'photo').replace(/\.[^.]+$/, '') + '-edited.jpg';
            finish(new File([blob], name, { type: 'image/jpeg', lastModified: Date.now() }));
          }, 'image/jpeg', 0.9);
        }

        build(); draw();
      });
    }).catch(function () { return null; }); // a file we cannot read: upload it as is and let the server explain
  }

  /* ---------- hook into the photo pickers ---------- */
  function attach(input) {
    var originals = [], edited = [];
    // cart.js adds its own preview box after each file input; ours replaces it here,
    // because that one would keep showing the photo from before it was edited.
    var oldPreview = input.nextElementSibling;
    if (oldPreview && oldPreview.classList.contains('photo-edit')) oldPreview.hidden = true;
    var thumbs = el('div', { class: 'pe-thumbs' });
    var note = el('div', { class: 'help', text: 'After you pick a photo you can crop it, turn it, and add text or stickers.' });
    input.insertAdjacentElement('afterend', thumbs);
    thumbs.insertAdjacentElement('beforebegin', note);

    function apply() {
      var dt = new DataTransfer();
      edited.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
      thumbs.textContent = '';
      edited.forEach(function (f, i) {
        thumbs.appendChild(el('button', { type: 'button', title: 'Edit this photo again', on: { click: function () {
          openEditor(originals[i], i, edited.length).then(function (res) { edited[i] = res || originals[i]; apply(); });
        } } }, [el('img', { src: URL.createObjectURL(f), alt: 'Photo ' + (i + 1) }), el('span', { text: 'Tap to edit again' })]));
      });
    }
    input.addEventListener('change', function () {
      var files = Array.prototype.slice.call(input.files || []).filter(function (f) { return /^image\//.test(f.type); });
      if (!files.length) { originals = []; edited = []; thumbs.textContent = ''; return; }
      originals = files; edited = [];
      files.reduce(function (p, f, i) {
        return p.then(function () { return openEditor(f, i, files.length).then(function (res) { edited.push(res || f); }); });
      }, Promise.resolve()).then(apply);
    });
  }

  function start() {
    var inputs = document.querySelectorAll('input[type=file][accept*="image"]');
    if (!inputs.length) return;
    Array.prototype.forEach.call(inputs, attach);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
