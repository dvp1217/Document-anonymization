[app]
title = Document Anonymizer
package.name = documentanonymizer
package.domain = org.anonymizer
source.dir = .
source.include_exts = py,png,jpg,txt,md,onnx
version = 1.0.0
requirements = python3,kivy==2.3.2,plyer==2.1.0,pillow,pypdf,reportlab
orientation = portrait
fullscreen = 0
icon.filename = %(source.dir)s/assets/icon.png
# Имя и пакет
android.package_name = org.anonymizer.documentanonymizer
android.accept_sdk_license = True
android.api = 34
android.minapi = 24
android.ndk = 25b
# PyMuPDF не собирается через python-for-android в v1.0.0 — используется
# fallback pypdf+reportlab (чистый Python). На Windows/Linux PyMuPDF доступен.

[buildozer]
log_level = 2
warn_on_root = 1
