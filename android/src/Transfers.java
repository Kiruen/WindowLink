package io.windowlink.mobile;

import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.database.Cursor;
import android.text.Editable;
import android.text.TextWatcher;
import android.widget.*;
import java.io.*;
import java.util.*;
import okhttp3.*;
import org.json.*;

final class Transfers {
    private final MainActivity a;
    private final int OPEN=21, SAVE=22, SHOT=23;
    private String pendingName;
    private WebSocket session;
    private Bitmap image;
    private static final long LIMIT=32*1024*1024;

    Transfers(MainActivity activity){a=activity;}
    private Request.Builder request(String name){
        HttpUrl.Builder url=HttpUrl.get(a.origin+"/files").newBuilder();
        if(name!=null)url.addQueryParameter("name",name);
        return new Request.Builder().url(url.build()).header("Authorization","Bearer "+a.token);
    }
    interface Job {void run() throws Exception;}
    private void task(Job job){
        new Thread(()->{
            try{job.run();}
            catch(Exception e){a.ui.post(()->a.toast("文件操作失败："+e.getMessage()));}
        },"WindowLink files").start();
    }
    private void valid(Response response)throws IOException{
        if(!response.isSuccessful())throw new IOException(response.code()==409?"同名文件已存在":"请求被拒绝 "+response.code());
    }
    void list(){
        session=a.socket;
        Request req=request(null).build();
        task(()->{
            try(Response r=a.client.newCall(req).execute()){
                valid(r);
                JSONArray items=new JSONArray(r.body().string());
                ArrayList<String> labels=new ArrayList<>(),names=new ArrayList<>();
                for(int i=0;i<items.length();i++){
                    JSONObject f=items.getJSONObject(i);
                    names.add(f.getString("name"));
                    labels.add(f.getString("name")+"  ·  "+(f.getLong("size")+1023)/1024+" KB");
                }
                a.ui.post(()->{
                    if(a.socket!=session||a.isFinishing())return;
                    LinearLayout panel=a.row(true);
                    EditText search=new EditText(a);
                    search.setSingleLine();search.setHint("搜索文件");
                    a.add(panel,search,-1,a.dp(48),0);
                    ListView results=new ListView(a);
                    a.add(panel,results,-1,a.dp(260),0);
                    ArrayAdapter<String> adapter=new ArrayAdapter<>(a,android.R.layout.simple_list_item_1,labels);
                    results.setAdapter(adapter);
                    search.addTextChangedListener(new TextWatcher(){
                        public void onTextChanged(CharSequence s,int start,int before,int count){adapter.getFilter().filter(s);}
                        public void beforeTextChanged(CharSequence s,int start,int count,int after){}
                        public void afterTextChanged(Editable e){}
                    });
                    AlertDialog.Builder d=new AlertDialog.Builder(a).setTitle("共享目录 · "+labels.size())
                        .setView(panel).setNegativeButton("关闭",null);
                    if(a.control)d.setPositiveButton("上传文件",(dialog,i)->a.startActivityForResult(
                        new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                            .setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES,new String[]{"image/jpeg","image/png","image/webp","text/plain","text/csv","application/pdf"}),OPEN));
                    AlertDialog listing=d.create();
                    results.setOnItemClickListener((p,v,i,id)->{
                        int index=labels.indexOf(adapter.getItem(i));
                        if(index<0)return;
                        pendingName=names.get(index);
                        listing.dismiss();
                        save(SAVE,pendingName,"application/octet-stream");
                    });
                    listing.show();
                });
            }
        });
    }
    void save(int code,String name,String mime){
        a.startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(mime).putExtra(Intent.EXTRA_TITLE,name),code);
    }
    void screenshot(){
        image=a.surface.snapshot();
        if(image==null)return;
        save(SHOT,"WindowLink-"+System.currentTimeMillis()+".png","image/png");
    }
    void result(int code,Uri uri){
        if(code!=SHOT&&session!=a.socket){a.toast("连接已改变");return;}
        if(uri==null){image=null;return;}
        if(code==SAVE){
            Request req=request(pendingName).build();
            task(()->{
                try(Response r=a.client.newCall(req).execute()){
                    valid(r);
                    try(OutputStream out=a.getContentResolver().openOutputStream(uri)){
                        if(out==null)throw new IOException("不能写入");
                        copy(r.body().byteStream(),out);
                    }
                }
                a.ui.post(()->a.toast("已保存"));
            });
        }else if(code==SHOT){
            Bitmap snap=image;image=null;
            task(()->{
                try(OutputStream out=a.getContentResolver().openOutputStream(uri)){
                    if(snap==null||out==null||!snap.compress(Bitmap.CompressFormat.PNG,100,out))throw new IOException("无法保存");
                }
                a.ui.post(()->a.toast("截图已保存"));
            });
        }else if(code==OPEN){
            final Request.Builder req=request(null);
            task(()->{
                String name;
                try(Cursor cur=a.getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)){
                    if(cur==null||!cur.moveToFirst())throw new IOException("文件不可读");
                    name=cur.getString(0);
                }
                File tmp=File.createTempFile("send",".tmp",a.getCacheDir());
                try{
                    try(InputStream in=a.getContentResolver().openInputStream(uri);OutputStream out=new FileOutputStream(tmp)){copy(in,out);}
                    if(a.socket!=session)throw new IOException("连接已改变");
                    HttpUrl url=req.build().url().newBuilder().addQueryParameter("name",name).build();
                    try(Response r=a.client.newCall(req.url(url).put(RequestBody.create(tmp,MediaType.get("application/octet-stream"))).build()).execute()){
                        valid(r);
                    }
                    a.ui.post(()->a.toast("上传完成"));
                }finally{tmp.delete();}
            });
        }
    }
    private void copy(InputStream in,OutputStream out)throws IOException{
        byte[] buffer=new byte[65536];int n;long size=0;
        while((n=in.read(buffer))!=-1){
            size+=n;if(size>=LIMIT)throw new IOException("文件需小于 32 MiB");
            out.write(buffer,0,n);
        }
    }
}
