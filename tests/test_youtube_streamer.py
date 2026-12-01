"""Тесты выбора формата YouTube."""

from __future__ import annotations

from unittest.mock import patch

from quantis.services.youtube_streamer import AsyncYoutubeStreamer, slim_youtube_info


def test_youtube_429_stops_extract_attempts_until_cooldown_expires() -> None:
    calls = []

    class BlockedYoutubeDL:
        def __init__(self, opts):
            calls.append(opts)
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *_args, **_kwargs):
            self.opts["logger"].warning("HTTP Error 429: Too Many Requests")
            raise RuntimeError("Requested format is not available")

    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._attempt_opts = lambda **_kwargs: [{"format": "audio"}]  # type: ignore[method-assign]
    with patch("yt_dlp.YoutubeDL", BlockedYoutubeDL):
        assert streamer.sync_stream("dQw4w9WgXcQ") == (None, 0)
        assert len(calls) == 1
        assert streamer.rate_limit_remaining() > 0
        assert streamer.sync_stream("another1234") == (None, 0)
        assert len(calls) == 1
        streamer._rate_limit_until = 0
        assert streamer.sync_stream("another1234") == (None, 0)
        assert len(calls) == 2
        assert streamer.rate_limit_remaining() > 5 * 60


def test_youtube_video_429_arms_audio_cooldown() -> None:
    calls = []

    class BlockedYoutubeDL:
        def __init__(self, opts):
            calls.append(opts)
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *_args, **_kwargs):
            self.opts["logger"].error("Sign in to confirm you’re not a bot")
            raise RuntimeError("not a bot")

    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._attempt_opts = lambda **_kwargs: [{"format": "video"}]  # type: ignore[method-assign]
    with patch("yt_dlp.YoutubeDL", BlockedYoutubeDL):
        assert streamer.sync_video_stream("dQw4w9WgXcQ") == (None, 0)
    assert len(calls) == 1
    assert streamer.rate_limit_remaining() > 0


def test_youtube_429_allows_one_configured_cookie_attempt() -> None:
    calls = []

    class YoutubeDL:
        def __init__(self, opts):
            self.opts = opts
            calls.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *_args, **_kwargs):
            if "cookiefile" not in self.opts:
                self.opts["logger"].warning("HTTP Error 429: Too Many Requests")
                raise RuntimeError("429")
            return _INFO

    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._attempt_opts = lambda **_kwargs: [  # type: ignore[method-assign]
        {"format": "audio"},
        {"format": "audio", "cookiefile": "cookies.txt"},
    ]
    with patch("yt_dlp.YoutubeDL", YoutubeDL):
        url, _duration = streamer.sync_stream("dQw4w9WgXcQ")
    assert url == "https://rr.example/audio.m4a"
    assert len(calls) == 2
    assert streamer.rate_limit_remaining() == 0


def test_youtube_video_429_allows_one_configured_cookie_attempt() -> None:
    calls = []

    class YoutubeDL:
        def __init__(self, opts):
            self.opts = opts
            calls.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *_args, **_kwargs):
            if "cookiefile" not in self.opts:
                self.opts["logger"].warning("HTTP Error 429: Too Many Requests")
                raise RuntimeError("429")
            return _INFO

    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._attempt_opts = lambda **_kwargs: [  # type: ignore[method-assign]
        {"format": "video"},
        {"format": "video", "cookiefile": "cookies.txt"},
    ]
    with patch("yt_dlp.YoutubeDL", YoutubeDL):
        url, _duration = streamer.sync_video_stream("dQw4w9WgXcQ")
    assert url == "https://rr.example/video-only.mp4"
    assert len(calls) == 2
    assert streamer.rate_limit_remaining() == 0


def test_rejects_hls_and_dash_formats() -> None:
    assert not AsyncYoutubeStreamer._is_playable_format(
        {"url": "http://x", "protocol": "m3u8_native"}
    )
    assert not AsyncYoutubeStreamer._is_playable_format(
        {"url": "http://x", "protocol": "http_dash_segments"}
    )


