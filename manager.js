"use strict";
let windows=[], filter="全部", previewTimer, previewAbort, requested=null;
const views=new Map();
const aliases=new Map(), drafts=new Map(), sketches=new Map();
let compact=false, previews=true, deadline=0, expiryWarning=false, reconnectTimer;
try{
 compact=localStorage.getItem("wl.compact")==="true";
 previews=localStorage.getItem("wl.previews")!=="false";
}catch{}
function labelFor(w){return aliases.get(w.key)||w.title}
function rename(w){
 const name=prompt("窗口备注",aliases.get(w.key)||"");
 if(name===null)return;
 if(name.trim())aliases.set(w.key,name.trim().slice(0,48));else aliases.delete(w.key);
 renderWindows();
}
function readKeys(name) {
 try {
  const keys=JSON.parse(localStorage.getItem("wl."+name));
  if(Array.isArray(keys))return keys.filter(k=>typeof k==="string").slice(0,100);
 }catch{}
 return [];
}
const favorites=new Set(readKeys("stars"));
let recent=readKeys("recent");
function saveKeys(name,keys){
 try{localStorage.setItem("wl."+name,JSON.stringify([...keys].slice(0,100)))}catch{}
}
function rank(w){
 const i=recent.indexOf(w.key);
 return i<0?Infinity:i;
}
function matches(w,query){
 const value=(w.app+" "+w.title+" "+labelFor(w)+" "+(w.virtualDesktop||"")).normalize("NFKC").toLowerCase();
 return query.normalize("NFKC").toLowerCase().split(/\s+/).every(word=>{
  let pos=0;
  for(const letter of word){
   const found=value.indexOf(letter,pos);
   if(found<0)return false;
   pos=found+letter.length;
  }
  return true;
 });
}
function stopPreviews(){
 clearTimeout(previewTimer);
 previewAbort?.abort();
}
async function refreshPreviews(){
 stopPreviews();
 if(rtcMode||!previews||hostPaused||document.hidden||$("#manager").hidden)return;
 const controller=previewAbort=new AbortController();
 const cards=[...document.querySelectorAll("#cards canvas")].filter(c=>{
  const bounds=c.getBoundingClientRect();
  return bounds.bottom>0&&bounds.top<innerHeight+100;
 });
 async function worker(){
  while(cards.length&&!controller.signal.aborted){
   const canvas=cards.shift(), ctx=canvas.getContext("2d");
   try{
    const response=await fetch("/preview/"+canvas.dataset.id,{
     headers:{Authorization:"Bearer "+token},signal:controller.signal,cache:"no-store"
    });
    if(!response.ok)throw Error();
    const img=await createImageBitmap(await response.blob());
    if(!controller.signal.aborted){
     canvas.width=img.width;canvas.height=img.height;ctx.drawImage(img,0,0);
     canvas.parentElement.dataset.loaded="1";
    }
    img.close();
   }catch{
    if(!controller.signal.aborted){
     ctx.clearRect(0,0,canvas.width,canvas.height);
     canvas.parentElement.dataset.loaded="0";
    }
   }
  }
 }
 await Promise.all([worker(),worker()]);
 if(!controller.signal.aborted)previewTimer=setTimeout(refreshPreviews,2400);
}
function renderWindows(){
 const box=$("#cards"),filters=$("#filters"),q=$("#query").value.trim();
 $("#total").textContent=windows.length;
 $("#return").hidden=!info;
 filters.replaceChildren();
 for(const [icon,label] of [["layout-grid","全部"],["star","收藏"],["history","最近"]]){
  const tab=button(filters,icon,label,()=>{filter=label;renderWindows()},true,filter===label);
  tab.setAttribute("aria-pressed",filter===label);
 }
 const apps=$("#appFilter"),selected=apps.value,actions=$("#viewActions");
 const names=[...new Set(windows.map(w=>w.app))].sort();
 apps.replaceChildren(new Option("所有应用",""),...names.map(n=>new Option(n,n)));
 apps.value=names.includes(selected)?selected:"";
 actions.replaceChildren();
 button(actions,compact?"layout-grid":"list",compact?"网格视图":"紧凑列表",()=>{
  compact=!compact;
  try{localStorage.setItem("wl.compact",compact)}catch{}
  renderWindows()
 });
 if(!rtcMode)button(actions,previews?"eye-off":"eye",previews?"隐藏画面":"显示画面",()=>{
  previews=!previews;
  try{localStorage.setItem("wl.previews",previews)}catch{}
  renderWindows()
 });
 if(filter==="最近")button(actions,"history","清空最近使用",()=>{
  recent=[];saveKeys("recent",recent);renderWindows()
 });
 box.classList.toggle("compact",compact||!previews);
 box.classList.toggle("private",!previews);
 const list=windows.filter(w=>(!apps.value||apps.value===w.app)&&matches(w,q)&&(filter==="收藏"?favorites.has(w.key):filter==="最近"?recent.includes(w.key):true));
 list.sort((a,b)=>Number(!!b.desktop)-Number(!!a.desktop)||(filter==="全部"&&Number(favorites.has(b.key))-Number(favorites.has(a.key)))||rank(a)-rank(b));
 const previous=new Map([...box.children].map(node=>[node.dataset.key,node]));
 const fragment=document.createDocumentFragment();
 for(const w of list){
  const card=el("article");card.dataset.key=w.id;
  if(info?.id===w.id)card.className="current";
  const item=button(card,null,labelFor(w),()=>selectWindow(w));
  item.replaceChildren();item.className="item";
  const preview=el("div");preview.className="preview";
  if(previews&&w.preview!==false){
   const canvas=previous.get(w.id)?.querySelector("canvas")||el("canvas");
   if(canvas.dataset.id)preview.dataset.loaded=canvas.parentElement.dataset.loaded||"";
   canvas.dataset.id=w.id;preview.append(canvas);
  }else{
   preview.dataset.loaded="1";
   const glyph=el("i");glyph.dataset.lucide="panels-top-left";
   preview.append(glyph);
   preview.classList.add("listed");
  }
  const name=el("b"),app=el("small");name.textContent=labelFor(w);
  app.textContent=[w.desktop?"完整桌面":w.app,w.virtualDesktop,w.minimized?"已最小化":"",w.id===info?.id?"当前":""].filter(Boolean).join(" · ");
  item.append(preview,name,app);
  button(card,"pencil","窗口备注",()=>rename(w)).className="rename";
  const star=button(card,"star",favorites.has(w.key)?"取消收藏":"收藏",()=>{
   if(favorites.has(w.key))favorites.delete(w.key);else favorites.add(w.key);
   saveKeys("stars",favorites);renderWindows();
  });
  star.className=favorites.has(w.key)?"star marked":"star";
  star.setAttribute("aria-pressed",favorites.has(w.key));
  fragment.append(card);
 }
 box.replaceChildren(fragment);
 $("#empty").hidden=!!list.length;
 $("#empty").textContent=q?"没有匹配的窗口":filter==="收藏"?"还没有收藏的窗口":filter==="最近"?"还没有访问记录":"没有可用窗口";
 lucide.createIcons();refreshPreviews();
}
function renderTabs(){
 const tabs=$("#tabs");
 tabs.replaceChildren();
 const multi=windows.length>1&&!!info&&$("#manager").hidden;
 document.body.classList.toggle("multiple",multi);
 $("#browse").disabled=!windows.length;
 const prev=windows.filter(w=>w.id!==info?.id&&recent.includes(w.key)).sort((a,b)=>rank(a)-rank(b))[0];
 $("#previous").hidden=!multi||!prev;
 $("#previous").onclick=()=>prev&&selectWindow(prev);
 if(!multi)return;
 for(const w of windows){
  const b=button(tabs,null,labelFor(w),()=>selectWindow(w),true,w.id===info.id);
  b.setAttribute("aria-current",w.id===info.id);
 }
 tabs.querySelector(".on")?.scrollIntoView({block:"nearest",inline:"nearest"});
}
function showLibrary(){
 if(!windows.length||switching)return;
 if(gesture?.drag)send("up",gesture.last);
 gesture=null;points.clear();hide();
 $("#manager").hidden=false;document.body.classList.add("browsing");
 $("#query").value="";$("#appFilter").value="";filter="全部";
 renderTabs();renderWindows();state.textContent=info?.control?"已连接":"窗口列表";
}
function hideLibrary(){
 $("#query").blur();$("#manager").hidden=true;
 document.body.classList.remove("browsing");stopPreviews();
 $("#cards").replaceChildren();
}
function selectWindow(w){
 if(switching)return;
 const switchDesktop=Boolean(w.virtualDesktop&&info?.id!==w.id);
 const changes=[];
 if(switchDesktop)changes.push(`切换到「${w.virtualDesktop}」`);
 if(w.minimized)changes.push("恢复最小化窗口");
 if(changes.length&&!window.confirm("电脑将"+changes.join("并")+"。继续？"))return;
 hideLibrary();hide();
 if(info?.id===w.id){renderTabs();layout();next();return}
 if(gesture?.drag)send("up",gesture.last);
 points.clear();gesture=null;
 if(recording&&recording.state!=="inactive")recording.stop();
 switching=true;requested=w.id;
 main.dataset.window=w.title;main.classList.add("loading");
 surface.style.pointerEvents="none";state.textContent="切换中";
 send("select",{id:w.id,q:quality,switchDesktop});
}
function rejectSelection(id){
 if(requested!==id)return;
 requested=null;switching=false;
 main.classList.remove("loading");
 if(info){surface.style.pointerEvents="";renderTabs();next()}
 else showLibrary();
}
function receiveCatalog(msg){
 const first=!windows.length;
 deadline=Number.isFinite(msg.remaining)?Date.now()+msg.remaining*1000:0;
 $("#retry").hidden=true;
 for(const old of windows){
  if(!msg.windows.some(w=>w.id===old.id)){
   views.delete(old.id);drafts.delete(old.id);sketches.delete(old.id);
   if(info?.id===old.id&&recording?.state==="recording")recording.stop();
  }
 }
 windows=msg.windows;retries=0;
 if(requested&&windows.some(w=>w.id===requested)&&requested!==msg.active)return;
 switching=false;requested=null;
 const w=windows.find(w=>w.id===msg.active);
 if(w&&w.id===info?.id){
  renderTabs();if(!$("#manager").hidden)renderWindows();
  return;
 }
 if(info&&windows.some(w=>w.id===info.id))views.set(info.id,{zoom,dx,dy,fit,mode,pointer,locked});
 $("#protected").hidden=true;
 points.clear();gesture=null;pendingFrame=false;clearTimeout(frameTimer);paused=false;
 image.width=ink.width=0;info=null;bar.replaceChildren();hide();
 if(!w){main.classList.remove("loading");showLibrary();return}
 info={...w,control:msg.control,files:!rtcMode&&msg.files};
 recent=[w.key,...recent.filter(k=>k!==w.key)].slice(0,50);
 saveKeys("recent",recent);
 const saved=views.get(w.id);
 ({zoom,dx,dy,fit,mode,pointer,locked}=saved||{zoom:1,dx:0,dy:0,fit:"fit",mode:"tap",pointer:{x:Math.floor(w.w/2),y:Math.floor(w.h/2)},locked:false});
 frames=0;start=performance.now();
 for(const c of [image,ink]){c.width=w.w;c.height=w.h}
 redraw();
 surface.style.pointerEvents="none";
 pendingFrame=msg.pushing;
 hideLibrary();tools();renderTabs();layout();next();
 if(!first)state.textContent="切换中";
}
function resetCatalog(){
 if(recording?.state==="recording")recording.stop();
 $("#protected").hidden=true;fold(false);
 hideLibrary();windows=[];requested=null;switching=false;pendingFrame=false;
 clearTimeout(frameTimer);renderTabs();ink.width=0;main.classList.remove("loading");
}
document.addEventListener("DOMContentLoaded",()=>{
 $("#browse").onclick=()=>!$("#manager").hidden&&info?selectWindow(info):showLibrary();
 $("#return").onclick=()=>selectWindow(info);
 $("#query").oninput=renderWindows;
 $("#appFilter").onchange=renderWindows;
 $("#query").onkeydown=e=>{
  if(e.key==="Enter"&&!e.isComposing)$("#cards .item")?.click();
 };
 $("#manager").onscroll=()=>{
  clearTimeout(previewTimer);previewTimer=setTimeout(refreshPreviews,160);
 };
 document.addEventListener("keydown",e=>{
  if(e.ctrlKey&&e.key.toLowerCase()==="k"&&windows.length){
   e.preventDefault();showLibrary();$("#query").focus();return;
  }
  if(e.altKey&&["ArrowLeft","ArrowRight"].includes(e.key)&&windows.length>1&&info&&$("#manager").hidden){
   e.preventDefault();
   const i=windows.findIndex(w=>w.id===info.id);
   selectWindow(windows[(i+(e.key==="ArrowRight"?1:-1)+windows.length)%windows.length]);return;
  }
  if(e.key==="Escape"&&!$("#manager").hidden&&info)selectWindow(info);
 });
});
