package io.windowlink.mobile;

import android.graphics.*;
import android.view.*;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;

final class RemoteView extends View {
    final MainActivity app;
    final RectF rect=new RectF();
    final RectF videoRect=new RectF();
    final Matrix transform=new Matrix();
    int textureWidth,textureHeight;
    final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG|Paint.FILTER_BITMAP_FLAG);
    final ScaleGestureDetector zoom;
    final GestureDetector clicks;
    Bitmap bitmap;
    final TextureView video;
    boolean videoShown;
    private int cursorX=-1,cursorY=-1;
    private final Path arrow=new Path();
    private final Paint pointer=new Paint(Paint.ANTI_ALIAS_FLAG);
    int width,height,mode;
    float scale=1,dx,dy,lastX,lastY,padX,padY,scroll;
    boolean multi,drag;
    int fitMode;
    boolean viewLocked;
    boolean annotating;
    int inkColor=0xffff746b;
    private final Map<String,ArrayList<Stroke>> marks=new HashMap<>();
    private Stroke stroke;
    private static final class Stroke {
        final int color;
        final Path path=new Path();
        Stroke(int color){this.color=color;}
    }
    RemoteView(MainActivity activity) {
        super(activity);app=activity;
        arrow.moveTo(0,0);arrow.lineTo(0,17);arrow.lineTo(4.5f,13);
        arrow.lineTo(8,20);arrow.lineTo(11,18.5f);arrow.lineTo(7.5f,12);
        arrow.lineTo(14,12);arrow.close();
        pointer.setStrokeJoin(Paint.Join.ROUND);
        pointer.setStrokeWidth(2);
        video=new TextureView(app);
        video.setSurfaceTextureListener(new TextureView.SurfaceTextureListener(){
            public void onSurfaceTextureAvailable(SurfaceTexture texture,int w,int h){
                videoRect.setEmpty();app.startVideo();
            }
            public void onSurfaceTextureSizeChanged(SurfaceTexture texture,int w,int h){invalidate();}
            public boolean onSurfaceTextureDestroyed(SurfaceTexture texture){app.stopVideo();return true;}
            public void onSurfaceTextureUpdated(SurfaceTexture texture){
                if(app.player!=null&&app.player.rendered>0){
                    app.presented();
                    if(!videoShown)showVideo();
                }
            }
        });
        zoom=new ScaleGestureDetector(app,new ScaleGestureDetector.SimpleOnScaleGestureListener(){
            float focusX,focusY;
            @Override public boolean onScaleBegin(ScaleGestureDetector d){
                focusX=d.getFocusX();focusY=d.getFocusY();
                return !viewLocked;
            }
            @Override public boolean onScale(ScaleGestureDetector d){
                if(viewLocked)return false;
                float next=Math.max(1,Math.min(6,scale*d.getScaleFactor()));
                float factor=next/scale;
                dx=(dx+getWidth()/2f-focusX)*factor+d.getFocusX()-getWidth()/2f;
                dy=(dy+getHeight()/2f-focusY)*factor+d.getFocusY()-getHeight()/2f;
                focusX=d.getFocusX();focusY=d.getFocusY();
                scale=next;
                invalidate();
                return true;
            }
        });
        clicks=new GestureDetector(app,new GestureDetector.SimpleOnGestureListener(){
            @Override public boolean onDown(MotionEvent e){return true;}
            @Override public boolean onSingleTapUp(MotionEvent e){
                if(!multi && mode<2)point("tap",e,0);
                return true;
            }
            @Override public void onLongPress(MotionEvent e){
                if(!multi&&mode<2)point("right",e,0);
            }
        });
    }
    void reset(){fitMode=0;scale=1;dx=dy=0;padX=width/2f;padY=height/2f;invalidate();}
    void fit(int mode){reset();fitMode=mode;invalidate();}
    boolean hasFrame(){return bitmap!=null||videoShown;}
    void setCursor(int x,int y){
        if(x==cursorX&&y==cursorY)return;
        cursorX=x;cursorY=y;
        if(x>=0&&y>=0&&!drag&&!multi){
            padX=x;padY=y;
        }
        invalidate();
    }
    void showVideo(){videoShown=true;bitmap=null;invalidate();}
    void retainFrame(){
        if(!videoShown||!video.isAvailable()||width<=0||height<=0)return;
        double factor=Math.min(1,1280.0/Math.max(width,height));
        Bitmap frame=video.getBitmap(Math.max(1,(int)(width*factor)),Math.max(1,(int)(height*factor)));
        if(frame!=null)bitmap=frame;
    }
    Bitmap snapshot(){
        Bitmap image=videoShown?video.getBitmap(width,height):bitmap;
        ArrayList<Stroke> list=marks.get(app.current);
        if(image==null||list==null||list.isEmpty())return image;
        Bitmap copy=image.copy(Bitmap.Config.ARGB_8888,true);
        Canvas canvas=new Canvas(copy);
        canvas.scale(copy.getWidth()/(float)width,copy.getHeight()/(float)height);
        drawMarks(canvas,list);
        return copy;
    }
    void clearMarks(){marks.clear();stroke=null;annotating=false;}
    void editMarks(boolean undo){
        ArrayList<Stroke> list=marks.get(app.current);
        if(list!=null&&!list.isEmpty()){
            if(undo)list.remove(list.size()-1);else list.clear();
            invalidate();
        }
    }
    private void drawMarks(Canvas canvas,ArrayList<Stroke> list){
        Paint pen=new Paint(Paint.ANTI_ALIAS_FLAG);
        pen.setStyle(Paint.Style.STROKE);
        pen.setStrokeCap(Paint.Cap.ROUND);
        pen.setStrokeJoin(Paint.Join.ROUND);
        pen.setStrokeWidth(Math.max(2f,width/220f));
        for(Stroke line:list){pen.setColor(line.color);canvas.drawPath(line.path,pen);}
    }
    @Override protected void onDraw(Canvas canvas){
        if(width==0 || height==0)return;
        float ratio=(fitMode==1?(float)getWidth()/width:fitMode==2?1f:
            Math.min((float)getWidth()/width,(float)getHeight()/height))*scale;
        float w=width*ratio,h=height*ratio;
        float a=Math.max(0,(w-getWidth())/2), b=Math.max(0,(h-getHeight())/2);
        dx=Math.max(-a,Math.min(a,dx));dy=Math.max(-b,Math.min(b,dy));
        float left=(getWidth()-w)/2+dx,top=(getHeight()-h)/2+dy;
        rect.set(left,top,left+w,top+h);
        if(videoShown){
            if(!rect.equals(videoRect)||textureWidth!=getWidth()||textureHeight!=getHeight()){
                videoRect.set(rect);
                textureWidth=getWidth();textureHeight=getHeight();
                transform.setRectToRect(new RectF(0,0,textureWidth,textureHeight),rect,Matrix.ScaleToFit.FILL);
                video.setTransform(transform);
            }
        }else{
            canvas.drawColor(0xff090c0c);
            if(bitmap!=null)canvas.drawBitmap(bitmap,null,rect,paint);
        }
        if(hasFrame()&&cursorX>=0&&cursorX<width&&cursorY>=0&&cursorY<height){
            canvas.save();
            canvas.clipRect(rect);
            canvas.translate(left+cursorX*ratio,top+cursorY*ratio);
            float density=getResources().getDisplayMetrics().density;
            canvas.scale(density,density);
            pointer.setStyle(Paint.Style.STROKE);pointer.setColor(Color.WHITE);
            canvas.drawPath(arrow,pointer);
            pointer.setStyle(Paint.Style.FILL);pointer.setColor(Color.BLACK);
            canvas.drawPath(arrow,pointer);
            canvas.restore();
        }else if(mode==1&&hasFrame()){
            paint.setColor(0xcc32d6bb);
            canvas.drawCircle(left+padX*ratio,top+padY*ratio,app.dp(7),paint);
        }
        ArrayList<Stroke> list=marks.get(app.current);
        if(list!=null&&!list.isEmpty()){
            canvas.save();
            canvas.clipRect(rect);
            canvas.translate(rect.left,rect.top);
            canvas.scale(ratio,ratio);
            drawMarks(canvas,list);
            canvas.restore();
        }
    }
    void point(String op,MotionEvent e,int delta){
        if(rect.isEmpty())return;
        if(mode!=1&&!rect.contains(e.getX(),e.getY())&&!drag)return;
        int x=(int)(mode==1?padX:(e.getX()-rect.left)*width/rect.width());
        int y=(int)(mode==1?padY:(e.getY()-rect.top)*height/rect.height());
        app.input(op,"x",Math.max(0,Math.min(width-1,x)),"y",Math.max(0,Math.min(height-1,y)),"dy",delta);
    }
    @Override public boolean onGenericMotionEvent(MotionEvent event){
        if(event.getActionMasked()==MotionEvent.ACTION_SCROLL&&hasFrame()){
            float delta=event.getAxisValue(MotionEvent.AXIS_VSCROLL);
            if(delta!=0){point("scroll",event,delta>0?1:-1);return true;}
        }
        return super.onGenericMotionEvent(event);
    }
    @Override public boolean onTouchEvent(MotionEvent e){
        if(!hasFrame() ||app.isInPictureInPictureMode())return true;
        if(annotating){
            int action=e.getActionMasked();
            if(action==MotionEvent.ACTION_DOWN&&rect.contains(e.getX(),e.getY())){
                ArrayList<Stroke> list=marks.computeIfAbsent(app.current,k->new ArrayList<>());
                if(list.size()>=128)list.remove(0);
                stroke=new Stroke(inkColor);
                stroke.path.moveTo((e.getX()-rect.left)*width/rect.width(),(e.getY()-rect.top)*height/rect.height());
                list.add(stroke);
            }else if(action==MotionEvent.ACTION_MOVE&&stroke!=null){
                stroke.path.lineTo((e.getX()-rect.left)*width/rect.width(),(e.getY()-rect.top)*height/rect.height());
                invalidate();
            }else if(action==MotionEvent.ACTION_UP||action==MotionEvent.ACTION_CANCEL)stroke=null;
            return true;
        }
        int action=e.getActionMasked();
        if(action==MotionEvent.ACTION_DOWN){
            multi=false;lastX=e.getX();lastY=e.getY();scroll=0;
            if(mode==2&&rect.contains(lastX,lastY)){drag=true;point("down",e,0);}
        }
        if(action==MotionEvent.ACTION_POINTER_DOWN)multi=true;
        zoom.onTouchEvent(e);clicks.onTouchEvent(e);
        if(action==MotionEvent.ACTION_UP||action==MotionEvent.ACTION_CANCEL||multi){
            if(drag){point("up",e,0);drag=false;}
        }
        if(action==MotionEvent.ACTION_MOVE&&!multi){
            float x=e.getX()-lastX,y=e.getY()-lastY;lastX=e.getX();lastY=e.getY();
            if(mode==1){
                float speed=app.prefs.getFloat("pad.speed",1f);
                padX=Math.max(0,Math.min(width-1,padX+x*speed));padY=Math.max(0,Math.min(height-1,padY+y*speed));
                point("move",e,0);invalidate();
            }else if(drag)point("move",e,0);
            else if(mode==3||scale>1||fitMode!=0){
                if(!viewLocked){dx+=x;dy+=y;invalidate();}
            }
            else if(Math.abs(scroll+=y)>app.dp(26)){point("scroll",e,(int)scroll);scroll=0;}
        }
        return true;
    }
}
