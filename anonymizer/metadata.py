# -*- coding: utf-8 -*-
"""Очистка скрытых данных PDF: метаданные, XMP, вложения, закладки, комментарии.

Даже если весь видимый текст закрашен, ФИО автора часто остаётся в полях
Author/Creator, в XMP, в закладках и в комментариях. Этот модуль убирает их.

Подключение (PyMuPDF), перед doc.save(...):

    from anonymizer.metadata import scrub_fitz_document
    report = scrub_fitz_document(doc)
    doc.save(out_path, garbage=4, deflate=True, clean=True)

Fallback pypdf:  from anonymizer.metadata import scrub_pypdf_writer; scrub_pypdf_writer(writer)
"""

_WIDGET_TYPE = 19  # PDF_ANNOT_WIDGET: поля форм не удаляем


def scrub_fitz_document(doc, remove_bookmarks=True, remove_attachments=True,
                        remove_annotations=True):
    """Очистить открытый fitz.Document на месте. Возвращает словарь-отчёт."""
    report = {"metadata": False, "xmp": False, "attachments": 0,
              "bookmarks": False, "annotations": 0}
    try:
        doc.set_metadata({})
        report["metadata"] = True
    except Exception:
        pass
    try:
        doc.del_xml_metadata()
        report["xmp"] = True
    except Exception:
        pass
    if remove_attachments:
        try:
            for name in list(doc.embfile_names()):
                doc.embfile_del(name)
                report["attachments"] += 1
        except Exception:
            pass
    if remove_bookmarks:
        try:
            if doc.get_toc():
                doc.set_toc([])
                report["bookmarks"] = True
        except Exception:
            pass
    if remove_annotations:
        try:
            for page in doc:
                for annot in list(page.annots() or []):
                    try:
                        if annot.type[0] == _WIDGET_TYPE:
                            continue
                        page.delete_annot(annot)
                        report["annotations"] += 1
                    except Exception:
                        continue
        except Exception:
            pass
    return report


def scrub_pypdf_writer(writer):
    """Очистить метаданные у pypdf.PdfWriter (fallback-бэкенд, Android)."""
    try:
        writer.add_metadata({
            "/Author": "", "/Creator": "", "/Producer": "",
            "/Title": "", "/Subject": "", "/Keywords": "",
        })
        return True
    except Exception:
        return False
