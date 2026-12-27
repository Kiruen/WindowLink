// Local-only Edge smoke test. Install playwright-core and ws in a test directory (NODE_PATH).
const {chromium}=require("playwright-core"),{WebSocketServer}=require("ws");
const http=require("node:http"),fs=require("node:fs"),crypto=require("node:crypto");
const assert=require("node:assert/strict");
const {once}=require("node:events");
const token=crypto.randomBytes(24).toString("base64url"),room=crypto.randomBytes(16).toString("hex");
const auth=crypto.createHash("sha256").update("windowlink:"+token).digest("hex");
const mac=(type,sdp)=>crypto.createHmac("sha256",token).update(type+":"+room+":"+sdp).digest("hex");
const paths=new Set(["/","/app.js","/rtc.js","/manager.js","/icons.js","/app.css","/manager.css"]);
let leak=false,attempts=0,invalid=false,outages=0;
const server=http.createServer((req,res)=>{
 if(req.headers.authorization||req.url.includes(token)||/^\/(files|preview)/.test(req.url))leak=true;
 if(req.url==="/host"){res.end("<!doctype html><title>Host</title>");return;}
 if(!paths.has(req.url)){res.writeHead(404).end();return;}
 const filename=req.url==="/icons.js"?"node_modules/lucide/dist/umd/lucide.min.js":req.url==="/"?"index.html":req.url.slice(1);
 res.setHeader("Content-Type",filename.endsWith(".js")?"text/javascript":filename.endsWith(".css")?"text/css":"text/html; charset=utf-8");
 res.end(fs.readFileSync(filename));
});

async function answer(sdp){
 const peer=window.peer=new RTCPeerConnection();
 const fixture=document.createElement("canvas");
 fixture.width=160;fixture.height=90;
 const ctx=fixture.getContext("2d");
 ctx.fillStyle="#20be70";ctx.fillRect(0,0,160,90);
 const jpg=new Uint8Array(await (await new Promise(resolve=>fixture.toBlob(resolve,"image/jpeg"))).arrayBuffer());
 peer.ondatachannel=e=>{
  const dc=e.channel;
  window.channel=dc;
  window.path="";
  dc.onmessage=({data})=>{
   if(data===window.secret){
    dc.send(JSON.stringify({windows:[{id:"a",key:"a",w:160,h:90,title:"Test",app:"Browser"}],
      active:"a",control:true,files:true}));
    return;
   }
   const msg=JSON.parse(data);
   if(msg.op==="frame"){
    dc.send(Uint8Array.of(0,...jpg.slice(0,31)));
    dc.send(Uint8Array.of(1,...jpg.slice(31)));
   }
   if(msg.op==="ping")dc.send(JSON.stringify({pong:msg.t}));
   if(msg.op==="route")window.path=msg.path;
  };
 };
 await peer.setRemoteDescription({type:"offer",sdp});
 await peer.setLocalDescription(await peer.createAnswer());
 if(peer.iceGatheringState!=="complete")await new Promise(done=>peer.onicegatheringstatechange=()=>{
  if(peer.iceGatheringState==="complete")done();
 });
 return peer.localDescription.sdp;
}

async function run(){
 const browser=await chromium.launch({channel:"msedge",headless:true});
 const hub=new WebSocketServer({server});
 server.listen(0,"127.0.0.1");
 await once(server,"listening");
 const origin="http://127.0.0.1:"+server.address().port;
 try{
  const host=await browser.newPage(),page=await browser.newPage({viewport:{width:360,height:780}});
  page.setDefaultTimeout(11000);
  page.on("pageerror",err=>{throw err});
  await host.goto(origin+"/host");await host.evaluate(t=>window.secret=t,token);
  hub.on("connection",(ws,req)=>{
   assert.equal(req.url,"/v1/"+room+"/viewer");
   ws.on("message",async bytes=>{
    assert(!bytes.toString().includes(token));
    const msg=JSON.parse(bytes);
    if(msg.auth){
     assert.equal(msg.auth,auth);
     if(outages>0){outages--;ws.close(4001);return;}
     ws.send(JSON.stringify({type:"ready",iceServers:[]}));
    }else{
     assert.equal(msg.type,"offer");
     assert.equal(msg.mac,mac("offer",msg.sdp));
     const sdp=await host.evaluate(answer,msg.sdp);
     attempts++;
     ws.send(JSON.stringify({type:"answer",sdp,mac:invalid?"0".repeat(64):mac("answer",sdp)}));
    }
   });
  });
  const invite={url:origin.replace("http:","ws:"),token,room,relay:false};
  const link=origin+"/#wlrtc:"+Buffer.from(JSON.stringify(invite)).toString("base64url");
  const visible=()=>page.waitForFunction(()=>document.querySelector("#route").textContent==="直连"&&
    document.querySelector("#image").getContext("2d").getImageData(3,3,1,1).data[1]>150);
  await page.goto(link);
  await visible();
  assert.equal(new URL(page.url()).hash,"");
  assert.equal(await page.evaluate(()=>document.querySelector("header").scrollWidth<=innerWidth),true);
  assert(await page.evaluate(data=>{
   const urls=["ws://192.0.2.1:123","wss://a@server","wss://s/test","wss://s?x","wss://s#test","wss://s:0"];
   return urls.every(url=>!RtcSession.invitation("wlrtc:"+btoa(JSON.stringify({...data,url})).replaceAll("+","-").replaceAll("/","_").replace(/=+$/,"")));
  },invite));
  await host.waitForFunction(()=>window.path==="direct");
  await page.click("#browse");
  await page.waitForSelector("#cards .item");
  assert.equal(await page.locator("#cards canvas").count(),0);
  await page.click("#return");
  await page.evaluate(()=>more());
  assert.equal(await page.locator('[title="共享目录"]').count(),0);
  assert(!leak);
  await page.setViewportSize({width:1200,height:760});
  await host.evaluate(()=>window.channel.close());
  await page.waitForFunction(()=>document.querySelector("#route").hidden);
  await visible();
  assert.equal(attempts,2);
  outages=1;
  await page.evaluate(()=>{
   window.dispatchEvent(new Event("offline"));
   window.dispatchEvent(new Event("online"));
  });
  await visible();
  assert.equal(attempts,3);
  assert.equal(outages,0);
  invalid=true;
  await host.evaluate(()=>window.channel.close());
  await page.waitForFunction(()=>document.querySelector("#state").textContent==="邀请已失效");
  assert.equal(attempts,4);
  const relay=await browser.newPage();
  await relay.goto(origin+"/#wlrtc:"+Buffer.from(JSON.stringify({...invite,relay:true})).toString("base64url"));
  await relay.waitForFunction(()=>document.querySelector("#state").textContent==="中继不可用",null,{timeout:13000});
  assert.equal(attempts,4,"Relay-only mode must not send direct candidates");
  assert(!leak);
  console.log("Edge RTC: direct, route feedback, JPEG, mobile fit, HTTP isolation, reconnect, simulated route change, host outage, rejected invalid URL and MAC, relay-only fail closed");
 }finally{
  await browser.close();
  hub.close();
  server.close();
 }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
