package org.quantis.mobile;

import android.app.Activity;
import android.app.Application;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.MediaMetadata;
import android.media.audiofx.BassBoost;
import android.media.audiofx.Equalizer;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.View;
import android.view.Window;
import android.view.WindowInsetsController;

import java.util.concurrent.ConcurrentLinkedQueue;

/**
 * Плашка плеера в шторке и на экране блокировки: MediaSession + уведомление
 * MediaStyle. Python вызывает статические методы через JNI из потока Qt, а
 * нажатия кнопок забирает опросом poll(): обратных вызовов в Python нет.
 * Вся работа с сессией и уведомлением идёт в главном потоке Android.
 */
public final class MediaBridge {
    public static final long NONE = -1;
    public static final long PLAY = 1;
    public static final long PAUSE = 2;
    public static final long NEXT = 3;
    public static final long PREV = 4;
    public static final long LIKE = 5;
    public static final long REPEAT = 6;
    /** Перемотка: SEEK_BASE + позиция в мс. */
    public static final long SEEK_BASE = 10;

    static final int NOTIFICATION_ID = 7301;
    private static final String TAG = "QuantisMedia";
    private static final String CHANNEL = "quantis_playback";
    static final String ACTION = "org.quantis.mobile.MEDIA_COMMAND";
    static final String EXTRA = "command";

    private static final ConcurrentLinkedQueue<Long> commands = new ConcurrentLinkedQueue<>();
    private static final ConcurrentLinkedQueue<String> sharedTexts = new ConcurrentLinkedQueue<>();
    private static final Handler main = new Handler(Looper.getMainLooper());

    private static Context context;
    private static MediaSession session;
    private static String title = "";
    private static String artist = "";
    private static boolean playing;
    private static long position;
    private static long duration;
    private static boolean serviceStarted;
    private static String source = ""; // подпись: «Яндекс Музыка», «Моя волна»…
    private static boolean liked;
    private static int repeatMode; // 0 — выкл, 1 — всё, 2 — один трек
    private static String coverPath = "";
    private static Bitmap cover;
    private static String lastMetaKey = "";
    private static String lastStateKey = "";
    private static String lastWidgetKey = "";
    private static Equalizer equalizer;
    private static BassBoost bassBoost;

    private static final String ACTION_LIKE = "org.quantis.mobile.LIKE";
    private static final String ACTION_REPEAT = "org.quantis.mobile.REPEAT";

    private MediaBridge() {
    }

    public static void init(final Context ctx) {
        main.post(() -> setup(ctx.getApplicationContext()));
        main.post(() -> styleSystemBars(20));
    }

    /** Фон приложения (Theme.bg) для системных панелей. */
    private static final int BAR_COLOR = 0xFF0B0D12;

