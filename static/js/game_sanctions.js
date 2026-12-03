/* 3 Dec 2026 (ZEUS-GAME-0004 / WYM0033): okno sankcji gospodarczych na ekranie Dyplomacji. */
(function () {
    'use strict';
    const node = document.getElementById('diplomacy-map-config');
    const dialog = document.getElementById('sanctions-dialog');
    if (!node || !dialog) return;
    const config = (JSON.parse(node.textContent).sanctions) || {};
    const form = document.getElementById('sanctions-form'), goods = document.getElementById('sanctions-goods');
    const months = document.getElementById('sanctions-months'), error = document.getElementById('sanctions-error');
    const all = document.getElementById('sanctions-all'), submit = document.getElementById('sanctions-submit');
    let target = null;
    (config.goods || []).forEach(item => {
        const label = document.createElement('label'), input = document.createElement('input'), icon = document.createElement('img'), text = document.createElement('span');
        input.type = 'checkbox'; input.value = item.code; input.name = 'goods';
        icon.src = item.icon; icon.alt = ''; text.textContent = item.label;
        label.append(input, icon, text); goods.append(label);
    });
    (config.months || []).forEach(value => {
        const option = document.createElement('option');
        option.value = value; option.textContent = value === 12 ? '12 miesięcy (rok)' : value === 3 ? '3 miesiące' : `${value} miesięcy`;
        months.append(option);
    });
    const boxes = () => [...goods.querySelectorAll('input[name="goods"]')];
    all.addEventListener('change', () => boxes().forEach(box => { box.checked = all.checked; }));
    goods.addEventListener('change', () => { all.checked = boxes().every(box => box.checked); });
    async function post(url, body) {
        const response = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': config.csrf || '' }, body: JSON.stringify(body) });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || 'Nie udało się zapisać sankcji.');
        return data;
    }
    form.addEventListener('submit', async event => {
        event.preventDefault(); error.textContent = '';
        const chosen = boxes().filter(box => box.checked).map(box => box.value);
        if (!chosen.length) { error.textContent = 'Zaznacz co najmniej jeden towar.'; return; }
        submit.disabled = true;
        try {
            const id = (crypto.randomUUID && crypto.randomUUID()) || String(Date.now());
            await post(config.imposeUrl, { request_id: id, target_id: target, goods: chosen, months: Number(months.value) });
            dialog.close(); window.location.reload();
        } catch (exc) { error.textContent = exc.message; } finally { submit.disabled = false; }
    });
    document.getElementById('sanctions-cancel').addEventListener('click', () => dialog.close());
    document.querySelectorAll('.sanctions-lift').forEach(button => button.addEventListener('click', async () => {
        if (!window.confirm('Znieść sankcje gospodarcze?')) return;
        button.disabled = true;
        try { await post(config.liftUrl, { sanction_id: Number(button.dataset.sanctionId) }); window.location.reload(); }
        catch (exc) { window.alert(exc.message); button.disabled = false; }
    }));
    window.GameSanctions = {
        open(id, name) {
            target = Number(id); error.textContent = ''; all.checked = false; boxes().forEach(box => { box.checked = false; });
            document.getElementById('sanctions-target-name').textContent = name || '';
            dialog.showModal();
        }
    };
}());
