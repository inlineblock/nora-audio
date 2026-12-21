// Nora's instrument glyphs share a 24-unit grid. Only registered shapes are rendered.
const shapes = new Map(Object.entries({
  down:'M6 9l6 6 6-6',
  close:'M6 6l12 12M6 18 18 6',
  full:'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5',
  exitFull:'M4 9h5V4m11 5h-5V4M9 20v-5H4m11 5v-5h5',
  inspect:'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM15 4v16',
  fold:'M9 6l6 6-6 6',
  more:'M5 12h.01m6.99 0h.01M19 12h.01',
  loop:'M3 11V9a4 4 0 0 1 4-4h13m-3-3 3 3-3 3m4 5v2a4 4 0 0 1-4 4H4m3-3-3 3 3 3',
  restart:'M5 5V19 M18 5 8 12l10 7Z',
  end:'M19 5v14M6 5l10 7-10 7Z',
  play:'M7 5.8c0-1.2 1.2-1.7 2.2-1.1l10 6.1c.9.6.9 1.8 0 2.4l-10 6.1c-1 .6-2.2.1-2.2-1.1Z',
  pause:'M6.7 5H10v14H6.7zM14 5h3.3v14H14z',
  folder:'M3.2 17V6a2 2 0 0 1 2-2h4.5l2.7 3H19a2 2 0 0 1 2 2M3.2 17.6l2-6.6H22l-2 7a2 2 0 0 1-2 1.5H5a1.8 1.8 0 0 1-1.8-1.9Z',
  download:'M12 3v12m-5-5 5 5 5-5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3',
  lock:'M7 10h10q2 0 2 2v7q0 2-2 2H7q-2 0-2-2v-7q0-2 2-2Zm1 0V7a4 4 0 0 1 8 0v3m-4 4v3',
  file:'M13 3H6q-1 0-1 1v16q0 1 1 1h12q1 0 1-1V9l-6-6Zm0 0v6h6M9 13h6m-6 4h4',
  tune:'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0Zm6 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0Z',
  layers:'M12 3 2 8l10 5 10-5-10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5',
  plus:'M5 12h14M12 5v14',
  minus:'M5 12h14',
  fit:'M3 5v14m18-14v14M6 12h12m-9-3-3 3 3 3m6-6 3 3-3 3',
  wave:'M2 12h2l2-5 3 11 4-15 3 17 2-8h4',
  track:'M4 10v4m4-8v12m4-9v6m4-11v16m4-10v4',
  kick:'M4 12a8 8 0 1 0 16 0 8 8 0 1 0-16 0ZM4 17l-2 4m18-4 2 4M8 12a4 4 0 0 1 4-4m0 11v-3',
  snare:'M3 11q9-5 18 0v7q-9 5-18 0v-7Zm0 0q9 5 18 0M8 14v5m8-5v5M4 4l8 4m3-2 5-4',
  hat:'M12 4v3m-9 4 9-4 9 4H3Zm0 4h18m-9 0v6m-4 0 4-3 4 3',
  bass:'M4 12h16M6 7h12M8 17h8M12 5v4m4 1v4m-6 1v4',
  keys:'M5 5h14q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM9 5v14m6-14v14M8 6v6h2V6m4 0v6h2V6',
  lead:'M2 12c3-15 7-7 10 0s7 15 10 0',
  bus:'M3 6h5l4 6h9m-18 6h5l4-6m5-4 4 4-4 4'
}))
const solid = new Set(['play','pause','restart','end'])
export function icon(name) {
  const path = shapes.get(name) || shapes.get('track')
  const weight = name==='more' ? 3.4 : name==='play' || name==='pause' ? 1 : 1.75
  return '<svg xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false" width="20" height="20" viewBox="0 0 24 24" fill="'+(solid.has(name)?'currentColor':'none')+'" stroke="currentColor" stroke-width="'+weight+'" stroke-linecap="round" stroke-linejoin="round"><path d="'+path+'"/></svg>'
}
if (typeof document!=='undefined') {
  document.querySelectorAll('[data-icon]').forEach(el=>{ el.innerHTML=icon(el.dataset.icon) })
  const extras = document.querySelector('.nr-more')
  if (extras) {
    const summary=extras.querySelector('summary')
    document.addEventListener('click',e=>{
      if (!extras.open || summary.contains(e.target)) return
      const item = extras.contains(e.target)
      extras.open=false
      if (item) summary.focus({preventScroll:true})
    })
    document.addEventListener('focusin',e=>{ if(extras.open&&!extras.contains(e.target)) extras.open=false })
    extras.addEventListener('keydown',e=>{
      if(e.key==='Escape'&&extras.open) { e.stopPropagation(); extras.open=false; summary.focus({preventScroll:true}) }
    })
  }
}
