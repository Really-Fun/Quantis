"""Плашка плеера в шторке Android: Python → Java MediaBridge через JNI.

В PySide для Android нет QJniObject, поэтому JNI вызывается через ctypes.
JavaVM отдаёт Qt (QtAndroidPrivate::javaVM из libQt6Core — голый указатель).
Context — через Java: QtNative.getContext(). Сишный QtAndroidPrivate::context()
не годится: он возвращает QJniObject по значению (через скрытый указатель
на результат), и ctypes получал мусор — JNI ронял приложение. Класс
приложения грузится через ClassLoader контекста.

Все вызовы — из главного потока Qt (слоты и QTimer): JNIEnv привязан к
потоку. Ссылки, созданные здесь, удаляются сразу: Python не возвращается
в Java, и локальные ссылки иначе копились бы до конца работы.
"""

from __future__ import annotations

import ctypes
import logging
import platform
import sys

log = logging.getLogger(__name__)

NONE, PLAY, PAUSE, NEXT, PREV, SEEK_BASE = -1, 1, 2, 3, 4, 10
LIKE, REPEAT = 5, 6  # свои кнопки плашки: «Нравится» и режим повтора

# Номера функций в таблицах JNI (jni.h из NDK r28c, без комментариев).
_ATTACH_CURRENT_THREAD = 4
_FIND_CLASS = 6
_EXCEPTION_DESCRIBE = 16
_EXCEPTION_CLEAR = 17
_NEW_GLOBAL_REF = 21
_DELETE_LOCAL_REF = 23
_GET_OBJECT_CLASS = 31
_GET_METHOD_ID = 33
_CALL_OBJECT_METHOD_A = 36
_GET_STATIC_METHOD_ID = 113
_CALL_STATIC_OBJECT_METHOD_A = 116
_CALL_STATIC_BOOLEAN_METHOD_A = 119
_CALL_STATIC_LONG_METHOD_A = 134
_CALL_STATIC_VOID_METHOD_A = 143
_NEW_STRING = 163
_GET_STRING_LENGTH = 164
_GET_STRING_CHARS = 165
_RELEASE_STRING_CHARS = 166
_EXCEPTION_CHECK = 228

_P = ctypes.c_void_p
_BRIDGE = "org.quantis.mobile.MediaBridge"


def is_android() -> bool:
    return hasattr(sys, "getandroidapilevel")


