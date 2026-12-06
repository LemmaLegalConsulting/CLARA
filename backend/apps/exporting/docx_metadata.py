"""Attach auditable drafting metadata to an OOXML Word package."""

import io
import json
import zipfile
from xml.etree import ElementTree as ET

from lxml import etree

from apps.drafting.audit import ai_audit_counts


CUSTOM_PATH = "docProps/custom.xml"
CUSTOM_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
CUSTOM_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
PROPERTY_PREFIX = "Legal Drafting Tool AI "
REVIEW_REFERENCE_PROPERTY = "CLARA Review ID"

ET.register_namespace("", CUSTOM_NS)
ET.register_namespace("vt", VT_NS)


def _custom_properties(existing, values):
    root = ET.fromstring(existing) if existing else ET.Element(f"{{{CUSTOM_NS}}}Properties")
    for child in list(root):
        name = child.get("name") or ""
        if name.startswith(PROPERTY_PREFIX) or name.casefold() == REVIEW_REFERENCE_PROPERTY.casefold():
            root.remove(child)
    pids = [int(child.get("pid", "1")) for child in root if child.get("pid", "").isdigit()]
    next_pid = max(pids, default=1) + 1
    for name, value, value_type in values:
        prop = ET.SubElement(
            root,
            f"{{{CUSTOM_NS}}}property",
            {"fmtid": FMTID, "pid": str(next_pid), "name": name},
        )
        ET.SubElement(prop, f"{{{VT_NS}}}{value_type}").text = value
        next_pid += 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def embed_ai_audit_metadata(docx_bytes, audit):
    """Return a working copy with its audit, not a previous export's reference."""
    counts = ai_audit_counts(audit)
    values = [
        ("Legal Drafting Tool AI Audit Schema", "1", "lpwstr"),
        ("Legal Drafting Tool AI Interaction Count", str(counts["interactions"]), "i4"),
        ("Legal Drafting Tool AI Paragraph Count", str(counts["paragraphs"]), "i4"),
        ("Legal Drafting Tool AI Source Count", str(counts["sources"]), "i4"),
        (
            "Legal Drafting Tool AI Audit JSON",
            # ASCII escaping keeps OCR/source text containing control or
            # malformed Unicode characters from making the OOXML part invalid;
            # JSON readers restore the original characters.
            json.dumps(audit, ensure_ascii=True, separators=(",", ":"), sort_keys=True),
            "lpwstr",
        ),
    ]
    return _write_custom_properties(docx_bytes, values)


def embed_review_reference(docx_bytes, review_reference):
    """Keep only an opaque CLARA lookup value, not audit details."""
    return _write_custom_properties(docx_bytes, [(REVIEW_REFERENCE_PROPERTY, str(review_reference), "lpwstr")])


def _package_manifest(existing, namespace):
    """Preserve the default OPC namespace expected by strict DOCX readers."""
    root = etree.fromstring(existing, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    if root.nsmap.get(None) == namespace:
        return root
    # Older CLARA exports could add a generated prefix (ns0) to this
    # manifest. Normalize it when the package is rewritten.
    namespaces = {key: value for key, value in root.nsmap.items() if key and value != namespace}
    canonical = etree.Element(root.tag, attrib=root.attrib, nsmap={None: namespace, **namespaces})
    canonical.text = root.text
    for child in list(root):
        canonical.append(child)
    return canonical


def _package_xml(root):
    return etree.tostring(root, encoding="utf-8", xml_declaration=True, standalone=True)


def _content_types(existing):
    root = _package_manifest(existing, CONTENT_TYPES_NS)
    present = any(child.get("PartName") == f"/{CUSTOM_PATH}" for child in root)
    if not present:
        etree.SubElement(
            root,
            f"{{{CONTENT_TYPES_NS}}}Override",
            {"PartName": f"/{CUSTOM_PATH}", "ContentType": CUSTOM_CONTENT_TYPE},
        )
    return _package_xml(root)


def _root_relationships(existing):
    root = _package_manifest(existing, REL_NS)
    present = any(child.get("Type") == CUSTOM_REL_TYPE for child in root)
    if not present:
        used = {child.get("Id") for child in root}
        number = 1
        while f"rIdCustomProperties{number}" in used:
            number += 1
        etree.SubElement(
            root,
            f"{{{REL_NS}}}Relationship",
            {"Id": f"rIdCustomProperties{number}", "Type": CUSTOM_REL_TYPE, "Target": CUSTOM_PATH},
        )
    return _package_xml(root)


def _write_custom_properties(docx_bytes, values):
    source = io.BytesIO(docx_bytes)
    output = io.BytesIO()
    with zipfile.ZipFile(source, "r") as incoming, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as outgoing:
        names = set(incoming.namelist())
        custom = _custom_properties(incoming.read(CUSTOM_PATH) if CUSTOM_PATH in names else None, values)
        replacements = {
            CUSTOM_PATH: custom,
            "[Content_Types].xml": _content_types(incoming.read("[Content_Types].xml")),
            "_rels/.rels": _root_relationships(incoming.read("_rels/.rels")),
        }
        for info in incoming.infolist():
            if info.filename not in replacements:
                outgoing.writestr(info, incoming.read(info.filename))
        for name, content in replacements.items():
            outgoing.writestr(name, content)
    return output.getvalue()


def strip_ai_audit_metadata(docx_bytes):
    """Remove only CLARA's audit properties, retaining unrelated Office metadata."""
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as incoming:
        if CUSTOM_PATH not in incoming.namelist():
            return docx_bytes
        root = ET.fromstring(incoming.read(CUSTOM_PATH))
        audit = [child for child in root if (child.get("name") or "").startswith(PROPERTY_PREFIX)]
        if not audit:
            return docx_bytes
        for child in audit:
            root.remove(child)
        replacements = {}
        if len(root):
            replacements[CUSTOM_PATH] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        else:
            replacements[CUSTOM_PATH] = None
            for path, namespace, attribute, value in [
                ("[Content_Types].xml", CONTENT_TYPES_NS, "PartName", f"/{CUSTOM_PATH}"),
                ("_rels/.rels", REL_NS, "Type", CUSTOM_REL_TYPE),
            ]:
                manifest = _package_manifest(incoming.read(path), namespace)
                for child in list(manifest):
                    if child.get(attribute) == value:
                        manifest.remove(child)
                replacements[path] = _package_xml(manifest)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as outgoing:
            for info in incoming.infolist():
                content = replacements.get(info.filename, incoming.read(info.filename))
                if content is not None:
                    outgoing.writestr(info, content)
    return output.getvalue()
