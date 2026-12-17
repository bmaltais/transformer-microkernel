tmk.define('tooltip',class extends tmk.Element{
  init(){
    this.keepKids=true;this.setAttribute('role','tooltip');this.timer=0;this.target=null;
    for(const id of (this.getAttribute('for')||'').trim().split(/\s+/)){
      const button=document.getElementById(id);if(!button)continue;
      const start=()=>{clearTimeout(this.timer);if(!this.hidden&&this.target===button)return;this.hide();this.timer=setTimeout(()=>this.showFor(button),800)};
      button.addEventListener('pointerenter',start);button.addEventListener('pointermove',start);button.addEventListener('pointerleave',()=>this.hide());
    }
    document.addEventListener('pointerdown',()=>this.hide(),true);
    document.addEventListener('click',()=>this.hide(),true);
    window.addEventListener('blur',()=>this.hide());
    window.addEventListener('resize',()=>this.hide());
  }
  showFor(button){
    if(button.hidden||!this.dispatchEvent(new CustomEvent('tooltipbeforeopen',{cancelable:true})))return;
    this.target=button;this.textContent=button.getAttribute('data-tooltip')||'';this.hidden=false;
    const base=this.parentElement.getBoundingClientRect(),r=button.getBoundingClientRect(),w=this.getBoundingClientRect().width;
    this.style.left=Math.max(0,Math.min(base.width-w,r.left-base.left+(r.width-w)/2))+'px';
    this.style.top=(r.bottom-base.top+4)+'px';
    this.dispatchEvent(new Event('tooltipchange'));
    requestAnimationFrame(()=>{if(!this.hidden&&this.target===button)this.classList.add('visible')});
  }
  hide(){clearTimeout(this.timer);this.timer=0;this.target=null;this.classList.remove('visible');if(!this.hidden){this.hidden=true;this.dispatchEvent(new Event('tooltipchange'))}}
});
