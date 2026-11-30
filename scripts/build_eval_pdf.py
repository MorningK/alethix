"""从 tests/eval/corpus/*.source.md 生成最小可解析 PDF 语料。

仅用于 M5 评测语料准备，不依赖第三方 PDF 生成库。
"""

from __future__ import annotations

from pathlib import Path


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(source: Path, target: Path) -> None:
    lines = source.read_text(encoding="utf-8").splitlines()
    commands = ["BT", "/F1 10 Tf", "14 TL", "60 760 Td"]
    for line in lines[:48]:
        commands.append(f"({_escape(line[:110])}) Tj")
        commands.append("T*")
    commands.append("ET")
    stream = "\n".join(commands).encode("latin-1", "replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]

    output = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")

    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    target.write_bytes(output)


def main() -> None:
    corpus_dir = Path(__file__).resolve().parents[1] / "tests" / "eval" / "corpus"
    for source in sorted(corpus_dir.glob("*.source.md")):
        target = corpus_dir / f"{source.name.removesuffix('.source.md')}.pdf"
        build_pdf(source, target)
        print(f"generated {target.name}")


if __name__ == "__main__":
    main()
