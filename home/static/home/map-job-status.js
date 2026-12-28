(() => {
    'use strict';
    const root = document.getElementById('map-job-status');
    if (!root) return;
    const started = performance.now();
    let status = root.dataset.status || 'queued';
    let runningSince = status === 'running' ? started : 0;
    const fill = document.getElementById('map-job-fill');
    const track = fill?.parentElement;
    const order = ['queued', 'running', 'succeeded'];

    // The bar shows the phase honestly: in the queue, calculating (moves
    // slowly forward but never finishes on its own) and ready.
    const paint = () => {
        let value = 8;
        if (status === 'running') value = 25 + 67 * (1 - Math.exp(-(performance.now() - runningSince) / 15000));
        else if (status === 'succeeded') value = 100;
        else if (status !== 'queued') value = Number(track?.getAttribute('aria-valuenow')) || 0;
        if (fill) fill.style.width = value.toFixed(1) + '%';
        track?.setAttribute('aria-valuenow', String(Math.round(value)));
        track?.classList.toggle('is-error', !order.includes(status));
        root.querySelectorAll('.map-job-steps li').forEach((item) => {
            const index = order.indexOf(item.dataset.phase), current = order.indexOf(status);
            item.classList.toggle('is-current', index === current);
            item.classList.toggle('is-done', current > index);
        });
        const seconds = Math.round((performance.now() - started) / 1000);
        const elapsed = document.getElementById('map-job-elapsed');
        if (elapsed && ['queued', 'running'].includes(status)) elapsed.textContent = interpolate(ngettext('Tid på denne siden: %(seconds)s sekund.', 'Tid på denne siden: %(seconds)s sekunder.', seconds), {seconds}, true);
    };
    const timer = window.setInterval(paint, 250);
    paint();

    const update = async () => {
        if (document.hidden) { window.setTimeout(update, 4000); return; }
        try {
            const response = await fetch(root.dataset.statusUrl, {
                headers: {Accept: 'application/json'}, credentials: 'same-origin', cache: 'no-store'
            });
            if (!response.ok || response.redirected) return;
            const data = await response.json();
            if (data.status === 'running' && status !== 'running') runningSince = performance.now();
            status = data.status;
            document.getElementById('map-job-label').textContent = data.label;
            document.getElementById('map-job-message').textContent = data.message;
            const position = document.getElementById('map-job-position');
            position.hidden = !data.position;
            if (data.position) position.textContent = interpolate(gettext('Plass i køen: %(position)s.'), {position: data.position}, true);
            const result = document.getElementById('map-job-result');
            result.hidden = !data.result_url;
            if (data.result_url) result.href = data.result_url;
            document.getElementById('map-job-cancel').hidden = !data.can_cancel;
            paint();
            if (!['queued', 'running'].includes(data.status)) {
                window.clearInterval(timer);
                if (data.status === 'succeeded' && data.result_url && document.getElementById('map-job-auto-open')?.checked) {
                    window.setTimeout(() => window.location.assign(data.result_url), 600);
                }
                return;
            }
        } catch (_) {
            document.getElementById('map-job-message').textContent = gettext('Status kunne ikke hentes. Prøv «Oppdater status».');
        }
        // Check often at first, then less often for long calculations.
        window.setTimeout(update, performance.now() - started < 60000 ? 1500 : 4000);
    };
    if (['queued', 'running'].includes(status)) window.setTimeout(update, 1000);
    else window.clearInterval(timer);
})();
