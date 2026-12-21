#!/usr/bin/env python3
"""Generate benchmark figures from checked-in raw JSON with the stdlib only."""
import argparse
from html import escape
import json
from math import log10
from pathlib import Path
from statistics import median

W, H = 960, 430
X0, X1, Y0, Y1 = 80, 904, 77, 318
COLORS = ("#285fb5", "#c05528", "#1f7b63", "#754da6", "#087fa0")


def med(rows):
    return median(row["wall_ms"] for row in rows)


def layout(title, subtitle, groups, scale, ticks):
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img">',
           f'<title>{escape(title)}</title><desc>{escape(subtitle)}</desc>',
           '<style>text{font-family:system-ui,sans-serif;fill:#172437}.tick{font-size:13px}.legend{font-size:14px}.axis{font-size:12px;fill:#33465e}</style>',
           f'<rect width="{W}" height="{H}" rx="16" fill="#f7f9fc"/>',
           f'<text x="34" y="34" font-size="24" font-weight="700">{escape(title)}</text>',
           f'<text x="34" y="58" font-size="14">{escape(subtitle)}</text>']
    low,high = map(log10,scale)
    def y(ms):
        log=log10(ms)
        return Y1-(Y1-Y0)*(log-low)/(high-low)
    def x(index):
        return X0+(X1-X0)*(index+0.5)/len(groups)
    for ms in ticks:
        pos=y(ms)
        out.append(f'<path d="M{X0} {pos:.1f}H{X1}" stroke="#d9e2ee" />')
        out.append(f'<text x="{X0-8}" y="{pos+4:.1f}" text-anchor="end" class="axis">{ms:g} ms</text>')
    for i,label in enumerate(groups):
        out.append(f'<text x="{x(i):.1f}" y="{Y1+22}" text-anchor="middle" class="tick">{escape(label)}</text>')
    return out,x,y


def legend(out, labels, colors):
    x=31
    for label,color in zip(labels,colors):
        out.append(f'<rect x="{x}" y="374" width="16" height="12" rx="2" fill="{color}" />')
        out.append(f'<text x="{x+24}" y="386" class="legend">{escape(label)}</text>')
        x += 24+len(label)*7+27


def first_round(report):
    names=("short_mix","bulk_mix","variants","fir127","fir1024")
    captions=("250 ms trim/mix","8 s bulk mix","8 variants","127-tap FIR","1,024-tap FIR")
    out,x,y=layout("M4 Max: CPU or Metal for audio DSP?",
                    "Median render wall time; smaller is better. Logarithmic scale; setup excluded.",captions,
                    (.002,10),(.003,.01,.03,.1,.3,1,3,10))
    for i,name in enumerate(names):
        case=report["cases"][name]
        values=(med(case["cpu"]["renders"]),med(case["gpu"]["fresh_buffers"]),med(case["gpu"]["resident_buffers"]))
        for j, value in enumerate(values):
            left=x(i)+(j-1)*29-11
            top=y(value)
            out.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="22" height="{Y1-top:.1f}" '
                       f'fill="{COLORS[j]}" rx="2"><title>{value:.3f} ms</title></rect>')
    legend(out,("CPU Accelerate","Metal fresh buffers","Metal resident buffers"),COLORS)
    out.append('<text x="31" y="409" class="axis">Fully measured Apple GPU path, including upload, synchronization and output copy. Not native Rattle.</text>')
    return "\n".join(out+["</svg>"])+"\n"


def long_tail(report):
    workloads=report["cases"]
    labels=[f"{r['impulse_frames']:,} taps" for r in workloads]
    out,x,y=layout("M4 Max: full York Minster convolution tail",
                   "Same 2-second stereo input and measured impulse response. Median elapsed, logarithmic scale.",
                   labels,(.7,90),(1,2,5,10,20,50,80))
    series = (
        ("Nora CPU portable",COLORS[3],[med(r["nora_cpu_portable"]["fresh_ir"]) for r in workloads]),
        ("SciPy CPU fresh",COLORS[0],[med(r["scipy_cpu_fft"]["fresh_ir"]) for r in workloads]),
        ("SciPy CPU resident","#68a0d6",[med(r["scipy_cpu_fft"]["resident_ir"]) for r in workloads]),
        ("Metal fresh",COLORS[1],[med(r["metal_gpu_fft"]["fresh_buffers"]) for r in workloads]),
        ("Metal resident",COLORS[2],[med(r["metal_gpu_fft"]["resident_buffers"]) for r in workloads]),
    )
    for j,(label,color,values) in enumerate(series):
        for i,value in enumerate(values):
            left=x(i)+(j-2)*25-10
            top=y(value)
            out.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="20" height="{Y1-top:.1f}" '
                       f'fill="{color}" rx="2"><title>{escape(label)}: {value:.3f} ms</title></rect>')
    legend(out,tuple(s[0] for s in series),tuple(s[1] for s in series))
    out.append('<text x="31" y="409" class="axis">Portable Nora is streaming; SciPy and Metal are offline whole-clip FFTs. Neither is native Rattle evidence.</text>')
    return "\n".join(out+["</svg>"])+"\n"


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir",type=Path,default=Path(__file__).parent/"results")
    p.add_argument("--out-dir",type=Path)
    args=p.parse_args()
    out=args.out_dir or args.data_dir
    out.mkdir(parents=True,exist_ok=True)
    for filename,fn,dest in (("m4max-dsp.json",first_round,"m4max-dsp.svg"),
                             ("m4max-york-tail.json",long_tail,"m4max-york-tail.svg")):
        report=json.loads((args.data_dir/filename).read_text())
        (out/dest).write_text(fn(report))


if __name__=="__main__":
    main()