class _Jni:
    def __init__(self, env: int | None = None, context: int | None = None) -> None:
        if env is not None:  # проверка на компьютере: своя JVM и свой «контекст»
            self.env, self.context = env, context
            return
        abi = {"aarch64": "arm64-v8a", "x86_64": "x86_64"}[platform.machine()]
        qtcore = ctypes.CDLL(f"libQt6Core_{abi}.so")
        java_vm = qtcore._ZN16QtAndroidPrivate6javaVMEv
        java_vm.restype = _P
        vm = java_vm()
        if not vm:
            raise RuntimeError("Qt не отдал JavaVM")
        attach = self._fn(vm, _ATTACH_CURRENT_THREAD, ctypes.c_int, _P, _P, _P)
        env = _P()
        if attach(vm, ctypes.byref(env), None) != 0:
            raise RuntimeError("AttachCurrentThread не удался")
        self.env = env.value
        self.context = self._app_context()

    def _static_object(self, class_name: str, method: str, sig: str) -> int:
        cls = self.call(
            _FIND_CLASS, _P, class_name.encode(), argtypes=(ctypes.c_char_p,)
        )
        if not cls:
            raise RuntimeError(f"нет класса {class_name}")
        try:
            mid = self.method_id(cls, method, sig, static=True)
            return self.call(_CALL_STATIC_OBJECT_METHOD_A, _P, cls, mid, self.jvalues())
        finally:
            self.delete(cls)

    def _app_context(self) -> int:
        """Context приложения глобальной ссылкой (переживает любые кадры)."""
        attempts = (
            (
                "org/qtproject/qt/android/QtNative",
                "getContext",
                "()Landroid/content/Context;",
            ),
            (
                "android/app/ActivityThread",
                "currentApplication",
                "()Landroid/app/Application;",
            ),
        )
        for class_name, method, sig in attempts:
            try:
                local = self._static_object(class_name, method, sig)
            except RuntimeError:
                log.warning("Context через %s.%s не получен", class_name, method)
                continue
            if local:
                context = self.call(_NEW_GLOBAL_REF, _P, local)
                self.delete(local)
                return context
        raise RuntimeError("Не удалось получить Context приложения")

    @staticmethod
    def _fn(obj: int, index: int, restype, *argtypes):
        table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(_P))[0], ctypes.POINTER(_P))
        return ctypes.CFUNCTYPE(restype, *argtypes)(table[index])

    def call(self, index: int, restype, *args, argtypes=()):
        types = argtypes or tuple(_P for _ in args)
        # Массивы (jvalue[], jchar[]) — явным указателем; сами массивы живы,
        # пока на них ссылается args.
        passed = [
            ctypes.cast(a, _P) if isinstance(a, ctypes.Array) else a for a in args
        ]
        result = self._fn(self.env, index, restype, _P, *types)(self.env, *passed)
        self.check()
        return result

    def check(self) -> None:
        raised = self._fn(self.env, _EXCEPTION_CHECK, ctypes.c_ubyte, _P)(self.env)
        if raised:
            self._fn(self.env, _EXCEPTION_DESCRIBE, None, _P)(self.env)  # в logcat
            self._fn(self.env, _EXCEPTION_CLEAR, None, _P)(self.env)
            raise RuntimeError("исключение Java (см. logcat)")

    def delete(self, ref: int | None) -> None:
        if ref:
            self._fn(self.env, _DELETE_LOCAL_REF, None, _P, _P)(self.env, ref)

    def string(self, text: str) -> int:
        data = text.encode("utf-16-le")
        chars = (ctypes.c_uint16 * (len(data) // 2)).from_buffer_copy(data)
        return self.call(
            _NEW_STRING, _P, chars, len(chars), argtypes=(_P, ctypes.c_int32)
        )

    def read_string(self, jstr: int | None) -> str:
        """Прочитать jstring в Python str и освободить локальную ссылку."""
        if not jstr:
            return ""
        try:
            length = int(self.call(_GET_STRING_LENGTH, ctypes.c_int32, jstr))
            if length <= 0:
                return ""
            ptr = self.call(
                _GET_STRING_CHARS, _P, jstr, 0, argtypes=(_P, _P)
            )
            if not ptr:
                return ""
            try:
                raw = ctypes.string_at(ptr, length * 2)
                return raw.decode("utf-16-le", errors="replace")
            finally:
                self._fn(self.env, _RELEASE_STRING_CHARS, None, _P, _P, _P)(
                    self.env, jstr, ptr
                )
        finally:
            self.delete(jstr)

    def method_id(self, cls: int, name: str, sig: str, *, static: bool) -> int:
        index = _GET_STATIC_METHOD_ID if static else _GET_METHOD_ID
        mid = self.call(
            index,
            _P,
            cls,
            name.encode(),
            sig.encode(),
            argtypes=(_P, ctypes.c_char_p, ctypes.c_char_p),
        )
        if not mid:
            raise RuntimeError(f"нет метода {name}{sig}")
        return mid

    @staticmethod
    def jvalues(*values: int) -> ctypes.Array:
        return (ctypes.c_uint64 * max(1, len(values)))(
            *[v & 0xFFFFFFFFFFFFFFFF for v in values]
        )

    def load_class(self, name: str) -> int:
        """Класс приложения — через ClassLoader контекста, глобальной ссылкой."""
        ctx_cls = self.call(_GET_OBJECT_CLASS, _P, self.context)
        get_loader = self.method_id(
            ctx_cls, "getClassLoader", "()Ljava/lang/ClassLoader;", static=False
        )
        self.delete(ctx_cls)
        loader = self.call(
            _CALL_OBJECT_METHOD_A, _P, self.context, get_loader, self.jvalues()
        )
        loader_cls = self.call(_GET_OBJECT_CLASS, _P, loader)
        load = self.method_id(
            loader_cls,
            "loadClass",
            "(Ljava/lang/String;)Ljava/lang/Class;",
            static=False,
        )
        self.delete(loader_cls)
        jname = self.string(name)
        try:
            cls = self.call(
                _CALL_OBJECT_METHOD_A, _P, loader, load, self.jvalues(jname)
            )
        finally:
            self.delete(jname)
            self.delete(loader)
        global_cls = self.call(_NEW_GLOBAL_REF, _P, cls)
        self.delete(cls)
        return global_cls


class MediaControls:
    """Плашка в шторке. Вне Android и при любой ошибке JNI — ничего не делает."""

    def __init__(self) -> None:
        self._jni: _Jni | None = None
        if not is_android():
            return
        try:
            jni = _Jni()
            cls = jni.load_class(_BRIDGE)
            self._cls = cls
            self._init = jni.method_id(
                cls, "init", "(Landroid/content/Context;)V", static=True
            )
            self._update = jni.method_id(
                cls,
                "update",
                "(Ljava/lang/String;Ljava/lang/String;ZJJLjava/lang/String;Ljava/lang/String;ZI)V",
                static=True,
            )
            self._poll = jni.method_id(cls, "poll", "()J", static=True)
            self._poll_shared = jni.method_id(
                cls, "pollShared", "()Ljava/lang/String;", static=True
            )
            self._share_text = jni.method_id(
                cls, "shareText", "(Ljava/lang/String;Ljava/lang/String;)V", static=True
            )
            self._is_wifi = jni.method_id(cls, "isWifi", "()Z", static=True)
            self._set_eq = jni.method_id(cls, "setEqualizer", "(ZIIIIII)V", static=True)
            self._release = jni.method_id(cls, "release", "()V", static=True)
            self._animators = jni.method_id(cls, "animatorsEnabled", "()Z", static=True)
            jni.call(
                _CALL_STATIC_VOID_METHOD_A,
                None,
                cls,
                self._init,
                jni.jvalues(jni.context),
            )
            self._jni = jni
        except Exception:
            log.exception("Плашка плеера недоступна")

    def update(
        self,
        title: str,
        artist: str,
        playing: bool,
        position_ms: int,
        duration_ms: int,
        cover_path: str = "",
        source: str = "",
        liked: bool = False,
        repeat_mode: int = 0,
    ) -> None:
        """cover_path — файл обложки на диске (Java читает его сама)."""
        jni = self._jni
        if jni is None:
            return
        try:
            strings = [jni.string(s) for s in (title, artist, cover_path, source)]
            jtitle, jartist, jcover, jsource = strings
            try:
                jni.call(
                    _CALL_STATIC_VOID_METHOD_A,
                    None,
                    self._cls,
                    self._update,
                    jni.jvalues(
                        jtitle,
                        jartist,
                        int(playing),
                        position_ms,
                        duration_ms,
                        jcover,
                        jsource,
                        int(liked),
                        repeat_mode,
                    ),
                )
            finally:
                for ref in strings:
                    jni.delete(ref)
        except Exception:
            log.exception("Не удалось обновить плашку")

    def poll(self) -> int:
        jni = self._jni
        if jni is None:
            return NONE
        try:
            return int(
                jni.call(
                    _CALL_STATIC_LONG_METHOD_A,
                    ctypes.c_int64,
                    self._cls,
                    self._poll,
                    jni.jvalues(),
                )
            )
        except Exception:
            log.exception("Не удалось прочитать команды плашки")
            return NONE

    def poll_shared(self) -> str:
        """Следующая ссылка/текст из «Поделиться в Quantis» или пустая строка."""
        jni = self._jni
        if jni is None:
            return ""
        try:
            jstr = jni.call(
                _CALL_STATIC_OBJECT_METHOD_A,
                _P,
                self._cls,
                self._poll_shared,
                jni.jvalues(),
            )
            return jni.read_string(jstr)
        except Exception:
            log.exception("Не удалось прочитать общую ссылку")
            return ""

    def share_text(self, text: str, subject: str = "") -> bool:
        """Открыть системное меню «Поделиться» на Android; False — вне Android."""
        jni = self._jni
        if jni is None or not text:
            return False
        try:
            jtext = jni.string(text)
            jsubject = jni.string(subject)
            try:
                jni.call(
                    _CALL_STATIC_VOID_METHOD_A,
                    None,
                    self._cls,
                    self._share_text,
                    jni.jvalues(jtext, jsubject),
                )
            finally:
                jni.delete(jtext)
                jni.delete(jsubject)
            return True
        except Exception:
            log.exception("Не удалось открыть «Поделиться»")
            return False

    def is_wifi(self) -> bool:
        """True на Wi-Fi (и на компьютере — для отладки)."""
        jni = self._jni
        if jni is None:
            return not is_android()
        try:
            return bool(
                jni.call(
                    _CALL_STATIC_BOOLEAN_METHOD_A,
                    ctypes.c_ubyte,
                    self._cls,
                    self._is_wifi,
                    jni.jvalues(),
                )
            )
        except Exception:
            log.exception("Не удалось проверить Wi-Fi")
            return False

    def set_equalizer(
        self, enabled: bool, bands_mb: list[int], bass_strength: int = 0
    ) -> None:
        """Применить 5-полосный эквалайзер (миллибелы) и BassBoost (0..1000)."""
        jni = self._jni
        if jni is None:
            return
        vals = (list(bands_mb) + [0, 0, 0, 0, 0])[:5]
        try:
            jni.call(
                _CALL_STATIC_VOID_METHOD_A,
                None,
                self._cls,
                self._set_eq,
                jni.jvalues(
                    int(bool(enabled)),
                    int(vals[0]),
                    int(vals[1]),
                    int(vals[2]),
                    int(vals[3]),
                    int(vals[4]),
                    int(bass_strength),
                ),
            )
        except Exception:
            log.exception("Не удалось применить эквалайзер")

    def animations_enabled(self) -> bool:
        """False — в системе выключены анимации: пластинка и аврора стоят."""
        jni = self._jni
        if jni is None:
            return True
        try:
            return bool(
                jni.call(
                    _CALL_STATIC_BOOLEAN_METHOD_A,
                    ctypes.c_ubyte,
                    self._cls,
                    self._animators,
                    jni.jvalues(),
                )
            )
        except Exception:
            log.exception("Не удалось узнать, включены ли анимации")
            return True

    def release(self) -> None:
        jni = self._jni
        if jni is None:
            return
        try:
            jni.call(
                _CALL_STATIC_VOID_METHOD_A,
                None,
                self._cls,
                self._release,
                jni.jvalues(),
            )
        except Exception:
            log.exception("Не удалось убрать плашку")
