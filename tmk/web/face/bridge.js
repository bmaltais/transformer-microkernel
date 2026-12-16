(()=>{
const up=parent,post=m=>up.postMessage(m,"*"),fns=[],errs=[];
// The id of this document (it is served from /frame/<id>, an id made for each load, which no earlier document knows). `ready` and `seen` carry it, and the page takes them only from the document it loaded last:
// the frame's window is the same across a reload, and the old document is still running until the new one replaces it.
const doc=location.pathname.split("/").pop();
// a text cut to n characters (code points: a letter outside the first plane is one, as the checks of the page and of the server count them)
const clip=(s,n)=>{s=String(s);return s.length<=n?s:[...s].slice(0,n).join("")};let{state:now,keys}=/*first*/{state:{},keys:[]};let t=0;
// ---- text into HTML: html`...` escapes every value; a list is joined; false and null are nothing
class Raw{constructor(s){this.s=s}toString(){return this.s}}
const E={"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"},esc=s=>String(s).replace(/[&<>"']/g,c=>E[c]);
// a value after `name=` inside a tag (not already in quotes) is quoted, so an empty or spaced value stays one attribute; there Raw is text too
const str=(v,q)=>v==null||v===false?"":!q&&v instanceof Raw?v.s:Array.isArray(v)?v.map(x=>str(x,q)).join(""):esc(v);
window.html=(p,...v)=>new Raw(p.reduce((a,s,i)=>{const q=/<[^<>"']*=\s*$/.test(a.slice(a.lastIndexOf("<")).replace(/"[^"]*"|'[^']*'/g,""));return a+(q?'"'+str(v[i-1],q)+'"':str(v[i-1]))+s}));
// ---- draw(el, html): changes only what differs, so a field keeps its text and caret, a transition runs, a scroll stays
const same=(a,b)=>a.nodeType===b.nodeType&&a.nodeName===b.nodeName&&(a.id||"")===(b.id||"");
function patch(a,b){
  if(a.nodeType!==1){if(a.data!==b.data)a.data=b.data;return}
  if(a.hasAttribute("data-keep"))return;
  for(const n of [...a.attributes])if(!b.hasAttribute(n.name))a.removeAttribute(n.name);
  for(const n of b.attributes)if(a.getAttribute(n.name)!==n.value){a.setAttribute(n.name,n.value);if(a!==document.activeElement){if(n.name==="value")a.value=n.value}}
  if(a.type==="checkbox")a.checked=b.hasAttribute("checked");
  if(a.nodeName==="TEXTAREA"||a.keepKids)return;      // (an element that made its own children keeps them: tmk.Element)
  kids(a,b)}
function kids(a,b){
  let x=a.firstChild;
  for(const y of [...b.childNodes]){
    if(y.id){const f=[...a.children].find(c=>c.id===y.id);if(f&&f!==x){a.insertBefore(f,x);x=f}}
    if(x&&same(x,y)){const n=x.nextSibling;patch(x,y);x=n}
    else if(x&&!y.id&&!x.id){const n=x.nextSibling;x.replaceWith(y);x=n}
    else a.insertBefore(y,x)}
  while(x){const n=x.nextSibling;x.remove();x=n}}
function draw(el,h){const d=document.createElement("template");d.innerHTML=str(h);el=typeof el==="string"?document.querySelector(el):el;kids(el,d.content);
  for(const x of el.querySelectorAll("*"))if(x instanceof El)run(s=>x.sync(s))}      // what a draw took off an element (an attribute its script set) is put back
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
// While the bridge dispatches a brain's press (`pressNow`, below) `press` holds its token, and a call or a set made then goes up tagged with it and with this document's id: the page
// forwards it on the server's word, not for a real click (blocks.js `fromFace`). Anything made after the dispatch (a timer, a promise) is untagged: a call of it needs a real gesture as ever, and a set goes up as any set does (declared state only, nothing runs: blocks.js `fromFace`).
let press=null;const tag=m=>press?{...m,press,doc}:m;
const call=(n,v)=>post(tag({tmk:"call",name:String(n),values:v||{}}));
let k=0,loaded=false;const early=[];      // a set made before the document has loaded waits and goes after `ready`: the page takes an epoch only from that
const set=v=>{now={...now,...v};const m=tag({tmk:"set",values:v,n:++k});loaded?post(m):early.push(m);fns.forEach(run);seen()};
window.tmk={call,set,draw,chart,on(f){fns.push(f);run(f);return()=>{const i=fns.indexOf(f);if(i>=0)fns.splice(i,1)}},get state(){return now},define:(n,c)=>customElements.get("tmk-"+n)||customElements.define("tmk-"+n,c)};
// ---- tmk.Element: the base of an element with behaviour (<tmk-NAME>, made by the JS of an element of components.tmk with tmk.define). It is light DOM, so the CSS of the element styles it.
// bind="x" is the declared state x (read through tmk.on, written with tmk.set); call="h" calls the handler h with {value}. A subclass has init() (once), sync(state) (paint; at each change and after a draw: only set what differs)
// and uses this.value (the state x, or what put() last stored when there is no bind) and this.put(v). A direct child that is added or taken away is a sync too. An element
// whose init makes children sets this.keepKids=true: a draw of the face then changes its attributes and leaves its children.
class El extends HTMLElement{
  static observedAttributes=["bind","call","min","max","step","disabled"];
  connectedCallback(){if(this.stop)return;if(!this.ready){this.ready=true;if(this.init)this.init()}
    this.stop=window.tmk.on(s=>this.sync(s));(this.mo=new MutationObserver(()=>this.sync(now))).observe(this,{childList:true})}
  disconnectedCallback(){if(this.stop)this.stop();this.stop=null;if(this.mo)this.mo.disconnect()}
  attributeChangedCallback(){if(this.stop)this.sync(now)}
  sync(){}      // a subclass paints here
  get bound(){return this.getAttribute("bind")}
  get value(){return this.bound?now[this.bound]:this.v}
  put(v){this.v=v;const c=this.getAttribute("call");if(this.bound)set({[this.bound]:v});if(c)call(c,{value:v});if(!this.bound)this.sync(now)}
  attr(k,v,el=this){if(el.getAttribute(k)!==v)el.setAttribute(k,v)}
}
window.tmk.Element=El;
const oops=m=>{errs.push(clip(m,200));errs.splice(0,errs.length-5);seen()};
const run=f=>{try{f(now)}catch(e){oops(e&&e.stack?e.message+" "+(e.stack.match(/:(\d+:\d+)/)||[""])[0]:e)}};
addEventListener("error",e=>oops(e.message+" line "+e.lineno));addEventListener("unhandledrejection",e=>oops(e.reason));
addEventListener("securitypolicyviolation",e=>oops("not allowed here: "+e.violatedDirective+" "+e.blockedURI));
addEventListener("message",e=>{if(e.source!==up)return;const m=e.data||{};
  if(m.tmk==="state"){if((m.ack||0)<k)return;now=m.state;rev=m.rev|0;keys=m.keys||[];if(m.look)document.documentElement.dataset.look=m.look;fns.forEach(run);seen()}
  else if(m.tmk==="look")document.documentElement.dataset.look=m.look
  else if(m.tmk==="press"&&m.doc===doc&&typeof m.token==="string")pressNow(m)});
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
for(const t of ["pointerdown","pointerup","click","keydown","keyup","change","input"])addEventListener(t,e=>{if(e.isTrusted)post(t==="pointerdown"?{tmk:"gesture",down:1}:{tmk:"gesture"})},true);      // the page lets a call through only after a real press here (a select picked from its popup, long after it opened, is a change)
let lone=false;      // the Windows key is down and nothing has come between: its release goes up (it is a key of the desktop when alone; its press went up as a shortcut, below)
addEventListener("keydown",e=>{lone=e.key==="Meta"},true);addEventListener("pointerdown",()=>{lone=false},true);
addEventListener("keyup",e=>{const was=lone;lone=false;if(was&&e.key==="Meta"&&e.isTrusted)post({tmk:"up",key:"Meta",code:e.code,release:true})},true);
addEventListener("keydown",e=>{
  const k=(e.ctrlKey?"ctrl+":"")+(K[e.key]||(e.key.length===1?e.ctrlKey?e.key.toLowerCase():e.key:"")),field=/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.nodeName);
  if(!e.altKey&&!e.metaKey&&keys.includes(k)&&!(field&&!e.ctrlKey)){e.preventDefault();post({tmk:"key",key:k})}
  else if(e.altKey||e.metaKey||/^F\d+$/.test(e.key)||(e.ctrlKey&&!field&&!"acvxz".includes(e.key)))post({tmk:"up",key:e.key,code:e.code,ctrl:e.ctrlKey,alt:e.altKey,meta:e.metaKey,shift:e.shiftKey})},true);
// ---- what a brain is told of the face: its size, text, controls with what is wrong with each, script errors. tmk's own measure. A face can post this message too (it is
// its own script), so the page does not take it as it comes: it builds the report again from the fields it knows (`blocks.js` `faceReport`), and takes it only from the document
// it loaded last (`doc`, below). 100 ms after the last state, resize or script error, and only when it changed.
const SHOWN=x=>x.getClientRects().length&&getComputedStyle(x).visibility==="visible";
const kindOf=x=>{const n=x.nodeName.toLowerCase();
  return n.startsWith("tmk-")?n:n==="a"&&x.hasAttribute("href")?"link":n==="select"?"select":n==="textarea"||n==="input"&&!/^(button|submit|reset|image)$/.test(x.type)?"field":n==="input"||n==="button"||x.getAttribute("role")==="button"||(x.hasAttribute("data-call")&&n!=="form")?"button":/^h[1-6]$/.test(n)?"heading":""};
const label=x=>clip((x.getAttribute("aria-label")||(x.nodeName!=="INPUT"||/^(button|submit|reset)$/.test(x.type)?x.innerText:"")||(x.labels&&x.labels[0]?x.labels[0].innerText:"")||x.placeholder||(x.type==="password"?"":x.value)||x.name||x.title||"").replace(/\s+/g," ").trim(),80);
const named=a=>a.nodeName.toLowerCase()+(a.id?"#"+a.id:a.classList[0]?"."+a.classList[0]:"");
// The ancestors of x that have an overflow of their own, from x up: each with its box (l t r b), whether it hides what is past it in x and y (hx hy) or scrolls there (sx sy). An absolute or fixed element is not cut by what is not its containing block.
function clips(x){const out=[];let e=x,skip=false;
  for(let a=e.parentElement;a&&a!==document.documentElement&&a!==document.body;e=a,a=a.parentElement){
    const ps=getComputedStyle(e).position;if(ps==="fixed")break;if(ps==="absolute")skip=true;
    const cs=getComputedStyle(a);if(skip&&cs.position==="static")continue;skip=false;
    const r=a.getBoundingClientRect(),nx=cs.overflowX!=="visible",ny=cs.overflowY!=="visible";
    if(nx||ny)out.push({a,l:r.left+a.clientLeft,t:r.top+a.clientTop,r:r.left+a.clientLeft+a.clientWidth,b:r.top+a.clientTop+a.clientHeight,
      hx:/^(hidden|clip)$/.test(cs.overflowX),hy:/^(hidden|clip)$/.test(cs.overflowY),sx:/^(auto|scroll)$/.test(cs.overflowX)&&a.scrollWidth>a.clientWidth+1,sy:/^(auto|scroll)$/.test(cs.overflowY)&&a.scrollHeight>a.clientHeight+1})}
  return out}
// the document scrolls in an axis unless the root (or the body, whose value it takes) hides it
const vscroll=a=>{const o=getComputedStyle(document.documentElement)["overflow"+a],v=o==="visible"?getComputedStyle(document.body)["overflow"+a]:o;return v!=="hidden"&&v!=="clip"};
// An element that is where the flow of the page put it (no absolute, fixed or sticky place, no offset, no transform on it or above it). One that is not is put there on purpose
// (a drawer at translateX(-100%), a skip link at left:-9999px), and is not a fault of the window when it is out of sight.
const inflow=x=>{for(let a=x;a&&a!==document.documentElement;a=a.parentElement){const s=getComputedStyle(a);
  if(/^(absolute|fixed|sticky)$/.test(s.position)||s.transform!=="none"||s.translate!=="none"||s.position==="relative"&&[s.left,s.top,s.right,s.bottom].some(v=>v!=="auto"&&parseFloat(v)))return false}return true};
function check(x,r,W,H,k){const p=[],cl=clips(x),sx=vscroll("X"),sy=vscroll("Y"),cs=getComputedStyle(x);
  const ax=r.left+scrollX,ay=r.top+scrollY,out=[];      // the page's own coordinates: a scroll does not move them
  // Past the left or the top is no fault of a narrow window (a page grows to the right and down): it is a part of the page that a scroller has moved away (a list scrolled), or
  // something put off the page on purpose (a drawer, a skip link: `inflow`). What is cut is what a person could not reach: the part of the element that its scrollers and hiding boxes leave
  // in sight (so a list scrolled away is no fault, and one that sits past the edge itself is), when part of it is in the page and part is not, or all of it is, where the flow put it
  // (a row that is `justify-content:flex-end` and wider than the window).
  const side=(lo,hi,boxes,lo0,hi0)=>{for(const c of boxes){lo=Math.max(lo,c[lo0]);hi=Math.min(hi,c[hi0])}return lo<-1&&hi>lo&&(hi>1||inflow(x))?Math.round(-lo):0};
  const off=parseFloat(cs.marginLeft)<=-W||parseFloat(cs.marginTop)<=-H;      // (a negative margin of a window's width or more on the element itself puts it off the page on purpose, a skip link at margin-left:-9999px: its box, an inline one, still reaches back into sight)
  const gx=off?0:side(ax,ax+r.width,cl.filter(c=>c.hx||c.sx).map(c=>({l:c.l+scrollX,r:c.r+scrollX})),"l","r"),gy=off?0:side(ay,ay+r.height,cl.filter(c=>c.hy||c.sy).map(c=>({t:c.t+scrollY,b:c.b+scrollY})),"t","b");
  if(gx)out.push(gx+" px past the left");if(gy)out.push(gy+" px past the top");
  if(r.right+scrollX>W+1&&!(sx||cl.some(c=>c.sx)))out.push(Math.round(r.right+scrollX-W)+" px past the right");
  if(r.bottom+scrollY>H+1&&!(sy||cl.some(c=>c.sy)))out.push(Math.round(r.bottom+scrollY-H)+" px past the bottom");
  if(out.length)p.push(["cut",out.join(", ")]);
  const hid=cl.find(c=>(c.hx&&(r.left<c.l-1||r.right>c.r+1))||(c.hy&&(r.top<c.t-1||r.bottom>c.b+1)));
  if(hid)p.push(["clipped",named(hid.a)+", overflow hidden"]);
  // what of it is in sight: of the largest of its boxes (an inline element that wraps has one for each line, and the middle of the box around them is in the gap between)
  const q=[...x.getClientRects()].reduce((m,o)=>o.width*o.height>m.width*m.height?o:m);
  let L=Math.max(q.left,0),T=Math.max(q.top,0),R=Math.min(q.right,W),B=Math.min(q.bottom,H);
  for(const c of cl){L=Math.max(L,c.l);T=Math.max(T,c.t);R=Math.min(R,c.r);B=Math.min(B,c.b)}
  if(R>L&&B>T&&cs.pointerEvents!=="none"){const hit=document.elementFromPoint((L+R)/2,(T+B)/2);if(hit&&!x.contains(hit))p.push(["covered","by "+named(hit)])}
  for(const y of /^(field|select)$/.test(k)?[]:[x,...x.querySelectorAll("*")].slice(0,30)){const s=getComputedStyle(y);
    const lc=s.getPropertyValue("-webkit-line-clamp"),dotsX=s.textOverflow==="ellipsis",clamp=lc&&lc!=="none";      // an ellipsis (the `.cut` helper) cuts a line on purpose, a line clamp the lines: each says so, and excuses only its own way
    if(!dotsX&&/^(hidden|clip)$/.test(s.overflowX)&&y.scrollWidth>y.clientWidth+1&&y.clientWidth){p.push(["text","needs "+y.scrollWidth+" px, has "+y.clientWidth]);break}
    if(!clamp&&/^(hidden|clip)$/.test(s.overflowY)&&y.scrollHeight>y.clientHeight+1&&y.clientHeight){p.push(["text","needs "+y.scrollHeight+" px, has "+y.clientHeight]);break}}
  return p.slice(0,4).map(([c,d])=>[c,clip(d,60)])}      // (the page and the server drop a whole report that holds a longer detail)
// How the face looks to itself, measured as drawn (a brain reads it in `layout`, to see that a change of /etc/style took): the corners that its `--r` gives and those of its first control, the body's
// font and colours, the accent and the gap. A probe element (off the body, so no face script that watches it sees it) resolves what the tokens come to; the canvas turns any colour into sRGB.
const cv=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
const hex=c=>{cv.clearRect(0,0,1,1);cv.fillStyle="#000";cv.fillStyle=c;cv.fillRect(0,0,1,1);const[r,g,b,a]=cv.getImageData(0,0,1,1).data;return a===0?"transparent":"#"+[r,g,b,...(a<255?[a]:[])].map(n=>n.toString(16).padStart(2,"0")).join("")};
const px=v=>Math.min(1e4,Math.max(0,Math.round(parseFloat(v)||0)));      // (capped: a pill idiom, 99999px or calc(infinity*1px), must not cost the face its report)
function looks(kept){
  const p=document.createElement("i");for(const[k,v]of[["position","absolute"],["visibility","hidden"],["border-radius","var(--r)"],["padding-top","var(--gap)"],["color","var(--accent)"]])p.style.setProperty(k,v);
  document.documentElement.append(p);const c=getComputedStyle(p),o={r:px(c.borderTopLeftRadius),gap:px(c.paddingTop),ac:hex(c.color)};p.remove();
  const b=getComputedStyle(document.body),h=getComputedStyle(document.documentElement),ctl=kept.find(x=>/^(button|field|select)$/.test(x.k)),cr=ctl&&getComputedStyle(ctl.el).borderTopLeftRadius;
  return{r:o.r,ctl:ctl?/%/.test(cr)?Math.min(1e4,Math.round(px(cr)*Math.min(ctl.w,ctl.h)/100)):px(cr):null,ff:clip(b.fontFamily.split(",")[0].trim().replace(/^["']|["']$/g,""),60),fs:px(b.fontSize),ac:o.ac,
    bg:hex(b.backgroundColor==="rgba(0, 0, 0, 0)"?h.backgroundColor:b.backgroundColor),fg:hex(b.color),gap:o.gap}}
const measure=()=>{const d=document.documentElement,b=document.body,W=innerWidth,H=innerHeight,all=[...b.querySelectorAll("*")].slice(0,4000),own=[],list=[];
  for(const x of all){const k=kindOf(x)||(x.children.length===0&&x.textContent.trim()&&!x.closest("button,a,select,textarea")?"text":"");
    if(!k||own.some(o=>o.contains(x))||!SHOWN(x))continue;
    if(k.startsWith("tmk-"))own.push(x);
    const r=x.getBoundingClientRect(),p=check(x,r,W,H,k);
    if(k==="text"&&!p.length)continue;
    list.push({k,l:label(x),x:Math.round(r.left+scrollX),y:Math.round(r.top+scrollY),w:Math.round(r.width),h:Math.round(r.height),p,i:list.length,el:x})}
  const kept=list.length>200?[...list.filter(c=>c.p.length),...list.filter(c=>!c.p.length)].slice(0,200).sort((a,b)=>a.i-b.i):list;
  lastEls=kept.map(c=>c.el);      // the control N of the report is the element N here: a press names its control by that number (`pressNow`)
  return{w:W,h:H,sw:Math.max(d.scrollWidth,b.scrollWidth),sh:Math.max(d.scrollHeight,b.scrollHeight),text:clip(b.innerText,6000),
    controls:kept.map(({i,el,...c})=>c),errors:[...errs],look:looks(kept)}};
let rev=0,last="",lastEls=[];
const report=()=>{t=0;if(!document.body)return;const m=measure(),s=JSON.stringify([rev,m]);if(s===last)return;last=s;post({tmk:"seen",doc,rev,...m})};
const seen=()=>{clearTimeout(t);t=setTimeout(report,100)};
addEventListener("resize",seen);addEventListener("load",()=>{post({tmk:"ready",doc});loaded=true;early.splice(0).forEach(post);seen()});
addEventListener("scroll",seen,true);      // a scroll moves what a sticky header covers, and what a list has in sight
// ---- a brain's press (`use` `[Label]` and `(field=v)`): the page says {tmk:"press", doc, token, id, k, l, value?} when the server asked for one, id being the number of the control in the
// last `seen`. The bridge finds that element again, checks it is still what the report said (kind and label) and that nothing cuts or covers it now, then does what a person does: a click,
// or for a field the value and its `input` and `change` events. The events are made here and are not trusted (no gesture goes up), so what the face's handlers call or set during that
// one dispatch goes up tagged with the token (`tag`, above), which the server takes only for the press it has open. It says `pressed` at the end, and measures again at once.
const fill=(x,v)=>{const n=x.nodeName;
  if(n==="SELECT"){const o=[...x.options].find(o=>o.value===v)||[...x.options].find(o=>o.text.trim()===v);
    if(!o)return"it has no option "+JSON.stringify(clip(v,30))+" (it has "+[...x.options].slice(0,6).map(o=>JSON.stringify(clip(o.text.trim(),20))).join(", ")+")";x.value=o.value}
  else if(/^(checkbox|radio)$/.test(x.type)){const on=!/^(false|off|no|0|)$/i.test(v);if(x.checked!==on&&(on||x.type==="checkbox"))x.click();return x.checked===on?"":"it would not be "+(on?"checked":"unchecked")}
  else{x.value=v;if(x.value!==v)return"it would not hold "+JSON.stringify(clip(v,30))}
  x.dispatchEvent(new Event("input",{bubbles:true}));x.dispatchEvent(new Event("change",{bubbles:true}));return""};
function pressNow(m){
  const done=why=>{post({tmk:"pressed",doc,token:m.token,ok:!why,why:clip(why||"",100)});last="";seen()},x=Number.isInteger(m.id)?lastEls[m.id]:null;
  if(!x||!x.isConnected||!SHOWN(x)||kindOf(x)!==m.k||label(x)!==m.l)return done("the page changed since it was measured: that control is not there now");
  const bad=check(x,x.getBoundingClientRect(),innerWidth,innerHeight,m.k).find(q=>/^(cut|clipped|covered)$/.test(q[0]));
  if(bad)return done((bad[0]==="cut"?"it is cut by the window edge":bad[0]==="clipped"?"it is clipped by an ancestor":"it is covered")+" ("+bad[1]+")");
  if(x.matches(":disabled")||x.getAttribute("aria-disabled")==="true")return done("it is disabled");      // (:disabled also holds for a control in a disabled fieldset)
  if(m.value!==undefined&&x.readOnly===true&&!/^(checkbox|radio)$/.test(x.type))return done("it is read-only");      // (a person cannot type in it; a read-only checkbox still takes a click)
  let why="";press=m.token;
  try{if(m.value===undefined)x.click();else why=fill(x,String(m.value))}catch(e){why="the page raised an error";oops(e&&e.message||e)}finally{press=null}
  done(why)}
})();
