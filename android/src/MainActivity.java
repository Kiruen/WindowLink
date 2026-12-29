package io.windowlink.mobile;

import android.app.*;
import android.content.*;
import android.content.ClipboardManager;
import android.content.res.Configuration;
import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.net.ConnectivityManager;
import android.os.*;
import android.text.*;
import android.view.*;
import android.view.inputmethod.*;
import android.widget.*;
import java.io.IOException;
import java.net.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.SSLException;
import org.json.*;
import okhttp3.*;
import okio.ByteString;

public final class MainActivity extends Activity {
    static final int BG=0xff101515,CARD=0xff212929,MINT=0xff88e5cc,FG=0xfff4f7f6,MUTED=0xffb0bfbb;
    static final int MATCH=-1,WRAP=-2;
    final Handler ui=new Handler(Looper.getMainLooper());
    final OkHttpClient baseClient=new OkHttpClient.Builder().proxy(Proxy.NO_PROXY).followRedirects(false)
        .connectTimeout(6,TimeUnit.SECONDS).pingInterval(12,TimeUnit.SECONDS).build();
    OkHttpClient client=baseClient;
    final Map<String,JSONObject> windows=new LinkedHashMap<>();
    final Map<String,float[]> positions=new HashMap<>();
    final Map<String,String> drafts=new HashMap<>();
    final Map<String,ImageView> previews=new HashMap<>();
    final Set<String> fetching=new HashSet<>();
    SharedPreferences prefs;
    final HomeScreen homeScreen=new HomeScreen(this);
    LinearLayout root,header,body,grid;
    LinearLayout desktopEntries;
    FrameLayout viewport;
    final PhoneAssist phoneAssist = new PhoneAssist(this);
    RtcViewer rtc;
    AlertDialog signalPrompt;
    RemoteView surface;
    final Transfers transfers=new Transfers(this);
    final ArrayList<String> history=new ArrayList<>();
    boolean fileAccess,clipboardAccess,freeze,restoreWindows;
    long delay;
    AvcPlayer player;
    String mediaTicket="";
    int tier=1, nextTier=1, tierSamples, videoFailures;
    long videoRetryAt, lastVideoFrame, lastTierChange, maxVideoGap;
    long streamStart, firstFrameMs, textureFrames, previousTexture, recoveryStart, recoveredMs;
    long controlStart, lastPong;
    final long[] intervals=new long[256];
    int intervalCount, streamNumber;
    final ArrayDeque<Long> delays=new ArrayDeque<>(),mediaDelays=new ArrayDeque<>();
    boolean metered;
    String resumeKey="";
    boolean autoVideo=true, videoEnabled=true, hostPaused=false;
    EditText search;
    TextView badge;
    WebSocket socket;
    String origin="",token="",current="",previous="",pending="",filter="",query="";
    boolean stopped,connected,library,waiting,control,covered,visible=true,reconnecting,retryPending;
    int attempts,quality=78;
    String appFilter="";
    boolean toolbarFolded,headerFolded;
    long expiresAt;
    boolean expiryNotified;
    int dp(float units){return Math.round(units*getResources().getDisplayMetrics().density);}
    LinearLayout row(boolean vertical){
        LinearLayout l=new LinearLayout(this);l.setOrientation(vertical?1:0);l.setGravity(Gravity.CENTER_VERTICAL);return l;
    }
    void add(LinearLayout parent,View v,int w,int h,float weight){
        parent.addView(v,new LinearLayout.LayoutParams(w,h,weight));
    }
    void rounded(View v,int color){
        GradientDrawable shape=new GradientDrawable();shape.setColor(color);shape.setCornerRadius(dp(8));v.setBackground(shape);
    }
    TextView text(String value,int size,int color){
        TextView t=new TextView(this);t.setText(value);t.setTextSize(size);t.setTextColor(color);
        t.setSingleLine(true);t.setEllipsize(TextUtils.TruncateAt.END);t.setGravity(Gravity.CENTER_VERTICAL);
        t.setPadding(dp(10),0,dp(10),0);return t;
    }
    TextView tab(String value,boolean on,Runnable action){
        TextView t=text(value,14,on?BG:FG);t.setGravity(Gravity.CENTER);
        rounded(t,on?MINT:Color.TRANSPARENT);t.setOnClickListener(v->action.run());return t;
    }
    ImageButton icon(int resource,String title,Runnable action){
        ImageButton b=new ImageButton(this);b.setImageResource(resource);b.setContentDescription(title);
        b.setTooltipText(title);b.setBackgroundColor(Color.TRANSPARENT);b.setColorFilter(FG);
        b.setOnClickListener(v->action.run());return b;
    }
    void tool(LinearLayout parent,int resource,String title,Runnable action){
        add(parent,icon(resource,title,action),dp(44),dp(46),0);
    }
    void toast(String t){Toast.makeText(this,t,Toast.LENGTH_SHORT).show();}
    void clear(){
        stopVideo();
        viewport=null;
        if(surface.getParent()!=null)((ViewGroup)surface.getParent()).removeView(surface);
        previews.clear();root.removeAllViews();
        header=row(false);header.setBackgroundColor(CARD);
        add(root,header,MATCH,dp(52),0);
        body=row(true);add(root,body,MATCH,0,1);
    }
    @Override public void onCreate(Bundle saved){
        super.onCreate(saved);
        prefs=getSharedPreferences("wl",MODE_PRIVATE);
        displayPolicy();
        surface=new RemoteView(this);
        root=row(true);root.setBackgroundColor(BG);setContentView(root);
        root.setOnApplyWindowInsetsListener((v,i)->{
            if(isInPictureInPictureMode())v.setPadding(0,0,0,0);
            else v.setPadding(i.getSystemWindowInsetLeft(),i.getSystemWindowInsetTop(),i.getSystemWindowInsetRight(),i.getSystemWindowInsetBottom());
            return i;
        });
        if(!sharedText(getIntent())){
            String invitation=getIntent().getStringExtra("invitation");
            accept(invitation==null?(prefs.getBoolean("auto.reconnect",true)?Pairing.load(prefs):""):invitation);
        }
        ui.post(pulse);
    }
    @Override protected void onNewIntent(Intent intent){
        super.onNewIntent(intent);
        if(sharedText(intent))return;
        String link=intent.getStringExtra("invitation");
        if(link!=null)accept(link);
    }
    boolean sharedText(Intent intent){
        if(!Intent.ACTION_SEND.equals(intent.getAction()))return false;
        CharSequence raw=intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if(connected||socket!=null||rtc!=null||reconnecting||retryPending||phoneAssist.running()){
            toast("请先结束当前会话");
        }else{
            homeScreen.prefill(raw==null||raw.length()>2048?"":raw.toString().trim());
        }
        return true;
    }
    private void confirmRtc(URI signal, String link){
        if(root.getChildCount()==0) home("未连接");
        signalPrompt=new AlertDialog.Builder(this).setTitle("连接 WebRTC 设备？")
            .setMessage("信令服务器：" + signal.getRawAuthority())
            .setNegativeButton("取消",null)
            .setPositiveButton("连接",(d,i)->{
                phoneAssist.stop();
                disconnect();
                clear();
                library=true;
                tool(header,R.drawable.back,"断开并返回",this::closeRtc);
                add(header,text("WebRTC",16,FG),WRAP,MATCH,0);
                add(header,text(signal.getRawAuthority(),13,MUTED),0,MATCH,1);
                try{
                    rtc=new RtcViewer(this,signal);
                    add(body,rtc,MATCH,0,1);
                    rtc.start(link);
                    displayPolicy();
                }catch(RuntimeException unavailable){
                    releaseRtc();
                    home("无法启动系统 WebView");
                }
            }).show();
        signalPrompt.setOnDismissListener(dialog->{if(signalPrompt==dialog)signalPrompt=null;});
    }
    private void releaseRtc(){
        RtcViewer viewer=rtc;
        rtc=null;
        if(viewer!=null)viewer.release();
    }
    void closeRtc(){
        releaseRtc();
        home("已断开");
    }
    void displayPolicy(){
        if(prefs.getBoolean("session.secure",false))
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
        if(visible&&(connected||rtc!=null)&&prefs.getBoolean("session.awake",false))
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }
    void accept(String link){
        if(signalPrompt!=null)signalPrompt.dismiss();
        link=link.trim();
        if(link.isEmpty()){
            if(rtc==null&&!connected)home("未连接");
            return;
        }
        try{
            if(link.startsWith(RtcViewer.PREFIX)){
                confirmRtc(RtcViewer.signalOrigin(link),link);
                return;
            }
            SessionRules.Direct direct=new SessionRules.Direct(link);
            OkHttpClient transport=direct.pin.isEmpty()?baseClient:LanTls.pinned(baseClient,direct.pin);
            phoneAssist.stop();
            disconnect();client=transport;origin=direct.origin;token=direct.token;
            metered=getSystemService(ConnectivityManager.class).isActiveNetworkMetered();
            if(autoVideo)setTier(metered?3:1);
            attempts=0;stopped=false;connect();
        }catch(Exception invalid){
            if(rtc!=null||connected||socket!=null)toast("邀请链接无效");
            else home("邀请链接无效");
        }
    }
    void home(String status){
        displayPolicy();
        homeScreen.show(status);
    }
    void connect(){
        if(stopped)return;
        retryPending=false;
        controlStart=SystemClock.elapsedRealtime();
        if(socket!=null)socket.cancel();
        home(attempts>0?"正在重连":"正在连接");
        Request req=new Request.Builder().url(origin+"/session").header("Origin",origin)
            .header("X-WindowLink-Cursor","1").build();
        socket=client.newWebSocket(req,new WebSocketListener(){
            @Override public void onOpen(WebSocket s,Response r){ui.post(()->{if(socket==s)s.send("app-avc:"+token);});}
            @Override public void onMessage(WebSocket s,String message){
                ui.post(()->{if(socket==s)receive(message);});
            }
            @Override public void onMessage(WebSocket s,ByteString raw){
                byte[] data=raw.toByteArray();
                Bitmap decoded=BitmapFactory.decodeByteArray(data,0,data.length);
                ui.post(()->{
                    if(socket!=s||!pending.isEmpty())return;
                    waiting=false;
                    if(!library&&!hostPaused&&!freeze&&decoded!=null&&!surface.videoShown){
                        surface.bitmap=decoded;surface.invalidate();
                    }
                    ui.postDelayed(MainActivity.this::frame,metered?140:45);
                });
            }
            @Override public void onFailure(WebSocket s,Throwable t,Response r){
                ui.post(()->{
                    if(r!=null&&(r.code()==403||r.code()==404))
                        lost(s,"此设备当前未获共享授权",false);
                    else if(t instanceof SSLException)
                        lost(s,"局域网证书校验失败，请获取新邀请",false);
                    else if(t instanceof ConnectException)
                        lost(s,"电脑未开启共享或端口不可达",true);
                    else lost(s,"连接超时或网络断开",true);
                });
            }
            @Override public void onClosing(WebSocket s,int code,String reason){
                s.close(1000,null);
                ui.post(()->{
                    if(code==4003)lost(s,"配对或邀请已失效，请获取新邀请",false);
                    else if(code==4009)lost(s,"电脑已有会话，请先断开另一端",reconnecting);
                    else lost(s,"共享已断开",true);
                });
            }
        });
    }
    void lost(WebSocket s,String message,boolean retryable){
        if(socket!=s)return;
        if(connected&&retryable){
            reconnecting=true;
            if(recoveryStart==0)recoveryStart=SystemClock.elapsedRealtime();
        }
        if(connected&&!library&&windows.containsKey(current))resumeKey=windows.get(current).optString("key");
        stopVideo();
        socket=null;connected=false;waiting=false;pending="";surface.bitmap=null;
        stopService(new Intent(this,SessionService.class));
        if(stopped)return;
        if(retryable&&(reconnecting||attempts<4)){
            attempts++;
            retryPending=true;
            home(message+"\n正在重试（"+attempts+"）");
            ui.postDelayed(retry,Math.min(visible?2500:15000,400L<<Math.min(attempts-1,6)));
        }else {reconnecting=false;retryPending=retryable;home(message);}
    }
    void retryNow(){
        if(stopped||socket!=null||!retryPending)return;
        ui.removeCallbacks(retry);
        attempts=0;
        connect();
    }
    final Runnable retry=()->{if(socket==null&&!stopped)connect();};
    void disconnect(){
        releaseRtc();
        ui.removeCallbacks(retry);stopped=true;connected=false;waiting=false;reconnecting=retryPending=false;
        displayPolicy();
        stopVideo();
        mediaTicket=resumeKey="";hostPaused=false;
        previousTexture=recoveryStart=recoveredMs=maxVideoGap=0;
        intervalCount=0;
        delays.clear();mediaDelays.clear();videoRetryAt=lastTierChange=videoFailures=0;
        ui.removeCallbacks(retryVideo);
        tierSamples=0;
        if(socket!=null)socket.close(1000,null);
        socket=null;windows.clear();positions.clear();drafts.clear();surface.bitmap=null;
        current=previous=pending=query=filter="";token="";history.clear();freeze=covered=false;
        appFilter="";toolbarFolded=headerFolded=false;expiresAt=0;expiryNotified=false;
        surface.clearMarks();
        stopService(new Intent(this,SessionService.class));
    }
    void send(String op,Object... kv){
        if(socket==null||!connected)return;
        try{
            JSONObject o=new JSONObject().put("op",op).put("id",current);
            for(int i=0;i<kv.length;i+=2)o.put((String)kv[i],kv[i+1]);
            socket.send(o.toString());
        }catch(JSONException err){toast("消息格式错误");}
    }
    void input(String op,Object... kv){
        if(control&&!covered&&!freeze&&!library&&pending.isEmpty()&&surface.hasFrame())send(op,kv);
    }
    void frame(){
        if(!visible||library||freeze||hostPaused||!connected||waiting||!pending.isEmpty()||surface.videoShown)return;
        if(player!=null&&(surface.bitmap!=null||SystemClock.elapsedRealtime()-lastVideoFrame<700))return;
        waiting=true;send("frame","q",metered?Math.min(quality,55):quality,"maxEdge",metered?768:1440);
    }
    void startVideo(){
        if(player!=null||!visible||!videoEnabled||hostPaused||freeze||library||!connected
                ||!pending.isEmpty()||mediaTicket.isEmpty()||SystemClock.elapsedRealtime()<videoRetryAt
                ||!surface.video.isAvailable())return;
        Request request=new Request.Builder()
            .url(origin+"/video/"+current+"?tier="+tier).header("Origin",origin)
            .header("Authorization","Bearer "+mediaTicket).build();
        lastVideoFrame=streamStart=SystemClock.elapsedRealtime();
        textureFrames=firstFrameMs=0;
        streamNumber++;
        ui.removeCallbacks(startupFrame);
        ui.postDelayed(startupFrame,750);
        player=new AvcPlayer(client,request,ui,new Surface(surface.video.getSurfaceTexture()),this::videoFailed);
    }
    final Runnable retryVideo=this::startVideo;
    final Runnable startupFrame=this::frame;
    void presented(){
        long now=SystemClock.elapsedRealtime();
        if(++textureFrames==1){
            firstFrameMs=now-streamStart;
            if(recoveryStart!=0){recoveredMs=now-recoveryStart;recoveryStart=0;}
        }
        if(previousTexture!=0){
            long gap=now-previousTexture;
            maxVideoGap=Math.max(maxVideoGap,gap);
            if(intervalCount<intervals.length)intervals[intervalCount++]=gap;
        }
        previousTexture=lastVideoFrame=now;
        if(textureFrames>=10)videoFailures=0;
    }
    long percentile(int p){
        return intervalCount==0?0:intervals[(intervalCount*p-1)/100];
    }
    void videoFailed(){
        if(recoveryStart==0)recoveryStart=previousTexture!=0?previousTexture:SystemClock.elapsedRealtime();
        surface.retainFrame();
        stopVideo();
        videoFailures=Math.min(5,videoFailures+1);
        long retryMs=Math.min(6000,150L<<(videoFailures-1));
        videoRetryAt=SystemClock.elapsedRealtime()+retryMs;
        ui.removeCallbacks(retryVideo);
        ui.postDelayed(retryVideo,retryMs);
        if(autoVideo&&tier!=0&&videoFailures>=2)setTier(tier==1?3:0);
        frame();
    }
    void stopVideo(){
        ui.removeCallbacks(startupFrame);
        if(player!=null){player.close();player=null;}
        if(surface!=null){
            surface.videoShown=false;
            surface.invalidate();
        }
    }
    void setTier(int value){
        quality=new int[]{42,78,92,60}[value];
        if(tier==value)return;
        tier=value;
        mediaDelays.clear();
        lastTierChange=SystemClock.elapsedRealtime();
        surface.retainFrame();
        stopVideo();
        startVideo();frame();
    }
    final Runnable pulse=new Runnable(){public void run(){
        long now=SystemClock.elapsedRealtime();
        if(socket!=null&&now-(connected?lastPong:controlStart)>(connected?6800:10000)){
            socket.cancel();
            lost(socket,"连接超时或网络断开",true);
        }
        if(connected){
            send("ping","t",SystemClock.elapsedRealtime());
            if(player!=null&&now-lastVideoFrame>(surface.videoShown?3200:6500))videoFailed();
            if(!expiryNotified&&expiresAt>0&&expiresAt-SystemClock.elapsedRealtime()<=60000){
                toast("共享将在一分钟内结束");
                expiryNotified=true;
            }
            if(player!=null&&surface.videoShown){
                Arrays.sort(intervals,0,intervalCount);
                send("videoStats","codec",player.codecName,"frames",player.rendered,
                     "bytes",player.receivedBytes,"rtt",delay,"tier",tier,"gap",maxVideoGap,
                     "stream",streamNumber,"shown",textureFrames,"first",firstFrameMs,"skipped",player.skipped,
                     "encoder",player.encoder,"capture",player.capture,
                     "p50",percentile(50),"p95",percentile(95),"recovery",recoveredMs,"clock",now);
                intervalCount=0;recoveredMs=0;
                maxVideoGap=0;
            }
            if(visible&&library)preview();
        }
        ui.postDelayed(this,2200);
    }};
    void receive(String json){
        try{
            JSONObject data=new JSONObject(json);
            if(data.has("cursor")){
                if(!freeze&&!hostPaused&&data.optString("id").equals(current)){
                    JSONArray point=data.optJSONArray("cursor");
                    surface.setCursor(point==null?-1:point.optInt(0,-1),point==null?-1:point.optInt(1,-1));
                }
                return;
            }
            if(data.optString("selectionRejected", "").equals(pending) && !pending.isEmpty()){
                pending="";waiting=false;startVideo();frame();
            }
            if(data.has("notice")){toast(data.getString("notice"));return;}
            if(data.has("chat")){
                String content=data.getString("chat");history.add("电脑："+content);
                if(visible)toast("电脑："+content);return;
            }
            if(data.has("clip")){
                if(visible&&clipboardAccess){
                    getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("WindowLink",data.getString("clip")));
                    toast("已复制到手机");
                }
                return;
            }
            if(data.has("paired")){
                token=data.getString("paired");Pairing.save(prefs,origin+"/#"+token);return;
            }
            if(data.has("pong")||data.has("blocked")){
                if(data.has("pong")){
                    lastPong=SystemClock.elapsedRealtime();
                    delay=lastPong-data.optLong("pong");
                    boolean wasPaused=hostPaused;
                    hostPaused=data.optBoolean("paused");
                    if(hostPaused){
                        surface.setCursor(-1,-1);
                        stopVideo();
                        surface.bitmap=null;surface.invalidate();
                    }else{
                        startVideo();
                        if(wasPaused){waiting=false;frame();}
                    }
                    if(autoVideo&&!hostPaused&&!library&&player!=null&&surface.videoShown)
                        adaptVideo(data.optLong("mediaDelay"));
                }
                covered=data.optBoolean("protected")||data.optBoolean("blocked")||data.optBoolean("paused");
                if(data.optBoolean("blocked"))toast("电脑优先，暂时只读");
                if(badge!=null)badge.setText(covered?"电脑优先":control?"控制中":"只读");
                if(data.optBoolean("paused"))for(ImageView v:previews.values())v.setImageDrawable(null);
                return;
            }
            if(data.optBoolean("paused")){
                hostPaused=true;waiting=false;stopVideo();surface.bitmap=null;surface.invalidate();return;
            }
            JSONArray list=data.getJSONArray("windows");
            boolean first=!connected;
            if(first)lastPong=SystemClock.elapsedRealtime();
            connected=true;reconnecting=false;attempts=0;control=data.optBoolean("control");
            if(first)displayPolicy();
            restoreWindows=data.optBoolean("restoreWindows");
            if(first)Pairing.connected(prefs,origin,data.optString("hostName"));
            if(data.has("remaining"))expiresAt=data.isNull("remaining")?0:
                SystemClock.elapsedRealtime()+data.optLong("remaining")*1000;
            mediaTicket=data.isNull("video")?"":data.optString("video","");
            fileAccess=data.optBoolean("files");clipboardAccess=data.optBoolean("clipboard");
            windows.clear();
            for(int i=0;i<list.length();i++){
                JSONObject obj=list.getJSONObject(i);windows.put(obj.getString("id"),obj);
            }
            if(first){
                try{startForegroundService(new Intent(this,SessionService.class));}
                catch(IllegalStateException|SecurityException e){toast("后台连接不可用");}
            }
            String id=data.optString("active","");
            if(first&&!resumeKey.isEmpty()){
                String key=resumeKey;resumeKey="";
                for(JSONObject candidate:windows.values()){
                    if(!key.equals(candidate.optString("key"))||!candidate.optString("virtualDesktop").isEmpty()
                            ||candidate.optBoolean("minimized"))continue;
                    if(!id.equals(candidate.optString("id"))){
                        current="";
                        showLibrary();
                        choose(candidate.optString("id"));
                        return;
                    }
                }
            }
            if(!pending.isEmpty()&&windows.containsKey(pending)&&!id.equals(pending))return;
            boolean switching=!pending.isEmpty();pending="";
            if(!windows.containsKey(id)){
                boolean refreshOnly=!first&&current.isEmpty()&&library;
                current="";waiting=false;
                if(refreshOnly)renderGrid();else showLibrary();
            }else if(first||switching||!id.equals(current)){
                if(!current.equals(id))previous=current;
                stopVideo();
                videoFailures=0;videoRetryAt=0;
                if(!id.equals(current)&&recoveryStart==0)previousTexture=0;
                current=id;surface.bitmap=null;
                JSONObject w=windows.get(id);
                surface.setCursor(-1,-1);
                surface.width=w.getInt("w");surface.height=w.getInt("h");surface.reset();
                float[] old=positions.get(id);
                surface.mode=control&&old!=null?(int)old[3]:control?0:3;
                surface.viewLocked=old!=null&&old[5]!=0;
                if(old!=null){surface.scale=old[0];surface.dx=old[1];surface.dy=old[2];surface.fitMode=(int)old[4];}
                prefs.edit().putLong("time."+w.optString("key"),System.currentTimeMillis()).apply();
                waiting=data.optBoolean("pushing");
                viewer();
                if(videoEnabled&&!mediaTicket.isEmpty())ui.postDelayed(startupFrame,750);
                else frame();
            }else if(library)renderGrid();
        }catch(Exception e){toast("无法读取会话信息");}
    }

    void adaptVideo(long mediaDelay){
        if(delay<0)return;
        boolean nowMetered=getSystemService(ConnectivityManager.class).isActiveNetworkMetered();
        if(nowMetered!=metered){
            metered=nowMetered;
            delays.clear();mediaDelays.clear();tierSamples=0;
        }
        delays.addLast(delay);
        if(delays.size()>20)delays.removeFirst();
        if(mediaDelay>0)mediaDelays.addLast(mediaDelay);
        if(mediaDelays.size()>20)mediaDelays.removeFirst();
        long excess=delay-Collections.min(delays);
        if(!mediaDelays.isEmpty())excess=Math.max(excess,mediaDelay-Collections.min(mediaDelays));
        boolean congested=delay>200||mediaDelay>230||excess>100;
        int goal=tier;
        if((congested||metered)&&tier==1)goal=3;
        else if(congested&&tier==3)goal=0;
        else if(!congested&&delay<130&&mediaDelay<165&&excess<65){
            if(tier==0)goal=3;
            else if(tier==3&&!metered)goal=1;
        }
        if(nextTier!=goal){nextTier=goal;tierSamples=0;}
        if(goal!=tier&&++tierSamples>=(congested||metered&&tier==1?2:6)
                &&SystemClock.elapsedRealtime()-lastTierChange>6000){
            setTier(goal);
            tierSamples=0;
        }
    }

    void choose(String id){
        choose(id,false);
    }

    void choose(String id, boolean switchDesktop){
        if(!windows.containsKey(id)||!pending.isEmpty())return;
        JSONObject selected=windows.get(id);
        String desktop=selected.optString("virtualDesktop");
        boolean minimized=selected.optBoolean("minimized");
        if(minimized&&!restoreWindows){
            toast("窗口已最小化，请在电脑开启「最小化后恢复到后台」");
            return;
        }
        if(!desktop.isEmpty()&&!control){toast("只读会话无法切换电脑虚拟桌面");return;}
        if(!switchDesktop&&(!desktop.isEmpty()||minimized)&&!current.equals(id)){
            String change=desktop.isEmpty()?"":("切换到「"+desktop+"」");
            if(minimized)change+=(change.isEmpty()?"":"并")+"恢复最小化窗口";
            new AlertDialog.Builder(this).setTitle("电脑将"+change)
                .setMessage(windowName(selected))
                .setNegativeButton("取消",null)
                .setPositiveButton("切换",(d,i)->choose(id,true)).show();
            return;
        }
        freeze=false;
        surface.annotating=false;
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(root.getWindowToken(),0);
        if(current.equals(id)){viewer();frame();return;}
        if(!current.isEmpty())positions.put(current,new float[]{surface.scale,surface.dx,surface.dy,surface.mode,
            surface.fitMode,surface.viewLocked?1:0});
        stopVideo();
        pending=id;send("select","id",id,"q",metered?Math.min(quality,55):quality,
            "maxEdge",metered?768:1440,"switchDesktop",switchDesktop,"preferVideo",videoEnabled);
    }
    void exit(){
        new AlertDialog.Builder(this).setTitle("断开本机连接？").setNegativeButton("取消",null)
            .setPositiveButton("断开",(d,i)->{disconnect();home("已断开");})
            .setNeutralButton("结束共享",(d,i)->new AlertDialog.Builder(this)
                .setTitle("结束本次共享？").setMessage("当前邀请将失效。")
                .setNegativeButton("取消",null).setPositiveButton("结束",(dialog,index)->{
                    send("end");disconnect();home("共享已结束");
                }).show()).show();
    }
    void showLibrary(){
        clear();library=true;
        String host=URI.create(origin).getHost();
        TextView name=text(Pairing.name(prefs,host),17,FG);
        name.setOnClickListener(v->switchComputer());
        name.setContentDescription("切换电脑");
        add(header,name,0,MATCH,1);
        tool(header,R.drawable.filter,"窗口筛选和显示",this::libraryOptions);
        tool(header,R.drawable.menu,"会话工具",this::options);
        if(!current.isEmpty())tool(header,R.drawable.back,"返回窗口",()->choose(current));
        tool(header,R.drawable.close,"断开",this::exit);
        body.setPadding(dp(12),dp(10),dp(12),0);
        HorizontalScrollView displays=new HorizontalScrollView(this);
        displays.setFillViewport(true);
        desktopEntries=row(false);
        displays.addView(desktopEntries);
        add(body,displays,MATCH,WRAP,0);
        search=new EditText(this);search.setHint("搜索应用或窗口标题");search.setText(query);
        search.setTextSize(16);search.setSingleLine();search.setPadding(dp(14),0,dp(14),0);
        rounded(search,CARD);add(body,search,MATCH,dp(48),0);
        search.addTextChangedListener(new TextWatcher(){
            public void onTextChanged(CharSequence s,int a,int b,int n){query=s.toString();renderGrid();}
            public void beforeTextChanged(CharSequence s,int a,int b,int n){}
            public void afterTextChanged(Editable e){}
        });
        LinearLayout tabs=row(false);add(body,tabs,MATCH,dp(58),0);
        for(String item:new String[]{"","收藏","最近"})
            add(tabs,tab(item.isEmpty()?"全部":item,item.equals(filter),()->{filter=item;showLibrary();}),0,dp(40),1);
        ScrollView scroll=new ScrollView(this);grid=row(true);scroll.addView(grid);
        scroll.setOnScrollChangeListener((v,x,y,oldX,oldY)->{
            ui.removeCallbacks(scrolled);
            ui.postDelayed(scrolled,150);
        });
        add(body,scroll,MATCH,0,1);renderGrid();
    }
    final Runnable scrolled=this::preview;

    void switchComputer(){
        List<String> other=new ArrayList<>();
        List<String> names=new ArrayList<>();
        for(String invite:Pairing.list(prefs)){
            String host=URI.create(invite).getHost();
            if(host.equals(URI.create(origin).getHost()))continue;
            other.add(invite);
            names.add(Pairing.name(prefs,host)+" · "+host);
        }
        names.add("返回设备列表");
        new AlertDialog.Builder(this).setTitle("切换电脑")
            .setItems(names.toArray(new String[0]),(dialog,i)->{
                if(i<other.size())accept(other.get(i));
                else{disconnect();home("未连接");}
            }).show();
    }
    boolean matches(JSONObject w){
        String value=(w.optString("app")+" "+w.optString("title")+" "+windowName(w)
            +" "+w.optString("virtualDesktop")).toLowerCase(Locale.ROOT);
        for(String word:query.toLowerCase(Locale.ROOT).split("\\s+")){
            int n=0;
            for(char ch:word.toCharArray()){int found=value.indexOf(ch,n);if(found<0)return false;n=found+1;}
        }
        return true;
    }
    String windowName(JSONObject w){
        return prefs.getString("alias."+w.optString("key"),w.optString("title"));
    }
    void libraryOptions(){
        boolean compact=prefs.getBoolean("library.compact",false);
        boolean thumbs=prefs.getBoolean("library.previews",true);
        String[] actions={"按应用筛选",compact?"预览网格":"紧凑列表",thumbs?"隐藏缩略图":"显示缩略图","清空最近使用"};
        new AlertDialog.Builder(this).setTitle("窗口列表").setItems(actions,(dialog, index)->{
            if(index==0){
                Set<String> apps=new TreeSet<>();
                for(JSONObject w:windows.values())apps.add(w.optString("app"));
                apps.remove("");
                ArrayList<String> names=new ArrayList<>();
                names.add("全部应用");names.addAll(apps);
                new AlertDialog.Builder(this).setTitle("按应用筛选").setItems(names.toArray(new String[0]),(d,i)->{
                    appFilter=i==0?"":names.get(i);
                    renderGrid();
                }).show();
            }else if(index==3){
                new AlertDialog.Builder(this).setTitle("清空窗口使用记录？").setNegativeButton("取消",null)
                    .setPositiveButton("清空",(d,i)->{
                        SharedPreferences.Editor editor=prefs.edit();
                        for(String key:prefs.getAll().keySet())if(key.startsWith("time."))editor.remove(key);
                        editor.apply();renderGrid();
                    }).show();
            }else{
                prefs.edit().putBoolean(index==1?"library.compact":"library.previews",index==1?!compact:!thumbs).apply();
                renderGrid();
            }
        }).show();
    }
    void editWindowName(JSONObject window){
        EditText field=new EditText(this);
        String key="alias."+window.optString("key");
        field.setSingleLine(true);
        field.setFilters(new InputFilter[]{new InputFilter.LengthFilter(48)});
        field.setText(prefs.getString(key,""));
        field.setHint(window.optString("title"));
        new AlertDialog.Builder(this).setTitle("窗口备注").setView(field).setNegativeButton("取消",null)
            .setPositiveButton("保存",(d,i)->{
                String name=field.getText().toString().trim();
                if(name.isEmpty())prefs.edit().remove(key).apply();else prefs.edit().putString(key,name).apply();
                renderGrid();
            }).show();
    }
    long rank(JSONObject w){
        String k=w.optString("key");
        return prefs.getLong("time."+k,0)+(filter.isEmpty()&&prefs.getBoolean("fav."+k,false)?10000000000000L:0);
    }
    void renderGrid(){
        Map<String,ImageView> oldPreviews=new HashMap<>(previews);
        grid.removeAllViews();previews.clear();
        desktopEntries.removeAllViews();
        for(JSONObject w:windows.values()){
            if(!w.optBoolean("desktop"))continue;
            LinearLayout entry=row(false);
            rounded(entry,CARD);
            String id=w.optString("id");
            Runnable select=()->choose(id);
            tool(entry,R.drawable.screen,"完整桌面",select);
            LinearLayout names=row(true);
            add(names,text("完整桌面",16,FG),MATCH,dp(25),0);
            add(names,text(w.optString("title"),12,MUTED),MATCH,dp(20),0);
            add(entry,names,0,MATCH,1);
            tool(entry,R.drawable.connect_device,"连接完整桌面",select);
            entry.setOnClickListener(v->select.run());
            entry.setMinimumWidth(dp(246));
            add(desktopEntries,entry,dp(260),dp(54),1);
            add(desktopEntries,new View(this),dp(7),1,0);
        }
        boolean thumbnails=prefs.getBoolean("library.previews",true)&&!prefs.getBoolean("library.compact",false);
        int cols=thumbnails?Math.max(2,getResources().getConfiguration().screenWidthDp/210):1;
        LinearLayout line=null;
        int count=0;
        List<JSONObject> list=new ArrayList<>(windows.values());
        list.sort((a,b)->Long.compare(rank(b),rank(a)));
        for(JSONObject w:list){
            if(w.optBoolean("desktop"))continue;
            String id=w.optString("id"),key=w.optString("key");
            boolean fav=prefs.getBoolean("fav."+key,false);
            if((!appFilter.isEmpty()&&!appFilter.equals(w.optString("app")))||!matches(w)
                    ||("收藏".equals(filter)&&!fav)||("最近".equals(filter)&&rank(w)==0))continue;
            if(count++%cols==0){line=row(false);add(grid,line,MATCH,WRAP,0);}
            LinearLayout box=row(true),card=row(true);
            box.setPadding(dp(4),dp(4),dp(4),dp(6));add(line,box,0,WRAP,1);
            rounded(card,CARD);add(box,card,MATCH,WRAP,0);card.setClipToOutline(true);
            if(thumbnails){
                ImageView img=new ImageView(this);img.setScaleType(ImageView.ScaleType.FIT_CENTER);
                if(w.optBoolean("preview",true)){
                    ImageView old=oldPreviews.get(id);
                    if(old!=null&&!hostPaused)img.setImageDrawable(old.getDrawable());
                    img.setBackgroundColor(0xff080b0b);previews.put(id,img);
                    add(card,img,MATCH,dp(108),0);
                }else{
                    img.setImageResource(R.drawable.mark);
                    img.setScaleType(ImageView.ScaleType.CENTER_INSIDE);
                    add(card,img,MATCH,dp(50),0);
                }
            }
            LinearLayout label=row(false);add(card,label,MATCH,dp(62),0);
            LinearLayout names=row(true);add(label,names,0,MATCH,1);
            add(names,text(windowName(w),14,FG),MATCH,dp(26),0);
            String appName=w.optString("app"),desktop=w.optString("virtualDesktop");
            String detail=desktop.isEmpty()?appName:desktop+" · "+appName;
            if(w.optBoolean("minimized"))detail="已最小化 · "+detail;
            add(names,text(detail,12,MUTED),MATCH,dp(19),0);
            ImageButton star=icon(R.drawable.star,fav?"取消收藏":"收藏",()->{
                prefs.edit().putBoolean("fav."+key,!fav).apply();renderGrid();
            });
            star.setColorFilter(fav?0xffffcc55:MUTED);
            add(label,star,dp(40),MATCH,0);
            if(!thumbnails)tool(label,R.drawable.pencil,"窗口备注",()->editWindowName(w));
            card.setOnClickListener(v->choose(id));
            card.setOnLongClickListener(v->{editWindowName(w);return true;});
        }
        if(count==0)add(grid,text("没有匹配的窗口",15,MUTED),MATCH,dp(70),0);
        while(count%cols!=0){add(line,new View(this),0,1,1);count++;}
        grid.post(this::preview);
    }
    void preview(){
        if(!library||!connected||!visible||hostPaused||!pending.isEmpty())return;
        for(String id:new ArrayList<>(previews.keySet())){
            ImageView img=previews.get(id);
            if(!img.getGlobalVisibleRect(new Rect())||!fetching.add(id))continue;
            Request r=new Request.Builder().url(origin+"/preview/"+id).header("Authorization","Bearer "+token).build();
            client.newCall(r).enqueue(new Callback(){
                public void onFailure(Call call,IOException err){ui.post(()->fetching.remove(id));}
                public void onResponse(Call call,Response response){
                    try(Response res=response){
                        Bitmap bmp=res.isSuccessful()?BitmapFactory.decodeStream(res.body().byteStream()):null;
                        ui.post(()->{
                            fetching.remove(id);
                            ImageView currentImage=previews.get(id);
                            if(currentImage==null||hostPaused)return;
                            if(bmp!=null)currentImage.setImageBitmap(bmp);
                            else if(currentImage.getDrawable()==null)currentImage.setImageResource(R.drawable.mark);
                        });
                    }
                }
            });
        }
    }
    void handle(int drawable,String title,int gravity,Runnable action){
        ImageButton button=icon(drawable,title,action);
        rounded(button,0xcc212929);
        viewport.addView(button,new FrameLayout.LayoutParams(dp(38),dp(38),gravity));
    }
    void viewer(){
        boolean reuse=viewport!=null&&!library;
        if(reuse){
            header.removeAllViews();
            header.setVisibility(View.VISIBLE);
            if(body.getChildCount()>1)body.removeViewAt(1);
        }else{
            clear();
            library=false;
        }
        tool(header,R.drawable.windows,"窗口列表",this::showLibrary);
        HorizontalScrollView scroll=new HorizontalScrollView(this);
        LinearLayout tabs=row(false);scroll.addView(tabs);add(header,scroll,0,MATCH,1);
        for(JSONObject w:windows.values()){
            String id=w.optString("id");boolean on=id.equals(current);
            TextView item=tab(windowName(w),on,()->choose(id));item.setMaxWidth(dp(152));item.setMinWidth(dp(84));
            add(tabs,item,WRAP,dp(38),0);
            if(on)item.post(()->scroll.scrollTo(Math.max(0,item.getRight()-scroll.getWidth()),0));
        }
        if(windows.containsKey(previous))tool(header,R.drawable.switcher,"切回上个窗口",()->choose(previous));
        tool(header,R.drawable.up,"收起顶栏",()->{headerFolded=true;viewer();});
        tool(header,R.drawable.close,"断开",this::exit);
        boolean landscape=getResources().getConfiguration().orientation==Configuration.ORIENTATION_LANDSCAPE;
        body.setOrientation(landscape?0:1);
        if(!reuse){
            viewport=new FrameLayout(this);
            viewport.setBackgroundColor(0xff090c0c);
            if(surface.video.getParent()!=null)((ViewGroup)surface.video.getParent()).removeView(surface.video);
            viewport.addView(surface.video,new FrameLayout.LayoutParams(MATCH,MATCH));
            viewport.addView(surface,new FrameLayout.LayoutParams(MATCH,MATCH));
            add(body,viewport,landscape?0:MATCH,landscape?MATCH:0,1);
        }else{
            viewport.setLayoutParams(new LinearLayout.LayoutParams(landscape?0:MATCH,landscape?MATCH:0,1));
            surface.invalidate();
            startVideo();
        }
        LinearLayout bar=row(landscape);bar.setBackgroundColor(CARD);
        add(body,bar,landscape?dp(52):MATCH,landscape?MATCH:dp(56),0);
        int[] icons={R.drawable.touch,R.drawable.pad,R.drawable.drag,R.drawable.pan};
        String[] titles={"点按","触控板","拖动","平移"};
        for(int i=control?0:3;i<4;i++){
            final int m=i;
            ImageButton b=icon(icons[i],titles[i],()->{surface.mode=m;surface.invalidate();viewer();});
            if(m==surface.mode){rounded(b,MINT);b.setColorFilter(BG);}
            add(bar,b,landscape?MATCH:0,landscape?0:dp(44),1);
        }
        if(control)add(bar,icon(R.drawable.type,"输入",this::keyboard),landscape?MATCH:0,landscape?0:dp(44),1);
        add(bar,icon(R.drawable.reset,"还原视图",surface::reset),landscape?MATCH:0,landscape?0:dp(44),1);
        add(bar,icon(R.drawable.menu,"更多",this::options),landscape?MATCH:0,landscape?0:dp(44),1);
        add(bar,icon(landscape?R.drawable.right:R.drawable.down,"收起工具栏",
            ()->{toolbarFolded=true;viewer();}),landscape?MATCH:0,landscape?0:dp(44),1);
        // Keep the TextureView and input overlay mounted during chrome changes.
        while(viewport.getChildCount()>2)viewport.removeViewAt(2);
        if(toolbarFolded||isInPictureInPictureMode())bar.setVisibility(View.GONE);
        if(headerFolded||isInPictureInPictureMode())header.setVisibility(View.GONE);
        if(!isInPictureInPictureMode()){
            if(headerFolded)handle(R.drawable.down,"展开顶栏",Gravity.TOP|Gravity.CENTER_HORIZONTAL,
                ()->{headerFolded=false;viewer();});
            if(toolbarFolded)handle(landscape?R.drawable.left:R.drawable.up,"展开工具栏",
                landscape?Gravity.END|Gravity.CENTER_VERTICAL:Gravity.BOTTOM|Gravity.CENTER_HORIZONTAL,
                ()->{toolbarFolded=false;viewer();});
        }
    }
    void options(){
        List<String> menu=new ArrayList<>();
        if(!library){
            Collections.addAll(menu,"画中画","切换横竖屏","跟随系统旋转","画质","连接信息");
            if(!prefs.getBoolean("session.secure",false))menu.add("截图");
            menu.add(freeze?"恢复画面":"冻结画面");
            Collections.addAll(menu,"视图大小",surface.viewLocked?"解锁视图":"锁定视图","收起工具栏","触控板灵敏度");
            Collections.addAll(menu,surface.annotating?"退出标注":"开始标注","标注颜色","撤销标注","清空标注");
            if(control&&windows.get(current).optBoolean("desktop"))menu.add("快捷键");
        }
        if(fileAccess)menu.add("文件传输");
        if(clipboardAccess)menu.add("剪贴板");
        Collections.addAll(menu,"消息","切换电脑","断开");
        String status=(covered?"电脑优先":control?"控制中":"只读")+" · "+delay+" ms";
        if(expiresAt>0)status+=" · 剩余 "+Math.max(0,(expiresAt-SystemClock.elapsedRealtime()+59999)/60000)+" 分钟";
        new AlertDialog.Builder(this).setTitle(status).setItems(menu.toArray(new String[0]),(d,i)->{
            switch(menu.get(i)){
                case "切换电脑":switchComputer();break;
                case "连接信息":connectionInfo();break;
                case "画中画":
                    try{if(!enterPictureInPictureMode(new PictureInPictureParams.Builder().build()))toast("画中画未开启");}
                    catch(Exception e){toast("设备不支持画中画");}break;
                case "切换横竖屏":setRequestedOrientation(getResources().getConfiguration().orientation==2?1:0);break;
                case "跟随系统旋转":setRequestedOrientation(-1);break;
                case "画质":new AlertDialog.Builder(this).setItems(new String[]{"自动","省流","均衡","高清","兼容 JPEG"},
                        (dialog,n)->{
                            autoVideo=n==0;videoEnabled=n!=4;
                            if(n==4){surface.retainFrame();stopVideo();frame();}
                            else{
                                videoRetryAt=0;
                                setTier(n==0?(metered?3:1):n-1);
                                startVideo();
                            }
                        }).show();break;
                case "文件传输":transfers.list();break;
                case "收起工具栏":toolbarFolded=true;viewer();break;
                case "视图大小":
                    new AlertDialog.Builder(this).setSingleChoiceItems(new String[]{"适应窗口","适应宽度","原始尺寸"},
                        surface.fitMode,(dialog,n)->{surface.fit(n);dialog.dismiss();}).show();
                    break;
                case "解锁视图": case "锁定视图": surface.viewLocked=!surface.viewLocked;break;
                case "开始标注":surface.annotating=true;toast("标注已开启");break;
                case "退出标注":surface.annotating=false;break;
                case "撤销标注":surface.editMarks(true);break;
                case "清空标注":surface.editMarks(false);break;
                case "标注颜色":
                    new AlertDialog.Builder(this).setItems(new String[]{"红","黄","青","白"},(dialog,n)->{
                        surface.inkColor=new int[]{0xffff746b,0xffffcc55,0xff61dcce,0xffffffff}[n];
                        surface.annotating=true;
                    }).show();
                    break;
                case "触控板灵敏度":
                    new AlertDialog.Builder(this).setItems(new String[]{"慢","标准","快"},(dialog,n)->
                        prefs.edit().putFloat("pad.speed",new float[]{.65f,1f,1.65f}[n]).apply()).show();
                    break;
                case "截图":transfers.screenshot();break;
                case "剪贴板":clipboard();break;
                case "消息":new AlertDialog.Builder(this).setTitle("会话消息")
                    .setMessage(history.isEmpty()?"暂无消息":String.join("\n",history))
                    .setPositiveButton("写消息",(dialog,n)->editor(true)).setNegativeButton("关闭",null).show();break;
                case "快捷键":shortcuts();break;
                case "冻结画面":case "恢复画面":
                    freeze=!freeze;
                    if(freeze){if(surface.videoShown)surface.bitmap=surface.video.getBitmap(surface.width,surface.height);stopVideo();}
                    else{frame();startVideo();}
                    toast(freeze?"画面和输入已暂停":"已恢复");break;
                default:exit();
            }
        }).show();
    }
    void connectionInfo(){
        AlertDialog dialog=new AlertDialog.Builder(this).setTitle("连接信息")
            .setMessage("").setPositiveButton("关闭",null).show();
        Runnable update=new Runnable(){
            AvcPlayer source;
            long lastTime,frames,bytes;
            @Override public void run(){
                if(!dialog.isShowing())return;
                if(!connected||library){dialog.dismiss();return;}
                String host=URI.create(origin).getHost();
                StringBuilder info=new StringBuilder(Pairing.name(prefs,host)).append(" · ").append(host);
                info.append(origin.startsWith("https:")?"\n局域网":"\nTailscale").append(" · ").append(delay).append(" ms");
                if(player!=null&&surface.videoShown){
                    long now=SystemClock.elapsedRealtime();
                    info.append("\n").append(player.width).append(" × ").append(player.height)
                        .append(" · ").append(player.capture).append("\n")
                        .append(player.encoder).append(" → ").append(player.codecName);
                    if(source==player&&now>lastTime){
                        double seconds=(now-lastTime)/1000.0;
                        info.append(String.format(Locale.ROOT,"\n%.1f fps · %.2f Mbps",
                            (player.rendered-frames)/seconds,(player.receivedBytes-bytes)*8e-6/seconds));
                    }
                    source=player;
                    frames=player.rendered;bytes=player.receivedBytes;lastTime=now;
                }else{
                    source=null;
                    info.append(freeze?"\n画面已冻结":hostPaused?"\n电脑已暂停":"\nJPEG");
                }
                dialog.setMessage(info.toString());
                ui.postDelayed(this,1000);
            }
        };
        dialog.setOnDismissListener(d->ui.removeCallbacks(update));
        update.run();
    }
    void shortcuts(){
        String[] keys={"复制","粘贴","全选","撤销","重做","剪切","保存","查找","切换程序","Tab","Esc","上一页","下一页","首页","末页","删除"};
        new AlertDialog.Builder(this).setTitle("桌面快捷键").setItems(keys,(d,i)->{
            if(i<9)input("shortcut","key",new String[]{"c","v","a","z","y","x","s","f","switch"}[i]);
            else input("key","key",new int[]{9,27,33,34,36,35,46}[i-9]);
        }).show();
    }
    void clipboard(){
        String[] choices=control?new String[]{"电脑复制到手机","手机发送到电脑"}:new String[]{"电脑复制到手机"};
        new AlertDialog.Builder(this).setTitle("文本剪贴板").setItems(choices,(d,i)->{
            if(i==0){send("clipGet");return;}
            ClipData data=getSystemService(ClipboardManager.class).getPrimaryClip();
            if(data==null||data.getItemCount()==0||data.getItemAt(0).getText()==null){toast("没有文本");return;}
            String value=data.getItemAt(0).getText().toString();
            if(value.length()>1024){toast("文本超过 1024 字符");return;}
            new AlertDialog.Builder(this).setTitle("发送这段文本到电脑？").setMessage(value)
                .setPositiveButton("发送",(dialog,n)->send("clipPut","text",value)).setNegativeButton("取消",null).show();
        }).show();
    }
    @Override protected void onActivityResult(int request,int result,Intent data){
        super.onActivityResult(request,result,data);
        transfers.result(request,result==RESULT_OK&&data!=null?data.getData():null);
    }
    void keyboard(){editor(false);}
    void editor(boolean note){
        String target=current;
        EditText t=new EditText(this);t.setHint(note?"消息":"输入文本");
        String key=note?"note":target;
        t.setText(drafts.getOrDefault(key,""));t.setSelection(t.length());
        t.setFilters(new InputFilter[]{new InputFilter.LengthFilter(note?256:512)});
        LinearLayout controls=row(true);controls.setPadding(dp(16),0,dp(16),0);add(controls,t,MATCH,WRAP,0);
        if(!note){
            LinearLayout keys=row(false);add(controls,keys,MATCH,dp(44),0);
            for(String name:new String[]{"退格","回车","左","右"})
                add(keys,tab(name,false,()->{
                    if(!target.equals(current))return;
                    if(name.equals("左")||name.equals("右"))input("key","key",name.equals("左")?37:39);
                    else input("text","text",name.equals("回车")?"\r":"\b");
                }),0,MATCH,1);
        }
        AlertDialog dialog=new AlertDialog.Builder(this).setView(controls).setPositiveButton("发送",(d,i)->{
            if(!target.equals(current)||!connected||(!note&&covered)){toast("未发送，内容已保留");return;}
            if(note){send("note","text",t.getText().toString());history.add("我："+t.getText());}
            else input("text","text",t.getText().toString());
            t.setText("");
        }).setNegativeButton("收起",null).create();
        dialog.setOnDismissListener(d->drafts.put(key,t.getText().toString()));
        dialog.getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE);
        t.requestFocus();dialog.show();
    }
    @Override public void onPictureInPictureModeChanged(boolean pip,Configuration config){
        super.onPictureInPictureModeChanged(pip,config);root.requestApplyInsets();if(connected&&!library)viewer();
    }
    @Override public void onConfigurationChanged(Configuration c){
        super.onConfigurationChanged(c);if(connected){if(library)renderGrid();else viewer();}
    }
    @Override public void onBackPressed(){
        if(rtc!=null){closeRtc();return;}
        if(connected&&!library)showLibrary();else moveTaskToBack(true);
    }
    @Override public boolean dispatchKeyEvent(KeyEvent event){
        if(connected&&event.getAction()==KeyEvent.ACTION_DOWN&&event.getRepeatCount()==0){
            if(event.isCtrlPressed()&&event.getKeyCode()==KeyEvent.KEYCODE_K){
                showLibrary();
                search.requestFocus();
                getSystemService(InputMethodManager.class).showSoftInput(search,InputMethodManager.SHOW_IMPLICIT);
                return true;
            }
            boolean forward=event.getKeyCode()==KeyEvent.KEYCODE_DPAD_RIGHT;
            if(!library&&event.isAltPressed()&&(forward||event.getKeyCode()==KeyEvent.KEYCODE_DPAD_LEFT)){
                ArrayList<String> ids=new ArrayList<>(windows.keySet());
                int index=ids.indexOf(current);
                if(index>=0&&ids.size()>1){
                    choose(ids.get(Math.floorMod(index+(forward?1:-1),ids.size())));
                    return true;
                }
            }
        }
        if(connected&&!library&&control&&event.getAction()==KeyEvent.ACTION_DOWN
                &&event.isFromSource(InputDevice.SOURCE_KEYBOARD)&&!event.isSystem()
                &&!event.isAltPressed()&&!event.isMetaPressed()&&windows.containsKey(current)){
            boolean desktop=windows.get(current).optBoolean("desktop");
            int code=event.getKeyCode();
            if(event.isCtrlPressed()){
                if(desktop&&event.getRepeatCount()==0){
                    char letter=Character.toLowerCase(event.getDisplayLabel());
                    if("acvxzsfy".indexOf(letter)>=0){
                        input("shortcut","key",String.valueOf(letter));return true;
                    }
                }
                return super.dispatchKeyEvent(event);
            }
            int key=0;
            switch(code){
                case KeyEvent.KEYCODE_DPAD_LEFT:key=37;break;
                case KeyEvent.KEYCODE_DPAD_UP:key=38;break;
                case KeyEvent.KEYCODE_DPAD_RIGHT:key=39;break;
                case KeyEvent.KEYCODE_DPAD_DOWN:key=40;break;
                case KeyEvent.KEYCODE_MOVE_HOME:key=36;break;
                case KeyEvent.KEYCODE_MOVE_END:key=35;break;
                case KeyEvent.KEYCODE_PAGE_UP:key=33;break;
                case KeyEvent.KEYCODE_PAGE_DOWN:key=34;break;
                case KeyEvent.KEYCODE_FORWARD_DEL:key=46;break;
                case KeyEvent.KEYCODE_DEL:key=8;break;
                case KeyEvent.KEYCODE_NUMPAD_ENTER:
                case KeyEvent.KEYCODE_ENTER:key=13;break;
                case KeyEvent.KEYCODE_ESCAPE:if(desktop)key=27;break;
                case KeyEvent.KEYCODE_TAB:if(desktop)key=9;break;
            }
            if(key!=0){
                if(!desktop&&(key==8||key==13))input("text","text",String.valueOf((char)key));
                else input("key","key",key);
                return true;
            }
            int point=event.getUnicodeChar();
            if(Character.isValidCodePoint(point)&&!Character.isISOControl(point)){
                input("text","text",new String(Character.toChars(point)));
                return true;
            }
        }
        return super.dispatchKeyEvent(event);
    }
    @Override public void onStart(){
        super.onStart();visible=true;
        displayPolicy();
        if(rtc!=null)rtc.onResume();
        if(connected){frame();preview();startVideo();}
        else if(reconnecting&&socket==null){ui.removeCallbacks(retry);retry.run();}
    }
    @Override public void onStop(){
        super.onStop();visible=isInPictureInPictureMode();
        displayPolicy();
        if(!visible&&rtc!=null)rtc.onPause();
        if(!visible){previousTexture=0;stopVideo();}
    }
    @Override public void onDestroy(){
        if(signalPrompt!=null)signalPrompt.dismiss();
        phoneAssist.stop();disconnect();ui.removeCallbacksAndMessages(null);client.dispatcher().cancelAll();super.onDestroy();
    }
}
