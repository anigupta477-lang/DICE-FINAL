//! Pure-Rust OOXML (`.docx`) generator for DICE research reports.
//!
//! Produces a valid PKZIP (`STORE`) archive containing the 5 UTF-8 XML parts
//! required for a WordprocessingML document with zero extra crate dependencies.

use crate::protocol::{
    CitationItem, HighlightItem, NoteItem, Research, SourceItem, SourceStatus, ValidationStatus,
};
use std::fmt::Write as _;

const CRC32_TABLE: [u32; 256] = {
    let mut table = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut crc = i as u32;
        let mut j = 0;
        while j < 8 {
            crc = if (crc & 1) != 0 {
                (crc >> 1) ^ 0xEDB8_8320
            } else {
                crc >> 1
            };
            j += 1;
        }
        table[i] = crc;
        i += 1;
    }
    table
};

/// Computes the standard IEEE 802.3 CRC-32 checksum (`0xEDB88320`).
pub fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        let idx = ((crc ^ (b as u32)) & 0xFF) as usize;
        crc = CRC32_TABLE[idx] ^ (crc >> 8);
    }
    !crc
}

/// Returns `true` if `c` is a legal XML 1.0 character (excluding C0/DEL control chars
/// other than tab, LF, and CR, and excluding U+FFFE/U+FFFF).
fn is_valid_xml_char(c: char) -> bool {
    matches!(
        c,
        '\t' | '\n' | '\r' | '\u{0020}'..='\u{007E}' | '\u{0080}'..='\u{D7FF}' | '\u{E000}'..='\u{FFFD}' | '\u{10000}'..='\u{10FFFF}'
    )
}

/// Strips invalid XML control characters and escapes `&`, `<`, `>`, `"`, `'`.
pub fn xml_escape(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for c in input.chars() {
        if !is_valid_xml_char(c) {
            continue;
        }
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            _ => out.push(c),
        }
    }
    out
}

/// Builds a valid `.docx` OOXML Word document from `r`.
pub fn build_docx(r: &Research) -> Vec<u8> {
    let content_types = content_types_xml();
    let root_rels = root_rels_xml();
    let doc_rels = document_rels_xml();
    let styles = styles_xml();
    let document = document_xml(r);

    let files: [(&str, &[u8]); 5] = [
        ("[Content_Types].xml", content_types.as_bytes()),
        ("_rels/.rels", root_rels.as_bytes()),
        ("word/_rels/document.xml.rels", doc_rels.as_bytes()),
        ("word/styles.xml", styles.as_bytes()),
        ("word/document.xml", document.as_bytes()),
    ];

    pack_zip_store(&files)
}

fn content_types_xml() -> &'static str {
    concat!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#,
        "\n",
        r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">"#,
        r#"<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>"#,
        r#"<Default Extension="xml" ContentType="application/xml"/>"#,
        r#"<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>"#,
        r#"<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>"#,
        "</Types>\n",
    )
}

fn root_rels_xml() -> &'static str {
    concat!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#,
        "\n",
        r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">"#,
        r#"<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>"#,
        "</Relationships>\n",
    )
}

fn document_rels_xml() -> &'static str {
    concat!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#,
        "\n",
        r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">"#,
        r#"<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>"#,
        "</Relationships>\n",
    )
}

fn styles_xml() -> &'static str {
    concat!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#,
        "\n",
        r#"<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">"#,
        r#"<w:docDefaults><w:rPrDefault><w:rPr>"#,
        r#"<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>"#,
        r#"<w:color w:val="1F2937"/><w:sz w:val="22"/><w:szCs w:val="22"/>"#,
        r#"</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>"#,
        r#"<w:spacing w:after="120" w:line="276" w:lineRule="auto"/>"#,
        r#"</w:pPr></w:pPrDefault></w:docDefaults>"#,
        r#"<w:style w:type="paragraph" w:default="1" w:styleId="Normal">"#,
        r#"<w:name w:val="Normal"/><w:qFormat/>"#,
        r#"<w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr>"#,
        r#"<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:color w:val="1F2937"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr>"#,
        r#"</w:style>"#,
        r#"<w:style w:type="paragraph" w:styleId="Title">"#,
        r#"<w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>"#,
        r#"<w:pPr><w:spacing w:before="0" w:after="140" w:line="260" w:lineRule="auto"/></w:pPr>"#,
        r#"<w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="44"/><w:szCs w:val="44"/></w:rPr>"#,
        r#"</w:style>"#,
        r#"<w:style w:type="paragraph" w:styleId="Heading1">"#,
        r#"<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>"#,
        r#"<w:pPr><w:keepNext/><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="CBD5E1"/></w:pBdr><w:spacing w:before="280" w:after="120"/></w:pPr>"#,
        r#"<w:rPr><w:b/><w:color w:val="1E3A8A"/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>"#,
        r#"</w:style>"#,
        r#"<w:style w:type="paragraph" w:styleId="Quote">"#,
        r#"<w:name w:val="Quote"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>"#,
        r#"<w:pPr><w:pBdr><w:left w:val="single" w:sz="18" w:space="12" w:color="64748B"/></w:pBdr><w:spacing w:before="80" w:after="80"/><w:ind w:left="360" w:right="180"/></w:pPr>"#,
        r#"<w:rPr><w:i/><w:color w:val="334155"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr>"#,
        r#"</w:style>"#,
        "</w:styles>\n",
    )
}