def test_accepts_https_progressive() -> None:
    assert AsyncYoutubeStreamer._is_playable_format(
        {"url": "https://rr.example/videoplayback", "protocol": "https", "ext": "m4a"}
    )


_INFO = {
    "duration": 201,
    "formats": [
        {
            "url": "https://rr.example/audio.m4a",
            "protocol": "https",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "aac",
            "abr": 128,
        },
        {
            "url": "https://rr.example/video-only.mp4",
            "protocol": "https",
            "ext": "mp4",
            "vcodec": "h264",
            "acodec": "none",
            "height": 360,
            "tbr": 250,
        },
    ],
}


def test_slim_info_drops_heavy_fields() -> None:
    fat = {
        **_INFO,
        "description": "x" * 4000,
        "thumbnails": [{"url": "http://x"}] * 40,
        "automatic_captions": {"en": [{"url": "http://c"}]},
        "heatmap": list(range(200)),
        "formats": [
            *_INFO["formats"],
            {"url": "", "protocol": "https", "ext": "m4a"},
        ],
    }
    slim = slim_youtube_info(fat)
    assert slim is not None
    assert "description" not in slim
    assert "thumbnails" not in slim
    assert "automatic_captions" not in slim
    assert "heatmap" not in slim  # не точки графика — отброшено
    assert slim["duration"] == 201

    # Настоящий график «самые пересматриваемые» — компактно, для итогов года.
    points = [
        {"start_time": i * 2.0, "end_time": i * 2.0 + 2, "value": i / 300}
        for i in range(300)
    ]
    kept = slim_youtube_info({**fat, "heatmap": points})
    assert kept is not None
    assert len(kept["heatmap"]) == 120
    assert kept["heatmap"][1] == {"start_time": 2.0, "value": 1 / 300}
    assert slim["duration"] == 201
    assert all(fmt.get("url") for fmt in slim["formats"])

    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._store_info("dQw4w9WgXcQ", fat)
    cached = streamer._cached_info("dQw4w9WgXcQ")
    assert cached is not None
    assert "thumbnails" not in cached
    assert cached["formats"]


def test_video_reuses_cached_audio_extract() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._store_info("dQw4w9WgXcQ", _INFO)
    audio, duration = streamer.sync_stream("dQw4w9WgXcQ")
    video, video_duration = streamer.sync_video_stream("dQw4w9WgXcQ", 360)
    assert audio == "https://rr.example/audio.m4a"
    assert video == "https://rr.example/video-only.mp4"
    assert duration == 201_000
    assert video_duration == 201


def test_picks_audio_only_over_muxed_video() -> None:
    info = {
        "url": "https://rr.example/video.mp4",
        "protocol": "https",
        "ext": "mp4",
        "vcodec": "h264",
        "acodec": "aac",
        "formats": [
            {
                "url": "https://rr.example/video.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "tbr": 200,
            },
            {
                "url": "https://rr.example/audio.m4a",
                "protocol": "https",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "aac",
                "abr": 128,
            },
        ],
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(info, prefer_video=False)
        == "https://rr.example/audio.m4a"
    )


def test_duration_from_info_seconds() -> None:
    assert AsyncYoutubeStreamer._duration_ms_from_info({"duration": 201}) == 201_000
    assert AsyncYoutubeStreamer._duration_ms_from_info({}) == 0
    assert AsyncYoutubeStreamer._duration_ms_from_info(None) == 0


def test_audio_attempts_use_socket_timeout() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    attempts = streamer._attempt_opts(video=False)
    assert attempts
    assert all(opts.get("socket_timeout") == 8 for opts in attempts)


def _clients(opts: dict) -> list[str] | None:
    return ((opts.get("extractor_args") or {}).get("youtube", {})).get("player_client")


