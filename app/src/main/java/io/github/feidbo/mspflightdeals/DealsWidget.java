package io.github.feidbo.mspflightdeals;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

import org.json.JSONArray;
import org.json.JSONObject;

import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;

/** Home-screen widget: best Paris price, best New York price, #1 deal anywhere. */
public class DealsWidget extends AppWidgetProvider {
    static final String ACTION_REFRESH = "io.github.feidbo.mspflightdeals.REFRESH";

    @Override
    public void onUpdate(Context c, AppWidgetManager mgr, int[] ids) {
        render(c, mgr, ids);
        RefreshJob.schedule(c);
        RefreshJob.runNow(c);
    }

    @Override
    public void onReceive(Context c, Intent intent) {
        super.onReceive(c, intent);
        if (ACTION_REFRESH.equals(intent.getAction())) RefreshJob.runNow(c);
    }

    static void updateAll(Context c) {
        AppWidgetManager mgr = AppWidgetManager.getInstance(c);
        render(c, mgr, mgr.getAppWidgetIds(new ComponentName(c, DealsWidget.class)));
    }

    private static final int[][] ROWS = {
            {R.id.row1, R.id.icon1, R.id.title1, R.id.sub1, R.id.price1},
            {R.id.row2, R.id.icon2, R.id.title2, R.id.sub2, R.id.price2},
            {R.id.row3, R.id.icon3, R.id.title3, R.id.sub3, R.id.price3},
    };

    static void render(Context c, AppWidgetManager mgr, int[] ids) {
        if (ids == null || ids.length == 0) return;
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.widget);
        JSONObject feed = Feed.parse(Feed.cached(c));
        String err = Feed.prefs(c).getString("last_error", null);

        if (feed == null) {
            v.setTextViewText(R.id.updated, err != null ? err : "Tap to set up");
            for (int[] r : ROWS) v.setViewVisibility(r[0], android.view.View.GONE);
        } else {
            double thr = feed.optDouble("threshold", 0.33);
            JSONObject[] picks = {bestFocus(feed, "Paris"), bestFocus(feed, "New York"), bestPlace(feed)};
            String[] icons = {"🇫🇷", "🗽", "🔥"};
            for (int i = 0; i < ROWS.length; i++) {
                int[] r = ROWS[i];
                JSONObject d = picks[i];
                if (d == null) {
                    v.setViewVisibility(r[0], android.view.View.GONE);
                    continue;
                }
                v.setViewVisibility(r[0], android.view.View.VISIBLE);
                String title = d.optString("city");
                if (i == 2) title = Emoji.forPlace(d.optString("code"), d.optString("country")) + " " + title;
                v.setTextViewText(r[1], i == 2 ? "🏆" : icons[i]);
                v.setTextViewText(r[2], title);
                v.setTextViewText(r[3], subtitle(d));
                v.setTextViewText(r[4], "$" + Math.round(d.optDouble("price")));
                double drop = d.optDouble("drop", Double.NaN);
                int bg = Double.isNaN(drop) ? R.drawable.row_normal
                        : drop >= thr ? R.drawable.row_deal : drop >= 0.15 ? R.drawable.row_good : R.drawable.row_normal;
                v.setInt(r[0], "setBackgroundResource", bg);
            }
            String upd = "Updated " + shortTime(feed.optString("updated"));
            if (stale(feed)) upd = "⏰ Old prices · " + upd;
            v.setTextViewText(R.id.updated, err != null ? "⚠ " + upd : upd);
        }

        Intent open = new Intent(c, MainActivity.class).setFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        v.setOnClickPendingIntent(R.id.root, PendingIntent.getActivity(c, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        Intent refresh = new Intent(c, DealsWidget.class).setAction(ACTION_REFRESH);
        v.setOnClickPendingIntent(R.id.refresh, PendingIntent.getBroadcast(c, 1, refresh, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        mgr.updateAppWidget(ids, v);
    }

    /** The city's headline entry, same rule as the app's city card: round trips first, then the best deal score
     *  (feed v2), else the biggest discount (feed v1). */
    static JSONObject bestFocus(JSONObject feed, String city) {
        JSONArray a = feed.optJSONArray("focus");
        JSONObject best = null;
        if (a == null) return null;
        for (int i = 0; i < a.length(); i++) {
            JSONObject o = a.optJSONObject(i);
            if (o == null || !o.optString("city").startsWith(city)) continue;
            if (best == null || rank(o) > rank(best)) best = o;
        }
        return best;
    }

    static double rank(JSONObject o) {
        String k = o.optString("kind");
        boolean rt = k.startsWith("rt") || k.endsWith("_rt");
        double merit = o.has("score") && !o.isNull("score") ? o.optDouble("score") : o.optDouble("drop", -9) * 100;
        return (rt ? 1000 : 0) + merit;
    }

    /** Best-scoring destination across anywhere + international (feed v2), else the first anywhere entry. */
    static JSONObject bestPlace(JSONObject feed) {
        JSONObject best = null;
        for (String key : new String[]{"anywhere", "international"}) {
            JSONArray a = feed.optJSONArray(key);
            for (int i = 0; a != null && i < a.length(); i++) {
                JSONObject o = a.optJSONObject(i);
                if (o != null && (best == null || o.optDouble("score", -1) > best.optDouble("score", -1))) best = o;
            }
        }
        return best;
    }

    static JSONObject first(JSONArray a) {
        return a != null && a.length() > 0 ? a.optJSONObject(0) : null;
    }

    static String subtitle(JSONObject d) {
        String kind = d.optString("kind");
        String trip = kind.startsWith("rt") || kind.endsWith("_rt") ? "Round trip" : ("to_home".equals(d.optString("direction")) ? "One way home" : "One way");
        String dates = dates(d.optString("out"), d.optString("ret", null));
        double drop = d.optDouble("drop", Double.NaN);
        String pct = Double.isNaN(drop) ? "" : drop >= 0 ? " · " + Math.round(drop * 100) + "% below usual" : " · " + Math.round(-drop * 100) + "% above usual";
        if (d.optBoolean("mistake")) pct = " · ⚡ possible mistake fare";
        return trip + " · " + dates + pct;
    }

    static String dates(String out, String ret) {
        try {
            DateTimeFormatter md = DateTimeFormatter.ofPattern("MMM d", Locale.US);
            LocalDate a = LocalDate.parse(out);
            if (ret == null || ret.isEmpty() || "null".equals(ret)) return a.format(md);
            LocalDate b = LocalDate.parse(ret);
            return a.format(md) + "–" + (a.getMonth() == b.getMonth() ? String.valueOf(b.getDayOfMonth()) : b.format(md));
        } catch (Exception e) {
            return out;
        }
    }

    static boolean stale(JSONObject feed) {
        try {
            long t = OffsetDateTime.parse(feed.optString("updated")).toInstant().toEpochMilli();
            return System.currentTimeMillis() - t > feed.optLong("stale_after_hours", 36) * 3600_000L;
        } catch (Exception e) {
            return false;
        }
    }

    static String shortTime(String iso) {
        try {
            return OffsetDateTime.parse(iso).format(DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.US));
        } catch (Exception e) {
            return iso;
        }
    }
}
