package org.quantis.mobile;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.res.Resources;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.PorterDuff;
import android.graphics.PorterDuffXfermode;
import android.graphics.Rect;
import android.graphics.RectF;
import android.widget.RemoteViews;

/**
 * Виджет Quantis (Вариант A — Обложка на весь фон).
 * Наследник QuantisWidgetWideProvider — Вариант B (Тёмное стекло + Аврора).
 */
public class QuantisWidgetProvider extends AppWidgetProvider {

    protected boolean isAuroraStyle() {
        return false;
    }

    @Override
    public void onUpdate(Context context, AppWidgetManager manager, int[] appWidgetIds) {
        updateIds(
                context,
                manager,
                appWidgetIds,
                isAuroraStyle(),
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
            int[] coverIds = manager.getAppWidgetIds(new ComponentName(ctx, QuantisWidgetProvider.class));
            if (coverIds != null && coverIds.length > 0) {
                updateIds(ctx, manager, coverIds, false, title, artist, playing, cover);
            }
            int[] auroraIds = manager.getAppWidgetIds(new ComponentName(ctx, QuantisWidgetWideProvider.class));
            if (auroraIds != null && auroraIds.length > 0) {
                updateIds(ctx, manager, auroraIds, true, title, artist, playing, cover);
            }
        } catch (RuntimeException ignored) {
        }
    }

    private static int resId(Context ctx, String type, String name) {
        Resources res = ctx.getResources();
        return res.getIdentifier(name, type, ctx.getPackageName());
    }

    private static Bitmap roundedCover(Bitmap src, int maxPx, float radiusFrac) {
        if (src == null) {
            return null;
        }
        try {
            int size = Math.min(src.getWidth(), src.getHeight());
            if (size <= 0) {
                return src;
            }
            int outSize = Math.min(size, maxPx);
            Bitmap out = Bitmap.createBitmap(outSize, outSize, Bitmap.Config.ARGB_8888);
            Canvas canvas = new Canvas(out);
            Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
            float radius = outSize * radiusFrac;
            RectF dst = new RectF(0, 0, outSize, outSize);
            canvas.drawRoundRect(dst, radius, radius, paint);
            paint.setXfermode(new PorterDuffXfermode(PorterDuff.Mode.SRC_IN));
            int sx = (src.getWidth() - size) / 2;
            int sy = (src.getHeight() - size) / 2;
            Rect srcRect = new Rect(sx, sy, sx + size, sy + size);
            canvas.drawBitmap(src, srcRect, dst, paint);
            return out;
        } catch (RuntimeException e) {
            return src;
        }
    }

    private static void updateIds(
            Context ctx,
            AppWidgetManager manager,
            int[] ids,
            boolean auroraStyle,
            String title,
            String artist,
            boolean playing,
            Bitmap cover) {
        int layoutId = resId(ctx, "layout", auroraStyle ? "quantis_widget" : "quantis_widget_2x2");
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
        int iconPlay = resId(ctx, "drawable", "quantis_w_play");
        int iconPause = resId(ctx, "drawable", "quantis_w_pause");
        int fallbackIcon = resId(ctx, "drawable", "quantis_stat");

        Bitmap rounded = auroraStyle
                ? roundedCover(cover, 224, 0.18f)
                : roundedCover(cover, 360, 0.14f);
        boolean hasTrack = title != null && !title.isEmpty();
        Intent launch = ctx.getPackageManager().getLaunchIntentForPackage(ctx.getPackageName());
        PendingIntent openApp = launch == null
                ? null
                : PendingIntent.getActivity(ctx, 100, launch, PendingIntent.FLAG_IMMUTABLE);

        for (int id : ids) {
            RemoteViews views = new RemoteViews(ctx.getPackageName(), layoutId);
            if (idRoot != 0 && openApp != null) {
                views.setOnClickPendingIntent(idRoot, openApp);
            }
            if (idTitle != 0) {
                views.setTextViewText(idTitle, hasTrack ? title : "Quantis");
            }
            if (idArtist != 0) {
                views.setTextViewText(
                        idArtist,
                        hasTrack ? (artist == null ? "" : artist) : "Нажми, чтобы открыть");
            }
            if (idCover != 0) {
                if (rounded != null) {
                    views.setImageViewBitmap(idCover, rounded);
                } else if (auroraStyle && fallbackIcon != 0) {
                    views.setImageViewResource(idCover, fallbackIcon);
                } else {
                    views.setImageViewResource(idCover, android.R.color.transparent);
                }
            }
            if (idPlay != 0) {
                int playRes = playing
                        ? (iconPause != 0 ? iconPause : android.R.drawable.ic_media_pause)
                        : (iconPlay != 0 ? iconPlay : android.R.drawable.ic_media_play);
                views.setImageViewResource(idPlay, playRes);
                views.setOnClickPendingIntent(
                        idPlay,
                        MediaBridge.commandPendingIntent(ctx, playing ? MediaBridge.PAUSE : MediaBridge.PLAY));
            }
            if (auroraStyle && idPrev != 0) {
                views.setOnClickPendingIntent(idPrev, MediaBridge.commandPendingIntent(ctx, MediaBridge.PREV));
            }
            if (auroraStyle && idNext != 0) {
                views.setOnClickPendingIntent(idNext, MediaBridge.commandPendingIntent(ctx, MediaBridge.NEXT));
            }
            manager.updateAppWidget(id, views);
        }
    }
}
