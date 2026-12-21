import {MAX_NOTES_BYTES,noteLink,notesSource,renderNotes} from './markdown.mjs';

const E=(tag,cls,label)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(label!==undefined)el.textContent=label;return el;};
const licenseLinks=new Map([
  ['CC0-1.0','https://creativecommons.org/publicdomain/zero/1.0/'],
  ['CC-BY-3.0','https://creativecommons.org/licenses/by/3.0/'],
  ['CC-BY-4.0','https://creativecommons.org/licenses/by/4.0/'],
  ['CC-BY-SA-3.0','https://creativecommons.org/licenses/by-sa/3.0/'],
  ['CC-BY-SA-4.0','https://creativecommons.org/licenses/by-sa/4.0/']
]);
export async function archiveNotes(archive,{signal}={}){
  if(!archive.notes)return null;
  const item=await archive.member(archive.notes,{signal});
  if(item.kind!=='notes'||item.role!=='notes')throw Error('The project points to a file that is not its notes document.');
  return notesSource(await archive.readText(item,MAX_NOTES_BYTES,{signal}));
}

function safeOrigins(origin,parent){
  let from=0;
  for(const match of origin.matchAll(/https?:\/\/[^\s<>]+/gi)){
    parent.append(document.createTextNode(origin.slice(from,match.index)));
    const url=match[0].replace(/[.,;]+$/,'');
    parent.append(noteLink(document,url,url),document.createTextNode(match[0].slice(url.length)));
    from=match.index+match[0].length;
  }
  parent.append(document.createTextNode(origin.slice(from)));
}

function rightsRow(credit){
  const detail=E('details','notes-credit');
  const summary=E('summary');
  summary.append(E('span','notes-credit-name',credit.name),E('span','notes-credit-license',credit.license||''));
  detail.append(summary);
  const body=E('div','notes-credit-description');
  const p=E('p');p.append(E('strong','','License: '));
  const link=licenseLinks.get(credit.license);
  p.append(link?noteLink(document,link,credit.license):document.createTextNode(credit.license));
  body.append(p);
  if(credit.origin){const info=E('p');safeOrigins(credit.origin,info);body.append(info);}
  detail.append(body);return detail;
}
export function demoNoteMetadata(data){
  if(!data||typeof data!=='object'||!Array.isArray(data.rights))throw Error('Invalid demo notes metadata.');
  // Only an explicitly selected compiled demo provides this static metadata;
  // the archive itself remains canonical for user-local files.
  if(data.rights.length>65536)throw Error('Demo credits exceed the archive metadata budget.');
  const rights=data.rights.map(r=>{
    if(!r||typeof r.name!=='string'||typeof r.license!=='string'||typeof r.origin!=='string'||
       r.name.length>96||r.license.length>100||r.origin.length>4096)throw Error('Invalid demo credit row.');
    return {name:r.name,license:r.license,origin:r.origin};
  });
  const note=data.markdown==null?null:notesSource(data.markdown);
  return {text:async()=>note,count:rights.length,page:async offset=>{
    const end=Math.min(rights.length,offset+64);
    return {entries:rights.slice(offset,end),next:end<rights.length?end:null};
  }};
}
export function createNotesPanel(){
  const dialog=document.getElementById('notesDialog'),title=document.getElementById('notes-title');
  const body=document.getElementById('notes-body'),close=document.getElementById('notes-close');
  let active=null,restore=null;
  close.onclick=()=>dialog.close();
  dialog.addEventListener('close',()=>{active?.abort();active=null;restore?.focus();restore=null;});
  async function open({title:label,archive,metadata}){
    active?.abort();
    const ctrl=new AbortController();active=ctrl;
    const signal=ctrl.signal;
    const read=archive?(opts=>archiveNotes(archive,opts)):metadata?.text;
    // Archive member listing is already paginated and never reads audio bodies.
    const page=archive?.page??metadata?.page;
    title.textContent=label;
    const article=E('article','notes-markdown');
    const credits=E('section','notes-credits');
    const catalog=E('div','notes-rights-list');
    const summary=E('p','notes-empty');
    const controls=E('div','notes-page');
    const back=E('button','notes-more','Previous'),more=E('button','notes-more','Next');
    back.type=more.type='button';back.hidden=more.hidden=true;
    controls.append(back,more);
    credits.append(E('h3','','Source credits'),catalog,summary,controls);
    body.replaceChildren(article,credits);
    if(!dialog.open){restore=document.activeElement;dialog.showModal();}
    body.scrollTop=0;close.focus();
    article.append(E('p','notes-empty','Opening notes…'));

    async function append(start){
      let offset=start, parsed=0;
      more.disabled=back.disabled=true;
      try{
        // Bound each turn; the button can continue even through a page with
        // no rights. This keeps 64k-member archives responsive and copyable.
        catalog.replaceChildren();
        while(offset!==null&&parsed++<2){
          const {entries,next}=await page(offset,{signal});
          if(signal.aborted)return;
          for(const entry of entries)if(entry.license)catalog.append(rightsRow(entry));
          offset=next;
        }
        more.hidden=offset===null;back.hidden=start===0;
        more.onclick=()=>append(offset);
        back.onclick=()=>append(Math.max(0,start-128));
        const last=archive?(offset===null?archive.count:offset):null;
        const count=catalog.childElementCount;
        summary.textContent=count
          ?count+' declared credit'+(count===1?'':'s')+' shown'+(last?' · members '+(start+1)+'–'+last:'')+'.'
          :start===0&&offset===null?'No source credits were declared in this file.':'No source credits on these pages.';
      }catch(e){if(!signal.aborted){summary.textContent=e.message;more.hidden=true;}}
      finally{more.disabled=back.disabled=false;}
    }
    const textTask=(async()=>{
      try{
        const markdown=read?await read({signal}):null;
        if(signal.aborted)return;
        article.replaceChildren(markdown?.trim()?renderNotes(markdown):E('p','notes-empty','No liner notes were included in this file.'));
      }catch(e){if(!signal.aborted)article.replaceChildren(E('p','notes-empty',e.message));}
    })();
    if(page)await Promise.all([textTask,append(0)]);
    else{summary.textContent='No source credits were declared in this file.';await textTask;}
  }
  return {open,get isOpen(){return dialog.open;}};
}
