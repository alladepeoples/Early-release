package com.alladepeoples.mediaforge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/** Keeps the web server and jobs alive behind a persistent notification. */
public class MediaService extends Service {
    static final int PORT = 5055;
    private static final String EXIT = "exit";
    private static MediaService instance;
    private PowerManager.WakeLock lock;
    private boolean started;

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        lock = getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mediaforge:job");
        lock.setReferenceCounted(false);
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel("jobs", "Jobs", NotificationManager.IMPORTANCE_LOW));
        startForeground(1, notification("Ready"));
    }

    private Notification notification(String text) {
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent exit = PendingIntent.getService(this, 1,
                new Intent(this, MediaService.class).setAction(EXIT), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, "jobs")
                .setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle("MediaForge")
                .setContentText(text)
                .setContentIntent(open)
                .addAction(new Notification.Action.Builder(null, "Exit", exit).build())
                .setOngoing(true)
                .build();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && EXIT.equals(intent.getAction())) {
            markBusy(false);
            stopForeground(true);
            stopSelf();
            android.os.Process.killProcess(android.os.Process.myPid());
            return START_NOT_STICKY;
        }
        if (!started) {
            started = true;
            new Thread(() -> {
                try {
                    if (!Python.isStarted()) Python.start(new AndroidPlatform(getApplicationContext()));
                    Python.getInstance().getModule("bridge").callAttr("serve",
                            getApplicationInfo().nativeLibraryDir,
                            getFilesDir().getAbsolutePath(), PORT);
                } catch (Throwable e) {
                    Log.e("MediaForge", "server failed", e);
                    getSystemService(NotificationManager.class)
                            .notify(1, notification("Server failed: " + e.getMessage()));
                }
            }).start();
        }
        return START_NOT_STICKY;
    }

    private void markBusy(boolean busy) {
        getSharedPreferences("mf", MODE_PRIVATE).edit().putBoolean("busy", busy).commit();
    }

    /** Called from Python when a job starts and ends. */
    public static void setBusy(boolean busy) {
        MediaService s = instance;
        if (s == null) return;
        s.markBusy(busy);
        if (busy) s.lock.acquire();
        else s.lock.release();
        s.getSystemService(NotificationManager.class)
                .notify(1, s.notification(busy ? "Job running" : "Ready"));
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
