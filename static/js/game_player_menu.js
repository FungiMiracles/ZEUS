"use strict";
// 30 Nov 2026 (ZEUS-GAME-0002): menu pod nazwą gracza i okno „Zgłoś błąd” (zgłoszenie trafia do HELIOS przez serwer gry).
(() => {
  const menus = [...document.querySelectorAll('[data-player-menu]')];
  // Zamknięcie menu po kliknięciu poza nim i klawiszem Escape.
  document.addEventListener('click', event => { for (const menu of menus) if (menu.open && !menu.contains(event.target)) menu.open = false; });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    for (const menu of menus) if (menu.open) { menu.open = false; menu.querySelector('summary')?.focus(); }
  });
  // „Panel administratora” w menu górnego paska otwiera to samo okno co w panelu bocznym.
  document.querySelectorAll('[data-admin-open]').forEach(button => button.addEventListener('click', () => {
    button.closest('details')?.removeAttribute('open');
    document.getElementById('sidebar-admin-open')?.click();
  }));
  const dialog = document.getElementById('bug-report-dialog'), form = document.getElementById('bug-report-form');
  if (!dialog || !form) return;
  const title = form.elements.title, text = form.elements.description, counter = document.getElementById('bug-report-counter');
  const status = document.getElementById('bug-report-status'), submit = form.querySelector('.bug-report-submit');
  const say = (message, kind) => { status.textContent = message || ''; status.hidden = !message; status.className = 'bug-report-status' + (kind ? ' is-' + kind : ''); };
  const count = () => { counter.textContent = `${text.value.replace(/\r\n/g, '\n').length.toLocaleString('pl-PL')} / 10 000 znaków`; };
  text.addEventListener('input', count);
  document.querySelectorAll('[data-bug-report-open]').forEach(button => button.addEventListener('click', () => {
    button.closest('details')?.removeAttribute('open');
    form.reset(); say(''); count(); submit.disabled = false; submit.hidden = false;
    form.querySelector('[data-bug-report-cancel]').textContent = 'Anuluj';
    dialog.showModal(); title.focus();
  }));
  form.querySelector('[data-bug-report-cancel]').addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!title.value.trim()) { say('Podaj tytuł błędu.', 'error'); title.focus(); return; }
    if (!text.value.trim()) { say('Opisz błąd.', 'error'); text.focus(); return; }
    submit.disabled = true; say('Wysyłanie zgłoszenia…');
    try {
      const response = await fetch(form.dataset.url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': form.dataset.csrf},
        body: JSON.stringify({title: title.value, description: text.value})});
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Nie udało się wysłać zgłoszenia.');
      say(data.message || 'Dziękujemy! Zgłoszenie zostało zarejestrowane.', 'success');
      submit.hidden = true; form.querySelector('[data-bug-report-cancel]').textContent = 'Zamknij';
    } catch (error) { say(error.message, 'error'); submit.disabled = false; }
  });
})();
