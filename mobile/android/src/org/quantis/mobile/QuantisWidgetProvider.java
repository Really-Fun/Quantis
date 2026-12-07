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
 * Виджеты Quantis:
 * - QuantisWidgetProvider      — Обложка 2x2 (полноразмерная обложка + Play)
 * - QuantisWidgetWideProvider  — Аврора 3x2 (тёмное стекло + мини-обложка + 3 кнопки)
 * - QuantisWidget3x3Provider   — Плеер 3x3 (полноразмерная обложка + 3 кнопки)
 * - QuantisWidget4x4Provider   — Большой 4x4 (полноразмерная обложка + 3 кнопки)
 */
public class QuantisWidgetProvider extends AppWidgetProvider {

    static final int STYLE_COVER_2X2 = 0;
    static final int STYLE_AURORA_3X2 = 1;
    static final int STYLE_LARGE = 2;

    protected int widgetStyle() {
        return STYLE_COVER_2X2;
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent != null && MediaBridge.ACTION.equals(intent.getAction())) {
            long cmd = intent.getLongExtra(MediaBridge.EXTRA, MediaBridge.NONE);
            if (cmd != MediaBridge.NONE) {
                if (MediaBridge.ready()) {
                    MediaBridge.enqueueCommand(cmd);
                } else {
                    // Процесс был выгружен системой: открываем приложение, чтобы кнопка
                    // виджета не уходила в пустоту.
                    Intent launch = context.getPackageManager()
                            .getLaunchIntentForPackage(context.getPackageName());
                    if (launch != null) {
                        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                                | Intent.FLAG_ACTIVITY_SINGLE_TOP
                                | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
                        try {
                            context.startActivity(launch);
                        } catch (RuntimeException ignored) {
                        }
                    }
                }
            }
            return;
        }
        super.onReceive(context, intent);
    }

    @Override
    public void onUpdate(Context context, AppWidgetManager manager, int[] appWidgetIds) {
        updateIds(
                context,
                manager,
                appWidgetIds,
                widgetStyle(),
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
            updateClass(ctx, manager, QuantisWidgetProvider.class, STYLE_COVER_2X2, title, artist, playing, cover);
            updateClass(ctx, manager, QuantisWidgetWideProvider.class, STYLE_AURORA_3X2, title, artist, playing, cover);
            updateClass(ctx, manager, QuantisWidget3x3Provider.class, STYLE_LARGE, title, artist, playing, cover);
            updateClass(ctx, manager, QuantisWidget4x4Provider.class, STYLE_LARGE, title, artist, playing, cover);
        } catch (RuntimeException ignored) {
        }
    }

    private static void updateClass(
            Context ctx,
            AppWidgetManager manager,
            Class<?> cls,
            int style,
            String title,
            String artist,
            boolean playing,
            Bitmap cover) {
        int[] ids = manager.getAppWidgetIds(new ComponentName(ctx, cls));
        if (ids != null && ids.length > 0) {
            updateIds(ctx, manager, ids, style, title, artist, playing, cover);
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

    private static Bitmap scaledCover(Bitmap src, int maxPx) {
        if (src == null) {
            return null;
        }
        try {
            int maxDim = Math.max(src.getWidth(), src.getHeight());
            if (maxDim <= maxPx || maxDim <= 0) {
                return src;
            }
            float scale = (float) maxPx / maxDim;
            return Bitmap.createScaledBitmap(
                    src,
                    Math.max(1, Math.round(src.getWidth() * scale)),
                    Math.max(1, Math.round(src.getHeight() * scale)),
                    true);
        } catch (RuntimeException e) {
            return src;
        }
    }

    private static void updateIds(
            Context ctx,
            AppWidgetManager manager,
            int[] ids,
            int style,
            String title,
            String artist,
            boolean playing,
            Bitmap cover) {
        String layoutName = style == STYLE_AURORA_3X2
                ? "quantis_widget"
                : style == STYLE_LARGE ? "quantis_widget_large" : "quantis_widget_2x2";
        int layoutId = resId(ctx, "layout", layoutName);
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

        // Для полноразмерных карточек (2x2, 3x3, 4x4) углы ровно режет clipToOutline,
        // поэтому обложку отдаём без пре-скругления (иначе centerCrop срезал углы).
        Bitmap prepared = style == STYLE_AURORA_3X2
                ? roundedCover(cover, 192, 0.20f)
                : scaledCover(cover, 480);
        boolean hasTrack = title != null && !title.isEmpty();
        boolean hasPrevNext = style != STYLE_COVER_2X2;
        PendingIntent openApp = MediaBridge.launchPendingIntent(ctx, 100);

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
                if (prepared != null) {
                    views.setImageViewBitmap(idCover, prepared);
                } else if (style == STYLE_AURORA_3X2 && fallbackIcon != 0) {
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
            if (hasPrevNext && idPrev != 0) {
                views.setOnClickPendingIntent(idPrev, MediaBridge.commandPendingIntent(ctx, MediaBridge.PREV));
            }
            if (hasPrevNext && idNext != 0) {
                views.setOnClickPendingIntent(idNext, MediaBridge.commandPendingIntent(ctx, MediaBridge.NEXT));
            }
            manager.updateAppWidget(id, views);
        }
    }
}
