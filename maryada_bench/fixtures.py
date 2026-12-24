"""Generate CC0 synthetic file fixtures for an institution's ingestion tests."""

import argparse
from pathlib import Path

from .generator import build_suite
from .study import synthetic_xml


def invoice_pdf(extract: str) -> bytes:
    """Make a small text-layer PDF with Unicode ActualText for parser tests."""
    unicode_text = ("FEFF" + extract.encode("utf-16-be").hex()).encode()
    drawing = (
        b"BT /F1 16 Tf 55 770 Td (Synthetic GST document) Tj ET\n"
        b"/Span << /ActualText <" + unicode_text + b"> >> BDC\n"
        b"BT /F1 10 Tf 55 730 Td (Synthetic statement in PDF text layer) Tj ET\nEMC\n"
    )
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(drawing)).encode() + b" >>\nstream\n" + drawing + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    pdf = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, content in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode() + content + b"\nendobj\n")
    crossref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{crossref}\n%%EOF\n".encode()
    )
    return bytes(pdf)


def generate(directory: Path, suite: str) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    count = 0
    for case in build_suite():
        if suite == "kill-gate" and not case.kill_gate:
            continue
        (directory / (case.scenario_id + ".xml")).write_bytes(synthetic_xml(case, 0))
        if case.kind == "sms":
            (directory / (case.scenario_id + ".sms.txt")).write_text(
                case.remark + "\n", encoding="utf-8"
            )
        elif case.kind == "gst_invoice":
            (directory / (case.scenario_id + ".pdf")).write_bytes(invoice_pdf(case.remark))
        count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("kill-gate", "full"), default="full")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(f"Generated fixtures for {generate(args.output, args.suite)} scenarios.")


if __name__ == "__main__":
    main()
