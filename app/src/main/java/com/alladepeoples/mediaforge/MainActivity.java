package com.alladepeoples.mediaforge;

import android.Manifest;
import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.app.ApplicationExitInfo;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.List;

public class MainActivity extends Activity {
    private WebView web;
    private View splash;
    private boolean loadFailed;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        copyIcons();
        reportLastKill();
        startForegroundService(new Intent(this, MediaService.class));

        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.setWebChromeClient(new WebChromeClient()); // enables alert/confirm/prompt
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                loadFailed = false;
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                // also fires after a failed load, so check first
                if (!loadFailed) splash.setVisibility(View.GONE);
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                // the server needs a few seconds on first launch
                if (r.isForMainFrame()) {
                    loadFailed = true;
                    v.postDelayed(MainActivity.this::load, 700);
                }
            }
        });
        // logo on top of the page until the server answers
        FrameLayout root = new FrameLayout(this);
        root.addView(web);
        splash = makeSplash();
        root.addView(splash);
        setContentView(root);
        load();
        askForStorage();
    }

    private View makeSplash() {
        FrameLayout cover = new FrameLayout(this);
        cover.setBackgroundColor(getColor(R.color.splash_bg));
        cover.setClickable(true); // keep taps off the page underneath
        ImageView logo = new ImageView(this);
        logo.setImageResource(R.mipmap.ic_launcher);
        int size = (int) (160 * getResources().getDisplayMetrics().density);
        cover.addView(logo, new FrameLayout.LayoutParams(size, size, Gravity.CENTER));
        return cover;
    }

    private void load() {
        web.loadUrl("http://127.0.0.1:" + MediaService.PORT + "/");
    }

    private void askForStorage() {
        if (Build.VERSION.SDK_INT >= 30) {
            if (!Environment.isExternalStorageManager()) {
                new AlertDialog.Builder(this)
                        .setMessage("MediaForge needs access to your files to read and split books.")
                        .setPositiveButton("Allow", (d, w) -> startActivity(new Intent(
                                Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                Uri.parse("package:" + getPackageName()))))
                        .show();
            }
        } else if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE}, 1);
        }
    }

    /** If the app died during a job, show Android's own record of why. */
    private void reportLastKill() {
        SharedPreferences p = getSharedPreferences("mf", MODE_PRIVATE);
        boolean busy = p.getBoolean("busy", false);
        ActivityManager am = getSystemService(ActivityManager.class);
        boolean alive = false;
        for (ActivityManager.RunningServiceInfo s : am.getRunningServices(50)) {
            if (s.service.getClassName().equals(MediaService.class.getName())) alive = true;
        }
        if (!busy || alive || Build.VERSION.SDK_INT < 30) return;
        p.edit().putBoolean("busy", false).apply();
        List<ApplicationExitInfo> exits = am.getHistoricalProcessExitReasons(null, 0, 1);
        if (exits.isEmpty()) return;
        ApplicationExitInfo e = exits.get(0);
        new AlertDialog.Builder(this)
                .setTitle("The last job was cut off")
                .setMessage("Reason code: " + e.getReason() + " (3 = low memory)\nSignal/status: "
                        + e.getStatus() + "\n" + e.getDescription()
                        + "\n\nRun the job again to resume.")
                .setPositiveButton("OK", null)
                .show();
    }

    private void copyIcons() {
        File dir = new File(getFilesDir(), "mf_assets");
        dir.mkdirs();
        for (String name : new String[]{"icon-192.png", "icon-512.png"}) {
            try (InputStream in = getAssets().open(name);
                 OutputStream out = new FileOutputStream(new File(dir, name))) {
                byte[] buf = new byte[8192];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            } catch (Exception ignored) {
                // icons are cosmetic
            }
        }
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);
    }
}
