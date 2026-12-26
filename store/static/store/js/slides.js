// The front page advert: shows the next item every few seconds.
(() => {
  const box = document.querySelector('[data-slides]');
  if (!box || box.children.length < 2 || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const slides = [...box.children];
  let now = 0;
  setInterval(() => {
    // Hold still while someone is reading or about to tap it.
    if (document.hidden || box.matches(':hover, :focus-within')) return;
    const next = (now + 1) % slides.length;
    const photo = slides[next].querySelector('img');
    if (!photo.complete) return;
    slides[now].classList.remove('on');
    slides[next].classList.add('on');
    now = next;
  }, 4000);
})();
