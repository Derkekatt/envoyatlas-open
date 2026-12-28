(() => {
    const data = document.getElementById('start-unit-coasts');
    const svg = document.querySelector('.party-lobby-layout .party-map-preview svg');
    if (!data || !svg) return;
    const coasts = JSON.parse(data.textContent);
    const outline = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    for (const [key, value] of Object.entries({fill: 'none', stroke: '#126cd3', 'stroke-width': '5', 'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke', 'pointer-events': 'none'})) outline.setAttribute(key, value);
    svg.append(outline);
    for (const select of document.querySelectorAll('select[name^="start_unit_"]')) {
        const mark = () => {
            const [kind, location = ''] = select.value.split(':');
            const [base, code] = location.split('/');
            outline.setAttribute('d', kind === 'Fleet' && code ? coasts[base]?.[code]?.path || '' : '');
        };
        select.addEventListener('change', mark);
        select.addEventListener('focus', mark);
    }
})();
