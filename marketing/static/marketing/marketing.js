'use strict';
{   // its own block, so names never clash with the shop's scripts
document.addEventListener('click', async event => {
  const button = event.target.closest('[data-copy]');
  if (!button) return;
  const text = document.getElementById(button.dataset.copy);
  try {
    await navigator.clipboard.writeText(text.textContent);
    button.textContent = 'Copied';
  } catch {                              // select it, so it can be copied by hand
    getSelection().selectAllChildren(text);
    button.textContent = 'Press copy on your keyboard';
  }
});

const box = document.querySelector('[data-count]');
if (box) {
  const limit = Number(box.form.dataset.limit), out = document.getElementById('count');
  const show = () => { out.textContent = `${box.value.length} of ${limit} letters.` + (box.value.length > limit ? ' Too long.' : ''); };
  box.addEventListener('input', show); show();
}
}
