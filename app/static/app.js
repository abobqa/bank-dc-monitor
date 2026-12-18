// графики без внешних CDN: приложение работает в закрытом контуре
const ns = 'http://www.w3.org/2000/svg';

function drawChart(el) {
    const data = JSON.parse(el.dataset.chart || '[]').filter(
        x => x[el.dataset.key] !== null && Number.isFinite(Number(x[el.dataset.key]))
    );

    if (!data.length) {
        el.textContent = 'Нет данных за выбранный период';
        return;
    }

    const w = 600, h = 210, l = 55, r = 15, t = 12, b = 32;
    const vals = data.map(x => Number(x[el.dataset.key]));
    const target = Number(el.dataset.target);
    let min = el.dataset.key === 'pue' ? 1 : 0;
    let max = Math.max(...vals, Number.isFinite(target) ? target : 0, min + 0.01) * 1.08;

    if (max <= min) max = min + 1;

    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', 'График ' + el.dataset.key);

    const add = (tag, attrs, text) => {
        let n = document.createElementNS(ns, tag);

        for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
        if (text !== undefined) n.textContent = text;

        svg.append(n);
        return n;
    };

    const x = i => l + (w - l - r) * (data.length === 1 ? .5 : i / (data.length - 1));
    const y = v => h - b - (v - min) / (max - min) * (h - t - b);

    for (let i = 0; i < 5; i++) {
        let v = min + (max - min) * i / 4;

        add('line', {
            x1: l,
            x2: w - r,
            y1: y(v),
            y2: y(v),
            stroke: '#dfe6ee'
        });

        add('text', {
            x: l - 8,
            y: y(v) + 4,
            'text-anchor': 'end'
        }, Number(v.toFixed(max < 10 ? 2 : 0)).toLocaleString('ru-RU'));
    }

    if (Number.isFinite(target)) {
        add('line', {
            x1: l,
            x2: w - r,
            y1: y(target),
            y2: y(target),
            stroke: '#a36b3c',
            'stroke-dasharray': '5 5'
        });
    }

    if (data.length > 1) {
        let points = data.map((d, i) => `${x(i)},${y(vals[i])}`).join(' ');

        add('polyline', {
            points,
            fill: 'none',
            stroke: '#35678e',
            'stroke-width': 2.4,
            'stroke-linejoin': 'round'
        });
    }

    data.forEach((d, i) => {
        const dot = add('circle', {
            cx: x(i),
            cy: y(vals[i]),
            r: data.length > 50 ? 1.5 : 3,
            fill: '#35678e'
        });

        const title = document.createElementNS(ns, 'title');
        title.textContent = `${d[el.dataset.label || 'date']}: ${vals[i]}`;
        dot.append(title);

        if (
            i === 0 ||
            i === data.length - 1 ||
            (i % Math.max(1, Math.ceil(data.length / 5)) === 0 &&
                data.length - 1 - i >= Math.max(1, Math.floor(data.length / 10)))
        ) {
            const date = String(d[el.dataset.label || 'date']);

            add('text', {
                x: x(i),
                y: h - 9,
                'text-anchor': i === 0 ? 'start' : i === data.length - 1 ? 'end' : 'middle'
            }, el.dataset.label === 'ts' ? date.slice(11, 19) : date.slice(5, 10));
        }
    });

    el.replaceChildren(svg);
}

document.querySelectorAll('[data-chart]').forEach(drawChart);

document.querySelectorAll('form[data-confirm]').forEach(form =>
    form.addEventListener('submit', e => {
        const value = prompt(form.dataset.confirm);

        if (value === null) {
            e.preventDefault();
            return;
        }

        form.elements.confirm.value = value;
    })
);
