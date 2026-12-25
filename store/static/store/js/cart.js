'use strict';
// The cart lives in this browser. Prices and stock always come from the server.
const CART_KEY = 'mjombaCart', COMPARE_KEY = 'mjombaCompare';
const read = key => { try { const v = JSON.parse(localStorage.getItem(key)); return Array.isArray(v) ? v : []; } catch { return []; } };
const write = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { toast('Your browser is blocking the cart. Please allow site data.'); } };
const getCart = () => read(CART_KEY).filter(i => i && /^\d+$/.test(i.id)).map(i => ({ id: String(i.id), quantity: Math.min(99, Math.max(1, parseInt(i.quantity, 10) || 1)) }));
const saveCart = cart => { write(CART_KEY, cart); updateCount(); };
const money = n => 'KSh ' + Number(n).toLocaleString('en-KE', { maximumFractionDigits: 2 });
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };

let toastTimer;
function toast(text, link) {
  document.querySelector('.toast')?.remove();
  const box = el('div', { className: 'toast', role: 'status' }, text);
  if (link) box.append(el('a', { href: link[1], textContent: link[0] }));
  document.body.append(box);
  clearTimeout(toastTimer); toastTimer = setTimeout(() => box.remove(), 4000);
}

function updateCount() {
  const n = getCart().reduce((t, i) => t + i.quantity, 0);
  document.querySelectorAll('.cart-count').forEach(e => { e.textContent = n; e.hidden = !n; });
}

function updateCompare() {
  const ids = read(COMPARE_KEY), bar = document.getElementById('compare-bar');
  document.querySelectorAll('[data-compare]').forEach(b => b.setAttribute('aria-pressed', ids.includes(b.dataset.compare)));
  if (!bar) return;
  bar.hidden = !ids.length;
  bar.querySelector('span').textContent = ids.length + (ids.length === 1 ? ' item picked' : ' items picked');
  bar.querySelector('a').href = bar.dataset.url + '?ids=' + ids.join(',');
}

document.addEventListener('click', async event => {
  const add = event.target.closest('[data-add]');
  if (add) {
    const cart = getCart(), max = Number(add.dataset.max || 99), found = cart.find(i => i.id === add.dataset.add);
    if (found && found.quantity >= max) return toast('That is all we have of this item.', ['View cart', '/cart/']);
    if (found) found.quantity++; else cart.push({ id: add.dataset.add, quantity: 1 });
    saveCart(cart); toast('Added to your cart.', ['View cart', '/cart/']); return;
  }
  const pick = event.target.closest('[data-compare]');
  if (pick) {
    let ids = read(COMPARE_KEY); const id = pick.dataset.compare;
    if (ids.includes(id)) ids = ids.filter(i => i !== id);
    else if (ids.length >= 4) return toast('You can compare up to 4 items.');
    else ids.push(id);
    write(COMPARE_KEY, ids); updateCompare(); return;
  }
  if (event.target.closest('[data-compare-clear]')) { write(COMPARE_KEY, []); updateCompare(); return; }
  const share = event.target.closest('[data-share]');
  if (share) {
    const url = share.dataset.share;
    if (navigator.share) { try { await navigator.share({ title: share.dataset.title, url }); } catch { /* closed */ } return; }
    try { await navigator.clipboard.writeText(url); toast('Link copied.'); } catch { prompt('Copy this link:', url); }
    return;
  }
  const thumb = event.target.closest('[data-photo]');
  if (thumb) {
    document.getElementById('main-photo').src = thumb.dataset.photo;
    document.querySelectorAll('[data-photo]').forEach(b => b.setAttribute('aria-pressed', b === thumb));
  }
});

document.addEventListener('submit', event => {
  const ask = event.submitter?.dataset.confirm || event.target.dataset.confirm;
  if (ask && !confirm(ask)) { event.preventDefault(); return; }
  if (event.target.dataset.once !== undefined) setTimeout(() => event.submitter?.setAttribute('disabled', ''), 0);
});

