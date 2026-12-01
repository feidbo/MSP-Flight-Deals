package io.github.feidbo.mspflightdeals;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;

/** Hourly background refresh (and one-off "refresh now" for the widget button). */
public class RefreshJob extends JobService {
    static final int PERIODIC = 1, NOW = 2;

    /** Scheduling problems must never crash the app or the widget; they only stop background refresh. */
    static void schedule(Context c) {
        try {
            JobScheduler js = c.getSystemService(JobScheduler.class);
            if (js.getPendingJob(PERIODIC) != null) return;
            js.schedule(new JobInfo.Builder(PERIODIC, new ComponentName(c, RefreshJob.class))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPeriodic(60 * 60 * 1000L, 15 * 60 * 1000L)
                    .setPersisted(true)
                    .build());
        } catch (RuntimeException e) {
            android.util.Log.w("MSPFlightDeals", "could not schedule hourly refresh", e);
        }
    }

    static void runNow(Context c) {
        try {
            c.getSystemService(JobScheduler.class).schedule(new JobInfo.Builder(NOW, new ComponentName(c, RefreshJob.class))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .build());
        } catch (RuntimeException e) {
            android.util.Log.w("MSPFlightDeals", "could not schedule refresh", e);
        }
    }

    @Override
    public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            if (Feed.fetch(this) == null) Feed.afterFetch(this);
            else DealsWidget.updateAll(this);
            jobFinished(params, false);
        }).start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return true;
    }
}