fn source_status_label(status: SourceStatus) -> &'static str {
    match status {
        SourceStatus::Queued => "Queued",
        SourceStatus::Reviewing => "Reviewing",
        SourceStatus::Reviewed => "Reviewed",
        SourceStatus::Skipped => "Skipped",
        SourceStatus::Failed => "Failed",
    }
}

fn validation_status_label(status: ValidationStatus) -> &'static str {
    match status {
        ValidationStatus::Pending => "Pending",
        ValidationStatus::Running => "Running",
        ValidationStatus::Passed => "Passed",
        ValidationStatus::Flagged => "Flagged",
        ValidationStatus::Failed => "Failed",
    }
}

fn document_xml(r: &Research) -> String {
    let mut xml = String::with_capacity(4096);
    xml.push_str(r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#);
    xml.push('\n');
    xml.push_str(r#"<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>"#);

    let title = if r.query.trim().is_empty() {
        "DICE Research Report"
    } else {
        r.query.trim()
    };
    push_styled_para(&mut xml, "Title", title);

    let session_id = r
        .request_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("N/A");
    let meta = format!(
        "Status: {} | Session ID: {} | Validation: {}",
        r.state.label(),
        session_id,
        validation_status_label(r.validation),
    );
    push_styled_runs(&mut xml, "Normal", &[Run::muted(&meta)]);

    if !r.validation_notes.trim().is_empty() {
        let notes_line = format!("Validation Notes: {}", r.validation_notes.trim());
        push_styled_runs(&mut xml, "Normal", &[Run::muted(&notes_line)]);
    }

    if let Some(err) = r.error.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        let err_line = format!("Error: {err}");
        push_styled_runs(&mut xml, "Normal", &[Run::colored(&err_line, "B91C1C")]);
    }

    // Sources
    push_styled_para(&mut xml, "Heading1", "Sources");
    if r.sources.is_empty() {
        push_styled_runs(&mut xml, "Normal", &[Run::muted("No sources discovered.")]);
    } else {
        for (idx, src) in r.sources.iter().enumerate() {
            append_source_para(&mut xml, idx + 1, src);
        }
    }

    // Saved Highlights
    push_styled_para(&mut xml, "Heading1", "Saved Highlights");
    if r.highlights.is_empty() {
        push_styled_runs(&mut xml, "Normal", &[Run::muted("No saved highlights.")]);
    } else {
        for h in &r.highlights {
            append_highlight_paras(&mut xml, h, &r.sources);
        }
    }

    // Notes
    push_styled_para(&mut xml, "Heading1", "Notes");
    if r.notes.is_empty() {
        push_styled_runs(&mut xml, "Normal", &[Run::muted("No saved notes.")]);
    } else {
        for n in &r.notes {
            append_note_para(&mut xml, n, &r.sources, &r.highlights);
        }
    }

    // Citations (only when present)
    if !r.citations.is_empty() {
        push_styled_para(&mut xml, "Heading1", "Citations");
        for (idx, c) in r.citations.iter().enumerate() {
            append_citation_paras(&mut xml, idx + 1, c);
        }
    }

    xml.push_str(
        r#"<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>"#,
    );
    xml.push_str("</w:body></w:document>\n");
    xml
}

struct Run<'a> {
    text: &'a str,
    bold: bool,
    italic: bool,
    color: Option<&'a str>,
    size_half_pts: Option<u16>,
}