def test_first_attempt_uses_default_clients_with_adaptive_formats() -> None:
    """Умолчания yt-dlp отдают и звук 140, и video-only для фона одним ответом."""
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    for video in (False, True):
        first = streamer._attempt_opts(video=video)[0]
        youtube = (first.get("extractor_args") or {}).get("youtube", {})
        assert _clients(first) is None
        assert "dash" not in (youtube.get("skip") or [])
        assert "webpage" not in (youtube.get("player_skip") or [])


def test_android_is_the_fallback_and_tv_embedded_is_gone() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    for video in (False, True):
        clients = [_clients(o) for o in streamer._attempt_opts(video=video)]
        assert clients[1] == ["android"]
        assert all("tv_embedded" not in (c or []) for c in clients)


def test_wallpaper_video_format_is_360p() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    video_opts = streamer._attempt_opts(video=True)
    for opts in video_opts:
        fmt = opts["format"]
        assert "bestvideo" in fmt
        assert "acodec=none" in fmt
        assert "height<=360" in fmt
        skip = (opts.get("extractor_args") or {}).get("youtube", {}).get("skip") or []
        assert "dash" not in skip
        youtube = (opts.get("extractor_args") or {}).get("youtube", {})
        assert "webpage" not in (youtube.get("player_skip") or [])
        assert opts["format"].endswith("/best")


def test_wallpaper_video_format_honors_720p() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    video_opts = streamer._attempt_opts(video=True, height=720)
    for opts in video_opts:
        assert "height=720" in opts["format"]
        assert "height<=720" in opts["format"]


def test_wallpaper_video_format_honors_1080p() -> None:
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    video_opts = streamer._attempt_opts(video=True, height=1080)
    for opts in video_opts:
        assert "height=1080" in opts["format"]
        assert "height<=1080" in opts["format"]


def test_picks_video_only_over_muxed() -> None:
    info = {
        "url": "https://rr.example/muxed.mp4",
        "protocol": "https",
        "ext": "mp4",
        "vcodec": "h264",
        "acodec": "aac",
        "height": 360,
        "formats": [
            {
                "url": "https://rr.example/muxed.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "height": 360,
                "tbr": 400,
            },
            {
                "url": "https://rr.example/video-only.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "none",
                "height": 360,
                "tbr": 250,
            },
        ],
    }
    picked = AsyncYoutubeStreamer._pick_stream_url(
        info, prefer_video=True, target_height=360
    )
    assert picked == "https://rr.example/video-only.mp4"


def test_video_pick_ignores_audio_only_cache() -> None:
    info = {
        "url": "https://rr.example/audio.m4a",
        "protocol": "https",
        "ext": "m4a",
        "vcodec": "none",
        "acodec": "aac",
        "formats": [
            {
                "url": "https://rr.example/audio.m4a",
                "protocol": "https",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "aac",
                "abr": 128,
            }
        ],
    }
    assert AsyncYoutubeStreamer._pick_stream_url(info, prefer_video=True) is None
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._store_info("dQw4w9WgXcQ", info)
    streamer._attempt_opts = lambda **_kwargs: []  # type: ignore[method-assign]
    url, _duration = streamer.sync_video_stream("dQw4w9WgXcQ", 360)
    assert url is None


def test_picks_h264_video_only_over_vp9() -> None:
    info = {
        "formats": [
            {
                "url": "https://rr.example/vp9.webm",
                "protocol": "https",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "height": 360,
                "tbr": 300,
            },
            {
                "url": "https://rr.example/h264.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.4d401e",
                "acodec": "none",
                "height": 360,
                "tbr": 250,
            },
        ],
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=360
        )
        == "https://rr.example/h264.mp4"
    )


def test_sync_video_does_not_reuse_muxed_audio_cache() -> None:
    muxed = {
        "duration": 236,
        "url": "https://rr.example/videoplayback?id=abc&itag=18",
        "protocol": "https",
        "ext": "mp4",
        "vcodec": "h264",
        "acodec": "aac",
        "format_id": "18",
        "height": 360,
        "formats": [
            {
                "url": "https://rr.example/videoplayback?id=abc&itag=18",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "format_id": "18",
                "height": 360,
            }
        ],
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(muxed, prefer_video=True, video_only=True)
        is None
    )
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._store_info("dQw4w9WgXcQ", muxed)
    streamer._attempt_opts = lambda **_kwargs: []  # type: ignore[method-assign]
    url, _duration = streamer.sync_video_stream("dQw4w9WgXcQ", 360)
    assert url is None


