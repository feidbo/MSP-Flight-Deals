package io.github.feidbo.mspflightdeals;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.HashSet;
import java.util.Set;

/** Downloads, caches and reads deals.json; posts notifications for new alerts. */
final class Feed {
    static final String CHANNEL = "deals";

    private Feed() {}

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("settings", Context.MODE_PRIVATE);
    }

    static File cacheFile(Context c) {
        return new File(c.getFilesDir(), "deals.json");
    }

    static String cached(Context c) {
        try {
            return new String(Files.readAllBytes(cacheFile(c).toPath()), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return null;
        }
    }

    static JSONObject parse(String s) {
        try {
            return s == null ? null : new JSONObject(s);
        } catch (Exception e) {
            return null;
        }
    }

    /** Fetch the feed. Returns null on success, otherwise a short error message (also saved for the widget). */
    static synchronized String fetch(Context c) {
        SharedPreferences p = prefs(c);
        String err = doFetch(c, p);
        p.edit().putString("last_error", err).putLong(err == null ? "last_ok" : "last_fail", System.currentTimeMillis()).apply();
        return err;
    }

    private static String doFetch(Context c, SharedPreferences p) {
        String url = p.getString("url", "").trim();
        if (url.isEmpty()) return "Add the deals address in Settings";
        if (!url.startsWith("https://")) return "The address must start with https://";
        HttpURLConnection con = null;
        try {
            con = (HttpURLConnection) new URL(url).openConnection();
            con.setConnectTimeout(20000);
            con.setReadTimeout(30000);
            con.setRequestProperty("Accept", "application/json");
            String etag = p.getString("etag", null);
            if (etag != null && cacheFile(c).exists()) con.setRequestProperty("If-None-Match", etag);  // feed changes ~once a day
            String user = p.getString("user", "");
            if (!user.isEmpty()) {
                String up = user + ":" + p.getString("pass", "");
                con.setRequestProperty("Authorization", "Basic " + Base64.encodeToString(up.getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP));
            }
            int code = con.getResponseCode();
            if (code == 304) return null;  // unchanged since last download
            if (code == 401) return "Wrong username or password";
            if (code != 200) return "Server answered HTTP " + code;
            byte[] body;
            try (InputStream in = con.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                byte[] buf = new byte[16384];
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                    if (out.size() > 4_000_000) return "Feed is too large";
                }
                body = out.toByteArray();
            }
            JSONObject feed = new JSONObject(new String(body, StandardCharsets.UTF_8));
            if (!feed.has("focus") || !feed.has("anywhere")) return "That address isn't a deals feed";
            File tmp = new File(c.getFilesDir(), "deals.json.tmp");
            try (FileOutputStream fo = new FileOutputStream(tmp)) {
                fo.write(body);
            }
            if (!tmp.renameTo(cacheFile(c))) return "Couldn't save the feed";
            p.edit().putString("etag", con.getHeaderField("ETag")).apply();
            return null;
        } catch (UnknownHostException e) {
            return "Can't reach the server. Check your internet connection";
        } catch (java.net.SocketTimeoutException e) {
            return "The server didn't answer. Try again later";
        } catch (Exception e) {
            return "Couldn't load deals: " + e.getClass().getSimpleName();
        } finally {
            if (con != null) con.disconnect();
        }
    }

    /** After a successful fetch: notify new alerts, refresh widgets. */
    static void afterFetch(Context c) {
        JSONObject feed = parse(cached(c));
        if (feed != null) notifyNew(c, feed);
        DealsWidget.updateAll(c);
    }

    static void ensureChannel(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        NotificationChannel ch = new NotificationChannel(CHANNEL, c.getString(R.string.channel_name), NotificationManager.IMPORTANCE_HIGH);
        ch.setDescription(c.getString(R.string.channel_desc));
        nm.createNotificationChannel(ch);
    }

    private static void notifyNew(Context c, JSONObject feed) {
        SharedPreferences p = prefs(c);
        JSONArray alerts = feed.optJSONArray("alerts");
        if (alerts == null) return;
        Set<String> seen = p.getStringSet("seen", new HashSet<>());
        boolean first = !p.getBoolean("seen_init", false);
        Set<String> now = new HashSet<>();
        boolean allowed = p.getBoolean("notify", true)
                && (Build.VERSION.SDK_INT < 33 || c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED);
        if (allowed) ensureChannel(c);
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        for (int i = 0; i < alerts.length(); i++) {
            JSONObject a = alerts.optJSONObject(i);
            if (a == null) continue;
            String id = a.optString("id");
            now.add(id);
            if (first || seen.contains(id) || !allowed || a.optBoolean("expired")) continue;
            String link = a.optString("link", "");
            Intent open = link.startsWith("https://") ? new Intent(Intent.ACTION_VIEW, Uri.parse(link)) : new Intent(c, MainActivity.class);
            PendingIntent pi = PendingIntent.getActivity(c, id.hashCode(), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            Notification n = new Notification.Builder(c, CHANNEL)
                    .setSmallIcon(R.drawable.ic_plane)
                    .setContentTitle("✈ " + a.optString("title"))
                    .setContentText(firstLine(a.optString("text")))
                    .setStyle(new Notification.BigTextStyle().bigText(a.optString("text")))
                    .setContentIntent(pi)
                    .setAutoCancel(true)
                    .build();
            nm.notify(id.hashCode(), n);
        }
        p.edit().putStringSet("seen", now).putBoolean("seen_init", true).apply();
    }

    private static String firstLine(String s) {
        int i = s.indexOf('\n');
        return i < 0 ? s : s.substring(0, i);
    }
}
