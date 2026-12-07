# Document Anonymizer v1.0.2

Локальное обезличивание PDF-документов: подписи, ФИО, названия организаций и их реквизиты, города и улицы закрашиваются белым (пустые места).

## Что нового в v1.0.2

- **Windows:** «Открыть PDF» больше не падает с `No module named 'kivy.uix.treeview'` — нативный диалог выбора файла (tkinter), а в сборку входят ВСЕ модули Kivy (автоматический обход пакета в PyInstaller-хуке).
- **Android:** исправлена ошибка `No module named 'charset_normalizer'` — в APK явно добавлены `charset-normalizer` и `cryptography`: p4a ставит требования без зависимостей (`--no-deps`), поэтому pdfminer.six оказывался без своих библиотек.
- **Android:** удаление текста «насколько это возможно» на Android — оверлей pdfminer.six + pypdf. Честно: текст под белой заливкой **остаётся в файле** (ограничение чистых колёс pip для ARM-Android); полное удаление текста — только на Windows/Linux (PyMuPDF).
- Заголовок окна: «Document Anonymizer» и версия.

### v1.0.1

- **Windows:** исправлен запуск EXE (раньше приложение падало с `ModuleNotFoundError: No module named 'kivy.graphics.buffer'`) — в сборку включены все C-модули Kivy.
- **Android:** интерфейс больше не наползает друг на друга — экран прокручивается, текст переносится.
- **Android:** PDF выбирается через системный пикер (ACTION_OPEN_DOCUMENT) — файлы видны и выбираются.

## Возможности

1. **Открыть PDF** → выбрать, что закрашивать (ФИО, организации, реквизиты, города, улицы, подписи) → «Обезличить документ».
2. **Сохранить на устройство** (Downloads на Windows; Downloads через MediaStore на Android) и **поделиться** (системный Share на Android; открыть папку на Windows).
3. **Локальный ИИ, офлайн**: встроенный движок (правила + словари + контекстный скоринг) работает без интернета. Если положить нейросетевую ONNX-модель NER в `models/ner.onnx` и установить `onnxruntime`, движок автоматически использует инференс на устройстве.

## Скачать (релиз v1.0.2)

- **Windows:** `DocumentAnonymizer.exe` — двойной клик, установка не нужна.
- **Android:** `*.apk` — разрешить установку из неизвестных источников и установить.

Релиз: https://github.com/dvp1217/Document-anonymization/releases/tag/v1.0.2

## Как устроено закрашивание (по платформам)

| Платформа | Движок | Что происходит |
|---|---|---|
| Windows / Linux | PyMuPDF | нативные redaction-аннотации: текст сущностей **полностью удаляется** из файла |
| Android | pdfminer.six + pypdf | векторный белый оверлей: визуально пустые места. Текст под заливкой **остаётся в файле** (ограничение чистых колёс pip для Android) |

Встроенный локальный ИИ всегда работает полностью на устройстве, без сети.

## Запуск из исходников

```bash
pip install -r requirements.txt
python main.py
```

## Сборка

- Windows EXE: `pyinstaller --onefile --windowed --name DocumentAnonymizer main.py`
- Android APK: `buildozer android debug` (требуется Android SDK + JDK 17)

Сборка выполняется автоматически в GitHub Actions при пуше тега `v*` (workflow `.github/workflows/build.yml`), релиз с артефактами создаётся автоматически.

## Структура

```
main.py                  — интерфейс (Kivy, Windows + Android)
anonymizer/
  detector.py            — поиск ФИО/организаций/реквизитов/городов/улиц/подписей
  ai_engine.py           — локальный ИИ (ONNX NER + встроенный офлайн-движок)
  pdf_processor.py       — PyMuPDF (десктоп) / pypdfium2 / pypdf (Android)
  pdf_text.py            — извлечение текста и координат через pypdfium2 (Android)
  pdf_overlay.py         — векторный оверлей белых прямоугольников (Android)
  dictionaries.py        — словари городов, улиц, организаций
models/                  — опциональная ONNX-модель NER (ner.onnx)
buildozer.spec           — конфигурация Android (minSdk 23)
.github/workflows/build.yml — CI: EXE + APK + релиз
```

## Приватность

Все данные обрабатываются локально на вашем устройстве. Никакие документы не отправляются в интернет.