    /**
     * Панель навигации и строка состояния — в цвет приложения, значки светлые.
     * Тема p4a оставляла панель навигации белой. Окно активности может ещё
     * не появиться: тогда пробуем снова через 250 мс (attempts раз).
     */
    private static void styleSystemBars(final int attempts) {
        Activity activity = null;
        try {
            activity = (Activity) Class.forName("org.kivy.android.PythonActivity")
                    .getField("mActivity").get(null);
        } catch (ReflectiveOperationException | ClassCastException e) {
            Log.w(TAG, "no activity for system bars", e);
        }
        if (activity == null || activity.getWindow() == null) {
            if (attempts > 0) {
                main.postDelayed(() -> styleSystemBars(attempts - 1), 250);
            }
            return;
        }
        Window window = activity.getWindow();
        window.setNavigationBarColor(BAR_COLOR);
        window.setStatusBarColor(BAR_COLOR);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.setNavigationBarContrastEnforced(false);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller != null) {
                controller.setSystemBarsAppearance(0,
                        WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                                | WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS);
            }
        } else {
            View decor = window.getDecorView();
            decor.setSystemUiVisibility(decor.getSystemUiVisibility()
                    & ~View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
                    & ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
    }

    public static void update(final String newTitle, final String newArtist,
                              final boolean isPlaying, final long positionMs,
                              final long durationMs, final String newCoverPath,
                              final String newSource, final boolean isLiked,
                              final int newRepeatMode) {
        // Обложку декодируем здесь, в потоке Qt, а не в главном потоке Android.
        final String path = newCoverPath == null ? "" : newCoverPath;
        final Bitmap decoded = path.equals(coverPath) ? null : decodeCover(path);
        main.post(() -> {
            title = newTitle == null ? "" : newTitle;
            artist = newArtist == null ? "" : newArtist;
            playing = isPlaying;
            position = Math.max(0, positionMs);
            duration = Math.max(0, durationMs);
            source = newSource == null ? "" : newSource;
            liked = isLiked;
            repeatMode = newRepeatMode;
            if (!path.equals(coverPath)) {
                coverPath = path;
                cover = decoded;
            }
            publish();
        });
    }

    /** Обложка из кэша Python на диске, до ~512 px; null — нет или не читается. */
    private static Bitmap decodeCover(String path) {
        if (path.isEmpty()) {
            return null;
        }
        try {
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(path, bounds);
            int sample = 1;
            while (Math.max(bounds.outWidth, bounds.outHeight) / (sample * 2) >= 512) {
                sample *= 2;
            }
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = sample;
            return BitmapFactory.decodeFile(path, options);
        } catch (RuntimeException e) {
            Log.w(TAG, "Обложка не прочиталась: " + path, e);
            return null;
        }
    }

    /** Значок из res/ библиотеки (своего R нет) или запасной системный. */
    private static int drawable(Context ctx, String name, int fallback) {
        int id = ctx.getResources().getIdentifier(name, "drawable", ctx.getPackageName());
        return id != 0 ? id : fallback;
    }

    private static String repeatIcon() {
        return repeatMode == 2 ? "quantis_repeat_one"
                : repeatMode == 1 ? "quantis_repeat" : "quantis_repeat_off";
    }

    private static String repeatLabel() {
        return repeatMode == 2 ? "Повтор трека" : repeatMode == 1 ? "Повтор всего" : "Без повтора";
    }

    /** Системные анимации включены (в «Для разработчиков» их можно выключить). */
    public static boolean animatorsEnabled() {
        return android.animation.ValueAnimator.areAnimatorsEnabled();
    }

    /** 5-полосный эквалайзер (миллибелы, 100 mB = 1 dB) + BassBoost (0..1000). */
    public static void setEqualizer(
            final boolean enabled,
            final int b0,
            final int b1,
            final int b2,
            final int b3,
            final int b4,
            final int bassStrength) {
        final int[] curve = {b0, b1, b2, b3, b4};
        final int bass = Math.max(0, Math.min(1000, bassStrength));
        main.post(() -> applyEqualizer(enabled, curve, bass));
    }

    private static void applyEqualizer(boolean enabled, int[] curve, int bass) {
        if (!enabled) {
            if (equalizer != null) {
                try {
                    equalizer.setEnabled(false);
                } catch (RuntimeException e) {
                    Log.w(TAG, "Не удалось выключить эквалайзер", e);
                }
            }
            if (bassBoost != null) {
                try {
                    bassBoost.setEnabled(false);
                } catch (RuntimeException ignored) {
                }
            }
            return;
        }
        try {
            if (equalizer == null) {
                equalizer = new Equalizer(0, 0);
            }
            short bands = equalizer.getNumberOfBands();
            short[] range = equalizer.getBandLevelRange();
            if (bands > 0 && range != null && range.length >= 2) {
                for (short i = 0; i < bands; i++) {
                    float pos = bands == 1 ? 0f : (float) i * (curve.length - 1) / (bands - 1);
                    int lo = (int) Math.floor(pos);
                    int hi = Math.min(curve.length - 1, lo + 1);
                    float frac = pos - lo;
                    int raw = Math.round(curve[lo] + (curve[hi] - curve[lo]) * frac);
                    int level = Math.max(range[0], Math.min(range[1], raw));
                    equalizer.setBandLevel(i, (short) level);
                }
                equalizer.setEnabled(true);
            }
        } catch (RuntimeException e) {
            Log.w(TAG, "Эквалайзер недоступен на устройстве", e);
        }
        try {
            if (bass > 0) {
                if (bassBoost == null) {
                    bassBoost = new BassBoost(0, 0);
                }
                if (bassBoost.getStrengthSupported()) {
                    bassBoost.setStrength((short) bass);
                }
                bassBoost.setEnabled(true);
            } else if (bassBoost != null) {
                bassBoost.setEnabled(false);
            }
        } catch (RuntimeException e) {
            Log.w(TAG, "BassBoost недоступен на устройстве", e);
        }
    }

    /** Следующая команда кнопок или NONE. */
    public static long poll() {
        Long command = commands.poll();
        return command == null ? NONE : command;
    }

    /** Следующий текст/URL из «Поделиться в Quantis» или пустая строка. */
    public static String pollShared() {
        String text = sharedTexts.poll();
        return text == null ? "" : text;
    }

    /** Открыть системное меню «Поделиться» (ACTION_SEND) с текстом/ссылкой. */
    public static void shareText(final String text, final String subject) {
        if (text == null || text.isEmpty()) {
            return;
        }
        main.post(() -> {
            Context ctx = context;
            if (ctx == null) {
                return;
            }
            try {
                Intent send = new Intent(Intent.ACTION_SEND);
                send.setType("text/plain");
                send.putExtra(Intent.EXTRA_TEXT, text);
                if (subject != null && !subject.isEmpty()) {
                    send.putExtra(Intent.EXTRA_SUBJECT, subject);
                }
                Intent chooser = Intent.createChooser(send, "Поделиться треком");
                chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                ctx.startActivity(chooser);
            } catch (RuntimeException e) {
                Log.w(TAG, "Не удалось открыть меню «Поделиться»", e);
            }
        });
    }

    /** True, если активная сеть — Wi-Fi (для автокэша любимых треков). */
    public static boolean isWifi() {
        Context ctx = context;
        if (ctx == null) {
            return false;
        }
        try {
            ConnectivityManager cm = ctx.getSystemService(ConnectivityManager.class);
            if (cm == null) {
                return false;
            }
            Network active = cm.getActiveNetwork();
            if (active == null) {
                return false;
            }
            NetworkCapabilities caps = cm.getNetworkCapabilities(active);
            return caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI);
        } catch (RuntimeException e) {
            Log.w(TAG, "Не удалось проверить Wi-Fi", e);
            return false;
        }
    }

    static String currentTitle() { return title; }
    static String currentArtist() { return artist; }
    static boolean isPlayingState() { return playing; }
    static Bitmap currentCover() { return cover; }

    private static void captureIntent(Activity activity) {
        if (activity == null) {
            return;
        }
        Intent intent = activity.getIntent();
        if (intent == null) {
            return;
        }
        String action = intent.getAction();
        String text = null;
        if (Intent.ACTION_SEND.equals(action)) {
            CharSequence extra = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
            if (extra != null) {
                text = extra.toString().trim();
            }
            intent.removeExtra(Intent.EXTRA_TEXT);
            intent.setAction(null);
        } else if (Intent.ACTION_VIEW.equals(action)) {
            String data = intent.getDataString();
            if (data != null) {
                text = data.trim();
            }
            intent.setData(null);
            intent.setAction(null);
        }
        if (text != null && !text.isEmpty()) {
            sharedTexts.add(text);
        }
    }

    public static void release() {
        main.post(() -> {
            if (context != null) {
                context.stopService(new Intent(context, PlaybackService.class));
                NotificationManager nm = context.getSystemService(NotificationManager.class);
                if (nm != null) {
                    nm.cancel(NOTIFICATION_ID);
                }
                QuantisWidgetProvider.updateAll(context, "", "", false, null);
            }
            serviceStarted = false;
            lastMetaKey = "";
            lastStateKey = "";
            lastWidgetKey = "";
            if (session != null) {
                session.setActive(false);
                session.release();
                session = null;
            }
            if (equalizer != null) {
                try {
                    equalizer.release();
                } catch (RuntimeException ignored) {
                }
                equalizer = null;
            }
            if (bassBoost != null) {
                try {
                    bassBoost.release();
                } catch (RuntimeException ignored) {
                }
                bassBoost = null;
            }
        });
    }

    /** Окно Python уже поднято в этом процессе (служба не сирота). */
    static boolean ready() {
        return context != null;
    }

    /**
     * Закрытие окна Qt на Android взаимно блокируется: главный поток в
     * QtActivityBase.onDestroy ждёт поток Qt, тот — поток отрисовки, а
     * отрисовка (eglSwapBuffers) — главный поток. Через 20 с система пишет
     * «не отвечает» и убивает процесс. Поэтому завершаем процесс сами до
     * onDestroy: состояние (лайки, история, плейлисты) Python сохраняет сразу
     * при изменении, а без окна Qt плеер всё равно не живёт.
     */
    private static void watchActivityDestroy(Context ctx) {
        if (!(ctx instanceof Application)) {
            return;
        }
        ((Application) ctx).registerActivityLifecycleCallbacks(
                new Application.ActivityLifecycleCallbacks() {
                    @Override
                    public void onActivityPreDestroyed(Activity activity) {
                        if (activity.isChangingConfigurations()) {
                            return;
                        }
                        Log.i(TAG, "Окно закрывается — завершаем процесс");
                        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
                        if (nm != null) {
                            nm.cancel(NOTIFICATION_ID);
                        }
                        // Служба остановлена явно — система не станет
                        // перезапускать её как «упавшую».
                        ctx.stopService(new Intent(ctx, PlaybackService.class));
                        android.os.Process.killProcess(android.os.Process.myPid());
                    }

                    @Override
                    public void onActivityCreated(Activity a, Bundle b) {
                        captureIntent(a);
                    }

                    @Override
                    public void onActivityStarted(Activity a) {
                    }

                    @Override
                    public void onActivityResumed(Activity a) {
                        captureIntent(a);
                    }

                    @Override
                    public void onActivityPaused(Activity a) {
                    }

                    @Override
                    public void onActivityStopped(Activity a) {
                    }

                    @Override
                    public void onActivitySaveInstanceState(Activity a, Bundle b) {
                    }

                    @Override
                    public void onActivityDestroyed(Activity a) {
                    }
                });
    }

    private static void setup(Context ctx) {
        if (session != null) {
            return;
        }
        context = ctx;
        watchActivityDestroy(ctx);
        try {
            Activity act = (Activity) Class.forName("org.kivy.android.PythonActivity")
                    .getField("mActivity").get(null);
            captureIntent(act);
        } catch (ReflectiveOperationException | ClassCastException ignored) {
        }
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm != null) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL, "Воспроизведение", NotificationManager.IMPORTANCE_LOW);
            channel.setShowBadge(false);
            nm.createNotificationChannel(channel);
        }
        session = new MediaSession(ctx, "Quantis");
        session.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS
                | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
        session.setCallback(new MediaSession.Callback() {
            @Override
            public void onPlay() {
                commands.add(PLAY);
            }

            @Override
            public void onPause() {
                commands.add(PAUSE);
            }

            @Override
            public void onSkipToNext() {
                commands.add(NEXT);
            }

            @Override
            public void onSkipToPrevious() {
                commands.add(PREV);
            }

            @Override
            public void onSeekTo(long pos) {
                commands.add(SEEK_BASE + Math.max(0, pos));
            }

            @Override
            public void onCustomAction(String action, android.os.Bundle extras) {
                if (ACTION_LIKE.equals(action)) {
                    commands.add(LIKE);
                } else if (ACTION_REPEAT.equals(action)) {
                    commands.add(REPEAT);
                }
            }
        }, main);
        session.setActive(true);

        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context c, Intent intent) {
                long command = intent.getLongExtra(EXTRA, NONE);
                if (command != NONE) {
                    Log.i(TAG, "broadcast cmd=" + command);
                    commands.add(command);
                }
            }
        };
        IntentFilter filter = new IntentFilter(ACTION);
        if (Build.VERSION.SDK_INT >= 33) {
            ctx.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED);
        } else {
            ctx.registerReceiver(receiver, filter);
        }
    }

    static void enqueueCommand(long command) {
        if (command != NONE) {
            Log.i(TAG, "enqueue cmd=" + command);
            commands.add(command);
        }
    }

    private static void publish() {
        if (session == null || context == null) {
            return;
        }
        String metaKey = title + "\0" + artist + "\0" + source + "\0" + duration + "\0" + coverPath;
        boolean metaChanged = !metaKey.equals(lastMetaKey);
        if (metaChanged) {
            lastMetaKey = metaKey;
            // Обложка — фон плеера в шторке (Android 13+) и картинка уведомления.
            MediaMetadata.Builder metadata = new MediaMetadata.Builder()
                    .putString(MediaMetadata.METADATA_KEY_TITLE, title)
                    // Плеер в шторке (Android 13+) показывает только название и
                    // исполнителя — подпись уведомления и альбом он не выводит.
                    // Источник — во второй строке, после исполнителя.
                    .putString(MediaMetadata.METADATA_KEY_ARTIST,
                            source.isEmpty() ? artist
                                    : artist.isEmpty() ? source : artist + " · " + source)
                    .putString(MediaMetadata.METADATA_KEY_ALBUM, source)
                    .putLong(MediaMetadata.METADATA_KEY_DURATION, duration);
            if (cover != null) {
                metadata.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, cover);
                metadata.putBitmap(MediaMetadata.METADATA_KEY_ART, cover);
            }
            session.setMetadata(metadata.build());
        }

        String stateKey = playing + "\0" + liked + "\0" + repeatMode + "\0" + (position / 1000L);
        boolean stateChanged = !stateKey.equals(lastStateKey);
        if (stateChanged || metaChanged) {
            lastStateKey = stateKey;
            // «Нравится» и повтор — свои кнопки рядом с перемоткой (Android 13+
            // берёт их из состояния сессии, а не из кнопок уведомления).
            session.setPlaybackState(new PlaybackState.Builder()
                    .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE
                            | PlaybackState.ACTION_PLAY_PAUSE
                            | PlaybackState.ACTION_SKIP_TO_NEXT
                            | PlaybackState.ACTION_SKIP_TO_PREVIOUS
                            | PlaybackState.ACTION_SEEK_TO)
                    .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                            position, playing ? 1f : 0f)
                    .addCustomAction(new PlaybackState.CustomAction.Builder(
                            ACTION_LIKE, liked ? "Убрать из «Нравится»" : "Нравится",
                            drawable(context, liked ? "quantis_liked" : "quantis_like",
                                    android.R.drawable.star_off)).build())
                    .addCustomAction(new PlaybackState.CustomAction.Builder(
                            ACTION_REPEAT, repeatLabel(),
                            drawable(context, repeatIcon(), android.R.drawable.ic_menu_rotate)).build())
                    .build());
        }

        String widgetKey = title + "\0" + artist + "\0" + playing + "\0" + coverPath;
        boolean widgetChanged = !widgetKey.equals(lastWidgetKey);
        if (widgetChanged) {
            lastWidgetKey = widgetKey;
            QuantisWidgetProvider.updateAll(context, title, artist, playing, cover);
        }

        if (!serviceStarted && playing) {
            // Служба переднего плана: без неё Android замораживает свёрнутое
            // приложение, и следующий трек не включается.
            try {
                context.startForegroundService(new Intent(context, PlaybackService.class));
                serviceStarted = true;
                return; // уведомление покажет сама служба
            } catch (RuntimeException e) {
                Log.w(TAG, "Служба переднего плана не запущена", e);
            }
        }
        if (metaChanged || widgetChanged || stateChanged) {
            NotificationManager nm = context.getSystemService(NotificationManager.class);
            if (nm != null) {
                nm.notify(NOTIFICATION_ID, buildNotification(context));
            }
        }
    }

    static Notification buildNotification(Context ctx) {
        // Кнопки — для Android до 13 (новые берут их из сессии): сердце,
        // назад, пауза, дальше, повтор; в свёрнутом виде — средние три.
        Notification.Builder builder = new Notification.Builder(ctx, CHANNEL)
                .setSmallIcon(drawable(ctx, "quantis_stat", android.R.drawable.ic_media_play))
                .setColor(0xFFFF2A7F)
                .setContentTitle(title)
                .setContentText(artist)
                .setSubText(source)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .addAction(action(ctx, drawable(ctx, liked ? "quantis_liked" : "quantis_like",
                        android.R.drawable.star_off), liked ? "Убрать из «Нравится»" : "Нравится", LIKE))
                .addAction(action(ctx, android.R.drawable.ic_media_previous, "Назад", PREV))
                .addAction(playing
                        ? action(ctx, android.R.drawable.ic_media_pause, "Пауза", PAUSE)
                        : action(ctx, android.R.drawable.ic_media_play, "Играть", PLAY))
                .addAction(action(ctx, android.R.drawable.ic_media_next, "Дальше", NEXT))
                .addAction(action(ctx, drawable(ctx, repeatIcon(), android.R.drawable.ic_menu_rotate),
                        repeatLabel(), REPEAT));
        if (cover != null) {
            builder.setLargeIcon(cover);
        }
        if (session != null) {
            builder.setStyle(new Notification.MediaStyle()
                    .setMediaSession(session.getSessionToken())
                    .setShowActionsInCompactView(1, 2, 3));
        }
        PendingIntent openApp = launchPendingIntent(ctx, 0);
        if (openApp != null) {
            builder.setContentIntent(openApp);
        }
        return builder.build();
    }

    static PendingIntent launchPendingIntent(Context ctx, int requestCode) {
        Intent launch = ctx.getPackageManager().getLaunchIntentForPackage(ctx.getPackageName());
        if (launch == null) {
            return null;
        }
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_SINGLE_TOP
                | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
        return PendingIntent.getActivity(
                ctx, requestCode, launch, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static PendingIntent commandPendingIntent(Context ctx, long command) {
        // Явный broadcast в манифестный AppWidgetProvider: Android 14–16 не откладывает
        // такие broadcast'ы в фоне (в отличие от динамически зарегистрированного ресивера).
        Intent intent = new Intent(ctx, QuantisWidgetProvider.class)
                .setAction(ACTION)
                .addFlags(Intent.FLAG_RECEIVER_FOREGROUND)
                .putExtra(EXTRA, command);
        return PendingIntent.getBroadcast(ctx, (int) command, intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private static Notification.Action action(Context ctx, int icon, String label, long command) {
        return new Notification.Action.Builder(
                Icon.createWithResource(ctx, icon), label, commandPendingIntent(ctx, command)).build();
    }
}
