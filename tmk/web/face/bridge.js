(()=>{
const up=parent,post=m=>up.postMessage(m,"*"),fns=[],errs=[];let{state:now,keys}=/*first*/{state:{},keys:[]};let t=0;
// ---- text into HTML: html`...` escapes every value; a list is joined; false and null are nothing
class Raw{constructor(s){this.s=s}toString(){return this.s}}
const E={"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"},esc=s=>String(s).replace(/[&<>"']/g,c=>E[c]);
const str=v=>v==null||v===false?"":v instanceof Raw?v.s:Array.isArray(v)?v.map(str).join(""):esc(v);
window.html=(p,...v)=>new Raw(p.reduce((a,s,i)=>a+str(v[i-1])+s));
// ---- draw(el, html): changes only what differs, so a field keeps its text and caret, a transition runs, a scroll stays
const same=(a,b)=>a.nodeType===b.nodeType&&a.nodeName===b.nodeName&&(a.id||"")===(b.id||"");
function patch(a,b){
  if(a.nodeType!==1){if(a.data!==b.data)a.data=b.data;return}
  if(a.hasAttribute("data-keep"))return;
  for(const n of [...a.attributes])if(!b.hasAttribute(n.name))a.removeAttribute(n.name);
  for(const n of b.attributes)if(a.getAttribute(n.name)!==n.value){a.setAttribute(n.name,n.value);if(a!==document.activeElement){if(n.name==="value")a.value=n.value}}
  if(a.type==="checkbox")a.checked=b.hasAttribute("checked");
  if(a.nodeName==="TEXTAREA")return;
  kids(a,b)}
function kids(a,b){
  let x=a.firstChild;
  for(const y of [...b.childNodes]){
    if(y.id){const f=[...a.children].find(c=>c.id===y.id);if(f&&f!==x){a.insertBefore(f,x);x=f}}
    if(x&&same(x,y)){const n=x.nextSibling;patch(x,y);x=n}
    else if(x&&!y.id&&!x.id){const n=x.nextSibling;x.replaceWith(y);x=n}
    else a.insertBefore(y,x)}
  while(x){const n=x.nextSibling;x.remove();x=n}}
function draw(el,h){const d=document.createElement("template");d.innerHTML=str(h);kids(typeof el==="string"?document.querySelector(el):el,d.content)}
// ---- a chart: one list of numbers or several; {max, min, bars}
function chart(s,o={}){
  const all=(Array.isArray(s[0])?s:[s]).map(x=>x.map(v=>+v||0)),hi=o.max??Math.max(1e-9,...all.flat())*1.1,lo=o.min??0,n=Math.max(2,...all.map(x=>x.length));
  const Y=v=>(100-(Math.min(hi,Math.max(lo,v))-lo)/(hi-lo||1)*100).toFixed(2);
  const one=(x,k)=>{const c=`var(--c${k%4+1})`;
    if(o.bars){const w=100/x.length;return x.map((v,i)=>`<rect x="${(i*w+w*.15).toFixed(2)}" width="${(w*.7).toFixed(2)}" y="${Y(v)}" height="${(100-Y(v)).toFixed(2)}" fill="${c}"/>`).join("")}
    const p=x.map((v,i)=>`${i?"L":"M"}${((n-x.length+i)/(n-1)*100).toFixed(2)} ${Y(v)}`).join("");
    return x.length<2?"":`<path class="area" style="fill:${c}" d="${p}L100 100L${((n-x.length)/(n-1)*100).toFixed(2)} 100Z"/><path style="stroke:${c}" d="${p}"/>`};
  return new Raw(`<svg class="chart" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${all.map(one).join("")}</svg>`)}
// ---- to and from the body
const call=(n,v)=>post({tmk:"call",name:String(n),values:v||{}});
let k=0,loaded=false;const early=[];      // a set made before the document has loaded waits and goes after `ready`: the page takes an epoch only from that
const set=v=>{now={...now,...v};const m={tmk:"set",values:v,n:++k};loaded?post(m):early.push(m);fns.forEach(run);seen()};
window.tmk={call,set,draw,chart,on(f){fns.push(f);run(f)},get state(){return now}};
const oops=m=>{errs.push(String(m).slice(0,200));errs.splice(0,errs.length-5);seen()};
const run=f=>{try{f(now)}catch(e){oops(e&&e.stack?e.message+" "+(e.stack.match(/:(\d+:\d+)/)||[""])[0]:e)}};
addEventListener("error",e=>oops(e.message+" line "+e.lineno));addEventListener("unhandledrejection",e=>oops(e.reason));
addEventListener("securitypolicyviolation",e=>oops("not allowed here: "+e.violatedDirective+" "+e.blockedURI));
addEventListener("message",e=>{if(e.source!==up)return;const m=e.data||{};
  if(m.tmk==="state"){if((m.ack||0)<k)return;now=m.state;keys=m.keys||[];if(m.look)document.documentElement.dataset.look=m.look;fns.forEach(run);seen()}
  else if(m.tmk==="look")document.documentElement.dataset.look=m.look;
  else if(m.tmk==="press"){const b=ctl().find(x=>label(x)===m.label&&!x.disabled);if(b)b.click();post({tmk:"pressed",ok:!!b,n:m.n})}
  else if(m.tmk==="ping")post({tmk:"pong",n:m.n})});
// ---- data-call="handler" data-x="..": a button, a form, a field that calls by itself
const vals=el=>{const {call,...v}=el.dataset;return v};
addEventListener("click",e=>{const b=e.target.closest("[data-call]");if(b&&!/^(FORM|INPUT|SELECT|TEXTAREA)$/.test(b.nodeName))call(b.dataset.call,vals(b))});
addEventListener("change",e=>{const b=e.target;if(b.dataset.call)call(b.dataset.call,{...vals(b),value:b.type==="checkbox"?b.checked:b.value})});
// A form: the frame is sandboxed without allow-forms, where the browser stops a submit before its event, so Enter in a field and the form's own button are read here.
// A form with no data-call is the face's own: its `submit` listener is told (the event is made here, as the browser would have made it).
const send=f=>{if(!f.reportValidity())return;if(!f.dataset.call){f.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}));return}
  const v={...vals(f)};for(const x of f.elements)if(x.name)v[x.name]=x.type==="checkbox"?x.checked:x.value;call(f.dataset.call,v);f.reset()};
addEventListener("keydown",e=>{const f=e.target.form;if(e.key==="Enter"&&!e.defaultPrevented&&!e.shiftKey&&!e.isComposing&&f&&e.target.nodeName==="INPUT"&&!/^(button|submit|reset|checkbox|radio)$/.test(e.target.type)){e.preventDefault();send(f)}});
addEventListener("click",e=>{const b=e.target.closest("button,input[type=submit]"),f=b&&b.form;if(f&&b.type==="submit"){e.preventDefault();send(f)}});
addEventListener("submit",e=>{e.preventDefault();if(e.target.dataset.call)send(e.target)});
// ---- keys: what the app declares goes to it, the desktop's own shortcuts go up
const K={Enter:"enter",Backspace:"backspace",Delete:"delete",Tab:"tab"," ":"space",ArrowUp:"up",ArrowDown:"down",ArrowLeft:"left",ArrowRight:"right",Home:"home",End:"end",PageUp:"pageup",PageDown:"pagedown"};
for(const t of ["pointerdown","pointerup","click","keydown","change","input"])addEventListener(t,e=>{if(e.isTrusted)post({tmk:"gesture"})},true);      // the page lets a call through only after a real press here (a select picked from its popup, long after it opened, is a change)
addEventListener("keydown",e=>{
  const k=(e.ctrlKey?"ctrl+":"")+(K[e.key]||(e.key.length===1?e.ctrlKey?e.key.toLowerCase():e.key:"")),field=/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.nodeName);
  if(!e.altKey&&!e.metaKey&&keys.includes(k)&&!(field&&!e.ctrlKey)){e.preventDefault();post({tmk:"key",key:k})}
  else if(e.altKey||e.metaKey||/^F\d+$/.test(e.key)||(e.ctrlKey&&!field&&!"acvxz".includes(e.key)))post({tmk:"up",key:e.key,code:e.code,ctrl:e.ctrlKey,alt:e.altKey,meta:e.metaKey,shift:e.shiftKey})},true);
