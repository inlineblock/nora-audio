import test from 'node:test';
import assert from 'node:assert/strict';
import {MAX_NOTES_BYTES,noteInline,notesSource,parseNotes,renderNotes,safeNoteLink} from '../dist/markdown.mjs';
import {demoNoteMetadata} from '../dist/project-notes.mjs';

function node(name,text=''){
 return {name,text,children:[],append(...kids){this.children.push(...kids);},
  set textContent(s){this.text=s;},
  set innerHTML(_){throw Error('Raw HTML is prohibited');}};
}
const doc={createElement:tag=>node(tag),createTextNode:text=>node('#text',text),createDocumentFragment:()=>node('#fragment')};
const flatten=n=>[n,...n.children.flatMap(flatten)];

test('authored notes render headings, emphasis, bullet and ordered lists, quotes, code and links',()=>{
 const ast=parseNotes('# Listen\n\n**Composed** by *Ada*. `dry` is deliberate.\n\n- One\n- Two\n\n3. Three\n4. Four\n\n> A quote.\n\n```txt\nCareful\n```\n\n[Audio source](https://example.org/audio)');
 assert.deepEqual(ast.map(n=>n.type),['heading','p','ul','ol','quote','pre','p']);
 const dom=flatten(renderNotes('# Heading\n\n**Bold** and [source](https://example.org/)',doc));
 assert.ok(dom.some(n=>n.name==='h1'&&n.children[0].text==='Heading'));
 const a=dom.find(n=>n.name==='a');assert.equal(a.href,'https://example.org/');assert.equal(a.rel,'noopener noreferrer');
 assert.ok(dom.some(n=>n.name==='strong'));
});

test('untrusted HTML, remote images and non-web links cannot create active markup or network requests',()=>{
 const src='<script>inert</script> <img src="https://example.org/pixel">\n\n![external image](https://example.org/pixel) [code](javascript:blocked) [data](data:text/plain,blocked) [file](file:///local) [relative](//example.org/no)';
 const dom=flatten(renderNotes(src,doc));
 assert.ok(dom.some(n=>n.name==='#text'&&n.text.includes('<script>inert</script>')));
 assert.equal(dom.filter(n=>['a','img','script','iframe','link'].includes(n.name)).length,0);
 assert.deepEqual(noteInline('[line](https://example.org/%23)'),[{type:'link',url:'https://example.org/%23',text:'line'}]);
 for(const url of ['https://x:y@example.org/','https:\\\\example.org/','https://example.org/\n','data:text/plain,no','file:///','java%73cript:no','ftp://example.org/','www.example.org']){
  assert.equal(safeNoteLink(url),null,url);
 }
});

test('notes text is bounded in bytes and normalizes line endings without replacing author data',()=>{
 assert.equal(notesSource('Crème\r\nMúsica 🎧\tfin'),'Crème\nMúsica 🎧\tfin');
 assert.throws(()=>notesSource('x'.repeat(MAX_NOTES_BYTES+1)),/UTF-8 Markdown/);
 assert.throws(()=>notesSource('è'.repeat(MAX_NOTES_BYTES/2+1)),/UTF-8 Markdown/);
 assert.throws(()=>notesSource('notes\x00drop'),/UTF-8 Markdown/);
});

test('demo metadata is only a paged projection of the document and declared member rights',async()=>{
 const rights=Array.from({length:81},(_,i)=>({name:'source-'+i+'.wav',license:'CC0-1.0',origin:'Generated example'}));
 const model=demoNoteMetadata({markdown:'# Demo',rights});
 assert.equal(await model.text(),'# Demo');
 assert.equal((await model.page(0)).entries.length,64);
 assert.equal((await model.page(64)).entries.length,17);
 assert.equal((await model.page(64)).next,null);
 assert.equal(await demoNoteMetadata({rights:[]}).text(),null);
});


test('notes list indentation retains a wrapped sentence within its original list item',()=>{
 const src='- Open and play its\n  embedded native render.\n- Notes include\n  [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).\n\n'+
           '13. Keep the exact\n    source and note text.\n14. Do not copy\n    an external link automatically.\nIndependent next paragraph.\n\n> Quoted author.';
 const ast=parseNotes(src);
 assert.deepEqual(ast.map(n=>n.type),['ul','ol','p','quote']);
 assert.equal(ast[0].values[0][0].text,'Open and play its embedded native render.');
 assert.equal(ast[0].values[1].find(n=>n.type==='link').text,'CC0 1.0');
 assert.equal(ast[1].start,13);
 assert.equal(ast[1].values[1][0].text,'Do not copy an external link automatically.');
 const safe=flatten(renderNotes('- Read this\n  ![author caption](https://example.org/remote-image) and <em>literal</em>.',doc));
 assert.equal(safe.filter(n=>['a','img','em'].includes(n.name)).length,0);
 assert.ok(safe.some(n=>n.name==='#text'&&n.text.includes('author caption and <em>literal</em>.')));
});
