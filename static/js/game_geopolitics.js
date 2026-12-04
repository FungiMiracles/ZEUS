/* 3 Dec 2026 (ZEUS-GAME-0004): ścieżka do hegemonii (rozwijanie) i okno awansu (WYM0034). */
(function () {
    'use strict';
    // 4 Dec 2026: pasek rozwija się tylko na bieżącym ekranie — po przejściu na inny ekran gry jest znowu zwinięty.
    const KEY = 'entenda.geoPath.open';
    function initPath() {
        const toggle = document.getElementById('geo-path-toggle');
        const body = document.getElementById('geo-path-body');
        if (!toggle || !body) return;
        try { localStorage.removeItem(KEY); } catch (e) { /* tryb prywatny */ }
        const set = open => {
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            body.hidden = !open;
        };
        set(false);
        toggle.addEventListener('click', () => set(toggle.getAttribute('aria-expanded') !== 'true'));
        window.addEventListener('pageshow', event => { if (event.persisted) set(false); });   // powrót „Wstecz” z pamięci przeglądarki
    }
    function initPromotion() {
        const dialog = document.getElementById('geo-promotion');
        if (!dialog || typeof dialog.showModal !== 'function') return;
        const close = () => {
            if (dialog.open) dialog.close();
            fetch('/game/status-geopolityczny/widziane', {
                method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': dialog.dataset.csrf || '' }, body: '{}'
            }).catch(() => {});
        };
        document.getElementById('geo-promotion-close')?.addEventListener('click', close);
        dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
        dialog.showModal();
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { initPath(); initPromotion(); });
    else { initPath(); initPromotion(); }
}());
