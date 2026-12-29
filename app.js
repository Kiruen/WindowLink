"use strict";
const $ = s => document.querySelector(s), el = name => document.createElement(name);
const main=$("main"), image=$("#image"), ink=$("#ink"), pen=ink.getContext("2d"), surface=$("#surface"), bar=$("nav"), panel=$("aside"), section=$("section"), state=$("#state");
const rtcMode=location.hash.startsWith("#wlrtc:");
const invitation=rtcMode?RtcSession.invitation(location.hash.slice(1)):null;
const token=rtcMode?invitation?.token:location.hash.slice(1).split(".")[0];
if(rtcMode)previews=false;
let lastResponse=0, established=false;
history.replaceState(null,"",location.pathname);
let ws, info, closing=false, retries=0, paused=false, frames=0, start=0, ping=0, quality=77, rate=20;
let mode="tap", zoom=1, dx=0, dy=0, fit="fit", pointer, gesture, pinch, locked=false, recording, noticeTimer;
const points=new Map(), clamp=(x,min,max)=>Math.max(min,Math.min(max,x));
let color="#ff5234",padSpeed=1.6,adaptive=false,hostPaused=false,penSize=3;
const redoLines=new Map();
try{padSpeed=clamp(Number(localStorage.getItem("wl.speed"))||1.6,.5,3)}catch{}
function notify(text){
 $("#notice").textContent=text;
 clearTimeout(noticeTimer);
 noticeTimer=setTimeout(()=>$("#notice").textContent="",2500);
}
let pendingFrame=false, frameTimer, switching=false;
const cursorShapes=new Set(["text","pointer","default","crosshair","wait","move","not-allowed","ew-resize","ns-resize","nesw-resize","nwse-resize"]);
let cursorShape="default",cursorId=null,moveFrame=0;
function interactive(){
 return info?.control&&!paused&&!hostPaused&&!switching&&$("#manager").hidden&&$("#protected").hidden&&surface.style.pointerEvents!=="none";
}
function refreshCursor(){
 if(cursorId!==info?.id){cursorId=info?.id;cursorShape="default"}
 surface.style.cursor=gesture?.pan?"grabbing":mode==="draw"?"crosshair":mode==="pan"?"grab":
   interactive()&&(mode==="tap"||mode==="drag")?cursorShape:"default";
}
function cancelHover(){
 cancelAnimationFrame(moveFrame);moveFrame=0;
}
function hover(p){
 cancelHover();
 const target=info;
 moveFrame=requestAnimationFrame(()=>{
  moveFrame=0;
  if(target===info&&interactive()&&!gesture&&panel.hidden)send("move",p);
 });
}
function cancelGesture(){
 cancelHover();
 if(gesture?.drag)send("up",gesture.last);
 gesture=null;pinch=null;
 for(const id of points.keys())if(surface.hasPointerCapture(id))surface.releasePointerCapture(id);
 points.clear();
 refreshCursor();
}
function send(op,data={}){
 if(surface.style.pointerEvents==="none"&&!["select","end","ping","frame","note"].includes(op))return;
 if((switching||!$("#manager").hidden)&&!["select","end","ping"].includes(op))return;
 if(ws?.readyState===1)ws.send(JSON.stringify({op,id:info?.id,...data}))
}
function next(){
 clearTimeout(frameTimer);
 if(!paused&&!document.hidden&&info&&!switching&&$("#manager").hidden&&!pendingFrame){
  pendingFrame=true;send("frame",{q:quality})
 }
}
function showRoute(path){
 const tag=$("#route");
 tag.hidden=!path;tag.dataset.path=path;
 tag.textContent=({direct:"直连",relay:"中继",tail:"Tailscale",lan:"局域网"})[path]||"";
}
function connect(){
 if(!token){state.textContent=rtcMode?"独立邀请无效":"需要邀请链接";return}
 if(rtcMode&&(!window.RTCPeerConnection||!crypto.subtle)){state.textContent="当前浏览器不支持此连接";return}
 if(ws||closing)return;
 clearTimeout(reconnectTimer);
 $("#retry").hidden=true;
 const socket=ws=rtcMode?new RtcSession(invitation,showRoute):
   new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/session");
 lastResponse=performance.now();
 socket.onopen=()=>{
  if(socket!==ws)return;
  lastResponse=performance.now();
  if(!rtcMode)showRoute(location.protocol==="https:"?"lan":"tail");
  socket.send(token);
 };
 socket.onmessage=async e=>{
  if(socket!==ws)return;
  lastResponse=performance.now();
  if(typeof e.data==="string"){
   let msg=JSON.parse(e.data);
   if(msg.cursorShape!==undefined){
    if(msg.id===info?.id&&cursorShapes.has(msg.cursorShape)){
     cursorId=msg.id;cursorShape=msg.cursorShape;refreshCursor();
    }
    return;
   }
   if(msg.windows&&msg.active!==info?.id)cancelGesture();
   if(msg.selectionRejected)rejectSelection(msg.selectionRejected);
   if(msg.notice){notify(msg.notice);return}
   if(msg.chat){notify("电脑："+msg.chat);return}
   if(msg.blocked){cancelGesture();$("#protected").hidden=false;refreshCursor();return}
   if(msg.pong){
    ping=Math.round(performance.now()-msg.pong);
    $("#protected").hidden=!msg.protected||!info?.control;
    if(msg.paused||msg.protected)cancelGesture();
    if(adaptive){[quality,rate]=ping>180?[42,7]:ping>80?[62,12]:[80,20]}
    if(hostPaused!==msg.paused){
     hostPaused=msg.paused;
     if(!$("#manager").hidden){
      $("#cards").replaceChildren();renderWindows();
     }
    }
    refreshCursor();return
   }
   if(msg.paused){cancelGesture();hostPaused=true;refreshCursor();pendingFrame=false;image.getContext("2d").clearRect(0,0,image.width,image.height);state.textContent="电脑暂停";main.classList.remove("loading");frameTimer=setTimeout(next,800);return}
   if(msg.windows){
    established=true;receiveCatalog(msg);$("#resume").hidden=!paused;
    for(const id of redoLines.keys())if(!windows.some(w=>w.id===id))redoLines.delete(id);
   }
   return;
  }
  const current=info;
  if(!current||switching){pendingFrame=false;return}
  let bitmap;
  try{bitmap=await createImageBitmap(e.data)}
  catch{
   if(socket===ws&&current===info){pendingFrame=false;frameTimer=setTimeout(next,150)}
   return;
  }
  if(current!==info||socket!==ws){bitmap.close();return}
  pendingFrame=false;
  if(switching||paused||hostPaused){bitmap.close();if(hostPaused)frameTimer=setTimeout(next,800);return}
  image.getContext("2d").drawImage(bitmap,0,0,info.w,info.h);
  main.classList.remove("loading");
  if(surface.style.pointerEvents){surface.style.pointerEvents="";refreshCursor()}
  bitmap.close();frames++;
  state.textContent=paused?"已冻结":(info.control?"控制中":"只读");
  frameTimer=setTimeout(next,Math.max(0,1000/rate-(performance.now()-start)/frames*.55));
 };
 function lost(code){
  if(socket!==ws)return;
  ws=null;showRoute("");cancelGesture();cursorId=null;hostPaused=false;
  resetCatalog();
  $("#resume").hidden=true;redoLines.clear();
  info=null;points.clear();gesture=null;panel.hidden=true;
  state.textContent="已断开";$("#stats").textContent="";bar.replaceChildren();
  image.getContext("2d").clearRect(0,0,image.width,image.height);
  if(closing){state.textContent="已结束";return}
  if(code===4003||code===4009&&!established){
   established=false;state.textContent=code===4009?"已有会话":"邀请已失效";return
  }
  if(!closing&&(established||retries<3)){
   state.textContent="正在重连";
   reconnectTimer=setTimeout(connect,Math.min(document.hidden?15000:2500,400*2**Math.min(6,retries++)));
  }
  else if(!closing){
   if(rtcMode&&code===4012)state.textContent="中继不可用";
   if(rtcMode&&code===4001)state.textContent="主机未上线";
   $("#retry").hidden=false;
  }
 }
 socket.onclose=e=>lost(e.code);
 socket.expire=()=>{lost(1006);socket.close()};
}
window.addEventListener("online",()=>{if(!closing&&established&&!ws)connect()});
if(rtcMode){
 window.addEventListener("offline",()=>ws?.expire());
 window.addEventListener("pagehide",()=>{closing=true;clearTimeout(reconnectTimer);ws?.close()});
 window.addEventListener("pageshow",event=>{if(event.persisted){closing=false;connect()}});
}
setInterval(()=>{
 if(ws&&(!rtcMode||ws.readyState===1)&&!document.hidden&&performance.now()-lastResponse>10000){ws.expire();return}
 if(!windows.length)return;
 send("ping",{t:performance.now()});
 if(deadline&&!expiryWarning&&deadline-Date.now()<60000){expiryWarning=true;notify("共享将在一分钟内结束")}
 if(!info)return;
 const now=performance.now();
 $("#stats").textContent=Math.round(frames*1000/(now-start))+" fps · "+ping+" ms";
 start=now;frames=0;
},2000);
window.addEventListener("blur",cancelGesture);
window.addEventListener("pagehide",cancelGesture,{capture:true});
document.onvisibilitychange=()=>{if(document.hidden)cancelGesture();else{next();refreshPreviews()}};
function layout(){
 if(!info)return;
 refreshCursor();
 const W=main.clientWidth,H=main.clientHeight;
 let scale=(fit==="width"?W/info.w:fit==="native"?1:Math.min(W/info.w,H/info.h))*zoom;
 let w=info.w*scale,h=info.h*scale;
 const a=Math.max(0,(w-W)/2),b=Math.max(0,(h-H)/2);
 dx=clamp(dx,-a,a);dy=clamp(dy,-b,b);
 Object.assign(surface.style,{left:((W-w)/2+dx)+"px",top:((H-h)/2+dy)+"px",width:w+"px",height:h+"px"});
 const cur=$("#cursor");
 Object.assign(cur.style,{display:mode==="pad"?"block":"none",left:(100*pointer.x/info.w)+"%",top:(100*pointer.y/info.h)+"%"});
}
new ResizeObserver(layout).observe(main);
function reset(type="fit"){fit=type;zoom=1;dx=dy=0;layout()}
function zoomAround(value,x,y,shiftX=0,shiftY=0){
 const box=main.getBoundingClientRect();
 const factor=clamp(value,1,6)/zoom;
 dx=dx*factor+(x-box.left-box.width/2)*(1-factor)+shiftX;
 dy=dy*factor+(y-box.top-box.height/2)*(1-factor)+shiftY;
 zoom=clamp(value,1,6);layout();
}
function pos(e){
 const r=surface.getBoundingClientRect();
 return {x:clamp(Math.floor((e.clientX-r.left)*info.w/r.width),0,info.w-1),y:clamp(Math.floor((e.clientY-r.top)*info.h/r.height),0,info.h-1)};
}
function mark(a,b,line){
 pen.lineCap="round";pen.lineWidth=line.width;pen.strokeStyle=line.color;
 if(a.x===b.x&&a.y===b.y){
  pen.beginPath();pen.arc(a.x,a.y,line.width/2,0,Math.PI*2);pen.fillStyle=line.color;pen.fill();return;
 }
 pen.beginPath();pen.moveTo(a.x,a.y);pen.lineTo(b.x,b.y);pen.stroke();
}
function redraw(){
 pen.clearRect(0,0,ink.width,ink.height);
 for(const line of sketches.get(info.id)||[]){
  mark(line.path[0],line.path[0],line);
  for(let i=1;i<line.path.length;i++)mark(line.path[i-1],line.path[i],line)
 }
}
function editMarks(action){
 const lines=sketches.get(info.id)||[],redo=redoLines.get(info.id)||[];
 if(action==="clear")redo.push(...lines.splice(0).reverse());
 else if(action==="undo"&&lines.length)redo.push(lines.pop());
 else if(action==="redo"&&redo.length)lines.push(redo.pop());
 sketches.set(info.id,lines);redoLines.set(info.id,redo);redraw();more();
}
const distance=()=>{const [a,b]=points.values();return Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)};
function pinchState(){
 const [a,b]=points.values();
 return {distance:distance()||1,x:(a.clientX+b.clientX)/2,y:(a.clientY+b.clientY)/2};
}
surface.oncontextmenu=e=>e.preventDefault();
surface.onpointerdown=e=>{
 if(!info)return;
 if(!panel.hidden){panel.hidden=true;return}
 if(e.pointerType==="mouse"&&![0,1,2].includes(e.button))return;
 if(e.pointerType==="mouse")surface.focus({preventScroll:true});
 cancelHover();
 surface.setPointerCapture(e.pointerId);points.set(e.pointerId,e);
 if(points.size>1){
  if(gesture?.drag)send("up",gesture.last);
  gesture=null;pinch=pinchState();return;
 }
 let p=pos(e);
 const mouse=e.pointerType==="mouse";
 const drag=interactive()&&e.button===0&&(mode==="drag"||(mode==="tap"&&mouse));
 const pan=mode==="pan"||(mouse&&e.button===1);
 gesture={x:e.clientX,y:e.clientY,last:p,t:Date.now(),scroll:0,drag,mouse,button:e.button,moved:false,pan};
 if(pan){refreshCursor();return}
 if(mode==="draw"){
  if(!sketches.has(info.id))sketches.set(info.id,[]);
  const lines=sketches.get(info.id);
  redoLines.delete(info.id);
  lines.push({color,width:penSize*Math.max(1,info.w/600),path:[p]});
  mark(p,p,lines.at(-1));
  if(lines.length>100){lines.shift();redraw()}
 }
 if(gesture.drag)send("down",p);
};
surface.onpointermove=e=>{
 if(!info)return;
 if(!points.has(e.pointerId)){
  if(e.pointerType==="mouse"&&!e.buttons&&!points.size&&interactive()&&panel.hidden&&(mode==="tap"||mode==="drag"))hover(pos(e));
  return;
 }
 const old=points.get(e.pointerId);points.set(e.pointerId,e);
 const X=e.clientX-old.clientX,Y=e.clientY-old.clientY;
 if(points.size>1){
  const now=pinchState();
  if(!locked&&pinch)zoomAround(zoom*now.distance/pinch.distance,pinch.x,pinch.y,now.x-pinch.x,now.y-pinch.y);
  pinch=now;
  return
 }
 const g=gesture;if(!g)return;
 const p=pos(e);
 if(Math.hypot(e.clientX-g.x,e.clientY-g.y)>6)g.moved=true;
 if(g.pan){if(!locked){dx+=X;dy+=Y;layout()}return}
 if(mode==="draw"){
  const line=sketches.get(info.id).at(-1);
  if(line.path.length<5000){line.path.push(p);mark(g.last,p,line)}
 }
 else if(g.drag){
  if(g.mouse&&!(e.buttons&1)){cancelGesture();return}
  if(g.last.x!==p.x||g.last.y!==p.y)send("move",p);
 }
 else if(mode==="pad"){
  pointer.x=clamp(pointer.x+Math.round(X*padSpeed),0,info.w-1);pointer.y=clamp(pointer.y+Math.round(Y*padSpeed),0,info.h-1);
  layout();if(interactive())send("move",pointer)
 }
 else if(!g.mouse&&interactive()&&g.moved){g.scroll+=Y;if(Math.abs(g.scroll)>28){send("scroll",{...p,dy:g.scroll});g.scroll=0}}
 g.last=p;
};
surface.onpointerleave=cancelHover;
surface.onlostpointercapture=surface.onpointercancel=surface.onpointerup=e=>{
 if(!points.delete(e.pointerId))return;
 const g=gesture;gesture=null;if(!g||!info)return;
 if(g.pan){refreshCursor();return}
 const p=e.type!=="pointerup"?g.last:mode==="pad"?pointer:pos(e);
 if(g.drag)send("up",p);
 else if(e.type==="pointerup"&&interactive()&&!g.moved&&["tap","pad","drag"].includes(mode))
  send(g.button===2||(!g.mouse&&Date.now()-g.t>550)?"right":"tap",p);
};
surface.onauxclick=e=>{if(e.button===1)e.preventDefault()};
surface.onwheel=e=>{
 e.preventDefault();
 if(!info||!panel.hidden||!e.deltaY)return;
 if(e.ctrlKey||e.metaKey){
  if(!locked&&!points.size)zoomAround(zoom*Math.exp(-e.deltaY*(e.deltaMode ? .04 : .002)),e.clientX,e.clientY);
 }else if(interactive())send("scroll",{...pos(e),dy:-e.deltaY});
};
function button(parent,icon,name,action,show=false,on=false){
 const b=el("button");b.title=name;b.setAttribute("aria-label",name);
 if(icon){let i=el("i");i.dataset.lucide=icon;b.append(i)}
 if(show||!icon)b.append(document.createTextNode(name));
 b.onclick=async()=>{try{await action()}catch(err){notify(err.message)}};
 if(on)b.className="on";parent.append(b);return b;
}
function group(name="row"){let d=el("div");d.className=name;section.append(d);return d}
function adjust(name,min,max,step,value,unit,apply){
 const row=group("adjust"),label=el("label"),range=el("input"),result=el("span");
 label.textContent=name;
 Object.assign(range,{type:"range",min,max,step,value,id:"range"+section.childElementCount});
 label.htmlFor=range.id;
 result.textContent=range.value+unit;
 range.oninput=()=>{result.textContent=range.value+unit;apply(Number(range.value))};
 row.append(label,range,result);
}
function open(title){cancelGesture();$("#caption").textContent=title;section.replaceChildren();panel.hidden=false}
function hide(){panel.hidden=true}
$("#close").onclick=hide;
$("#end").onclick=()=>{
 if(windows.length&&!confirm("结束共享？本次邀请链接将失效。"))return;
 cancelGesture();closing=true;clearTimeout(reconnectTimer);send("end");ws?.close();state.textContent="已结束";
};
$("#retry").onclick=()=>{closing=false;retries=0;$("#retry").hidden=true;connect()};
function fold(value){
 document.body.classList.toggle("folded",value);
 $("#unfold").hidden=!value;hide()
}
$("#unfold").onclick=()=>fold(false);
function setMode(value){cancelGesture();mode=value;hide();tools();layout()}
function tools(){
 bar.replaceChildren();
 const modes=[["tap","pointer","触控"],["pad","mouse","触控板"],["drag","move","拖拽"]];
 if(info.control)for(let [v,i,n] of modes)button(bar,i,n,()=>setMode(v),false,mode===v);
 button(bar,"hand","平移",()=>setMode("pan"),false,mode==="pan");
 if(info.control)button(bar,"keyboard","键盘",keyboard);
 button(bar,"scan","显示",display);
 button(bar,"ellipsis","更多",more);
 lucide.createIcons();
}
function display(){
 open("显示");let g=group("grid");
 for(let [v,i,n] of [["fit","scan","适应窗口"],["width","move-horizontal","适应宽度"],["native","square","原始尺寸"]])
  button(g,i,n,()=>{reset(v);hide()},true,fit===v);
 button(g,"zoom-in","放大",()=>{zoom=clamp(zoom*1.4,1,6);layout()},true);
 button(g,"zoom-out","缩小",()=>{zoom=clamp(zoom/1.4,1,6);layout()},true);
 button(g,"lock","锁定视图",()=>{locked=!locked;display()},true,locked);
 button(g,"maximize","全屏",async()=>{hide();if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()},true);
 button(g,"rotate-cw","横屏",async()=>{hide();if(!document.fullscreenElement)await document.documentElement.requestFullscreen();await screen.orientation.lock("landscape")},true);
 button(g,"smartphone","自动旋转",()=>{screen.orientation.unlock();hide()},true);
 adjust("缩放比例",100,600,5,Math.round(zoom*100),"%",value=>{
  const box=main.getBoundingClientRect();
  zoomAround(value/100,box.left+box.width/2,box.top+box.height/2);
 });
 const row=group();
 for(let [n,q,f] of [["省流",42,6],["均衡",77,20],["精细",92,12]])button(row,null,n,()=>{adaptive=false;quality=q;rate=f;display()},true,!adaptive&&quality===q);
 button(row,null,"自动",()=>{adaptive=true;display()},true,adaptive);
 if(info.control){
  const speeds=group(), label=el("label"),slider=el("input");
  label.textContent="触控板速度";label.htmlFor="speed";
  Object.assign(slider,{id:"speed",type:"range",min:.5,max:3,step:.1,value:padSpeed});
  slider.oninput=()=>{padSpeed=Number(slider.value);try{localStorage.setItem("wl.speed",padSpeed)}catch{}};
  speeds.append(label,slider)
 }
 lucide.createIcons()
}
function keyboard(note=false){
 open(note?"给电脑留言":"输入");
 const t=el("textarea");t.maxLength=note?256:512;t.rows=2;t.placeholder=note?"消息":"文本";section.append(t);
 const draft=note?"note":info.id;t.value=drafts.get(draft)||"";
 const count=el("small");count.className="count";section.append(count);
 let row=group();
 function submit(){
  if(!t.value)return;
  if(!note&&!interactive()){notify("当前只读，草稿已保留");return}
  send(note?"note":"text",{text:t.value});
  drafts.delete(draft);t.value="";update();t.focus()
 }
 const sendButton=button(row,"send","发送",submit,true);
 sendButton.className="accent";
 function update(){count.textContent=t.value.length+" / "+t.maxLength;sendButton.disabled=!t.value}
 update();
 t.oninput=()=>{drafts.set(draft,t.value);update()};
 t.onkeydown=e=>{
  if(e.isComposing||e.keyCode===229)return;
  if(e.key==="Enter"&&(e.ctrlKey||e.metaKey)){e.preventDefault();submit()}
 };
 if(!note){
  for(let [i,c] of [["delete",8],["corner-down-left",13],["space",32]])button(row,i,c===8?"退格":c===13?"回车":"空格",()=>send("text",{text:String.fromCharCode(c)}));
  row=group();
  for(let [i,k] of [["arrow-left",37],["arrow-up",38],["arrow-down",40],["arrow-right",39],["trash-2",46]])button(row,i,["左","上","右","下"][k-37]||"删除",()=>send("key",{key:k}));
  row=group();
  for(let [n,k] of [["首页",36],["上一页",33],["下一页",34],["末页",35]])button(row,null,n,()=>send("key",{key:k}));
 }
 lucide.createIcons();t.focus();
}
document.onkeydown=e=>{
 if(e.isComposing||e.keyCode===229)return;
 if(!panel.hidden&&e.key==="Escape"){hide();surface.focus({preventScroll:true});return}
 if(!interactive()||!panel.hidden||e.altKey||e.target.closest("input,button,textarea,select"))return;
 if(e.ctrlKey||e.metaKey){
  const key=e.key.toLowerCase();
  if(info.desktop&&document.activeElement===surface&&!e.shiftKey&&["a","c","v","x","z","s","f","y"].includes(key)){
   e.preventDefault();send("shortcut",{key});
  }
  return;
 }
 if([33,34,35,36,37,38,39,40,46].includes(e.keyCode))send("key",{key:e.keyCode});
 else if(e.key.length===1||["Enter","Backspace"].includes(e.key))send("text",{text:e.key.length===1?e.key:String.fromCharCode(e.keyCode)});
 else return;e.preventDefault()
};
function save(blob,name){
 const a=el("a");a.href=URL.createObjectURL(blob);a.download=name;a.hidden=true;
 document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
}
function snapshot(){
 const c=el("canvas");c.width=info.w;c.height=info.h;
 let ctx=c.getContext("2d");ctx.drawImage(image,0,0);ctx.drawImage(ink,0,0);
 const file=info.app.replace(/[^a-z0-9_\u4e00-\u9fff-]/gi,"_")+"-"+Date.now()+".png";
 c.toBlob(b=>save(b,file));hide()
}
function stopRecord(){
 if(recording&&recording.state!=="inactive")recording.stop();
}
$("#stopRecord").onclick=stopRecord;
function record(){
 if(recording){stopRecord();hide();return}
 const chunks=[],stream=image.captureStream(15);
 let timer;
 const cleanup=()=>{
  clearInterval(timer);stream.getTracks().forEach(t=>t.stop());
  recording=null;$("#stopRecord").hidden=true;
 };
 try{
  recording=new MediaRecorder(stream);
  recording.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
  recording.onstop=()=>{
   cleanup();
   if(chunks.length)save(new Blob(chunks,{type:chunks[0].type||"video/webm"}),"Window-"+Date.now()+".webm");
   else notify("未收到可录制的画面");
  };
  recording.start();
 }catch(err){cleanup();throw err}
 const start=performance.now();
 function elapsed(){
  const s=Math.floor((performance.now()-start)/1000);
  $("#stopRecord time").textContent=[Math.floor(s/60),s%60].map(n=>String(n).padStart(2,"0")).join(":");
  if(s>=120)stopRecord();
 }
 hide();elapsed();timer=setInterval(elapsed,250);$("#stopRecord").hidden=false;
}
function freeze(value){
 cancelGesture();paused=value;refreshCursor();hide();$("#resume").hidden=!paused;
 if(paused){clearTimeout(frameTimer);state.textContent="已冻结"}
 else next();
}
$("#resume").onclick=()=>freeze(false);
async function files(){
 if(rtcMode)return;
 open("共享目录");
 const headers={Authorization:"Bearer "+token};
 async function load(file="",upload){
  const response=await fetch("/files"+(file?"?name="+encodeURIComponent(file):""),{method:upload?"PUT":"GET",headers,body:upload});
  if(!response.ok)throw Error("文件操作失败 "+response.status);
  return response;
 }
 if(info.control){
  const input=el("input");input.type="file";input.accept=".jpg,.jpeg,.png,.webp,.txt,.csv,.pdf";
  button(section,"upload","上传文件",()=>input.click(),true);
  input.onchange=async()=>{const f=input.files[0];if(f)try{await load(f.name,f);await files()}catch(e){notify(e.message)}};
 }
 const search=el("input");search.type="search";search.placeholder="搜索文件";section.append(search);
 const rows=group("grid");rows.style.gridTemplateColumns="1fr";
 const list=await (await load()).json();
 search.oninput=()=>{
  rows.replaceChildren();
  for(const f of list.filter(f=>f.name.toLowerCase().includes(search.value.toLowerCase()))){
   button(rows,"download",f.name+" · "+Math.ceil(f.size/1024)+" KB",async()=>save(await (await load(f.name)).blob(),f.name),true).className="file"
  }
  if(!rows.children.length)rows.textContent="没有匹配的文件";
  lucide.createIcons()
 }
 search.oninput()
}
function more(){
 open("会话");const g=group("grid");
 button(g,"camera","截图",snapshot,true);
 button(g,"video",recording?"停止录制":"录制",record,true,!!recording);
 button(g,paused?"play":"pause",paused?"恢复":"冻结",()=>freeze(!paused),true);
 button(g,"pencil","本地标注",()=>setMode("draw"),true,mode==="draw");
 const hasInk=!!sketches.get(info.id)?.length;
 button(g,"eraser","清除标注",()=>editMarks("clear"),true).disabled=!hasInk;
 button(g,"undo-2","撤销标注",()=>editMarks("undo"),true).disabled=!hasInk;
 button(g,"redo-2","重做标注",()=>editMarks("redo"),true).disabled=!redoLines.get(info.id)?.length;
 button(g,"panel-bottom-close","收起工具栏",()=>fold(true),true);
 button(g,"message-square","留言",()=>keyboard(true),true);
 if(info.files)button(g,"folder","共享目录",files,true);
 button(g,"activity","连接信息",()=>{hide();notify(info.w+" × "+info.h+" · "+ping+" ms"+(deadline?" · 剩余 "+Math.max(0,Math.ceil((deadline-Date.now())/60000))+" 分钟":""))},true);
 button(g,"refresh-cw","重新连接",()=>{retries=0;ws.close()},true);
 adjust("笔宽",1,12,1,penSize,"",value=>{penSize=value});
 const palette=group("row palette");
 for(const [name,hue] of [["红","#ff5234"],["黄","#ffcf38"],["绿","#27db95"],["蓝","#4692ff"],["白","#ffffff"]]){
  const swatch=button(palette,null,name+"色标注",()=>{color=hue;setMode("draw")},false,color===hue);
  swatch.textContent="";swatch.style.background=hue;
 }
 lucide.createIcons()
}
lucide.createIcons();connect()
