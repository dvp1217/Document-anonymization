[app]
title = Document Anonymizer
package.name = documentanonymizer
package.domain = org.anonymizer
source.dir = .
source.include_exts = py,png,jpg,txt,md,onnx
version = 1.0.10
requirements = python3,kivy,plyer,pillow,pypdf,pdfminer.six,https://files.pythonhosted.org/packages/d2/0d/07ab8eb9b7015274353eac2add4067bde1ab1b51912bbae505392905eedd/charset_normalizer-3.5.3-py3-none-any.whl,cryptography,certifi
orientation = portrait
fullscreen = 0
icon.filename = %(source.dir)s/assets/icon.png
# Имя и пакет
android.package_name = org.anonymizer.documentanonymizer
# python-for-android v2024.01.21: Python 3.11.5 + Kivy 2.3.0 (стабильная связка,
# собирается на API 23; у Python 3.14 из p4a 2026.5.9 нет preadv/pwritev на API 23)
p4a.branch = v2024.01.21
# minSdk 23 — под Kivy/SDL2 и openssl (cryptography)
android.minapi = 23
android.api = 34
android.ndk = 25b
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
# SDK предустановлено в CI (pre-seed): буилдозер не должен тянуть
# несуществующую preview-версию build-tools (38.0.0rc1)
android.skip_update = True
# PyMuPDF не собирается через python-for-android; используется
# pdfminer.six (чистый Python, детектор) + pypdf (оверлей) + charset-normalizer.
# charset-normalizer указан прямой ссылкой на pure-python колесо (py3-none-any):
# иначе p4a ставит manylinux-колесо с x86_64 .so, и APK падает с dlopen EM_X86_64 vs EM_AARCH64.
# certifi — корневые CA для проверки https (без них urllib падает с CERTIFICATE_VERIFY_FAILED).
# Internet — для проверки/загрузки обновлений (неблокирующая операция); WAKE_LOCK добавит SDL сам.
android.permissions = INTERNET,REQUEST_INSTALL_PACKAGES,WAKE_LOCK
# cryptography ставится штатным рецептом p4a (openssl). pypdfium2 НЕ ставим:
# колёса в APK попадут manylinux x86_64 — native lib для ARM-Android оттуда не загрузится.
# На Windows/Linux PyMuPDF доступен.

[buildozer]
log_level = 2
warn_on_root = 1
