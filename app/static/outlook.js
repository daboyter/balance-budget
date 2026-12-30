/*
  outlook.js: tooltips for the Outlook charts (templates/outlook.html).
  Every column in a chart is a transparent rect with data-tip: a title line,
  then "name|value" lines. Hover (or tap, on the phone) shows them in a small
  box beside the pointer. Loaded as a file because the app's security policy
  allows no inline scripts. Without it, the rects' <title> still works.
*/
document.querySelectorAll('.oc-plot').forEach((plot) => {
  const box = document.createElement('div');
  box.className = 'oc-tip';
  box.hidden = true;
  plot.appendChild(box);
  plot.querySelectorAll('.oc-hit title').forEach((t) => t.remove());
  let on = null;

  function show(rect, ev) {
    if (on !== rect) {
      if (on) on.classList.remove('on');
      on = rect;
      rect.classList.add('on');
      const [title, ...rows] = rect.dataset.tip.split('\n');
      const head = document.createElement('b');
      head.textContent = title;
      box.replaceChildren(head);
      rows.forEach((r) => {
        const [name, value] = r.split('|');
        const line = document.createElement('div');
        const a = document.createElement('span'); a.textContent = name;
        const b = document.createElement('span'); b.textContent = value;
        line.append(a, b);
        box.appendChild(line);
      });
      box.hidden = false;
    }
    const area = plot.getBoundingClientRect();
    const x = ev.clientX - area.left, y = ev.clientY - area.top;
    let left = x + 14;
    if (left + box.offsetWidth > area.width) left = Math.max(0, x - box.offsetWidth - 14);
    box.style.left = left + 'px';
    box.style.top = Math.max(0, Math.min(y - box.offsetHeight / 2, area.height - box.offsetHeight)) + 'px';
  }

  function hide() {
    if (on) on.classList.remove('on');
    on = null;
    box.hidden = true;
  }

  plot.addEventListener('pointermove', (ev) => {
    const rect = ev.target.closest('.oc-hit');
    if (rect) show(rect, ev); else hide();
  });
  plot.addEventListener('pointerdown', (ev) => {
    const rect = ev.target.closest('.oc-hit');
    if (rect) show(rect, ev);
  });
  plot.addEventListener('pointerleave', (ev) => { if (ev.pointerType === 'mouse') hide(); });
  document.addEventListener('pointerdown', (ev) => { if (!plot.contains(ev.target)) hide(); });
});
