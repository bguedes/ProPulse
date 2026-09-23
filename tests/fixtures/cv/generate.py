"""Regenerate the synthetic CV fixtures of the persona "Alex Example".

Run ``uv run python -m tests.fixtures.cv.generate`` from the repository root. The files are
committed; no real person's CV is ever stored in the repository.
"""

from pathlib import Path
from typing import Final

import docx

from tests.fixtures.cv.persona import (
    CERTIFICATIONS,
    EDUCATION,
    EXPERIENCE,
    HEADER,
    LANGUAGES,
    SUMMARY,
)

HERE: Final = Path(__file__).resolve().parent


def build_docx(path: Path) -> None:
    """Write the persona's CV as a DOCX, the languages in a table."""
    document = docx.Document()
    for line in HEADER:
        document.add_paragraph(line)
    document.add_heading("Summary", level=1)
    document.add_paragraph(" ".join(SUMMARY))
    document.add_heading("Experience", level=1)
    for employer, role, period, technologies, bullets in EXPERIENCE:
        document.add_paragraph(f"{role} – {employer}")
        document.add_paragraph(period)
        document.add_paragraph("Technologies: " + ", ".join(technologies))
        for bullet in bullets:
            document.add_paragraph(f"• {bullet}")
    document.add_heading("Education", level=1)
    for title, issuer, period in EDUCATION:
        document.add_paragraph(f"{title}, {issuer}, {period}")
    document.add_heading("Certifications", level=1)
    for title, issuer, period in CERTIFICATIONS:
        document.add_paragraph(f"{title}, {issuer}, {period}")
    document.add_heading("Languages", level=1)
    table = document.add_table(rows=len(LANGUAGES), cols=2)
    for row, (name, level) in zip(table.rows, LANGUAGES, strict=True):
        row.cells[0].text = name
        row.cells[1].text = level
    document.save(str(path))


def _pdf_lines() -> list[str]:
    lines = [*HEADER, "Summary", *SUMMARY, "Experience"]
    for employer, role, period, technologies, bullets in EXPERIENCE:
        lines.extend([f"{role} - {employer}", period, "Technologies: " + ", ".join(technologies)])
        lines.extend(f"- {bullet}" for bullet in bullets)
    lines.append("Education")
    lines.extend(", ".join(item) for item in EDUCATION)
    lines.append("Certifications")
    lines.extend(", ".join(item) for item in CERTIFICATIONS)
    lines.append("Languages")
    lines.extend(f"{name}: {level}" for name, level in LANGUAGES)
    return lines


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(path: Path) -> None:
    """Write the persona's CV as a one-page PDF with a Helvetica text stream."""
    body = ["BT", "/F1 10 Tf", "14 TL", "50 800 Td"]
    body.extend(f"({_escape(line)}) Tj T*" for line in _pdf_lines())
    body.append("ET")
    stream = "\n".join(body).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))


if __name__ == "__main__":
    build_docx(HERE / "alex_example.docx")
    build_pdf(HERE / "alex_example.pdf")
