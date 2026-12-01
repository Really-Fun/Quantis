#!/usr/bin/env bash
# Подпись APK релизным ключом: ./sign_apk.sh <in.apk> <out.apk>
#
# build_apk.sh собирает debug-APK, подписанный отладочным ключом той машины,
# где шла сборка (в CI — каждый раз новым). Такие APK не ставятся поверх
# друг друга. Релизный ключ один на все версии: только APK, подписанные им,
# обновляются без удаления приложения (и без потери входа и скачанного).
#
# Ключ — переменные окружения:
#   QUANTIS_KEYSTORE           путь к .jks (PKCS12)
#   QUANTIS_KEYSTORE_PASSWORD  пароль хранилища (и ключа)
#   QUANTIS_KEY_ALIAS          псевдоним ключа (по умолчанию quantis)
set -euo pipefail

IN="${1:?нужен входной APK}"
OUT="${2:?нужен путь для подписанного APK}"
: "${QUANTIS_KEYSTORE:?не задан QUANTIS_KEYSTORE}"
: "${QUANTIS_KEYSTORE_PASSWORD:?не задан QUANTIS_KEYSTORE_PASSWORD}"
ALIAS="${QUANTIS_KEY_ALIAS:-quantis}"

CACHE="${PYSIDE_ANDROID_CACHE:-$HOME/.pyside6_android_deploy}"
SDK="${ANDROID_SDK:-$CACHE/android-sdk}"
TOOLS="$(find "$SDK/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -1)"
[[ -x "$TOOLS/apksigner" ]] || { echo "нет apksigner в $SDK/build-tools" >&2; exit 1; }

# Выравнивание до подписи: после подписи APK менять нельзя.
TMP="$(mktemp --suffix=.apk)"
trap 'rm -f "$TMP"' EXIT
"$TOOLS/zipalign" -P 16 -f 4 "$IN" "$TMP"
"$TOOLS/apksigner" sign \
    --ks "$QUANTIS_KEYSTORE" --ks-key-alias "$ALIAS" \
    --ks-pass env:QUANTIS_KEYSTORE_PASSWORD --key-pass env:QUANTIS_KEYSTORE_PASSWORD \
    --out "$OUT" "$TMP"
rm -f "$OUT.idsig"
"$TOOLS/apksigner" verify --print-certs "$OUT" | grep -E "certificate (DN|SHA-256 digest):"
