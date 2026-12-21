// A bounded, DOM-only subset for authored liner notes. There is deliberately
// no HTML interpretation, remote image loading, plugin execution or upload.
export const MAX_NOTES_BYTES=32768;
const utf8=new TextEncoder();
const control=/\p{Cc}/u;
const forbidden=/[\p{Cc}\p{White_Space}\\]/u;

export function notesSource(value){
  if(typeof value!=='string'||!value.length||value.length>MAX_NOTES_BYTES||
     utf8.encode(value).length>MAX_NOTES_BYTES||control.test(value.replace(/[\t\r\n]/g,'')))
    throw Error('Project notes must be 1–32 KiB of plain UTF-8 Markdown.');
  return value.replace(/\r\n?/g,'\n');
}
export function safeNoteLink(raw){
  if(typeof raw!=='string'||raw.length>2048||forbidden.test(raw)||!/^https?:\/\//i.test(raw))return null;
  try{
    const u=new URL(raw);
    if(!u.hostname||u.username||u.password||!['https:','http:'].includes(u.protocol))return null;
    return u.href;
  }catch{return null;}
}

function appendText(out,source){
  if(!source)return;
  const previous=out.at(-1);
  if(previous?.type==='text')previous.text+=source;else out.push({type:'text',text:source});
}

export function noteInline(line,depth=0){
  if(depth>=5)return [{type:'text',text:line}];
  const out=[];
  let start=0,i=0;
  const take=(type,end,parts)=>{appendText(out,line.slice(start,i));out.push({type,...parts});start=i=end;};
  const near=(value,from,window)=>{const p=line.slice(from,from+window).indexOf(value);return p<0?-1:from+p;};
  while(i<line.length){
    const ch=line[i];
    if(ch==='\\'&&i+1<line.length&&/[\\`*_[\]()!~#>+.\-]/.test(line[i+1])){
      appendText(out,line.slice(start,i)+line[i+1]);start=i=i+2;continue;
    }
    if(ch==='`'){
      const end=near('`',i+1,2049);
      if(end>i+1){take('code',end+1,{text:line.slice(i+1,end)});continue;}
    }
    if(ch==='['||ch==='!'&&line[i+1]==='['){
      const image=ch==='!', labelStart=i+(image?2:1);
      const labelEnd=near('](',labelStart,513);
      let urlEnd=-1,parens=0;
      if(labelEnd>=0)for(let j=labelEnd+2;j<Math.min(labelEnd+2051,line.length);j++){
        if(line[j]==='(')parens++;
        else if(line[j]===')'){if(!parens){urlEnd=j;break;}parens--;}
      }
      if(urlEnd>0){
        const label=line.slice(labelStart,labelEnd), raw=line.slice(labelEnd+2,urlEnd);
        const url=safeNoteLink(raw.startsWith('<')&&raw.endsWith('>')?raw.slice(1,-1):raw);
        if(!image&&url&&label){take('link',urlEnd+1,{url,text:label});continue;}
        // Blocked links and images render their author text, never a fetch.
        appendText(out,line.slice(start,i)+label);start=i=urlEnd+1;continue;
      }
    }
    if((ch==='*'||ch==='_')&&(ch!=='_'||i===0||/\W/.test(line[i-1]))){
      const mark=line[i+1]===ch?ch+ch:ch, from=i+mark.length;
      const end=near(mark,from,2049);
      if(end>from&&!/\s/.test(line[from])&&!/\s/.test(line[end-1])){
        take(mark.length===2?'strong':'em',end+mark.length,{items:noteInline(line.slice(from,end),depth+1)});continue;
      }
    }
    i++;
  }
  appendText(out,line.slice(start));
  return out;
}

const heading=/^ {0,3}(#{1,6})\s+(.+)$/;
const fence=/^ {0,3}(`{3,}|~{3,})([^\r\n]*)$/;
const list=/^ {0,3}([-+*]|[1-9]\d{0,5}[.)])\s+(.+)$/;
const quote=/^ {0,3}> ?/;
const rule=/^ {0,3}(?:-(?:\s*-){2,}|\*(?:\s*\*){2,}|_(?:\s*_){2,})\s*$/;
const block=line=>heading.test(line)||fence.test(line)||list.test(line)||quote.test(line)||rule.test(line);
function blocks(lines,depth=0){
  const out=[];
  let i=0;
  while(i<lines.length){
    const line=lines[i++];
    if(!line.trim())continue;
    const f=line.match(fence);
    if(f){
      const code=[];
      while(i<lines.length){
        const t=lines[i++], end=t.trim();
        if(end.length>=f[1].length&&Array.from(end).every(c=>c===f[1][0]))break;
        code.push(t);
      }
      out.push({type:'pre',text:code.join('\n')});continue;
    }
    const h=line.match(heading);
    if(h){out.push({type:'heading',level:h[1].length,items:noteInline(h[2].replace(/\s+#+\s*$/,''))});continue;}
    if(rule.test(line)){out.push({type:'hr'});continue;}
    const item=line.match(list);
    if(item){
      const ordered=/^\d/.test(item[1]), values=[];
      const appendItem=(lead,match)=>{
        const content=[match[2]], indent=lead.length-match[2].length;
        while(i<lines.length){
          const row=lines[i], text=row.trimStart();
          // Only plain text indented to the content column continues this item.
          if(!text||row.length-text.length<indent||block(text))break;
          content.push(lines[i++].trim());
        }
        values.push(noteInline(content.join(' ')));
      };
      appendItem(line,item);
      while(i<lines.length){
        const lead=lines[i], next=lead.match(list);
        if(!next||/^\d/.test(next[1])!==ordered)break;
        i++;appendItem(lead,next);
      }
      out.push({type:ordered?'ol':'ul',start:ordered?parseInt(item[1],10):1,values});continue;
    }
    if(depth<4&&quote.test(line)){
      const content=[line.replace(quote,'')];
      while(i<lines.length&&quote.test(lines[i]))content.push(lines[i++].replace(quote,''));
      out.push({type:'quote',children:blocks(content,depth+1)});continue;
    }
    const p=[line.trim()];
    while(i<lines.length&&lines[i].trim()&&!block(lines[i]))p.push(lines[i++].trim());
    out.push({type:'p',items:noteInline(p.join(' '))});
  }
  return out;
}
export function parseNotes(markdown){return blocks(notesSource(markdown).split('\n'));}
const node=(doc,tag,s)=>{const el=doc.createElement(tag);if(s!==undefined)el.textContent=s;return el;};
export function noteLink(doc,url,label){
  const safe=safeNoteLink(url);
  if(!safe)return doc.createTextNode(label);
  const a=node(doc,'a',label);a.href=safe;a.target='_blank';a.rel='noopener noreferrer';return a;
}
function renderInline(doc,items,parent){
  for(const i of items){
    if(i.type==='text')parent.append(doc.createTextNode(i.text));
    else if(i.type==='link')parent.append(noteLink(doc,i.url,i.text));
    else if(i.type==='code')parent.append(node(doc,'code',i.text));
    else if(i.type==='strong'||i.type==='em'){const span=node(doc,i.type);renderInline(doc,i.items,span);parent.append(span);}
  }
}
export function renderNotes(markdown,doc=document){
  const root=doc.createDocumentFragment();
  function add(parent,entries){
    for(const item of entries){
      if(item.type==='pre'){const p=node(doc,'pre');p.append(node(doc,'code',item.text));parent.append(p);}
      else if(item.type==='hr')parent.append(node(doc,'hr'));
      else if(item.type==='quote'){const q=node(doc,'blockquote');add(q,item.children);parent.append(q);}
      else if(item.type==='ol'||item.type==='ul'){
        const x=node(doc,item.type);if(item.type==='ol')x.start=item.start;
        for(const row of item.values){const li=node(doc,'li');renderInline(doc,row,li);x.append(li);}
        parent.append(x);
      }else{const p=node(doc,item.type==='heading'?'h'+item.level:'p');renderInline(doc,item.items,p);parent.append(p);}
    }
  }
  add(root,parseNotes(markdown));
  return root;
}