// Filters start folded on a phone, unless some are in use.
const filters = document.getElementById('filters');
if (filters && matchMedia('(max-width: 800px)').matches && filters.dataset.keep === undefined) filters.open = false;

// Show the chosen photos and video before they are sent.
document.querySelectorAll('input[type=file]').forEach(input => {
  const box = el('div', { className: 'photo-edit' }); input.after(box);
  input.addEventListener('change', () => {
    box.querySelectorAll('img, video').forEach(m => URL.revokeObjectURL(m.src));
    box.replaceChildren(...[...input.files].map(f => {
      if (f.size > (f.type.startsWith('video') ? 50 : 12) * 1048576) return el('p', { className: 'errorlist', textContent: f.name + ' is too big.' });
      return el(f.type.startsWith('video') ? 'video' : 'img', { src: URL.createObjectURL(f), alt: f.name, muted: true, controls: true });
    }));
  });
});

// Waiting for M-Pesa
const waiting = document.querySelector('[data-pay-status]');
if (waiting) {
  let tries = 0;
  const timer = setInterval(async () => {
    if (++tries > 45) { clearInterval(timer); waiting.append(el('p', { textContent: 'This is taking longer than usual. Press Check again in a minute.' })); return; }
    try {
      const data = await (await fetch(waiting.dataset.payStatus)).json();
      if (data.status !== 'pending') { clearInterval(timer); location.reload(); }
    } catch { /* offline for a moment: try again */ }
  }, 4000);
}

// Cart page
const box = document.getElementById('cart-lines');
async function showCart() {
  const cart = getCart(), full = document.getElementById('cart-full'), empty = document.getElementById('cart-empty');
  if (!cart.length) { full.hidden = true; empty.hidden = false; return; }
  let data;
  try {
    const reply = await fetch(box.dataset.url + '?ids=' + cart.map(i => i.id).join(','));
    if (!reply.ok) throw new Error();
    data = await reply.json();
  } catch { box.textContent = 'We could not load your cart. Check your connection and refresh the page.'; full.hidden = false; return; }
  const live = new Map(data.products.map(p => [String(p.id), p]));
  const kept = cart.filter(i => live.has(i.id) && live.get(i.id).max > 0);
  kept.forEach(i => { i.quantity = Math.min(i.quantity, live.get(i.id).max); });
  if (kept.length !== cart.length) toast('An item that is no longer available was removed.');
  saveCart(kept);
  if (!kept.length) { full.hidden = true; empty.hidden = false; return; }
  let total = 0;
  box.replaceChildren(...kept.map(item => {
    const p = live.get(item.id), sub = Number(p.price) * item.quantity; total += sub;
    const change = (by, label, sign) => el('button', { type: 'button', textContent: sign, ariaLabel: label + ' ' + p.name, disabled: by > 0 && item.quantity >= p.max, onclick: () => { item.quantity += by; saveCart(kept.filter(i => i.quantity > 0)); showCart(); } });
    return el('div', { className: 'line' },
      el('img', { src: p.image, alt: '' }),
      el('div', {}, el('h3', {}, el('a', { href: p.url, textContent: p.name })),
        el('p', { className: 'muted small', textContent: p.owner + ', ' + money(p.price) + ' each' }),
        el('div', { className: 'qty' }, change(-1, 'One less', '−'), el('span', { textContent: item.quantity }), change(1, 'One more', '+'),
          el('strong', { textContent: money(sub) }),
          el('button', { type: 'button', className: 'link', textContent: 'Remove', ariaLabel: 'Remove ' + p.name, onclick: () => { saveCart(kept.filter(i => i !== item)); showCart(); } }))));
  }));
  document.getElementById('cart-total').textContent = money(total);
  const used = kept.some(i => live.get(i.id).used), agree = document.getElementById('agree-used');
  agree.hidden = !used; agree.querySelector('input').required = used;
  document.getElementById('cart-input').value = JSON.stringify(kept);
  full.hidden = false; empty.hidden = true;
}
if (box) showCart();
if (document.querySelector('[data-clear-cart]')) saveCart([]);
updateCount(); updateCompare();
