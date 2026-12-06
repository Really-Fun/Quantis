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
import android.os.Bundle;
import android.widget.RemoteViews;

/**
 * Неоновый виджет Quantis: компактный 2x2 и широкий плеер 3x2.
 * Автоматически переключает раскладку при изменении размера виджета.
 */
public class QuantisWidgetProvider extends AppWidgetProvider {

    protected boolean defaultWide() {
        return false;
    }

    @Override
    public void onUpdate(Context context, AppWidgetManager manager, int[] appWidgetIds) {
        updateIds(
                context,
                manager,
                appWidgetIds,
                defaultWide(),
                MediaBridge.currentTitle(),
                MediaBridge.currentArtist(),
                MediaBridge.isPlayingState(),
                MediaBridge.currentCover());
    }

    @Override
    public void onAppWidgetOptionsChanged(
            Context context, AppWidgetManager manager, int appWidgetId, Bundle newOptions) {
        updateIds(
                context,
                manager,
                new int[]{appWidgetId},
                defaultWide(),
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
            int[] compactIds = manager.getAppWidgetIds(new ComponentName(ctx, QuantisWidgetProvider.class));
            if (compactIds != null && compactIds.length > 0) {
                updateIds(ctx, manager, compactIds, false, title, artist, playing, cover);
            }
            int[] wideIds = manager.getAppWidgetIds(new ComponentName(ctx, QuantisWidgetWideProvider.class));
            if (wideIds != null && wideIds.length > 0) {
                updateIds(ctx, manager, wideIds, true, title, artist, playing, cover);
            }
        } catch (RuntimeException ignored) {
        }
    }

    private static int resId(Context ctx, String type, String name) {
        Resources res = ctx.getResources();
        return res.getIdentifier(name, type, ctx.getPackageName());
    }

    private static Bitmap roundedCover(Bitmap src) {
        if (src == null) {
            return null;
        }
        try {
            int size = Math.min(src.getWidth(), src.getHeight());
            if (size <= 0) {
                return src;
            }
            int outSize = Math.min(size, 192);
            Bitmap out = Bitmap.createBitmap(outSize, outSize, Bitmap.Config.ARGB_8888);
            Canvas canvas = new Canvas(out);
            Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
            float radius = outSize * 0.22f;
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
            boolean defaultWide,
            String title,
            String artist,
            boolean playing,
            Bitmap cover) {
        int layoutCompact = resId(ctx, "layout", "quantis_widget_2x2");
        int layoutWide = resId(ctx, "layout", "quantis_widget");
        if (layoutCompact == 0 && layoutWide == 0) {
            return;
        }
        int idRoot = resId(ctx, "id", "widget_root");
        int idCover = resId(ctx, "id", "widget_cover");
        int idTitle = resId(ctx, "id", "widget_title");
        int idArtist = resId(ctx, "id", "widget_artist");
        int idPrev = resId(ctx, "id", "widget_prev");
        int idPlay = resId(ctx, "id", "widget_play");
        int idNext = resId(ctx, "id", "widget_next");
        int bgMain = resId(ctx, "drawable", "quantis_widget_bg");
        int bgAlt = resId(ctx, "drawable", "quantis_widget_bg_alt");
        int iconPlay = resId(ctx, "drawable", "quantis_w_play");
        int iconPause = resId(ctx, "drawable", "quantis_w_pause");
        int fallbackIcon = resId(ctx, "drawable", "quantis_stat");

        Bitmap rounded = roundedCover(cover);
        boolean hasTrack = title != null && !title.isEmpty();
        Intent launch = ctx.getPackageManager().getLaunchIntentForPackage(ctx.getPackageName());
        PendingIntent openApp = launch == null
                ? null
                : PendingIntent.getActivity(ctx, 100, launch, PendingIntent.FLAG_IMMUTABLE);

        for (int id : ids) {
            Bundle opts = manager.getAppWidgetOptions(id);
            int minW = opts != null ? opts.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 0) : 0;
            boolean wide = minW > 0 ? minW >= 180 : defaultWide;
            int layoutId = (wide && layoutWide != 0) ? layoutWide : (layoutCompact != 0 ? layoutCompact : layoutWide);

            RemoteViews views = new RemoteViews(ctx.getPackageName(), layoutId);
            if (idRoot != 0) {
                int bg = playing ? bgMain : (bgAlt != 0 ? bgAlt : bgMain);
                if (bg != 0) {
                    views.setInt(idRoot, "setBackgroundResource", bg);
                }
                if (openApp != null) {
                    views.setOnClickPendingIntent(idRoot, openApp);
                }
            }
            if (idTitle != 0) {
                views.setTextViewText(idTitle, hasTrack ? title : "QUANTIS");
            }
            if (idArtist != 0) {
                views.setTextViewText(
                        idArtist,
                        hasTrack ? (artist == null ? "" : artist) : "Нажми, чтобы открыть");
            }
            if (idCover != 0) {
                if (rounded != null) {
                    views.setImageViewBitmap(idCover, rounded);
                } else if (fallbackIcon != 0) {
                    views.setImageViewResource(idCover, fallbackIcon);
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
            if (wide && idPrev != 0) {
                views.setOnClickPendingIntent(idPrev, MediaBridge.commandPendingIntent(ctx, MediaBridge.PREV));
            }
            if (wide && idNext != 0) {
                views.setOnClickPendingIntent(idNext, MediaBridge.commandPendingIntent(ctx, MediaBridge.NEXT));
            }
            manager.updateAppWidget(id, views);
        }
    }
}
