package io.windowlink.mobile;
import android.app.*;
import android.content.*;
import android.os.IBinder;

public final class SessionService extends Service {
    @Override public IBinder onBind(Intent i) { return null; }
    @Override public int onStartCommand(Intent i, int flags, int startId) {
        getSystemService(NotificationManager.class).createNotificationChannel(
            new NotificationChannel("connection","电脑连接",NotificationManager.IMPORTANCE_LOW));
        PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,MainActivity.class),
            PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        startForeground(1,new Notification.Builder(this,"connection").setSmallIcon(R.drawable.screen)
            .setContentTitle("WindowLink").setContentText("已连接电脑").setOngoing(true)
            .setContentIntent(open).build());
        return START_NOT_STICKY;
    }
    @Override public void onTaskRemoved(Intent i) { stopSelf(); }
}
