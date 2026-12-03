/* 3 Dec 2026 (ZEUS-GAME-0004): ścieżka do hegemonii (rozwijanie, pamięć stanu) i okno awansu (WYM0034). */
(function () {
    'use strict';
    const KEY = 'entenda.geoPath.open';
    function initPath() {
        const toggle = document.getElementById('geo-path-toggle');
        const body = document.getElementById('geo-path-body');
        if (!toggle || !body) return;
        const set = open => {
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            body.hidden = !open;
            try { localStorage.setItem(KEY, open ? '1' : '0'); } catch (e) { /* tryb prywatny */ }
        };
        let open = false;
        try { open = localStorage.getItem(KEY) === '1'; } catch (e) { open = false; }
        set(open);
        toggle.addEventListener('click', () => set(toggle.getAttribute('aria-expanded') !== 'true'));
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
