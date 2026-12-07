[app]
title = Document Anonymizer
package.name = documentanonymizer
package.domain = org.anonymizer
source.dir = .
source.include_exts = py,png,jpg,txt,md,onnx
version = 1.0.0
requirements = python3,kivy==2.3.2,plyer==2.1.0,pillow,pypdf,pdfminer.six,pypdfium2
orientation = portrait
fullscreen = 0
icon.filename = %(source.dir)s/assets/icon.png
# Имя и пакет
android.package_name = org.anonymizer.documentanonymizer
# minSdk 23 — под совпадающие теги колёс pypdfium2 (android_23_*)
android.minapi = 23
android.api = 34
android.ndk = 28c
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
# SDK предустановлено в CI (pre-seed): буилдозер не должен тянуть
# несуществующую preview-версию build-tools (38.0.0rc1)
android.skip_update = True
# PyMuPDF не собирается через python-for-android в v1.0.0 — используется
# pypdfium2 (растеризация) либо оверлей pdfminer.six+pypdf (чистые колёса).
# На Windows/Linux PyMuPDF доступен.

[buildozer]
log_level = 2
warn_on_root = 1
