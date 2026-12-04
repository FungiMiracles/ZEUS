/* 3 Dec 2026 (ZEUS-GAME-0004): ścieżka do hegemonii (rozwijanie) i okno awansu (WYM0034). */
(function () {
    'use strict';
    // 4 Dec 2026: pasek rozwija się tylko na bieżącym ekranie — po przejściu na inny ekran gry jest znowu zwinięty.
    const KEY = 'entenda.geoPath.open';
    const GAP = 8;
    function initPath() {
        const toggle = document.getElementById('geo-path-toggle');
        const body = document.getElementById('geo-path-body');
        const scroller = document.getElementById('geo-path-scroll');
        if (!toggle || !body) return;
        try { localStorage.removeItem(KEY); } catch (e) { /* tryb prywatny */ }
        const steps = Array.from(body.querySelectorAll('.geo-step'));
        const arrows = Array.from(body.querySelectorAll('[data-geo-scroll]'));
        let openStep = null;
        let openTip = null;
        // warstwa dymków w <body>: dymek wychodzi poza pasek i jest nad ekranem gry (telefony przycinały go w przewijanym pasku)
        let layer = document.getElementById('geo-tip-layer');
        if (!layer) {
            layer = document.createElement('div');
            layer.id = 'geo-tip-layer';
            document.body.appendChild(layer);
        }

        // Dymek tuż pod kulą (nad nią, gdy pod spodem brakuje miejsca), w granicach ekranu.
        function place(step, tip) {
            const orb = step.querySelector('.geo-orb') || step;
            if (!tip) return;
            const r = orb.getBoundingClientRect();
            const vw = document.documentElement.clientWidth;
            const vh = window.innerHeight;
            const width = tip.offsetWidth;
            const height = tip.offsetHeight;
            const center = r.left + r.width / 2;
            const x = Math.max(GAP, Math.min(center - width / 2, vw - width - GAP));
            const below = vh - r.bottom - GAP * 2;
            const above = r.top - GAP * 2;
            const up = height > below && above > below;
            tip.classList.toggle('is-above', up);
            tip.style.setProperty('--tip-x', `${Math.round(x)}px`);
            tip.style.setProperty('--tip-space', `${Math.round(above)}px`);
            tip.style.setProperty('--tip-y', `${Math.round(up ? Math.max(GAP, r.top - GAP - Math.min(height, above)) : r.bottom + GAP)}px`);
        }
        function show(step) {
            if (openStep === step) return;
            if (openStep) hide();
            const tip = step.querySelector('.geo-tip');
            openStep = step;
            step.classList.add('is-tip-open');
            if (!tip) return;
            openTip = tip;
            tip.classList.toggle('is-locked', step.classList.contains('is-locked'));
            layer.appendChild(tip);   // dymek wraca do kuli w hide()
            place(step, tip);
        }
        function hide() {
            if (openStep) {
                openStep.classList.remove('is-tip-open');
                if (openTip) openStep.appendChild(openTip);
            }
            openStep = null;
            openTip = null;
        }
        steps.forEach(step => {
            step.addEventListener('pointerenter', event => { if (event.pointerType === 'mouse') show(step); });
            step.addEventListener('pointerleave', event => { if (event.pointerType === 'mouse' && openStep === step) hide(); });
            step.addEventListener('focusin', () => show(step));
            step.addEventListener('focusout', event => { if (!step.contains(event.relatedTarget) && openStep === step) hide(); });
            // dotyk: stuknięcie kuli pokazuje dymek, drugie stuknięcie go zamyka (stan sprzed dotyku — fokus otwiera dymek wcześniej)
            let wasOpen = false;
            step.addEventListener('pointerdown', () => { wasOpen = openStep === step; });
            step.addEventListener('click', () => {
                if (wasOpen && event.pointerType !== 'mouse') { hide(); step.blur(); }
                else show(step);
                wasOpen = false;
            });
        });
        document.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); });
        document.addEventListener('pointerdown', event => { if (openStep && !openStep.contains(event.target) && !layer.contains(event.target)) hide(); }, true);
        window.addEventListener('scroll', hide, { passive: true });
        window.addEventListener('resize', () => { hide(); updateArrows(); });

        // Przewijanie ścieżki w lewo i w prawo
        function updateArrows() {
            if (!scroller) return;
            const max = scroller.scrollWidth - scroller.clientWidth;
            const overflow = !body.hidden && max > 2;
            arrows.forEach(button => {
                const dir = Number(button.dataset.geoScroll);
                button.hidden = !overflow;   // kolumna strzałki tylko, gdy ścieżka się nie mieści
                button.disabled = dir < 0 ? scroller.scrollLeft <= 2 : scroller.scrollLeft >= max - 2;   // na końcu ukryta bez przesunięcia układu
            });
        }
        if (scroller) {
            scroller.addEventListener('scroll', () => { hide(); updateArrows(); }, { passive: true });
            arrows.forEach(button => button.addEventListener('click', () => {
                const step = steps[0] ? steps[0].getBoundingClientRect().width : 120;
                const max = scroller.scrollWidth - scroller.clientWidth;
                let target = scroller.scrollLeft + Number(button.dataset.geoScroll) * Math.max(step, scroller.clientWidth * 0.6);
                if (target > max - 40) target = max;   // bez kilku pikseli niedosytu na końcach
                if (target < 40) target = 0;
                scroller.scrollTo({ left: target, behavior: 'smooth' });
            }));
        }
        // po rozwinięciu bieżący status widoczny na środku (telefon)
        function revealCurrent() {
            const current = body.querySelector('.geo-step.is-current');
            if (!scroller || !current || scroller.scrollWidth <= scroller.clientWidth) return;
            const left = current.offsetLeft - (scroller.clientWidth - current.offsetWidth) / 2;
            scroller.scrollTo({ left: Math.max(0, left), behavior: 'auto' });
        }

        const set = open => {
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            body.hidden = !open;
            hide();
            if (open) revealCurrent();
            updateArrows();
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
