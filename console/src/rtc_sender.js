// Rust owns permissions and capture. Only the authenticated loopback bridge
// and the current WebRTC peer are allowed to exchange application messages.
(() => {
 "use strict";
 let ticket=location.hash.slice(1);
 history.replaceState(null,"",location.pathname);
 let bridge,room,key,relay,stopped=false,servers=[],current;
 const utf8=new TextEncoder(), HIGH=256*1024;
 const hex=bytes=>Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,"0")).join("");

 function start(){
  document.documentElement.lang="zh-CN";
  document.title="WindowLink · 独立共享";
  const style=document.createElement("style");
  style.textContent=`
   body{margin:0;background:#17191d;color:#edf0f5;font:15px system-ui,sans-serif;color-scheme:dark}
   main{max-width:620px;margin:0 auto;padding:28px 22px}
   header,section{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:14px}
   header{border-bottom:1px solid #343841;padding-bottom:19px;color:#b0bac5}
   strong{font-size:21px;color:#7ce2c1}section{padding:24px 0}
   output{font-weight:600;font-size:18px}small{display:block;margin-top:6px;color:#a4abb9}
   button{background:#44292e;border:1px solid #72404b;border-radius:6px;font:inherit;color:#ffaaa4;
     cursor:pointer;min-height:42px;padding:8px 17px}button:hover{background:#63333f}
   button:disabled{background:none;border-color:#343841;color:#a4abb9;cursor:default}
  `;
  document.head.append(style);
  document.body.innerHTML=`<main><header><strong>WindowLink</strong>独立共享</header>
   <section><div><output>连接本机服务</output><small>WebRTC</small></div>
   <button type="button">结束共享</button></section></main>`;
  document.querySelector("button").onclick=stop;
  window.addEventListener("pagehide",stop);
  if(!ticket||location.hostname!=="127.0.0.1"||!crypto.subtle||!window.RTCPeerConnection)return stop();
  bridge=new WebSocket("ws://"+location.host+"/bridge");
  bridge.binaryType="arraybuffer";
  bridge.onopen=()=>{if(!stopped)bridge.send(ticket);ticket=""};
  bridge.onclose=bridge.onerror=stop;
  bridge.onmessage=({data})=>{
   if(stopped)return;
   try{
    if(typeof data==="string")command(JSON.parse(data));
    else enqueue(new Uint8Array(data));
   }catch{stop()}
  };
 }
 function status(label){
  document.querySelector("output").textContent=label;
  document.querySelector("small").textContent=relay?"WebRTC · 仅中继":"WebRTC";
 }
 function send(msg){
  if(stopped)return;
  if(bridge.readyState!==WebSocket.OPEN||bridge.bufferedAmount>HIGH)return stop();
  try{bridge.send(JSON.stringify(msg))}catch{stop()}
 }
 function stop(){
  if(stopped)return;
  stopped=true;
  disconnect();
  bridge?.close();
  servers=[];
  key=room=ticket=null;
  status("共享已停止");
  document.querySelector("button").disabled=true;
 }
 function disconnect(label="等待连接"){
  const session=current;
  current=null;
  if(session){
   clearTimeout(session.timer);
   clearTimeout(session.disconnected);
   session.gathered?.();
   session.pending.length=0;
   session.dc?.close();
   session.pc?.close();
   if(session.open)send({type:"close"});
  }
  if(!stopped)status(label);
 }
 function command(msg){
  if(msg.type==="init"&&!key){
   if(!/^[a-f0-9]{32}$/.test(msg.room)||!/^[\w-]{32}$/.test(msg.token)||typeof msg.relay!=="boolean")return stop();
   room=msg.room;
   relay=msg.relay;
   key=crypto.subtle.importKey("raw",utf8.encode(msg.token),{name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
   key.catch(stop);
   status("正在连接信令");
  }else if(!key)stop();
  else if(msg.type==="ready"||msg.type==="joined"){
   disconnect(msg.type==="joined"?"等待对端协商":"等待连接");
   if(Array.isArray(msg.iceServers))servers=msg.iceServers;
  }else if(msg.type==="left")disconnect();
  else if(msg.type==="offer"){
   disconnect("正在协商连接");
   const session=current={pending:[],bytes:0,offset:0,open:false};
   session.timer=setTimeout(()=>{if(current===session)disconnect("连接超时，等待重连")},40000);
   answer(session,msg).catch(()=>{if(current===session)disconnect("协商失败，等待重连")});
  }else if(msg.type==="out"&&typeof msg.data==="string")enqueue(msg.data);
 }

 async function answer(session,{sdp,mac}){
  const signingKey=await key;
  if(current!==session)return;
  if(typeof mac!=="string"||!/^[a-f0-9]{64}$/.test(mac)||typeof sdp!=="string"||sdp.length>128*1024||
     !await crypto.subtle.verify("HMAC",signingKey,Uint8Array.from(mac.match(/../g),v=>parseInt(v,16)),
       utf8.encode("offer:"+room+":"+sdp))){
   if(current===session)disconnect("对端验证失败");
   return;
  }
  if(current!==session)return;
  const pc=session.pc=new RTCPeerConnection({iceServers:servers,iceTransportPolicy:relay?"relay":"all"});
  pc.ondatachannel=({channel})=>attach(session,channel);
  pc.oniceconnectionstatechange=()=>{
   if(current!==session)return;
   clearTimeout(session.disconnected);
   if(pc.iceConnectionState==="failed")disconnect();
   if(pc.iceConnectionState==="disconnected")session.disconnected=setTimeout(()=>{
    if(current===session)disconnect();
   },2500);
  };
  await pc.setRemoteDescription({type:"offer",sdp});
  await pc.setLocalDescription(await pc.createAnswer());
  if(current!==session)return;
  if(pc.iceGatheringState!=="complete"){
   await new Promise(resolve=>{
    session.gathered=resolve;
    pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==="complete")resolve()};
   });
  }
  if(current!==session)return;
  const reply=pc.localDescription.sdp;
  if(relay&&!/^a=candidate:.* typ relay\b/m.test(reply))return disconnect("中继不可用");
  const signature=await crypto.subtle.sign("HMAC",signingKey,utf8.encode("answer:"+room+":"+reply));
  if(current===session)send({type:"answer",sdp:reply,mac:hex(signature)});
 }

 function attach(session,dc){
  if(current!==session||session.dc||dc.label!=="session"||!dc.ordered||
     dc.maxRetransmits!=null||dc.maxPacketLifeTime!=null)return dc.close();
  session.dc=dc;
  dc.bufferedAmountLowThreshold=HIGH/2;
  dc.onbufferedamountlow=()=>flush(session);
  dc.onopen=()=>{
   if(current!==session||session.open)return;
   session.open=true;
   clearTimeout(session.timer);
   status("已连接");
   send({type:"open"});
  };
  dc.onclose=dc.onerror=()=>{if(current===session)disconnect()};
  dc.onmessage=({data})=>{
   if(current!==session||!session.open)return;
   if(typeof data!=="string"||utf8.encode(data).length>8192)return disconnect();
   send({type:"in",data});
  };
  if(dc.readyState==="open")dc.onopen();
 }

 function enqueue(data){
  const session=current;
  if(!session?.open)return;
  const size=typeof data==="string"?utf8.encode(data).length:data.length;
  if(!size||session.bytes+size>32*1024*1024||session.pending.length>=128)return disconnect("数据积压，等待重连");
  session.pending.push({data,size});
  session.bytes+=size;
  flush(session);
 }
 // Resume at the same byte after the low-water event; do not queue a whole
 // desktop frame in the SCTP stack when the receiver is slow.
 function flush(session){
  if(current!==session)return;
  const dc=session.dc;
  try{
   while(session.pending.length&&dc.bufferedAmount<HIGH){
    const {data,size}=session.pending[0];
    if(typeof data==="string")dc.send(data);
    else{
     const end=Math.min(size,session.offset+16383);
     const part=new Uint8Array(1+end-session.offset);
     part[0]=end===size?1:0;
     part.set(data.subarray(session.offset,end),1);
     dc.send(part);
     session.offset=end;
     if(end<size)continue;
    }
    session.offset=0;
    session.bytes-=size;
    session.pending.shift();
   }
  }catch{disconnect()}
 }
 if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",start,{once:true});
 else start();
})();
