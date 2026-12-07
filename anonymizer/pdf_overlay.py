# -*- coding: utf-8 -*-
"""Оверлей белых прямоугольников в PDF без внешних зависимостей.

Генерирует минимальный валидный PDF с белыми прямоугольниками (векторные
операции, без шрифтов) и объединяет его с оригиналом через pypdf.
Используется как fallback-путь (Android), где нет PyMuPDF/reportlab.
"""
import io


def build_overlay_pdf(rects, width, height) -> bytes:
    """rects: list of (x, y, w, h) в пользовательских координатах PDF (0,0 — слева снизу)."""
    content = "1 1 1 rg\n"
    for x, y, w, h in rects:
        content += f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re f\n"
    content_bytes = content.encode("ascii")

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] "
         f"/Contents 4 0 R >>").encode("ascii"),
        b"<< /Length " + str(len(content_bytes)).encode() + b" >>\nstream\n" + content_bytes + b"endstream",
    ]

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(str(i).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
    xref_pos = out.tell()
    n = len(objs) + 1
    out.write(f"xref\n0 {n}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {n} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return out.getvalue()
