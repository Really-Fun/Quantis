package org.quantis.mobile;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.res.Resources;
import android.graphics.Bitmap;
import android.widget.RemoteViews;

/**
 * Минималистичный виджет плеера на рабочий стол Android (4x1 / 4x2).
 * Обновляется напрямую из MediaBridge.publish() и MediaBridge.release().
 * Кнопки шлют те же команды MediaBridge.ACTION, что и шторка уведомлений.
 */
public final class QuantisWidgetProvider extends AppWidgetProvider {

    @Override
    public void onUpdate(Context context, AppWidgetManager manager, int[] appWidgetIds) {
        updateIds(
                context,
                manager,
                appWidgetIds,
                MediaBridge.currentTitle(),
                MediaBridge.currentArtist(),
                MediaBridge.isPlayingState(),
                MediaBridge.currentCover());
    }

    static void updateAll(Context ctx, String title, String artist, boolean playing, Bitmap cover) {
        if (ctx == null) {
            return;
        }
        try {
            AppWidgetManager manager = AppWidgetManager.getInstance(ctx);
            if (manager == null) {
                return;
            }
            int[] ids = manager.getAppWidgetIds(new ComponentName(ctx, QuantisWidgetProvider.class));
            if (ids == null || ids.length == 0) {
                return;
            }
            updateIds(ctx, manager, ids, title, artist, playing, cover);
        } catch (RuntimeException ignored) {
        }
    }

    private static int resId(Context ctx, String type, String name) {
        Resources res = ctx.getResources();
        return res.getIdentifier(name, type, ctx.getPackageName());
    }

    private static void updateIds(
            Context ctx,
            AppWidgetManager manager,
            int[] ids,
            String title,
            String artist,
            boolean playing,
            Bitmap cover) {
        int layoutId = resId(ctx, "layout", "quantis_widget");
        if (layoutId == 0) {
            return;
        }
        int idRoot = resId(ctx, "id", "widget_root");
        int idCover = resId(ctx, "id", "widget_cover");
        int idTitle = resId(ctx, "id", "widget_title");
        int idArtist = resId(ctx, "id", "widget_artist");
        int idPrev = resId(ctx, "id", "widget_prev");
        int idPlay = resId(ctx, "id", "widget_play");
        int idNext = resId(ctx, "id", "widget_next");
        int fallbackIcon = resId(ctx, "drawable", "quantis_stat");

        RemoteViews views = new RemoteViews(ctx.getPackageName(), layoutId);
        boolean hasTrack = title != null && !title.isEmpty();
        if (idTitle != 0) {
            views.setTextViewText(idTitle, hasTrack ? title : "Quantis");
        }
        if (idArtist != 0) {
            views.setTextViewText(idArtist, hasTrack ? (artist == null ? "" : artist) : "Нажми, чтобы открыть");
        }
        if (idCover != 0) {
            if (cover != null) {
                views.setImageViewBitmap(idCover, cover);
            } else if (fallbackIcon != 0) {
                views.setImageViewResource(idCover, fallbackIcon);
            } else {
                views.setImageViewResource(idCover, android.R.drawable.ic_media_play);
            }
        }
        if (idPlay != 0) {
            views.setImageViewResource(
                    idPlay,
                    playing ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play);
            views.setOnClickPendingIntent(
                    idPlay,
                    MediaBridge.commandPendingIntent(ctx, playing ? MediaBridge.PAUSE : MediaBridge.PLAY));
        }
        if (idPrev != 0) {
            views.setOnClickPendingIntent(idPrev, MediaBridge.commandPendingIntent(ctx, MediaBridge.PREV));
        }
        if (idNext != 0) {
            views.setOnClickPendingIntent(idNext, MediaBridge.commandPendingIntent(ctx, MediaBridge.NEXT));
        }
        Intent launch = ctx.getPackageManager().getLaunchIntentForPackage(ctx.getPackageName());
        if (launch != null && idRoot != 0) {
            PendingIntent open = PendingIntent.getActivity(ctx, 100, launch, PendingIntent.FLAG_IMMUTABLE);
            views.setOnClickPendingIntent(idRoot, open);
        }
        for (int id : ids) {
            manager.updateAppWidget(id, views);
        }
    }
}
