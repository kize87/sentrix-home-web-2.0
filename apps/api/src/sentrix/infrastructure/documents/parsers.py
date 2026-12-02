from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import TypeAlias
from xml.etree import ElementTree

from charset_normalizer import from_bytes

MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_PDF_PAGES = 1000
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DocumentLocator: TypeAlias = dict[str, int | str]
DocumentRecord: TypeAlias = tuple[str, str, int | None, str, DocumentLocator, float]


class DocumentFormatError(ValueError):
    """The upload is unsupported or its declared format does not match its bytes."""


class DeterministicDocumentParser:
    """Parse TXT, DOCX and text-bearing PDF without generating model-authored facts."""

    def read_text(self, path: Path, file_name: str, content_type: str | None) -> str:
        # The original asset remains byte-for-byte intact. The observation is a text projection.
        if path.stat().st_size > 50 * 1024 * 1024:
            raise DocumentFormatError("文档超过 50 MiB 限制")
        suffix = Path(file_name).suffix.lower()
        if suffix == ".doc":
            raise DocumentFormatError("旧式 .doc 暂不支持，请先转换为 .docx")
        if suffix not in {".txt", ".docx", ".pdf"}:
            raise DocumentFormatError(f"不支持的文档格式: {suffix or '无扩展名'}")
        raw = path.read_bytes()
        self._validate_signature(suffix, raw, content_type)
        if suffix == ".txt":
            records = self._txt(raw)
        elif suffix == ".docx":
            records = self._docx(path)
        else:
            records = self._pdf(path)
        text = "\n\n".join(record[1] for record in records if record[1].strip())
        if not text:
            raise DocumentFormatError("文档没有可索引文字")
        return text

    @staticmethod
    def _validate_signature(suffix: str, raw: bytes, content_type: str | None) -> None:
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        allowed = {
            ".txt": {"", "text/plain", "application/octet-stream"},
            ".docx": {
                "",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/octet-stream",
                "application/zip",
            },
            ".pdf": {"", "application/pdf", "application/octet-stream"},
        }[suffix]
        if mime not in allowed:
            raise DocumentFormatError(f"MIME 与 {suffix} 不一致: {mime}")
        if suffix == ".pdf" and not raw.startswith(b"%PDF-"):
            raise DocumentFormatError("PDF 文件签名无效")
        if suffix == ".docx" and not raw.startswith(b"PK"):
            raise DocumentFormatError("DOCX 文件签名无效")

    @staticmethod
    def _txt(raw: bytes) -> list[DocumentRecord]:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        elif raw.startswith(b"\xef\xbb\xbf"):
            text = raw.decode("utf-8-sig")
        else:
            match = from_bytes(raw).best()
            if match is None or (match.percent_chaos or 0) > 20:
                raise DocumentFormatError("无法可靠识别 TXT 编码")
            text = str(match)
        records: list[DocumentRecord] = []
        paragraph: list[str] = []
        offset = 0
        start_line = 1
        start_offset = 0
        lines = text.splitlines(keepends=True)
        for line_no, line in enumerate(lines, 1):
            clean = line.strip()
            if clean:
                if not paragraph:
                    start_line = line_no
                    start_offset = offset
                paragraph.append(clean)
            elif paragraph:
                value = "\n".join(paragraph)
                records.append(
                    (
                        "paragraph",
                        value,
                        None,
                        "",
                        {
                            "line_start": start_line,
                            "line_end": line_no - 1,
                            "char_start": start_offset,
                            "char_end": offset,
                        },
                        1.0,
                    )
                )
                paragraph = []
            offset += len(line)
        if paragraph:
            records.append(
                (
                    "paragraph",
                    "\n".join(paragraph),
                    None,
                    "",
                    {
                        "line_start": start_line,
                        "line_end": len(lines),
                        "char_start": start_offset,
                        "char_end": len(text),
                    },
                    1.0,
                )
            )
        return records

    @staticmethod
    def _docx(path: Path) -> list[DocumentRecord]:
        try:
            with zipfile.ZipFile(path) as archive:
                if sum(item.file_size for item in archive.infolist()) > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise DocumentFormatError("DOCX 解压后超过 100 MiB 限制")
                if (
                    "word/document.xml" not in archive.namelist()
                    or "[Content_Types].xml" not in archive.namelist()
                ):
                    raise DocumentFormatError("DOCX 包缺少必要结构")
                root = ElementTree.fromstring(archive.read("word/document.xml"))
        except (zipfile.BadZipFile, ElementTree.ParseError) as error:
            raise DocumentFormatError(f"DOCX 解析失败: {error}") from error
        body = root.find(f"{_W}body")
        records: list[DocumentRecord] = []
        section, paragraph_index, table_index = "", 0, 0
        if body is None:
            return records
        for child in body:
            if child.tag == f"{_W}p":
                text = "".join(node.text or "" for node in child.iter(f"{_W}t")).strip()
                if not text:
                    paragraph_index += 1
                    continue
                style_node = child.find(f"{_W}pPr/{_W}pStyle")
                style = style_node.get(f"{_W}val", "") if style_node is not None else ""
                kind = "heading" if style.lower().startswith("heading") else "paragraph"
                if kind == "heading":
                    section = text
                records.append(
                    (kind, text, None, section, {"paragraph": paragraph_index, "style": style}, 1.0)
                )
                paragraph_index += 1
            elif child.tag == f"{_W}tbl":
                rows = []
                for row in child.findall(f"{_W}tr"):
                    cells = [
                        "".join(n.text or "" for n in cell.iter(f"{_W}t")).strip()
                        for cell in row.findall(f"{_W}tc")
                    ]
                    if any(cells):
                        rows.append("\t".join(cells))
                if rows:
                    records.append(("table", "\n".join(rows), None, section, {"table": table_index}, 1.0))
                table_index += 1
        return records

    @staticmethod
    def _pdf(path: Path) -> list[DocumentRecord]:
        try:
            from pypdf import PdfReader
        except ImportError as error:
            raise DocumentFormatError("PDF 解析依赖 pypdf 未安装") from error
        try:
            reader = PdfReader(path)
            if len(reader.pages) > MAX_PDF_PAGES:
                raise DocumentFormatError("PDF 超过 1000 页限制")
            records: list[DocumentRecord] = []
            for page_no, page in enumerate(reader.pages, 1):
                # PDF text streams may carry NUL/control glyph codes.  SQLite can
                # store them, but its CLI and some FTS consumers treat NUL as a
                # string terminator, making later pages appear to disappear.
                text = _remove_control_characters(page.extract_text() or "")
                blocks = [re.sub(r"\s+", " ", block).strip() for block in re.split(r"\n\s*\n", text)]
                for block_no, block in enumerate(blocks):
                    if block:
                        records.append(
                            ("paragraph", block, page_no, "", {"page": page_no, "block": block_no}, 1.0)
                        )
            # 一些中文 PDF 视觉上可读，但嵌入子集字体没有正确 ToUnicode 映射。
            # pypdf 会“成功”返回藏文/阿拉伯文等乱码，于是不能仅以 records 是否为空
            # 决定是否 OCR。对明显的这类乱码，页面 OCR 才是可检索文本的权威投影。
            if not records or DeterministicDocumentParser._pdf_text_is_garbled(records):
                ocr_records = DeterministicDocumentParser._ocr_pdf_pages(path)
                return ocr_records
            return records
        except Exception as error:
            raise DocumentFormatError(f"PDF 解析失败: {error}") from error

    @staticmethod
    def _pdf_text_is_garbled(records: Sequence[DocumentRecord]) -> bool:
        """Detect common broken CJK font maps without treating ordinary text as bad.

        The broken Chinese font map observed in imported PDFs yields dense
        Devanagari/Tibetan-like code points while containing almost no Han
        characters.  Arabic is intentionally excluded here so a legitimate
        Arabic document is not sent to the Chinese OCR fallback.
        """
        text = " ".join(record[1] for record in records)
        if len(text) < 40:
            return False
        han = sum("\u4e00" <= character <= "\u9fff" for character in text)
        suspicious = sum("\u0900" <= character <= "\u0fff" for character in text)
        return suspicious >= 24 and suspicious > max(24, han * 3)

    @staticmethod
    def _ocr_pdf_pages(path: Path) -> list[DocumentRecord]:
        """Render image-only PDF pages locally and OCR them with explicit provenance."""
        try:
            import pypdfium2 as pdfium
            import pytesseract
        except ImportError as error:
            raise DocumentFormatError("扫描 PDF OCR 依赖未安装") from error
        try:
            document = pdfium.PdfDocument(str(path))
            records: list[DocumentRecord] = []
            for index in range(len(document)):
                page_no = index + 1
                image = document[index].render(scale=2.0).to_pil()
                text = pytesseract.image_to_string(image, lang="chi_sim+eng", config="--psm 6")
                clean = re.sub(r"\s+", " ", text).strip()
                if clean:
                    records.append(
                        (
                            "ocr_paragraph",
                            clean,
                            page_no,
                            "",
                            {"page": page_no, "source": "ocr_fallback"},
                            0.82,
                        )
                    )
            return records
        except Exception as error:
            raise DocumentFormatError(f"扫描 PDF OCR 失败: {error}") from error


def _remove_control_characters(text: str) -> str:
    """Drop non-printing controls while retaining ordinary whitespace."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