def test_sync_video_excludes_audio_itag() -> None:
    info = {
        "duration": 236,
        "formats": [
            {
                "url": "https://rr.example/videoplayback?id=abc&itag=18",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "format_id": "18",
                "height": 360,
            },
            {
                "url": "https://rr.example/videoplayback?id=abc&itag=134",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.4d401e",
                "acodec": "none",
                "format_id": "134",
                "height": 360,
            },
        ],
    }
    streamer = AsyncYoutubeStreamer(None)  # type: ignore[arg-type]
    streamer._store_info("dQw4w9WgXcQ", info)
    url, _duration = streamer.sync_video_stream("dQw4w9WgXcQ", 360, frozenset({"18"}))
    assert url == "https://rr.example/videoplayback?id=abc&itag=134"


def test_picks_video_near_requested_height() -> None:
    info = {
        "formats": [
            {
                "url": "https://rr.example/360.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "height": 360,
                "tbr": 400,
            },
            {
                "url": "https://rr.example/720.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "h264",
                "acodec": "aac",
                "height": 720,
                "tbr": 1500,
            },
        ],
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=360
        )
        == "https://rr.example/360.mp4"
    )
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=720
        )
        == "https://rr.example/720.mp4"
    )


def test_picks_requested_height_over_lower_avc1() -> None:
    info = {
        "url": "https://rr.example/360-avc.mp4",
        "protocol": "https",
        "ext": "mp4",
        "vcodec": "avc1.4d401e",
        "acodec": "none",
        "height": 360,
        "formats": [
            {
                "url": "https://rr.example/360-avc.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.4d401e",
                "acodec": "none",
                "height": 360,
                "tbr": 250,
            },
            {
                "url": "https://rr.example/720-vp9.webm",
                "protocol": "https",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "height": 720,
                "tbr": 900,
            },
            {
                "url": "https://rr.example/1080-vp9.webm",
                "protocol": "https",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "height": 1080,
                "tbr": 1800,
            },
        ],
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=720, video_only=True
        )
        == "https://rr.example/720-vp9.webm"
    )
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=1080, video_only=True
        )
        == "https://rr.example/1080-vp9.webm"
    )
    info["formats"].append(
        {
            "url": "https://rr.example/720-avc.mp4",
            "protocol": "https",
            "ext": "mp4",
            "vcodec": "avc1.4d401f",
            "acodec": "none",
            "height": 720,
            "tbr": 800,
        }
    )
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=720, video_only=True
        )
        == "https://rr.example/720-avc.mp4"
    )


def test_picks_itag_quality_class_not_raw_pixels() -> None:
    info = {
        "formats": [
            {
                "url": "https://rr.example/134.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.4d401e",
                "acodec": "none",
                "format_id": "134",
                "width": 640,
                "height": 268,
                "tbr": 250,
            },
            {
                "url": "https://rr.example/136.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.4d401f",
                "acodec": "none",
                "format_id": "136",
                "width": 1280,
                "height": 534,
                "tbr": 800,
            },
            {
                "url": "https://rr.example/137.mp4",
                "protocol": "https",
                "ext": "mp4",
                "vcodec": "avc1.640028",
                "acodec": "none",
                "format_id": "137",
                "width": 1920,
                "height": 802,
                "tbr": 1400,
            },
        ]
    }
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=720, video_only=True
        )
        == "https://rr.example/136.mp4"
    )
    assert (
        AsyncYoutubeStreamer._pick_stream_url(
            info, prefer_video=True, target_height=1080, video_only=True
        )
        == "https://rr.example/137.mp4"
    )
