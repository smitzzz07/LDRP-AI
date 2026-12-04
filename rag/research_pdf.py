"""Extract the supplied institutional research PDFs without flattening tables."""

import re

import pymupdf


RESEARCH_TITLES = {
    "LDRP_AI_Deep_Knowledge_Base.pdf": "LDRP-ITR institutional research",
    "LDRP_MCA_Department_Deep_Knowledge_Base.pdf": "LDRP-ITR MCA department research",
    "LDRP_Sports_NCC_NSS_Campus_Activities.pdf": "LDRP-ITR sports, NCC, NSS and campus activities",
}
RESEARCH_COLLECTION = "institutional_research"
_SOURCE_ENTRY = re.compile(r"^[SMA]\d{2}\s*[|—:]")
_CHUNK_LIMIT = 1020


def _units(page):
    blocks = page.get_text("dict", sort=True, flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    for block in blocks:
        lines = block["lines"]
        spans = [span for line in lines for span in line["spans"]]
        if not spans:
            continue
        columns = {}
        for line in lines:
            left = round(line["bbox"][0])
            words = "".join(span["text"] for span in line["spans"]).strip()
            if words:
                columns.setdefault(left, []).append(words)
        is_table = len(columns) > 1 and max(columns) - min(columns) >= 24
        joiner = " | " if is_table else " "
        text = joiner.join(" ".join(parts) for parts in columns.values())
        if not text or "Research snapshot" in text and block["bbox"][1] > page.rect.height - 62:
            continue
        if _SOURCE_ENTRY.match(text):
            continue
        bold = all("Bold" in span["font"] for span in spans)
        if is_table:
            yield "table_header" if bold else "table_row", text
        elif bold and spans[0]["size"] >= 11:
            yield "heading", text
        else:
            yield "text", text


def _page_chunks(page):
    section = ""
    table_header = ""
    body = []
    for kind, text in _units(page):
        if kind == "heading":
            if body:
                yield section, "\n".join(body)
            section, table_header, body = text, "", []
            continue
        if kind == "table_header":
            table_header = text
        if body and sum(len(line) + 1 for line in body) + len(text) > _CHUNK_LIMIT:
            yield section, "\n".join(body)
            body = [table_header] if kind == "table_row" and table_header else []
        body.append(text)
    if body:
        yield section, "\n".join(body)


def research_chunks(path, start_id):
    title = RESEARCH_TITLES[path.name]
    chunks = []
    with pymupdf.open(path) as document:
        for page in document:
            page_number = page.number + 1
            for section, body in _page_chunks(page):
                heading = f"{title} | {section}" if section else title
                chunks.append({
                    "chunk_id": start_id + len(chunks),
                    "text": f"{heading}\n{body}",
                    "metadata": {
                        "source": path.name,
                        "source_type": "pdf",
                        "title": title,
                        "section": section,
                        "page": page_number,
                        "collection": RESEARCH_COLLECTION,
                    },
                })
    if not chunks:
        raise ValueError(f"No text extracted from {path.name}.")
    return chunks, start_id + len(chunks)
