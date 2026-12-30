/*
  info.js: the (i) explanation popups (templates/_info.html).

  Tapping an (i) shows its explanation; tapping it again, tapping anywhere
  else, or pressing Escape hides it. Only one is open at a time.

  Loaded from base.html as a file because the app's security policy allows
  no inline scripts.
*/
(() => {
  const close = (btn) => {
    btn.setAttribute('aria-expanded', 'false');
    btn.nextElementSibling.hidden = true;
  };
  const closeAll = (except) => {
    document.querySelectorAll('.info-btn[aria-expanded="true"]').forEach((b) => {
      if (b !== except) close(b);
    });
  };
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.info-btn');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      const open = btn.getAttribute('aria-expanded') === 'true';
      closeAll(btn);
      if (open) {
        close(btn);
      } else {
        btn.setAttribute('aria-expanded', 'true');
        btn.nextElementSibling.hidden = false;
      }
      return;
    }
    if (!e.target.closest('.info-pop')) closeAll(null);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeAll(null);
  });
})();