impl<'a> Run<'a> {
    fn plain(text: &'a str) -> Self {
        Self { text, bold: false, italic: false, color: None, size_half_pts: None }
    }
    fn bold(text: &'a str) -> Self {
        Self { text, bold: true, italic: false, color: None, size_half_pts: None }
    }
    fn muted(text: &'a str) -> Self {
        Self { text, bold: false, italic: false, color: Some("475569"), size_half_pts: Some(20) }
    }
    fn colored(text: &'a str, hex: &'a str) -> Self {
        Self { text, bold: false, italic: false, color: Some(hex), size_half_pts: None }
    }
}

fn push_styled_para(xml: &mut String, style_id: &str, text: &str) {
    push_styled_runs(xml, style_id, &[Run::plain(text)]);
}

fn push_styled_runs(xml: &mut String, style_id: &str, runs: &[Run<'_>]) {
    let _ = write!(xml, r#"<w:p><w:pPr><w:pStyle w:val="{style_id}"/></w:pPr>"#);
    for r in runs {
        push_run(xml, r);
    }
    xml.push_str("</w:p>");
}

fn push_run(xml: &mut String, r: &Run<'_>) {
    xml.push_str("<w:r>");
    if r.bold || r.italic || r.color.is_some() || r.size_half_pts.is_some() {
        xml.push_str("<w:rPr>");
        if r.bold {
            xml.push_str("<w:b/>");
        }
        if r.italic {
            xml.push_str("<w:i/>");
        }
        if let Some(c) = r.color {
            let _ = write!(xml, r#"<w:color w:val="{c}"/>"#);
        }
        if let Some(sz) = r.size_half_pts {
            let _ = write!(xml, r#"<w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/>"#);
        }
        xml.push_str("</w:rPr>");
    }
    let normalized = r.text.replace("\r\n", "\n").replace('\r', "\n");
    let mut lines = normalized.split('\n').peekable();
    while let Some(line) = lines.next() {
        xml.push_str(r#"<w:t xml:space="preserve">"#);
        xml.push_str(&xml_escape(line));
        xml.push_str("</w:t>");
        if lines.peek().is_some() {
            xml.push_str("<w:br/>");
        }
    }
    xml.push_str("</w:r>");
}

fn append_source_para(xml: &mut String, index: usize, src: &SourceItem) {
    let title = if src.title.trim().is_empty() {
        if src.url.trim().is_empty() { "Untitled source" } else { src.url.trim() }
    } else {
        src.title.trim()
    };
    let head = format!("{index}. {title}");
    let status = format!(" [{}]", source_status_label(src.status));
    let mut runs = vec![Run::bold(&head), Run::muted(&status)];

    let url_part;
    if !src.url.trim().is_empty() {
        url_part = format!(" — {}", src.url.trim());
        runs.push(Run::colored(&url_part, "1D4ED8"));
    }

    let err_part;
    if let Some(err) = src.error.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        err_part = format!(" (Error: {err})");
        runs.push(Run::colored(&err_part, "B91C1C"));
    }

    push_styled_runs(xml, "Normal", &runs);
}

fn append_highlight_paras(xml: &mut String, h: &HighlightItem, sources: &[SourceItem]) {
    let quote = format!("\"{}\"", h.passage.trim());
    push_styled_para(xml, "Quote", &quote);

    let fallback_src = (!h.source_id.is_empty())
        .then(|| sources.iter().find(|s| s.id == h.source_id))
        .flatten();

    let title = if !h.source_title.trim().is_empty() {
        h.source_title.trim()
    } else {
        fallback_src.map(|s| s.title.trim()).unwrap_or("")
    };
    let url = if !h.source_url.trim().is_empty() {
        h.source_url.trim()
    } else {
        fallback_src.map(|s| s.url.trim()).unwrap_or("")
    };

    let attribution = match (title.is_empty(), url.is_empty()) {
        (false, false) => format!("Source: {title} ({url})"),
        (false, true) => format!("Source: {title}"),
        (true, false) => format!("Source: {url}"),
        (true, true) => {
            if h.source_id.trim().is_empty() {
                "Source: Unspecified".to_string()
            } else {
                format!("Source ID: {}", h.source_id.trim())
            }
        }
    };
    push_styled_runs(xml, "Normal", &[Run::muted(&attribution)]);
}

fn append_note_para(
    xml: &mut String,
    n: &NoteItem,
    sources: &[SourceItem],
    highlights: &[HighlightItem],
) {
    let body = format!("- {}", n.text.trim());
    let mut context_parts: Vec<String> = Vec::new();

    if !n.source_id.trim().is_empty() {
        if let Some(src) = sources.iter().find(|s| s.id == n.source_id) {
            let label = if !src.title.trim().is_empty() {
                src.title.trim()
            } else {
                src.url.trim()
            };
            if !src.url.trim().is_empty() && !src.title.trim().is_empty() {
                context_parts.push(format!("Source: {} ({})", src.title.trim(), src.url.trim()));
            } else if !label.is_empty() {
                context_parts.push(format!("Source: {label}"));
            }
        } else {
            context_parts.push(format!("Source ID: {}", n.source_id.trim()));
        }
    }

    if let Some(hid) = n.highlight_id.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        if let Some(hl) = highlights.iter().find(|h| h.id == hid) {
            if context_parts.is_empty() && !hl.source_title.trim().is_empty() {
                context_parts.push(format!("Source: {}", hl.source_title.trim()));
            }
            let snippet: String = hl
                .passage
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .take(60)
                .collect();
            if !snippet.is_empty() {
                context_parts.push(format!("Highlight: \"{snippet}\""));
            }
        } else {
            context_parts.push(format!("Highlight ID: {hid}"));
        }
    }

    if context_parts.is_empty() {
        push_styled_para(xml, "Normal", &body);
    } else {
        let ctx = format!(" [{}]", context_parts.join(" | "));
        push_styled_runs(xml, "Normal", &[Run::plain(&body), Run::muted(&ctx)]);
    }
}

fn append_citation_paras(xml: &mut String, index: usize, c: &CitationItem) {
    let title = if c.title.trim().is_empty() {
        if c.url.trim().is_empty() { "Untitled citation" } else { c.url.trim() }
    } else {
        c.title.trim()
    };
    let head = format!("[{index}] {title}");
    let url_part;
    let mut runs = vec![Run::bold(&head)];
    if !c.url.trim().is_empty() {
        url_part = format!(" — {}", c.url.trim());
        runs.push(Run::colored(&url_part, "1D4ED8"));
    }
    push_styled_runs(xml, "Normal", &runs);

    if let Some(q) = c.quote.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        let quoted = format!("\"{q}\"");
        push_styled_para(xml, "Quote", &quoted);
    }
}

/// Packages `(path, bytes)` entries into a valid PKZIP archive using `STORE` (method 0).
fn pack_zip_store(entries: &[(&str, &[u8])]) -> Vec<u8> {
    const VERSION_NEEDED: u16 = 20;
    const VERSION_MADE_BY: u16 = 20;
    const UTF8_FLAG: u16 = 0x0800;
    const METHOD_STORE: u16 = 0;
    const MOD_TIME: u16 = 0x0000; // 00:00:00
    const MOD_DATE: u16 = 0x0021; // 1980-01-01

    struct CentralEntry<'a> {
        name: &'a [u8],
        crc: u32,
        size: u32,
        offset: u32,
    }

    let mut out = Vec::with_capacity(
        entries
            .iter()
            .map(|(n, d)| 30 + 46 + n.len() * 2 + d.len())
            .sum::<usize>()
            + 22,
    );
    let mut central = Vec::with_capacity(entries.len());

    for &(name_str, data) in entries {
        let name = name_str.as_bytes();
        let crc = crc32(data);
        let size = u32::try_from(data.len()).expect("OOXML entry exceeds 4 GiB ZIP32 limit");
        let name_len = u16::try_from(name.len()).expect("ZIP filename exceeds 64 KiB");
        let offset = u32::try_from(out.len()).expect("ZIP archive exceeds 4 GiB ZIP32 limit");

        // Local file header: PK\x03\x04
        out.extend_from_slice(b"PK\x03\x04");
        out.extend_from_slice(&VERSION_NEEDED.to_le_bytes());
        out.extend_from_slice(&UTF8_FLAG.to_le_bytes());
        out.extend_from_slice(&METHOD_STORE.to_le_bytes());
        out.extend_from_slice(&MOD_TIME.to_le_bytes());
        out.extend_from_slice(&MOD_DATE.to_le_bytes());
        out.extend_from_slice(&crc.to_le_bytes());
        out.extend_from_slice(&size.to_le_bytes());
        out.extend_from_slice(&size.to_le_bytes());
        out.extend_from_slice(&name_len.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // extra field len
        out.extend_from_slice(name);
        out.extend_from_slice(data);

        central.push(CentralEntry { name, crc, size, offset });
    }

    let cd_offset = u32::try_from(out.len()).expect("ZIP central directory offset exceeds 4 GiB");

    for entry in &central {
        let name_len = entry.name.len() as u16;
        // Central directory file header: PK\x01\x02
        out.extend_from_slice(b"PK\x01\x02");
        out.extend_from_slice(&VERSION_MADE_BY.to_le_bytes());
        out.extend_from_slice(&VERSION_NEEDED.to_le_bytes());
        out.extend_from_slice(&UTF8_FLAG.to_le_bytes());
        out.extend_from_slice(&METHOD_STORE.to_le_bytes());
        out.extend_from_slice(&MOD_TIME.to_le_bytes());
        out.extend_from_slice(&MOD_DATE.to_le_bytes());
        out.extend_from_slice(&entry.crc.to_le_bytes());
        out.extend_from_slice(&entry.size.to_le_bytes());
        out.extend_from_slice(&entry.size.to_le_bytes());
        out.extend_from_slice(&name_len.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // extra len
        out.extend_from_slice(&0u16.to_le_bytes()); // comment len
        out.extend_from_slice(&0u16.to_le_bytes()); // disk number start
        out.extend_from_slice(&0u16.to_le_bytes()); // internal attrs
        out.extend_from_slice(&0u32.to_le_bytes()); // external attrs
        out.extend_from_slice(&entry.offset.to_le_bytes());
        out.extend_from_slice(entry.name);
    }

    let cd_size = u32::try_from(out.len() - cd_offset as usize)
        .expect("ZIP central directory size exceeds 4 GiB");
    let count = u16::try_from(central.len()).expect("ZIP entry count exceeds 65535");

    // End of central directory record: PK\x05\x06
    out.extend_from_slice(b"PK\x05\x06");
    out.extend_from_slice(&0u16.to_le_bytes()); // disk number
    out.extend_from_slice(&0u16.to_le_bytes()); // disk where CD starts
    out.extend_from_slice(&count.to_le_bytes());
    out.extend_from_slice(&count.to_le_bytes());
    out.extend_from_slice(&cd_size.to_le_bytes());
    out.extend_from_slice(&cd_offset.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes()); // comment len

    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::ResearchState;
    use std::collections::HashMap;

    fn read_u16_le(bytes: &[u8], offset: usize) -> u16 {
        u16::from_le_bytes([bytes[offset], bytes[offset + 1]])
    }

    fn read_u32_le(bytes: &[u8], offset: usize) -> u32 {
        u32::from_le_bytes([
            bytes[offset],
            bytes[offset + 1],
            bytes[offset + 2],
            bytes[offset + 3],
        ])
    }

    /// Minimal pure-Rust ZIP parser that verifies local headers, central directory,
    /// EOCD offsets, and CRC32 checksums for every stored entry.
    fn parse_and_verify_zip(zip: &[u8]) -> HashMap<String, String> {
        assert!(zip.len() >= 22, "archive smaller than EOCD");
        let eocd_off = zip.len() - 22;
        assert_eq!(&zip[eocd_off..eocd_off + 4], b"PK\x05\x06");
        let disk_entries = read_u16_le(zip, eocd_off + 8);
        let total_entries = read_u16_le(zip, eocd_off + 10);
        assert_eq!(disk_entries, total_entries);
        let cd_size = read_u32_le(zip, eocd_off + 12) as usize;
        let cd_off = read_u32_le(zip, eocd_off + 16) as usize;
        assert_eq!(cd_off + cd_size, eocd_off);

        let mut files = HashMap::new();
        let mut cursor = cd_off;
        for _ in 0..total_entries {
            assert_eq!(&zip[cursor..cursor + 4], b"PK\x01\x02");
            let method = read_u16_le(zip, cursor + 10);
            assert_eq!(method, 0, "expected STORE compression method 0");
            let cd_crc = read_u32_le(zip, cursor + 16);
            let cd_comp = read_u32_le(zip, cursor + 20) as usize;
            let cd_uncomp = read_u32_le(zip, cursor + 24) as usize;
            assert_eq!(cd_comp, cd_uncomp);
            let name_len = read_u16_le(zip, cursor + 28) as usize;
            let extra_len = read_u16_le(zip, cursor + 30) as usize;
            let comment_len = read_u16_le(zip, cursor + 32) as usize;
            let local_off = read_u32_le(zip, cursor + 42) as usize;
            let cd_name = std::str::from_utf8(&zip[cursor + 46..cursor + 46 + name_len]).unwrap();
            cursor += 46 + name_len + extra_len + comment_len;

            // Verify matching local file header
            assert_eq!(&zip[local_off..local_off + 4], b"PK\x03\x04");
            let lfh_method = read_u16_le(zip, local_off + 8);
            assert_eq!(lfh_method, 0);
            let lfh_crc = read_u32_le(zip, local_off + 14);
            let lfh_comp = read_u32_le(zip, local_off + 18) as usize;
            let lfh_uncomp = read_u32_le(zip, local_off + 22) as usize;
            let lfh_name_len = read_u16_le(zip, local_off + 26) as usize;
            let lfh_extra_len = read_u16_le(zip, local_off + 28) as usize;
            let lfh_name =
                std::str::from_utf8(&zip[local_off + 30..local_off + 30 + lfh_name_len]).unwrap();
            assert_eq!(lfh_name, cd_name);
            assert_eq!(lfh_crc, cd_crc);
            assert_eq!(lfh_comp, cd_comp);
            assert_eq!(lfh_uncomp, cd_uncomp);

            let data_start = local_off + 30 + lfh_name_len + lfh_extra_len;
            let data = &zip[data_start..data_start + lfh_comp];
            assert_eq!(crc32(data), cd_crc, "CRC32 mismatch for {cd_name}");

            let text = std::str::from_utf8(data).expect("OOXML entry must be valid UTF-8");
            files.insert(cd_name.to_owned(), text.to_owned());
        }
        assert_eq!(cursor, eocd_off);
        files
    }

    #[test]
    fn crc32_matches_standard_ieee_vector() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
        assert_eq!(crc32(b""), 0x0000_0000);
    }

    #[test]
    fn xml_escape_escapes_entities_and_strips_control_chars() {
        let raw = "A\x00 & <B>\x07 \"C\"\x1B 'D'\x7F\u{FFFE}\n\tOK";
        let escaped = xml_escape(raw);
        assert_eq!(escaped, "A &amp; &lt;B&gt; &quot;C&quot; &apos;D&apos;\n\tOK");
        assert!(!escaped.chars().any(|c| matches!(c, '\x00'..='\x08' | '\x0B' | '\x0C' | '\x0E'..='\x1F' | '\x7F' | '\u{FFFE}')));
    }

    #[test]
    fn build_docx_packages_all_five_ooxml_files_with_valid_zip_and_sections() {
        let research = Research {
            request_id: Some("sess-42".into()),
            query: "Rust & WebAssembly <2026>".into(),
            state: ResearchState::Completed,
            step: "Completed".into(),
            sources: vec![
                SourceItem {
                    id: "s1".into(),
                    url: "https://example.com/a?x=1&y=2".into(),
                    title: "Primary <Paper>".into(),
                    domain: Some("example.com".into()),
                    order: 0,
                    status: SourceStatus::Reviewed,
                    error: None,
                },
                SourceItem {
                    id: "s2".into(),
                    url: "https://example.org/b".into(),
                    title: "Skipped \"Blog\"".into(),
                    domain: None,
                    order: 1,
                    status: SourceStatus::Skipped,
                    error: Some("Paywall".into()),
                },
            ],
            active_source_id: Some("s1".into()),
            highlights: vec![HighlightItem {
                id: "h1".into(),
                source_id: "s1".into(),
                source_title: "Primary <Paper>".into(),
                source_url: "https://example.com/a?x=1&y=2".into(),
                passage: "Zero-cost abstractions & memory safety's core.".into(),
            }],
            notes: vec![NoteItem {
                id: "n1".into(),
                source_id: "s1".into(),
                highlight_id: Some("h1".into()),
                text: "Check benchmark numbers < 10ms.\x00\x07\x1B\x7F\u{FFFE}".into(),
            }],
            citations: vec![CitationItem {
                id: "c1".into(),
                title: "Wasm Spec".into(),
                url: "https://webassembly.org/spec".into(),
                quote: Some("Portable binary instruction format.".into()),
            }],
            validation: ValidationStatus::Passed,
            validation_notes: "All claims grounded.".into(),
            error: None,
        };

        let bytes = build_docx(&research);
        let files = parse_and_verify_zip(&bytes);
        assert_eq!(files.len(), 5);
        for required in [
            "[Content_Types].xml",
            "_rels/.rels",
            "word/_rels/document.xml.rels",
            "word/styles.xml",
            "word/document.xml",
        ] {
            assert!(files.contains_key(required), "missing {required}");
        }

        let styles = &files["word/styles.xml"];
        for style_id in ["Title", "Heading1", "Normal", "Quote"] {
            assert!(styles.contains(&format!(r#"w:styleId="{style_id}""#)), "missing style {style_id}");
        }

        let doc = &files["word/document.xml"];
        assert!(doc.contains("Rust &amp; WebAssembly &lt;2026&gt;"));
        assert!(doc.contains("Status: Completed | Session ID: sess-42 | Validation: Passed"));
        assert!(doc.contains("All claims grounded."));
        assert!(doc.contains("1. Primary &lt;Paper&gt;"));
        assert!(doc.contains("[Reviewed]"));
        assert!(doc.contains("https://example.com/a?x=1&amp;y=2"));
        assert!(doc.contains("2. Skipped &quot;Blog&quot;"));
        assert!(doc.contains("[Skipped]"));
        assert!(doc.contains("(Error: Paywall)"));
        assert!(doc.contains("Zero-cost abstractions &amp; memory safety&apos;s core."));
        assert!(doc.contains("Source: Primary &lt;Paper&gt; (https://example.com/a?x=1&amp;y=2)"));
        assert!(doc.contains("Check benchmark numbers &lt; 10ms."));
        for forbidden in ['\x00', '\x07', '\x1B', '\x7F', '\u{FFFE}'] {
            assert!(!doc.contains(forbidden), "control char {forbidden:?} leaked into docx XML");
        }
        assert!(doc.contains("Citations"));
        assert!(doc.contains("[1] Wasm Spec"));
        assert!(doc.contains("Portable binary instruction format."));
    }

    #[test]
    fn empty_research_uses_default_title_and_omits_citations_heading() {
        let research = Research::default();
        let bytes = build_docx(&research);
        let files = parse_and_verify_zip(&bytes);
        let doc = &files["word/document.xml"];

        assert!(doc.contains("DICE Research Report"));
        assert!(doc.contains("Status: Idle | Session ID: N/A | Validation: Pending"));
        assert!(doc.contains("No sources discovered."));
        assert!(doc.contains("No saved highlights."));
        assert!(doc.contains("No saved notes."));
        assert!(!doc.contains(">Citations<"));
    }

    #[test]
    fn resolves_highlight_source_fallback_and_preserves_multiline_breaks() {
        let research = Research {
            query: "Multiline & Fallback".into(),
            state: ResearchState::Failed,
            sources: vec![SourceItem {
                id: "s1".into(),
                url: "https://fallback.example/doc".into(),
                title: "Fallback Title".into(),
                status: SourceStatus::Failed,
                error: Some("Timeout".into()),
                ..Default::default()
            }],
            highlights: vec![HighlightItem {
                id: "h1".into(),
                source_id: "s1".into(),
                source_title: String::new(),
                source_url: String::new(),
                passage: "Line one\r\nLine two".into(),
            }],
            notes: vec![NoteItem {
                id: "n1".into(),
                source_id: "s1".into(),
                highlight_id: Some("h1".into()),
                text: "Note line A\nNote line B".into(),
            }],
            error: Some("Network error".into()),
            ..Default::default()
        };

        let bytes = build_docx(&research);
        let files = parse_and_verify_zip(&bytes);
        let doc = &files["word/document.xml"];

        assert!(doc.contains("Error: Network error"));
        assert!(doc.contains("Source: Fallback Title (https://fallback.example/doc)"));
        assert!(doc.contains("Line one</w:t><w:br/><w:t xml:space=\"preserve\">Line two"));
        assert!(doc.contains("Note line A</w:t><w:br/><w:t xml:space=\"preserve\">Note line B"));
        assert!(doc.contains("Highlight: &quot;Line one Line two&quot;"));
    }
}
