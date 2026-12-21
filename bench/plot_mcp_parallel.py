#!/usr/bin/env python3
"""Draw the three comparable local-IPC measurements from a benchmark receipt."""
import argparse
from html import escape
import json
from pathlib import Path

MODES=(('eval','Separate eval','#8dbfff','circle'),('batch','Recipe batch','#f9a768','square'),('sweep','Typed sweep','#d1fb73','diamond'))
PANELS=(
 ('Median wave time','Milliseconds', 'wave_ms_p50',1,500,100),
 ('Request + response','KiB of UTF-8 JSONL', 'total_B_per_wave_p50',1024,192,48),
 ('Peak aggregate RSS','MiB (sampled)', 'peak_sampled_aggregate_rss_kib',1024,100,25),
)

def render(result):
    rows={(r['workers'],r['mode']):r['summary'] for r in result['cells']}
    n=sorted({w for w,_ in rows})
    assert n==[1,4,16,64]
    W,H=940,378
    lines=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" aria-labelledby="title desc">',
           '<title id="title">Nora v0.1.0: 128 matched renders at each concurrency level</title>',
           '<desc id="desc">Separate eval, recipe batch, and typed sweep shown for one, four, sixteen, and sixty-four warm local processes. Batching and sweeps reduce wire traffic. Resident memory grows at higher concurrency. Measurements are on the released Linux x86-64 executable. Audio output is bit-identical per take.</desc>',
           '<rect width="940" height="378" rx="22" fill="#181b22"/>']
    def text(x,y,s,size=12,fill='#aeb7c8',anchor='start',weight=400):
        lines.append(f'<text x="{x}" y="{y}" fill="{fill}" text-anchor="{anchor}" font-family="system-ui, sans-serif" font-size="{size}" font-weight="{weight}">{escape(s)}</text>')
    def line(x,y,X,Y,stroke='#363d4c'):
        lines.append(f'<path d="M{x:.2f} {y:.2f}L{X:.2f} {Y:.2f}" stroke="{stroke}" fill="none"/>')
    text(30,40,'Nora v0.1.0 · 128 renders per test',26,'#f2f4f8',weight=700)
    text(31,66,'Released Linux build  /  1, 4, 16 and 64 warm MCP processes  /  identical PCM per take',13)
    def point(mode,x,y,color):
        if mode=='circle': return f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4.4" fill="{color}"/>'
        if mode=='square': return f'<rect x="{x-4:.2f}" y="{y-4:.2f}" width="8" height="8" rx="1" fill="{color}"/>'
        return f'<path d="M{x:.2f} {y-5:.2f}l5 5-5 5-5-5Z" fill="{color}"/>'
    for i,(_,label,c,m) in enumerate(MODES):
        lx=32+i*130
        lines.append(point(m,lx+4,90,c));text(lx+16,94,label,12,'#d6dce8',weight=550)
    for i,(title,u,metric,base,ceiling,step) in enumerate(PANELS):
        L=30+i*303; bx=L+36; width=244; top=157; bot=310
        def y(v):return bot-v/ceiling*(bot-top)
        text(L,124,title,17,'#f2f4f8',weight=650)
        text(L,142,u,11)
        for v in range(0,ceiling+1,step):
            ly=y(v);line(bx,ly,bx+width,ly);text(bx-8,ly+4,str(v),10,anchor='end')
        for j,k in enumerate(n):
            x=bx+6+j*(width-16)/3
            text(x,329,str(k),11,anchor='middle')
        for s,_,c,m in MODES:
            coords=[(bx+6+j*(width-16)/3,y(rows[(k,s)][metric]/base)) for j,k in enumerate(n)]
            assert all(top<=p[1]<=bot for p in coords)
            d=' '.join(('M' if j==0 else 'L')+f'{x:.2f} {z:.2f}' for j,(x,z) in enumerate(coords))
            lines.append(f'<path d="{d}" fill="none" stroke="{c}" stroke-width="2.1" stroke-linecap="round"/>')
            for x,z in coords:lines.append(point(m,x,z,c))
    text(30,354,'Horizontal axis: warm MCP processes. Less time, traffic and RAM are better. See the linked receipt for exact values and tail latency.',11)
    return '\n'.join(lines+['</svg>',''])

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('receipt',type=Path)
    p.add_argument('svg',type=Path)
    args=p.parse_args()
    args.svg.write_text(render(json.loads(args.receipt.read_text())),encoding='utf-8')
