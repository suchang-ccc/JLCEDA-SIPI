"""Self-contained SVG views. Scaling here is display-only."""

from html import escape

from jlceda_sipi.contracts import Section, Snapshot


def _axis(low, high):
    span = high - low
    if low == high:
        return lambda value: 0.5
    if span == float("inf"):
        return lambda value: (value / 2 - low / 2) / (high / 2 - low / 2)
    return lambda value: (value - low) / span


def board(snapshot: Snapshot) -> str:
    """Uniform scale in X and Y; overlay padding does not change board dimensions."""
    if not snapshot.segments:
        return '<p class="missing">没有可绘制的区段。</p>'
    traces = [trace for segment in snapshot.segments for trace in (segment.p, segment.n)]
    points = [point for trace in traces for point in (trace.start_m, trace.end_m)]
    xs, ys = zip(*points, strict=True)
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    # Divide before taking differences so a display span cannot overflow float64.
    extent = max(x1 / 2 - x0 / 2, y1 / 2 - y0 / 2)
    if not extent:
        return '<p class="missing">没有可绘制的非零长度区段。</p>'

    def xy(point):
        x, y = point
        return (35 + 730 * ((x / 2 - x0 / 2) / extent),
                35 + 730 * ((y1 / 2 - y / 2) / extent))

    w, h = xy((x1, y0))
    groups = []
    for i, segment in enumerate(snapshot.segments):
        lines = []
        for leg, trace in (("p", segment.p), ("n", segment.n)):
            xa, ya = xy(trace.start_m)
            xb, yb = xy(trace.end_m)
            label = escape(f"{segment.id} · {leg.upper()} · {', '.join(trace.ids)}")
            lines.append(
                f'<g id="trace-{i}-{leg}" class="trace {leg}"><title>{label}</title>'
                f'<line x1="{xa:.4f}" y1="{ya:.4f}" x2="{xb:.4f}" y2="{yb:.4f}"/></g>'
            )
        groups.append(f'<g id="segment-{i}" class="segment">{"".join(lines)}</g>')
    return (
        f'<svg class="board" viewBox="0 0 {w + 35:.4f} {h + 35:.4f}"'
        ' role="img" aria-label="同尺度走线中心线；P 青色，N 紫色，所选对象橙色">'
        '<rect width="100%" height="100%" rx="8"/>' + "".join(groups) + "</svg>"
    )


def chart(title, source, axis, xunit, series, yunit) -> str:
    """Plot recorded samples only; null splits a line and never becomes zero."""
    present = [v for _, ys in series for v in ys if v is not None]
    if not axis or not present:
        return f'<p class="missing">{escape(title)}：无可绘制的有限样本。{source}</p>'
    xmin, xmax, ymin, ymax = axis[0], axis[-1], min(present), max(present)
    xscale, yscale = _axis(xmin, xmax), _axis(ymin, ymax)
    marks = []
    palette = ("#007e82", "#654dc4", "#bd4f12")
    for index, (_, values) in enumerate(series):
        color = palette[index % len(palette)]
        current = []

        def flush():
            if len(current) == 1:
                x, y = current[0].split(",")
                marks.append(f'<circle cx="{x}" cy="{y}" r="3" fill="{color}"/>')
            elif current:
                points = " ".join(current)
                marks.append(f'<polyline points="{points}" fill="none" stroke="{color}"/>')
            current.clear()

        for x, y in zip(axis, values, strict=True):
            if y is None:
                flush()
            else:
                current.append(f"{90 + 500 * xscale(x):.2f},{130 - 102 * yscale(y):.2f}")
        flush()
    labels = (
        f'<text x="85" y="28" text-anchor="end">{ymax:.5g}</text>'
        f'<text x="85" y="131" text-anchor="end">{ymin:.5g}</text>'
        f'<text x="90" y="150">{xmin:.5g}</text>'
        f'<text x="590" y="150" text-anchor="end">{xmax:.5g}</text>'
    )
    legend = " · ".join(escape(name) for name, _ in series if name)
    return (
        f'<figure><figcaption>{escape(title)} · {escape(yunit)} / {escape(xunit)}</figcaption>'
        f'<svg viewBox="0 0 620 162" role="img" aria-label="{escape(title)}">'
        '<path class="axis" d="M90 23V130H590"/>' + labels + "".join(marks) + "</svg>"
        f'<small>{legend} {source}</small></figure>'
    )


def section_sketch(section: Section) -> str:
    """Layer order only: dimensions and material come from the accompanying record."""
    is_stripline = section.kind == "stripline"
    upper = '<rect x="26" y="15" width="268" height="9" fill="#af6432"/>' if is_stripline else ""
    coat = (
        '<rect x="26" y="34" width="268" height="21" fill="#cce9ec"/>'
        if section.coat_m and not is_stripline else ""
    )
    return (
        '<svg viewBox="0 0 320 117" role="img" aria-label="P、N 截面层序示意，非比例">'
        '<rect x="26" y="24" width="268" height="65" fill="#ebf4ed"/>' + upper + coat +
        '<rect x="88" y="48" width="48" height="15" fill="#007e82"/>'
        '<rect x="184" y="48" width="48" height="15" fill="#654dc4"/>'
        '<text x="112" y="59" text-anchor="middle" fill="white">P</text>'
        '<text x="208" y="59" text-anchor="middle" fill="white">N</text>'
        '<rect x="26" y="89" width="268" height="9" fill="#af6432"/></svg>'
    )