// ---- what a brain is told of the face: size, text, what is cut, controls, script errors
const ctl=()=>[...document.querySelectorAll("button,[data-call],input,select,textarea,a[href]")].filter(x=>x.nodeName!=="FORM"&&x.getClientRects().length);
const label=x=>(x.ariaLabel||x.innerText||x.placeholder||x.name||"").trim().slice(0,60);
const report=()=>{t=0;const d=document.documentElement,b=document.body;if(!b)return;const W=innerWidth,H=innerHeight;
  const rolls=x=>{for(;x;x=x.parentElement)if(x.scrollHeight>x.clientHeight+1&&/auto|scroll/.test(getComputedStyle(x).overflowY))return true};
  const out=ctl().filter(x=>{if(rolls(x.parentElement))return false;const r=x.getBoundingClientRect();return r.right>W+1||r.left<-1||r.bottom>H+1||r.top<-1}).map(label);
  const cut=[...b.querySelectorAll("*")].filter(x=>x.children.length===0&&x.textContent.trim()&&x.scrollWidth>x.clientWidth+1&&x.clientWidth&&getComputedStyle(x).overflowX!=="visible").map(x=>x.textContent.trim().slice(0,40));
  post({tmk:"seen",w:W,h:H,need:[Math.max(d.scrollWidth,b.scrollWidth),Math.max(d.scrollHeight,b.scrollHeight)],text:b.innerText.slice(0,4000),out:out.slice(0,20),cut:cut.slice(0,20),
    controls:ctl().map(x=>({label:label(x),call:x.dataset.call||(x.form&&x.form.dataset.call)||"",kind:x.nodeName.toLowerCase()})).slice(0,80),errors:errs.slice()})};
const seen=()=>{if(!t)t=setTimeout(report,300)};
addEventListener("resize",seen);addEventListener("load",()=>{post({tmk:"ready"});loaded=true;early.splice(0).forEach(post);seen()});
})();
