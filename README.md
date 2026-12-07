# Document Anonymizer v1.0.0

Локальное обезличивание PDF-документов: подписи, ФИО, названия организаций и их реквизиты, города и улицы закрашиваются белым (пустые места).

## Возможности

1. **Открыть PDF** → выбрать, что закрашивать (ФИО, организации, реквизиты, города, улицы, подписи) → нажать «Обезличить».
2. **Сохранить на устройство** (Downloads) и **поделиться** (Android — системный Share, Windows — открыть папку).
3. **Локальный ИИ, офлайн**: встроенный движок (правила + словари + контекстный скоринг) работает без интернета. Если положить ONNX-модель в `models/ner.onnx`, движок автоматически использует нейросетевой инференс на устройстве.

## Скачать (релиз v1.0.0)

- **Windows:** `DocumentAnonymizer.exe` — двойной клик, установка не нужна.
- **Android:** `*.apk` — разрешить установку из неизвестных источников и установить.

Релиз: https://github.com/dvp1217/Document-anonymization/releases/tag/v1.0.0

## Запуск из исходников

```bash
pip install -r requirements.txt
python main.py
```

## Сборка

- Windows EXE: `pyinstaller --onefile --windowed --name DocumentAnonymizer main.py`
- Android APK: `buildozer android debug` (требуется Android SDK + JDK 17)

Сборка выполняется автоматически в GitHub Actions при пуше тега `v*`.

## Структура

```
main.py                  — интерфейс (Kivy, Windows + Android)
anonymizer/
  detector.py            — поиск ФИО/организаций/реквизитов/городов/улиц/подписей
  ai_engine.py           — локальный ИИ (ONNX + встроенный офлайн-движок)
  pdf_processor.py       — закрашивание PDF (PyMuPDF / pypdf fallback)
  dictionaries.py        — словари городов, улиц, организаций
models/                  — опциональная ONNX-модель NER (ner.onnx)
buildozer.spec           — конфигурация Android
DocumentAnonymizer.spec  — конфигурация PyInstaller (Windows)
.github/workflows/build.yml — CI: EXE + APK + релиз
```

## Приватность

Все данные обрабатываются локально на вашем устройстве. Никакие документы не отправляются в интернет.
