package io.github.feidbo.mspflightdeals;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import org.json.JSONObject;

/** The app screen is a local web page (assets/app.html) with a small bridge to native code. */
public class MainActivity extends Activity {
    private WebView web;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#0d1330"));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#0d1330"));
        root.addView(web);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets i = insets.getInsets(android.view.WindowInsets.Type.systemBars() | android.view.WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
            }
            return insets;
        });
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                openExternal(req.getUrl().toString());
                return true; // never navigate away from the app page
            }
        });
        web.addJavascriptInterface(new Bridge(), "App");
        web.loadUrl("file:///android_asset/app.html");

        RefreshJob.schedule(this);
        handleSetupLink(getIntent());
        if (Build.VERSION.SDK_INT >= 33 && Feed.prefs(this).getBoolean("notify", true)
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        handleSetupLink(intent);
    }

    /** mspdeals://feed?url=https://host/path/deals.json -> ask, then use that feed (never silently). */
    private void handleSetupLink(Intent intent) {
        Uri data = intent == null ? null : intent.getData();
        if (data == null || !"mspdeals".equals(data.getScheme())) return;
        String url;
        try {
            url = data.getQueryParameter("url");
        } catch (Exception e) {
            return;
        }
        if (url == null || !url.startsWith("https://")) return;
        Uri u = Uri.parse(url);
        if (u.getHost() == null) return;
        String feedUrl = url;
        new AlertDialog.Builder(this)
                .setTitle("Use this deals feed?")
                .setMessage("Load flight deals from:\n\n" + u.getHost() + u.getPath() + "\n\nOnly accept links from people you trust.")
                .setPositiveButton("Use it", (d, w) -> {
                    Feed.prefs(this).edit().putString("url", feedUrl).putString("user", "").putString("pass", "").remove("etag").apply();
                    refresh();
                })
                .setNegativeButton("Cancel", null)
                .show();
        intent.setData(null);
    }

    @Override
    protected void onResume() {
        super.onResume();
        long last = Feed.prefs(this).getLong("last_ok", 0);
        if (System.currentTimeMillis() - last > 20 * 60 * 1000L) refresh();
    }

    private void refresh() {
        new Thread(() -> {
            String err = Feed.fetch(this);
            if (err == null) Feed.afterFetch(this);
            else DealsWidget.updateAll(this);
            runOnUiThread(() -> web.evaluateJavascript("window.onRefreshed && window.onRefreshed(" + JSONObject.quote(err == null ? "" : err) + ")", null));
        }).start();
    }

    private void openExternal(String url) {
        if (url == null || !(url.startsWith("https://") || url.startsWith("http://"))) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        } catch (Exception ignored) {
        }
    }

    /** Methods the page can call as App.xxx(). */
    private class Bridge {
        @JavascriptInterface
        public String data() {
            String s = Feed.cached(MainActivity.this);
            return s == null ? "" : s;
        }

        @JavascriptInterface
        public String lastError() {
            String e = Feed.prefs(MainActivity.this).getString("last_error", null);
            return e == null ? "" : e;
        }

        @JavascriptInterface
        public String settings() {
            SharedPreferences p = Feed.prefs(MainActivity.this);
            try {
                return new JSONObject()
                        .put("url", p.getString("url", ""))
                        .put("user", p.getString("user", ""))
                        .put("hasPass", !p.getString("pass", "").isEmpty())
                        .put("notify", p.getBoolean("notify", true))
                        .put("version", BuildConfig.VERSION_NAME)
                        .toString();
            } catch (Exception e) {
                return "{}";
            }
        }

        @JavascriptInterface
        public void saveSettings(String json) {
            try {
                JSONObject o = new JSONObject(json);
                SharedPreferences.Editor e = Feed.prefs(MainActivity.this).edit()
                        .putString("url", o.optString("url", "").trim())
                        .putString("user", o.optString("user", "").trim())
                        .putBoolean("notify", o.optBoolean("notify", true))
                        .remove("etag");
                if (o.has("pass")) e.putString("pass", o.optString("pass", ""));
                e.apply();
                if (o.optBoolean("notify", true) && Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    runOnUiThread(() -> requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1));
                }
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public void refresh() {
            MainActivity.this.refresh();
        }

        @JavascriptInterface
        public void share(String text) {
            if (text == null || text.isEmpty()) return;
            Intent send = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text);
            runOnUiThread(() -> {
                try {
                    startActivity(Intent.createChooser(send, "Share deal"));
                } catch (Exception ignored) {
                }
            });
        }

        @JavascriptInterface
        public void open(String url) {
            runOnUiThread(() -> openExternal(url));
        }
    }
}
