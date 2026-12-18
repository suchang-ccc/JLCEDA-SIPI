"""Report-wide local styles. Fragment links work with JavaScript disabled."""

CSS = """
:root{color-scheme:light;--ink:#17283b;--muted:#45576a;--accent:#006c70;--line:#cedbe3;
background:#eef3f5;color:var(--ink);font-family:system-ui,"Microsoft YaHei",sans-serif}
*{box-sizing:border-box}
body{max-width:1120px;margin:auto;padding:24px clamp(12px,4vw,42px);line-height:1.55;overflow-wrap:anywhere}
header,section{background:white;border:1px solid var(--line);border-radius:12px;padding:clamp(14px,3vw,26px);margin:0 0 16px}
header{border-top:5px solid var(--accent)}
h1,h2,h3,p{margin:0 0 .7em}h1{font-size:clamp(1.55rem,4vw,2.45rem)}
h2{font-size:1.25rem}h3{font-size:1.05rem}code,small{color:var(--muted)}
nav{display:flex;flex-wrap:wrap;gap:8px 16px;margin:12px 0 0}
a{color:var(--accent);text-underline-offset:3px}
a:focus-visible{outline:3px solid #a54b16;outline-offset:3px}
.tag{margin:0 0 12px;border-inline-start:4px solid #007e82;background:#e7f6f4;padding:10px 12px}
.blocked{border-color:#ac481a;background:#fff1e8}
.missing{background:#f2f4f6;color:var(--muted);padding:9px 12px}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:8px 20px;margin:12px 0}
.summary div{border-bottom:1px solid var(--line);padding:5px 0}
dt{color:var(--muted);font-size:.88em}dd{margin:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:12px}
.scroll{overflow:auto;margin:8px 0 16px}
table{width:100%;border-collapse:collapse;text-align:left}
th,td{padding:8px;vertical-align:top;border-bottom:1px solid var(--line)}
th{background:#eaf3f5}tbody tr:target{background:#fff4dc}
figure{margin:0;padding:10px;border:1px solid var(--line);border-radius:8px;min-width:0}
figcaption{font-weight:650;margin-bottom:5px}
svg{display:block;width:100%;max-height:380px}svg text{font:11px system-ui}
.axis{stroke:#708897;fill:none}polyline{stroke-width:2}
.board{margin:10px 0;background:#142637;border-radius:8px;scroll-margin:15vh}
.board .segment,.board .trace{scroll-margin-block-start:40vh}
.board rect{fill:#142637}.board line{stroke-width:2.2;vector-effect:non-scaling-stroke;stroke-linecap:round}
.board .p line{stroke:#71dddb}.board .n line{stroke:#c3b2ff}
.board .trace:target line,.board .segment:target line{stroke:#ffb458;stroke-width:3.3}
article+article{border-top:1px solid var(--line);margin-top:12px;padding-top:12px}
"""
