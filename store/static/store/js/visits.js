// Counts visits with Google Analytics, but only for people who press OK.
// Never sends searches, referral codes, order messages or phone numbers.
(() => {
  const box = document.getElementById('visits-box');
  if (!box) return;
  const id = box.dataset.id;
  const KEY = 'mjomba-visits';
  let choice = null;
  try { choice = localStorage.getItem(KEY); } catch { /* private browsing: ask each time */ }

  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }

  // Google's script reads the page's address and where the visitor came from by itself,
  // so both are cleaned before it loads. The server has already remembered the referral.
  function clean() {
    const here = new URL(location.href);
    if (here.searchParams.has('ref')) {
      here.searchParams.delete('ref');
      history.replaceState(history.state, '', here);
    }
    let from = '';
    try {
      const last = new URL(document.referrer);
      if (last.origin !== location.origin) from = last.origin + '/';
    } catch { /* opened directly */ }
    Object.defineProperty(document, 'referrer', { configurable: true, get: () => from });
  }

  let running = false;
  function start() {
    window['ga-disable-' + id] = false;
    // Search words are in the page's title and address, so searches are never counted.
    if (running || new URLSearchParams(location.search).get('q')) return;
    running = true;
    clean();
    gtag('consent', 'default', {
      analytics_storage: 'granted', ad_storage: 'denied', ad_user_data: 'denied', ad_personalization: 'denied' });
    gtag('js', new Date());
    gtag('config', id, { allow_google_signals: false, allow_ad_personalization_signals: false });
    const script = document.createElement('script');
    script.async = true;
    script.src = 'https://www.googletagmanager.com/gtag/js?id=' + id;
    document.head.append(script);
  }

  function stop() {
    window['ga-disable-' + id] = true;
    const host = location.hostname.split('.');
    for (const cookie of document.cookie.split('; ')) {
      const name = cookie.split('=')[0];
      if (!name.startsWith('_ga')) continue;
      document.cookie = name + '=; Max-Age=0; path=/';
      for (let i = 0; i < host.length - 1; i++) {
        document.cookie = name + '=; Max-Age=0; path=/; domain=.' + host.slice(i).join('.');
      }
    }
  }

  function choose(answer) {
    try { localStorage.setItem(KEY, answer); } catch { /* not saved */ }
    box.hidden = true;
    if (answer === 'yes') start(); else stop();
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-visits]');
    if (button) {
      if (button.dataset.visits === 'ask') { box.hidden = false; box.querySelector('button').focus(); }
      else choose(button.dataset.visits);
      return;
    }
    // Only that WhatsApp was tapped and on which page, never the message.
    if (running && !window['ga-disable-' + id] && event.target.closest('a[href^="https://wa.me/"]')) {
      gtag('event', 'whatsapp_tap');
    }
  });

  if (choice === 'yes') start();
  else if (choice === 'no') stop();
  else box.hidden = false;
})();
