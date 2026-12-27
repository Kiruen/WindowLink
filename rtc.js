"use strict";

// WebSocket-compatible session adapter. The invitation secret stays off the
// signalling channel; only send it once the peer's SDP has been authenticated.
class RtcSession {
 static invitation(fragment){
  try{
   if(!/^wlrtc:[\w-]{1,2048}$/.test(fragment))return null;
   const bytes=atob(fragment.slice(6).replace(/-/g,"+").replace(/_/g,"/"));
   const data=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(Uint8Array.from(bytes,c=>c.charCodeAt(0))));
   const {url,room,token,relay}=data;
   if(Object.keys(data).length!==4||typeof url!=="string"||!/^wss?:\/\/[^/?#@\\\s]+$/.test(url)
      ||typeof room!=="string"||!/^([a-f0-9]{32})$/.test(room)
      ||typeof token!=="string"||!/^[\w-]{32}$/.test(token)||typeof relay!=="boolean")return null;
   const parsed=new URL(url);
   if(parsed.port==="0"||parsed.protocol!=="wss:"&&!/^ws:\/\/127\.0\.0\.1:[0-9]+$/.test(url))return null;
   return {url:parsed.origin,room,token,relay};
  }catch{return null}
 }
 constructor(invite,showRoute){
  this.invite=invite;
  this.showRoute=showRoute;
  this.readyState=0;
  this.chunks=[];
  this.length=0;
  this.timeout=setTimeout(()=>this.close(1006),40000);
  this.start().catch(()=>this.close(1006));
 }
 async start(){
  const {url,room,token}=this.invite;
  const utf8=new TextEncoder();
  const hex=bytes=>Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,"0")).join("");
  const auth=hex(await crypto.subtle.digest("SHA-256",utf8.encode("windowlink:"+token)));
  const key=await crypto.subtle.importKey("raw",utf8.encode(token),{name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
  if(this.readyState!==0)return;
  const signal=this.signal=new WebSocket(url+"/v1/"+room+"/viewer");
  signal.onopen=()=>signal.send(JSON.stringify({auth}));
  signal.onclose=e=>this.close(e.code);
  signal.onerror=()=>this.close(1006);
  signal.onmessage=async event=>{
   if(this.readyState!==0)return;
   try{
    if(typeof event.data!=="string"||event.data.length>262144)throw Error();
    const {type,iceServers,sdp,mac}=JSON.parse(event.data);
    if(type==="ready"&&!this.pc&&Array.isArray(iceServers)){
     const offer=await this.offer(iceServers);
     if(!offer||this.readyState!==0)return;
     const signature=hex(await crypto.subtle.sign("HMAC",key,utf8.encode("offer:"+room+":"+offer)));
     this.offered=true;
     signal.send(JSON.stringify({type:"offer",sdp:offer,mac:signature}));
    }else if(type==="answer"&&this.offered&&typeof sdp==="string"&&typeof mac==="string"&&/^[a-f0-9]{64}$/.test(mac)){
     this.offered=false;
     const signature=Uint8Array.from(mac.match(/../g),v=>parseInt(v,16));
     if(!await crypto.subtle.verify("HMAC",key,signature,utf8.encode("answer:"+room+":"+sdp))){
      this.close(4003);
      return;
     }
     if(this.readyState===0)await this.pc.setRemoteDescription({type,sdp});
    }else this.close(1006);
   }catch{this.close(1006)}
  };
 }
 async offer(iceServers){
  const pc=this.pc=new RTCPeerConnection({
   iceServers,iceTransportPolicy:this.invite.relay?"relay":"all"
  });
  const dc=this.channel=pc.createDataChannel("session",{ordered:true});
  dc.binaryType="arraybuffer";
  dc.onopen=()=>{
   if(this.readyState!==0)return;
   clearTimeout(this.timeout);
   this.readyState=1;
   this.onopen();
   if(this.readyState!==1)return;
   this.route();
   this.monitor=setInterval(()=>this.route(),2500);
  };
  dc.onmessage=e=>this.receive(e.data);
  dc.onclose=dc.onerror=()=>this.close(1006);
  pc.oniceconnectionstatechange=()=>{
   clearTimeout(this.disconnected);
   if(pc.iceConnectionState==="failed")this.close(this.invite.relay?4012:1006);
   if(pc.iceConnectionState==="disconnected")this.disconnected=setTimeout(()=>this.close(1006),2000);
  };
  await pc.setLocalDescription(await pc.createOffer());
  // Non-trickle ICE: no partial offers and no separately forwarded candidates.
  if(pc.iceGatheringState!=="complete"&&this.readyState===0){
   await new Promise(resolve=>{
    this.cancelGather=resolve;
    pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==="complete")resolve()};
   });
  }
  const sdp=pc.localDescription?.sdp;
  if(this.invite.relay&&!/^a=candidate:.* typ relay\b/m.test(sdp||"")){
   this.close(4012);
   return null;
  }
  return sdp;
 }
 async route(){
  try{
   const stats=await this.pc.getStats();
   if(this.readyState!==1)return;
   const records=[...stats.values()];
   const transport=records.find(s=>s.type==="transport"&&s.selectedCandidatePairId);
   const pair=transport?stats.get(transport.selectedCandidatePairId):
     records.find(s=>s.type==="candidate-pair"&&s.nominated&&s.state==="succeeded");
   if(!pair)return;
   const local=stats.get(pair.localCandidateId),remote=stats.get(pair.remoteCandidateId);
   if(!local?.candidateType||!remote?.candidateType)return;
   const path=local.candidateType==="relay"||remote.candidateType==="relay"?"relay":"direct";
   if(path===this.path)return;
   this.path=path;
   this.showRoute(path);
   this.send(JSON.stringify({op:"route",path}));
  }catch{/* Stats may become unavailable as the peer connection closes. */}
 }
 receive(data){
  if(this.readyState!==1)return;
  if(typeof data==="string"){
   this.onmessage({data});
   return;
  }
  const bytes=new Uint8Array(data);
  this.length+=bytes.length-1;
  if(bytes.length<2||bytes[0]>1||this.length>32*1024*1024||this.chunks.length>=4096){
   this.close(1006);
   return;
  }
  this.chunks.push(bytes.subarray(1));
  if(bytes[0]){
   const jpeg=new Blob(this.chunks,{type:"image/jpeg"});
   this.chunks=[];
   this.length=0;
   this.onmessage({data:jpeg});
  }
 }
 send(text){
  if(this.readyState!==1)return;
  try{this.channel.send(text)}catch{this.close(1006)}
 }
 close(code=1000){
  if(this.readyState===3)return;
  this.readyState=3;
  clearTimeout(this.timeout);
  clearTimeout(this.disconnected);
  clearInterval(this.monitor);
  this.cancelGather?.();
  this.chunks=[];
  this.channel?.close();
  this.pc?.close();
  this.signal?.close();
  this.onclose?.({code});
 }
}
